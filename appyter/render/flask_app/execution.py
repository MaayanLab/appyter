''' Executing notebooks & following their progress

POST {PREFIX}/execute/{instance_id}  start executing an instance (if it isn't already)
GET  {PREFIX}/events/{instance_id}   follow an execution (text/event-stream)

Executions report progress to an event log in storage (see `appyter.ext.events`) rather
 than to this process, so all that's kept in memory here is the set of executions this
 process is currently submitting.
'''
import os
import re
import json
import time
import asyncio
import traceback
import logging
logger = logging.getLogger(__name__)

from aiohttp import web

from appyter.ext.events import events_url, events_fs, clear_events, read_events, relay, execution_log_state, write_events
from appyter.ext.emitter import url_to_emitter
from appyter.ext.uuid import sanitize_sha1sum, generate_uuid
from appyter.ext.urllib import URI
from appyter.render.flask_app.prepare import _prepare_storage, _prepare_executor

# instance_id => the task submitting/relaying its execution
_executions = {}
# the event streams this process is serving (each one polls storage)
_streams = set()
MAX_EVENT_STREAMS = int(os.environ.get('APPYTER_MAX_EVENT_STREAMS', 1000))

async def request_data(request, body=True):
  ''' The request's session variables (see `prepare._prepare_request`), from the
  json body (unless `body` is False, e.g. it's something else), the query string or the
  Authorization header
  '''
  json_body = {}
  if body and request.can_read_body and request.content_type == 'application/json':
    try: json_body = await request.json()
    except ValueError: json_body = {}
    if not isinstance(json_body, dict): json_body = {}
  data = dict(_config=request.app['config'])
  for k in ('_auth', '_storage', '_executor'):
    v = json_body.get(k) or request.query.get(k)
    if v and isinstance(v, str): data[k] = v
  if not data.get('_storage') and request.query.get('storage'):
    data['_storage'] = request.query['storage']
  if not data.get('_auth'):
    m = re.match(r'^Bearer (.+)$', request.headers.get('Authorization', ''))
    if m: data['_auth'] = m.group(1)
  return data

def _instance_id(request):
  instance_id = sanitize_sha1sum(request.match_info['instance_id'])
  if instance_id is None: raise web.HTTPNotFound()
  return instance_id

def _execution_state(storage, instance_id, ipynb):
  ''' One of missing, pending, started or completed
  '''
  from appyter.ext.fsspec.core import url_to_chroot_fs
  from appyter.parse.nb import nb_from_ipynb_io
  with url_to_chroot_fs(str(URI(storage).join('output', instance_id))) as fs:
    try:
      with fs.open(ipynb, 'r') as fr:
        nb = nb_from_ipynb_io(fr)
    except FileNotFoundError:
      return 'missing'
  nbexecute = nb.get('metadata', {}).get('appyter', {}).get('nbexecute', {})
  if 'completed' in nbexecute: return 'completed'
  elif 'started' in nbexecute: return 'started'
  else: return 'pending'

def _started_long_ago(storage, instance_id, ipynb):
  ''' Whether an execution without any events (e.g. from before event logs) started long enough
  ago that it would have written some if it were still running
  '''
  import datetime
  from appyter.ext.events import STALE_TIMEOUT
  from appyter.ext.fsspec.core import url_to_chroot_fs
  from appyter.parse.nb import nb_from_ipynb_io
  with url_to_chroot_fs(str(URI(storage).join('output', instance_id))) as fs:
    with fs.open(ipynb, 'r') as fr:
      nb = nb_from_ipynb_io(fr)
  started = nb.metadata.get('appyter', {}).get('nbexecute', {}).get('started')
  try:
    started = datetime.datetime.fromisoformat(started)
  except (TypeError, ValueError):
    return True
  return (datetime.datetime.now(datetime.timezone.utc) - started).total_seconds() > 2 * STALE_TIMEOUT

def _reset_execution(storage, instance_id, ipynb):
  ''' Allow a failed execution (one which started but never completed) to be executed again
  '''
  from appyter.ext.fsspec.core import url_to_chroot_fs
  from appyter.parse.nb import nb_from_ipynb_io, nb_to_ipynb_io
  with url_to_chroot_fs(str(URI(storage).join('output', instance_id))) as fs:
    with fs.open(ipynb, 'r') as fr:
      nb = nb_from_ipynb_io(fr)
    nbexecute = nb.metadata.get('appyter', {}).pop('nbexecute', None)
    if nbexecute and 'completed' in nbexecute:
      raise RuntimeError('Refusing to reset a completed execution')
    with fs.open(ipynb, 'w') as fw:
      nb_to_ipynb_io(nb, fw)

async def _execute(data, instance_id, storage, fallback_executor):
  config = data['_config']
  async def messages():
    yield dict(type='status', data='Submitting execution...')
    async with _prepare_executor(data, fallback_executor) as executor:
      job = dict(
        cwd=f"output/{instance_id}",
        ipynb=os.path.basename(config['IPYNB']),
        session=instance_id,
        id=generate_uuid(),
        # where the execution reports its progress, relative to `storage`
        url=events_url(instance_id),
        storage=storage,
        debug=config['DEBUG'],
      )
      async for msg in executor._run(**job):
        yield msg
  async with url_to_emitter(events_url(instance_id), storage=storage) as emit:
    await relay(messages(), emit)

async def execute(request):
  instance_id = _instance_id(request)
  if instance_id in _executions:
    return web.json_response(dict(_id=instance_id, status='running'), status=202)
  _executions[instance_id] = None # reserve it while we check on it
  try:
    data = await request_data(request)
    try:
      storage = await _prepare_storage(data)
    except PermissionError:
      raise web.HTTPForbidden()
    state = await asyncio.to_thread(_execution_state, storage, instance_id, os.path.basename(data['_config']['IPYNB']))
    if state == 'missing':
      raise web.HTTPNotFound()
    if state == 'completed':
      return web.json_response(dict(_id=instance_id, status=state), status=200)
    # an execution which isn't complete may be in progress elsewhere (e.g. queued or running
    #  in a job), or may have failed (e.g. the process running it died): its event log tells us
    fs = events_fs(storage, instance_id)
    log_state = await execution_log_state(fs)
    if log_state == 'active' or (state == 'started' and log_state == 'none' and not await asyncio.to_thread(_started_long_ago, storage, instance_id, os.path.basename(data['_config']['IPYNB']))):
      return web.json_response(dict(_id=instance_id, status='running'), status=202)
    if state == 'started':
      logger.info(f"{instance_id}: resubmitting failed execution ({log_state})")
      await asyncio.to_thread(_reset_execution, storage, instance_id, os.path.basename(data['_config']['IPYNB']))
    #
    if 'catalog-integration' in data['_config']['EXTRAS']:
      # if you execute the notebook, it should get registered (only when it's actually
      #  submitted, not by whoever views a running execution), we'll omit metadata which
      #  would already be captured when the instance was created
      try:
        from appyter.extras.catalog_integration.notebooks import InstanceInfo, add_instance
        await add_instance(InstanceInfo(instance=instance_id), auth=data.get('_auth'), config=data.get('_config'))
      except:
        logger.warning(traceback.format_exc())
    # events from a previous attempt (e.g. one which failed)
    await clear_events(fs)
    task = asyncio.create_task(_execute(data, instance_id, storage, request.app['executor']))
  except:
    del _executions[instance_id]
    raise
  _executions[instance_id] = task
  task.add_done_callback(lambda _: _executions.pop(instance_id, None))
  return web.json_response(dict(_id=instance_id, status='submitted'), status=202)

async def events(request):
  instance_id = _instance_id(request)
  data = await request_data(request)
  try:
    storage = await _prepare_storage(data)
  except PermissionError:
    raise web.HTTPForbidden()
  ipynb = os.path.basename(data['_config']['IPYNB'])
  # (only instances which exist have events)
  if await asyncio.to_thread(_execution_state, storage, instance_id, ipynb) == 'missing':
    raise web.HTTPNotFound()
  if len(_streams) >= MAX_EVENT_STREAMS:
    raise web.HTTPServiceUnavailable(reason='Too many viewers, please try again later')
  async def is_complete():
    return await asyncio.to_thread(_execution_state, storage, instance_id, ipynb) == 'completed'
  #
  response = web.StreamResponse(headers={
    'Content-Type': 'text/event-stream',
    'Cache-Control': 'no-cache',
    # don't let nginx buffer the stream
    'X-Accel-Buffering': 'no',
  })
  await response.prepare(request)
  fs = events_fs(storage, instance_id)
  async def on_stale(*failure):
    # recorded in the log so that every viewer sees it, and the execution can be resubmitted,
    #  if the log itself says it's stale (rather than since when we're following it, e.g. it
    #  might have just been (re)submitted) & there's a log (e.g. not an id nobody executed)
    from appyter.ext.events import STALE_TIMEOUT
    log_state = await execution_log_state(fs, stale_timeout=STALE_TIMEOUT / 2)
    if log_state == 'stale':
      await write_events(fs, *failure)
      return True
    elif log_state in {'active', 'ended'}:
      return False
    else:
      return None
  last_write = time.monotonic()
  _streams.add(response)
  try:
    async for msg in read_events(fs, is_complete=is_complete, on_stale=on_stale):
      if msg is not None:
        await response.write(f"data: {json.dumps(msg)}\n\n".encode())
        last_write = time.monotonic()
      elif time.monotonic() - last_write > 15:
        # keep-alive for proxies
        await response.write(b": keep-alive\n\n")
        last_write = time.monotonic()
  except ConnectionResetError:
    # the client went away
    return response
  finally:
    _streams.discard(response)
  await response.write_eof()
  return response

def register(app, prefix):
  from appyter.ext.urllib import join_slash
  app.router.add_post(join_slash(prefix, 'execute', '{instance_id}'), execute)
  app.router.add_get(join_slash(prefix, 'events', '{instance_id}'), events)
