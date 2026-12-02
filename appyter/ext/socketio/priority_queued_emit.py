import asyncio
import itertools
import logging
logger = logging.getLogger(__name__)

class PriorityQueuedEmitMixin:
  ''' A mixin for queuing `emit` calls to get triggered sequentially when `emit_enabled` event is set
  '''
  async def __aenter__(self):
    self._emit_enabled = asyncio.Event()
    self._emit_counter = iter(itertools.count())
    self._emit_queue = asyncio.PriorityQueue()
    self._emit_dispatcher_task = asyncio.create_task(self._emit_dispatcher())

  async def __aexit__(self, *args):
    if self._emit_queue.qsize() != 0:
      logger.warning(f"{self._emit_queue.qsize()} items in queue weren't processed...")
    try:
      self._emit_dispatcher_task.cancel()
      await self._emit_dispatcher_task
    except asyncio.CancelledError:
      pass

  async def _emit_dispatcher(self):
    while True:
      _, _, args, kwargs = await self._emit_queue.get()
      try:
        await self._emit_enabled.wait()
        await super().emit(*args, **{k:v for k,v in kwargs.items() if v})
      except asyncio.CancelledError:
        raise
      except:
        import traceback
        logger.error(traceback.format_exc())
      finally:
        self._emit_queue.task_done()

  async def emit(self, evt, data, priority=0, **kwargs):
    await self._emit_queue.put((
      priority, next(self._emit_counter), 
      (evt, data),
      kwargs,
    ))

  async def disconnect(self, flush_timeout=60):
    if self._emit_enabled.is_set():
      logger.debug('Ensuring emit queue has been fully processed...')
      # if the connection dropped (and doesn't come back), the queue is never processed
      try:
        await asyncio.wait_for(self._emit_queue.join(), flush_timeout)
      except asyncio.TimeoutError:
        logger.warning(f"{self._emit_queue.qsize()} items in queue couldn't be sent within {flush_timeout}s, giving up")
    await super().disconnect()
