from dataclasses import dataclass, asdict
from appyter.extras.catalog_integration.postgrest import postgrest_url, postgrest_rpc

@dataclass(frozen=True,)
class FileInfo:
  file: str
  filename: str
  metadata: dict = None

async def add_file(data: FileInfo, auth=None, config=None):
  return await postgrest_rpc('add_file', asdict(data), auth=auth, config=config)

async def list_files(auth=None, config=None):
  if not auth: raise PermissionError
  import aiohttp
  async with aiohttp.ClientSession(
    headers={
      'Authorization': f"Bearer {auth}",
    },
    raise_for_status=True,
  ) as session:
    async with session.get(
      postgrest_url(config, 'user_file'),
    ) as res:
      return await res.json()
