import asyncio
import datetime
import traceback
from aiohttp import web
from collections import OrderedDict, Counter
import logging
logger = logging.getLogger(__name__)

routes = web.RouteTableDef()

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
      tasks=list(core['tasks'].values()),
      ts=_now(),
    ))

@routes.post('/')
async def on_submit(request):
  ''' Queue a job, returns its position in the queue.
  Submissions are idempotent: a job which is already known (e.g. a retried submission whose
   response was lost) isn't queued again.
  '''
  core = request.app
  request_data = await request.json()
  job_id = request_data['id']
  async with core['tasks_changed']:
    if job_id not in core['tasks']:
      core['tasks'][job_id] = dict(request_data, queued_ts=_now())
      core['tasks_changed'].notify_all()
    return web.json_response(_position(core['tasks'], job_id))

async def dispatcher_ctx(app):
  logger.info('Initializing dispatcher...')
  #
  # job id => job, in submission order, jobs which have started have a `started_ts`
  app['tasks'] = OrderedDict()
  app['tasks_changed'] = asyncio.Condition()
  timeout = app['config'].get('TIMEOUT')
  if timeout: timeout = float(timeout)
  #
  logger.info('Starting background tasks...')
  tasks = [
    asyncio.create_task(
      dispatcher(
        tasks=app['tasks'],
        tasks_changed=app['tasks_changed'],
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

def create_core(config):
  app = web.Application()
  app['config'] = config
  app.add_routes(routes)
  app.cleanup_ctx.append(dispatcher_ctx)
  return app

async def dispatch(job_id, job):
  from appyter.ext.emitter import url_to_emitter
  from appyter.execspec.core import url_to_executor
  async with url_to_executor(job['executor']) as executor:
    async with url_to_emitter(job['url']) as emitter:
      logger.info(f"Dispatching job {job_id}")
      async for msg in executor._run(**job):
        await emitter(msg)

async def dispatcher(tasks=None, tasks_changed=None, jobs_per_image=1, timeout=None):
  ''' A worker: runs the next job which can be run, one at a time
  '''
  while True:
    async with tasks_changed:
      await tasks_changed.wait_for(lambda: _next_job(tasks, jobs_per_image) is not None)
      job_id, job = _next_job(tasks, jobs_per_image)
      job['started_ts'] = _now()
    try:
      await asyncio.wait_for(dispatch(job_id, job), timeout=timeout)
    except asyncio.CancelledError:
      raise
    except asyncio.TimeoutError:
      logger.error(f"dispatch timeout: {job_id} ran for more than {timeout}s")
    except Exception:
      logger.error(f"dispatch error: {traceback.format_exc()}")
    finally:
      # (so a worker cancelled (again) while finishing still frees the slot)
      from appyter.ext.asyncio.helpers import finish_despite_cancellation
      await finish_despite_cancellation(_finish(tasks, tasks_changed, job_id))

async def _finish(tasks, tasks_changed, job_id):
  async with tasks_changed:
    tasks.pop(job_id, None)
    tasks_changed.notify_all()
