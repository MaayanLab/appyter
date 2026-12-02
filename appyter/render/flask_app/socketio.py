import hmac
import uuid
import hashlib
import traceback
import logging
logger = logging.getLogger(__name__)

from appyter.ext.socketio import AsyncServer

def forward_token(secret_key, room):
  ''' A token allowing whoever holds it (i.e. the execution of an instance) to forward events
  to its room, see `AppyterAsyncServer.can_forward`. It's derived from the secret key so that it
  remains valid as long as the execution runs (e.g. queued in the dispatcher) without keeping state,
  (set APPYTER_SECRET_KEY for it to remain valid across restarts)
  '''
  return hmac.new(str(secret_key).encode(), f"forward:{room}".encode(), hashlib.sha256).hexdigest()

class AppyterAsyncServer(AsyncServer):
  async def can_forward(self, sid, to):
    async with self.session(sid) as sess:
      return sess.get('forward_to') is not None and sess.get('forward_to') == to

socketio = AppyterAsyncServer(async_mode='aiohttp', cors_allowed_origins=[])

# socketio only supports one handler per event, so we dispatch disconnects to all registered handlers
_disconnect_handlers = []
def on_disconnect(handler):
  _disconnect_handlers.append(handler)
  return handler

@socketio.on('disconnect')
async def _disconnect(sid, *args):
  for handler in _disconnect_handlers:
    try:
      await handler(sid)
    except Exception:
      logger.error(traceback.format_exc())

@socketio.on('connect')
async def _(sid, environ, auth=None):
  request = environ['aiohttp.request']
  uid = request.headers.get('Authorization')
  if uid is None:
    uid = str(uuid.uuid4())
  logger.debug(f"connect: {uid} ({sid})")
  async with socketio.session(sid) as sess:
    sess['uid'] = uid
    sess['request_url'] = request_url = f"{request.scheme}://{request.host}{request.path}"
    if not request.app['config']['DEBUG']:
      public_url = request.app['config'].get('PUBLIC_URL')
      request_url = sess['request_url']
      if not public_url or not request_url.startswith(public_url):
        logger.warning(f"This could cause issues in production:\n{request_url=} {public_url=}")
    sess['config'] = request.app['config']
    # executions authenticate with the token they were given to forward events to their room
    if isinstance(auth, dict) and isinstance(auth.get('room'), str) and isinstance(auth.get('token'), str):
      if hmac.compare_digest(auth['token'], forward_token(request.app['config']['SECRET_KEY'], auth['room'])):
        sess['forward_to'] = auth['room']
      else:
        logger.warning(f"{sid} presented an invalid forward token for {auth['room']}")
    sess['executor'] = request.app['executor']
  #
  from appyter.render.flask_app.room_manager import ensure_joined
  await ensure_joined(sid)
