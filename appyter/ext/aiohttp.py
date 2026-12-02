import asyncio
import aiohttp, aiohttp.web
import contextlib
import logging
from appyter.ext.asyncio.helpers import ensure_sync

logger = logging.getLogger(__name__)

@contextlib.asynccontextmanager
async def with_app_running(app, host='127.0.0.1', port=5000, path=None, ssl_context=None):
  runner = aiohttp.web.AppRunner(app)
  await runner.setup()
  if path:
    site = aiohttp.web.UnixSite(runner, path, ssl_context=ssl_context)
    logger.info(f"Starting server at unix://{path}")
  elif port is not None:
    site = aiohttp.web.TCPSite(runner, host, port, ssl_context=ssl_context)
    logger.info(f"Starting server on http://{host}:{port}")
  else:
    raise NotImplementedError
  await site.start()
  try:
    yield
  finally:
    logger.info(f"Cleaning up server...")
    await runner.cleanup()

@ensure_sync
async def _run_app(app, host='127.0.0.1', port=5000, path=None):
  async with with_app_running(app, host=host, port=port, path=path):
    try:
      await asyncio.Event().wait()
    except asyncio.CancelledError:
      pass

def run_app(app, host='127.0.0.1', port=5000, path=None):
  ''' Run the app until interrupted. SIGTERM (e.g. how kubernetes stops a pod) is handled like
  SIGINT, so that the app is shut down gracefully (e.g. its cleanup contexts run) rather than
  the process being killed outright.
  '''
  import signal, threading
  if threading.current_thread() is threading.main_thread():
    signal.signal(signal.SIGTERM, signal.default_int_handler)
  return _run_app(app, host=host, port=port, path=path)
