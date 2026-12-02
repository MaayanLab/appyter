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

from appyter.ext.events import events_url, events_fs, clear_events, read_events, relay
from appyter.ext.emitter import url_to_emitter
from appyter.ext.uuid import sanitize_sha1sum, generate_uuid
from appyter.ext.urllib import URI
from appyter.render.flask_app.prepare import _prepare_storage, _prepare_executor

# instance_id => the task submitting/relaying its execution
_executions = {}

async def request_data(request):
  ''' The request's session variables (see `prepare._prepare_request`), from the
  json body, the query string or the Authorization header
  '''
  body = {}
  if request.can_read_body and request.content_type == 'application/json':
    try: body = await request.json()
    except ValueError: body = {}
  data = dict(_config=request.app['config'])
  for k in ('_auth', '_storage', '_executor'):
    v = body.get(k) or request.query.get(k)
    if v: data[k] = v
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
    #
    if 'catalog-integration' in data['_config']['EXTRAS']:
      # if you execute the notebook, it should get registered
      #  we'll omit metadata which would already be captured
      #  when the instance was created
      try:
        from appyter.extras.catalog_integration.notebooks import InstanceInfo, add_instance
        await add_instance(InstanceInfo(instance=instance_id), auth=data.get('_auth'), config=data.get('_config'))
      except:
        logger.warning(traceback.format_exc())
    #
    if state != 'pending':
      return web.json_response(dict(_id=instance_id, status=state), status=200)
    # events from a previous attempt (e.g. one which failed to start)
    await clear_events(events_fs(storage, instance_id))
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
  last_write = time.monotonic()
  try:
    async for msg in read_events(events_fs(storage, instance_id), is_complete=is_complete):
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
  await response.write_eof()
  return response

def register(app, prefix):
  from appyter.ext.urllib import join_slash
  app.router.add_post(join_slash(prefix, 'execute', '{instance_id}'), execute)
  app.router.add_get(join_slash(prefix, 'events', '{instance_id}'), events)
