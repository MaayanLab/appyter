import socketio
import logging
logger = logging.getLogger(__name__)

from appyter.ext.socketio.priority_queued_emit import PriorityQueuedEmitMixin
from appyter.ext.socketio.chunked_emit import ChunkedEmitMixin

class AsyncServer(
  ChunkedEmitMixin,
  PriorityQueuedEmitMixin,
  socketio.AsyncServer,
):
  ''' Server with packet forwarding.
  `async with` is necessary for initialization
  '''
  def __init__(self, *args, **kwargs):
    ChunkedEmitMixin.__init__(self)
    PriorityQueuedEmitMixin.__init__(self)
    socketio.AsyncServer.__init__(self, *args, **kwargs)
    self._listeners = { 'forward': [] }

  async def __aenter__(self):
    await super().__aenter__()
    super().on('forward')(self._on_forward)
    self._emit_enabled.set()
    return self
  
  async def __aexit__(self, *args):
    await super().__aexit__(*args)

  async def can_forward(self, sid, to):
    ''' Whether the client `sid` may forward messages to `to`, by default it may not
    '''
    return False

  async def _on_forward(self, sid, data):
    # forward events from clients are only relayed if they're allowed to forward to that room,
    #  otherwise anyone could send anything (e.g. scripts in notebook outputs) to anyone
    if not isinstance(data, dict) or not isinstance(data.get('to'), str) or not isinstance(data.get('event'), str) or 'data' not in data:
      logger.warning(f"{sid} sent an invalid forward")
      return
    if not await self.can_forward(sid, data['to']):
      logger.warning(f"{sid} isn't allowed to forward to {data['to']}")
      return
    await self.forward(sid, data)

  async def forward(self, sid, data):
    ''' Relay an event to a room (`sid` is the sender, None for the server itself), unlike `forward`
    events received from clients, this isn't checked
    '''
    logger.debug(f"{sid} forward {data['event']} to {data['to']}")
    await super().emit(data['event'], data['data'], priority=max(0, int(data.get('priority') or 0)) + 1, to=data['to'], skip_sid=sid)
    for listener in self._listeners['forward']:
      await listener(sid, data)

  def on(self, event):
    if event == 'forward':
      return self._listeners['forward'].append
    else:
      return super().on(event)
