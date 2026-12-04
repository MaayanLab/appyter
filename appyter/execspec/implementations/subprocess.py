import os
import asyncio
import sys
import json
import traceback
import logging
logger = logging.getLogger()

from appyter.execspec.spec import AbstractExecutor
from appyter.ext.asyncio.subprocess import sh
from appyter.ext.json import async_json_loads

class SubprocessExecutor(AbstractExecutor):
  ''' Run executions in a subprocess
  '''
  protocol = 'subprocess'

  async def _submit(self, **job):
    async for msg, done in sh(
      sys.executable, '-u', '-m',
      'appyter', 'nbexecute',
      '-w', f"storage://{job['cwd']}",
      '-s', 'file:///dev/stdout',
      '--fuse=true',
      job['ipynb'],
      stderr=sys.stderr,
      env=dict(
        { k: v for k, v in os.environ.items() if not k.startswith('APPYTER_') },
        PYTHONPATH=':'.join(sys.path),
        # (rather than an argument, visible to anyone on the host, the storage may have credentials)
        APPYTER_DATA_DIR=job['storage'],
      ),
    ):
      yield msg, done

  async def _run(self, **job):
    yield dict(type='status', data=f"Launching subprocess...")
    async for msg, done in self._submit(**job):
      if not done:
        try: yield await async_json_loads(msg)
        except asyncio.CancelledError: raise
        except Exception: logger.warning(traceback.format_exc())
    if msg != 0:
      from appyter.ext.events import FAILURE_MESSAGE
      yield dict(type='error', data=f"The execution exited unexpectedly (exit code {msg}). {FAILURE_MESSAGE}")
