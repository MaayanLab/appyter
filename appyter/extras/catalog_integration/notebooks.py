import logging
logger = logging.getLogger(__name__)
from dataclasses import dataclass, asdict
from appyter.extras.catalog_integration.postgrest import postgrest_rpc

@dataclass(frozen=True,)
class InstanceInfo:
  instance: str
  metadata: dict = None

async def add_instance(data: InstanceInfo, auth=None, config=None):
  return await postgrest_rpc('add_instance', asdict(data), auth=auth, config=config)
