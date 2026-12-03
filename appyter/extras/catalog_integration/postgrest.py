import os
from appyter.ext.urllib import join_url, parent_url

def postgrest_url(config, path):
  ''' The catalog's postgrest api, served under the catalog at /postgrest by default.
  APPYTER_POSTGREST_URL can point elsewhere (e.g. postgrest's internal url in kubernetes).
  '''
  base = os.environ.get('APPYTER_POSTGREST_URL') or join_url(parent_url(config['PUBLIC_URL']), 'postgrest')
  return join_url(base, path)

async def postgrest_rpc(name, data, auth=None, config=None):
  ''' Call a postgrest rpc function, returning its result (None for functions returning void,
  which recent versions of postgrest answer with 204 No Content)
  '''
  import aiohttp
  async with aiohttp.ClientSession(
    headers={
      'Authorization': f"Bearer {auth}",
    } if auth else {},
  ) as session:
    async with session.post(
      postgrest_url(config, f"rpc/{name}"),
      json=data,
    ) as res:
      if not res.ok:
        raise Exception(f"{res.status}: {await res.text()}")
      if res.status == 204 or not await res.read():
        return None
      return await res.json(content_type=None)
