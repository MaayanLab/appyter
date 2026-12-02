import re
import hmac
import asyncio
import datetime
import traceback
from aiohttp import web
from collections import OrderedDict, Counter
import logging
logger = logging.getLogger(__name__)

routes = web.RouteTableDef()

# executor options a job may use by default, see `_executor_allowed`
DEFAULT_EXECUTOR_PROTOCOLS = {'kube', 'docker'}
DEFAULT_EXECUTOR_OPTION = re.compile(r'fuse|resources\.(limits|requests)\.[A-Za-z0-9_.-]+')

def _executor_allowed(executor, pattern=None):
  ''' Whether jobs may use this executor: it decides what runs, how (e.g. docker flags, privileged
  pods) & where. When configured, it must match `pattern`, otherwise it must be a kube/docker
  executor with at most fuse & resources options.
  '''
  if not isinstance(executor, str): return False
  if pattern: return re.fullmatch(pattern, executor) is not None
  protocol, sep, rest = executor.partition('::')
  if not sep or protocol not in DEFAULT_EXECUTOR_PROTOCOLS: return False
  image, _, options = rest.partition('#')
  if not image or '?' in image or '::' in rest: return False
  if not options: return True
  if not options.startswith('?'): return False
  import urllib.parse
  try:
    options = urllib.parse.parse_qsl(options[1:], keep_blank_values=True, strict_parsing=True)
  except ValueError:
    return False
  return all(DEFAULT_EXECUTOR_OPTION.fullmatch(key) for key, _ in options)

def _validate_job(job, config):
  ''' An error message if the job isn't valid '''
  if not isinstance(job, dict): return 'Invalid job'
  for key in ('id', 'executor', 'url', 'storage', 'cwd', 'ipynb'):
    if not isinstance(job.get(key), str) or not job[key]: return f"Invalid job, {key} is required"
  if not _executor_allowed(job['executor'], config.get('EXECUTOR_PATTERN')): return 'Executor not allowed'
  # where the job reports its progress: the instance's event log in its storage
  if not re.fullmatch(r'storage://events/[0-9a-f]{40}/', job['url']): return 'Invalid job url'
  return None

@web.middleware
async def token_auth(request, handler):
  ''' When the dispatcher has a token (APPYTER_DISPATCHER_TOKEN), it's required to use it '''
  token = request.app['config'].get('TOKEN')
  if token:
    if not hmac.compare_digest(request.headers.get('Authorization', ''), f"Bearer {token}"):
      raise web.HTTPUnauthorized()
  return await handler(request)

def _already_executed(job):
  ''' Whether the job's notebook was already executed (or is executing), according to storage
  '''
  from appyter.ext.urllib import URI
  from appyter.ext.fsspec.core import url_to_chroot_fs
  from appyter.parse.nb import nb_from_ipynb_io
  if not all(job.get(k) for k in ('storage', 'cwd', 'ipynb')): return False
  try:
    with url_to_chroot_fs(str(URI(job['storage']).join(job['cwd']))) as fs:
      with fs.open(job['ipynb'], 'r') as fr:
        nb = nb_from_ipynb_io(fr)
  except FileNotFoundError:
    return False
  except Exception:
    logger.warning(f"couldn't check whether {job.get('id')} was already executed: {traceback.format_exc()}")
    return False
  return 'started' in nb.get('metadata', {}).get('appyter', {}).get('nbexecute', {})

def _now():
  return datetime.datetime.now().replace(tzinfo=datetime.timezone.utc).isoformat()

def _position(tasks, job_id):
  ''' The number of jobs which haven't started yet, up to & including this one (in submission order)
  '''
  position = 0
  for task_id, task in tasks.items():
    if 'started_ts' not in task: position += 1
    if task_id == job_id: return position
  return position

def _next_job(tasks, jobs_per_image):
  ''' The earliest submitted job which hasn't started & whose image has a free slot
  '''
  running = Counter(task.get('executor') for task in tasks.values() if 'started_ts' in task)
  for task_id, task in tasks.items():
    if 'started_ts' not in task and running[task.get('executor')] < jobs_per_image:
      return task_id, task
  return None

@routes.get('/')
async def on_get(request):
  core = request.app
  async with core['tasks_changed']:
    return web.json_response(dict(
      # (not the job's storage & url, which may contain credentials/tokens)
      tasks=[
        {k: task[k] for k in ('id', 'executor', 'queued_ts', 'started_ts') if k in task}
        for task in core['tasks'].values()
      ],
      ts=_now(),
    ))

@routes.post('/')
async def on_submit(request):
  ''' Queue a job, returns its position in the queue (0 if it was already executed).
  Submissions are idempotent: a job which is already queued or running (e.g. a retried
   submission whose response was lost) isn't queued again, nor is one whose notebook was
   already executed according to storage (e.g. a retry which arrived after it finished).
  '''
  core = request.app
  try:
    request_data = await request.json()
  except ValueError:
    raise web.HTTPBadRequest(reason='Invalid job')
  error = _validate_job(request_data, core['config'])
  if error:
    logger.warning(f"rejected job: {error}")
    raise web.HTTPBadRequest(reason=error)
  job_id = request_data['id']
  async with core['tasks_changed']:
    known = job_id in core['tasks']
    if not known and len(core['tasks']) >= int(core['config'].get('MAX_QUEUED') or 1000):
      raise web.HTTPServiceUnavailable(reason='The queue is full')
  if not known and await asyncio.to_thread(_already_executed, request_data):
    return web.json_response(0)
  async with core['tasks_changed']:
    if job_id not in core['tasks']:
      # the job's event log is kept open (with heartbeats) from now on, so that viewers can tell
      #  a queued job from one nobody is reporting on anymore
      from appyter.ext.events import EventLogWriter, url_to_events_fs
      event_log = EventLogWriter(url_to_events_fs(request_data['url'], storage=request_data['storage']))
      core['event_logs'][job_id] = await event_log.__aenter__()
      core['tasks'][job_id] = dict(request_data, queued_ts=_now())
      core['tasks_changed'].notify_all()
    return web.json_response(_position(core['tasks'], job_id))

async def dispatcher_ctx(app):
  logger.info('Initializing dispatcher...')
  #
  # job id => job, in submission order, jobs which have started have a `started_ts`
  app['tasks'] = OrderedDict()
  app['tasks_changed'] = asyncio.Condition()
  # job id => its (open) event log
  app['event_logs'] = {}
  timeout = app['config'].get('TIMEOUT')
  if timeout: timeout = float(timeout)
  #
  logger.info('Starting background tasks...')
  tasks = [
    asyncio.create_task(
      dispatcher(
        tasks=app['tasks'],
        tasks_changed=app['tasks_changed'],
        event_logs=app['event_logs'],
        jobs_per_image=int(app['config']['JOBS_PER_IMAGE']),
        timeout=timeout,
      )
    )
    for _ in range(int(app['config']['JOBS']))
  ]
  yield
  # (e.g. while the server shuts down, we may be cancelled again before we're done)
  from appyter.ext.asyncio.helpers import finish_despite_cancellation
  await finish_despite_cancellation(_shutdown(app, tasks))

async def _shutdown(app, workers):
  # queued jobs only exist in memory, they're lost either way (running ones are cancelled)
  for worker in workers:
    worker.cancel()
  for worker in workers:
    try:
      await worker
    except asyncio.CancelledError:
      pass
  # let the viewers of jobs which never started know now, rather than when they go stale
  from appyter.ext.events import FAILURE_MESSAGE
  for job_id, event_log in list(app['event_logs'].items()):
    try:
      await event_log.emit(dict(type='error', data=FAILURE_MESSAGE))
      await event_log.emit(dict(type='end'))
      await event_log.__aexit__(None, None, None)
    except Exception:
      logger.warning(f"failed to close the event log of {job_id}", exc_info=True)
  app['event_logs'].clear()

def create_core(config):
  app = web.Application(middlewares=[token_auth])
  app['config'] = config
  if not config.get('TOKEN'):
    logger.warning('The dispatcher has no token (APPYTER_DISPATCHER_TOKEN): anyone who can reach it can submit jobs')
  app.add_routes(routes)
  app.cleanup_ctx.append(dispatcher_ctx)
  return app

async def dispatch(job_id, job, emit):
  from appyter.ext.events import relay
  from appyter.execspec.core import url_to_executor
  async def messages():
    async with url_to_executor(job['executor']) as executor:
      logger.info(f"Dispatching job {job_id}")
      async for msg in executor._run(**job):
        yield msg
  await relay(messages(), emit)

async def dispatcher(tasks=None, tasks_changed=None, event_logs=None, jobs_per_image=1, timeout=None):
  ''' A worker: runs the next job which can be run, one at a time
  '''
  while True:
    async with tasks_changed:
      await tasks_changed.wait_for(lambda: _next_job(tasks, jobs_per_image) is not None)
      job_id, job = _next_job(tasks, jobs_per_image)
      job['started_ts'] = _now()
    event_log = event_logs.get(job_id)
    try:
      await asyncio.wait_for(dispatch(job_id, job, event_log.emit), timeout=timeout)
    except asyncio.CancelledError:
      raise
    except asyncio.TimeoutError:
      logger.error(f"dispatch timeout: {job_id} ran for more than {timeout}s")
    except Exception:
      logger.error(f"dispatch error: {traceback.format_exc()}")
    finally:
      # (so a worker cancelled (again) while finishing still closes the log & frees the slot)
      from appyter.ext.asyncio.helpers import finish_despite_cancellation
      await finish_despite_cancellation(_finish(tasks, tasks_changed, event_logs, job_id))

async def _finish(tasks, tasks_changed, event_logs, job_id):
  event_log = event_logs.pop(job_id, None)
  if event_log is not None:
    try: await event_log.__aexit__(None, None, None)
    except Exception: logger.warning(f"failed to close the event log of {job_id}", exc_info=True)
  async with tasks_changed:
    tasks.pop(job_id, None)
    tasks_changed.notify_all()
