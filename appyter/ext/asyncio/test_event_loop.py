import time
import asyncio
import threading
from appyter.ext.asyncio import event_loop
from appyter.ext.asyncio.helpers import ensure_sync

async def _answer():
  await asyncio.sleep(0)
  return 42

def test_event_loop_slow_thread_start(monkeypatch):
  ''' The loop thread may start running the loop well after new_event_loop returns (e.g. under
  emulation), the loop must still run (previously: "This event loop is already running")
  '''
  run = event_loop.EventLoopThread.run
  def slow_run(self):
    time.sleep(0.5)
    return run(self)
  monkeypatch.setattr(event_loop.EventLoopThread, 'run', slow_run)
  errors = []
  excepthook = threading.excepthook
  threading.excepthook = lambda args: errors.append(args.exc_value)
  try:
    with event_loop.with_event_loop() as loop:
      assert loop.is_running()
      assert asyncio.run_coroutine_threadsafe(_answer(), loop).result(timeout=5) == 42
      assert ensure_sync(_answer)() == 42
  finally:
    threading.excepthook = excepthook
  assert errors == []

def test_event_loop_runs_in_its_thread():
  with event_loop.with_event_loop() as loop:
    assert loop.is_running()
    assert ensure_sync(_answer)() == 42
    async def thread_ident():
      return threading.get_ident()
    future = asyncio.run_coroutine_threadsafe(thread_ident(), loop)
    assert future.result(timeout=5) != threading.get_ident()
