import contextlib
import logging
logger = logging.getLogger(__name__)

def json_emitter_factory(output):
  async def json_emitter(obj):
    import json
    # flushed: whoever reads this (e.g. the subprocess & docker executors) is following progress
    print(json.dumps(obj), file=output, flush=True)
  return json_emitter

@contextlib.asynccontextmanager
async def url_to_emitter(url, storage=None):
  ''' Get an emitter for a url:
  file://...               write json lines to a file (e.g. file:///dev/stdout)
  storage://events/{id}/   write to the event log of an execution, see `appyter.ext.events`
                            `storage` resolves `storage://` explicitly, otherwise the
                            registered storage (see `appyter.ext.fsspec.storage`) is used
  '''
  if url.startswith('file://'):
    import fsspec
    with fsspec.open(url, 'w') as fw:
      yield json_emitter_factory(fw)
  elif url.startswith('storage://'):
    from appyter.ext.events import EventLogWriter, url_to_events_fs
    async with EventLogWriter(url_to_events_fs(url, storage=storage)) as writer:
      yield writer.emit
  else:
    logger.error(f"Emitter not recognized ({url}), falling back to stderr")
    import fsspec
    with fsspec.open('file:///dev/stderr', 'w') as fw:
      yield json_emitter_factory(fw)
