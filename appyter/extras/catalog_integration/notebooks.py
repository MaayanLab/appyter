import logging
logger = logging.getLogger(__name__)
from dataclasses import dataclass, asdict
from appyter.extras.catalog_integration.postgrest import postgrest_url

@dataclass(frozen=True,)
class InstanceInfo:
  instance: str
  metadata: dict = None

async def add_instance(data: InstanceInfo, auth=None, config=None):
  import aiohttp
  async with aiohttp.ClientSession(
    headers={
      'Authorization': f"Bearer {auth}",
    } if auth else {},
  ) as session:
    async with session.post(
      postgrest_url(config, 'rpc/add_instance'),
      json=asdict(data),
    ) as res:
      if res.status != 200:
        raise Exception(await res.text())
      return await res.json()
