''' Live reloading in development

GET  {PREFIX}/livereload  browsers follow this (text/event-stream) and reload on events
POST {PREFIX}/livereload  the development server triggers a reload
'''
import asyncio
import logging
from aiohttp import web

logger = logging.getLogger(__name__)

_listeners = set()

async def follow(request):
  response = web.StreamResponse(headers={
    'Content-Type': 'text/event-stream',
    'Cache-Control': 'no-cache',
    'X-Accel-Buffering': 'no',
  })
  await response.prepare(request)
  queue = asyncio.Queue()
  _listeners.add(queue)
  try:
    await response.write(b": connected\n\n")
    while True:
      try:
        await asyncio.wait_for(queue.get(), timeout=15)
        await response.write(b"event: livereload\ndata: {}\n\n")
      except asyncio.TimeoutError:
        await response.write(b": keep-alive\n\n")
  except ConnectionResetError:
    return response
  finally:
    _listeners.discard(queue)

async def trigger(request):
  logger.info('Live reloading...')
  for queue in _listeners:
    queue.put_nowait(None)
  return web.json_response(len(_listeners))

def register(app, prefix):
  from appyter.ext.urllib import join_slash
  app.router.add_get(join_slash(prefix, 'livereload'), follow)
  app.router.add_post(join_slash(prefix, 'livereload'), trigger)
