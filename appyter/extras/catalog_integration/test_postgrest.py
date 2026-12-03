import pytest
from aiohttp import web
from appyter.ext.asyncio.helpers import ensure_sync
from appyter.ext.asyncio.event_loop import with_event_loop
from appyter.extras.catalog_integration.postgrest import postgrest_rpc

@pytest.fixture(scope="session", autouse=True)
def event_loop_fixture():
  with with_event_loop():
    yield

async def _call(monkeypatch, name, data):
  ''' A minimal postgrest: void functions answer 204 (like postgrest>=12), others json '''
  calls = []
  async def rpc(request):
    calls.append((request.match_info['name'], await request.json(), request.headers.get('Authorization')))
    if request.match_info['name'] == 'void': return web.Response(status=204)
    if request.match_info['name'] == 'json': return web.json_response(dict(ok=True))
    return web.Response(status=404, text='not found')
  app = web.Application()
  app.router.add_post('/rpc/{name}', rpc)
  runner = web.AppRunner(app)
  await runner.setup()
  site = web.TCPSite(runner, '127.0.0.1', 0)
  await site.start()
  port = site._server.sockets[0].getsockname()[1]
  monkeypatch.setenv('APPYTER_POSTGREST_URL', f"http://127.0.0.1:{port}")
  try:
    return await postgrest_rpc(name, data, auth='token', config={}), calls
  finally:
    await runner.cleanup()

def test_postgrest_rpc_void(monkeypatch):
  result, calls = ensure_sync(_call)(monkeypatch, 'void', dict(instance='x'))
  assert result is None
  assert calls == [('void', dict(instance='x'), 'Bearer token')]

def test_postgrest_rpc_json(monkeypatch):
  result, _ = ensure_sync(_call)(monkeypatch, 'json', {})
  assert result == dict(ok=True)

def test_postgrest_rpc_error(monkeypatch):
  with pytest.raises(Exception, match='404: not found'):
    ensure_sync(_call)(monkeypatch, 'missing', {})
