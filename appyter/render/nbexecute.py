import os
import sys
import click
import fsspec
import asyncio
import pathlib
import datetime
import traceback
import logging
logger = logging.getLogger(__name__)

from appyter import __version__
from appyter.cli import cli
from appyter.ext.emitter import json_emitter_factory
from appyter.ext.fsspec.core import url_to_chroot_fs
from appyter.ext.asyncio.helpers import ensure_sync, ensure_async
from appyter.ext.nbclient import NotebookClientIOPubHook
from appyter.parse.nb import nb_from_ipynb_io, nb_to_ipynb_io, nb_to_json
from appyter.ext.click import click_option_setenv, click_argument_setenv
from appyter.ext.urllib import URI

def cell_is_code(cell):
    return cell.get('cell_type') == 'code'

def cell_has_error(cell):
    for output in cell['outputs']:
        if output['output_type'] == 'error':
            return True
    return False

def iopub_hook_factory(nb, emit):
  async def iopub_hook(cell, cell_index):
    await emit({ 'type': 'cell', 'data': [cell, cell_index] })
  return iopub_hook

def ensure_saved(fs, ipynb, nb):
  ''' The notebook was written through the fuse mount, where its upload happens in the fuse process
  which doesn't report failures to us (the final notebook was occasionally missing from storage while
  the execution looked successful): make sure storage has it, writing it directly otherwise.

  The stored notebook is this execution's final one if it has its completion time (serializations
  differ, e.g. by the cell ids nbformat generates).
  '''
  from appyter.ext.asyncio.try_n_times import try_n_times
  completed = nb.metadata['appyter']['nbexecute']['completed']
  def is_saved():
    try:
      with fs.open(ipynb, 'r') as fr:
        stored = nb_from_ipynb_io(fr)
    except FileNotFoundError:
      return False
    return stored.get('metadata', {}).get('appyter', {}).get('nbexecute', {}).get('completed') == completed
  if is_saved(): return
  logger.warning(f"{ipynb} didn't reach storage through the mount, writing it directly")
  def write():
    with fs.open(ipynb, 'w') as fw:
      nb_to_ipynb_io(nb, fw)
    assert is_saved(), f"{ipynb} couldn't be saved"
  try_n_times(3, write)

def nbexecute_sync(ipynb='', emit=json_emitter_factory(sys.stdout), cwd='', subscribe=None, fuse=False):
  logger.info('starting')
  assert callable(emit), 'Emit must be callable'
  emit_sync = ensure_sync(emit)
  with fsspec.open(str(URI(cwd).join(ipynb)), 'r') as fr:
    nb = nb_from_ipynb_io(fr)
  #
  if 'appyter' not in nb.metadata:
    logger.warning('detected legacy format, upgrading..')
    nb.metadata['appyter'] = {
      'nbconstruct': {
        'version': 'unknown',
      }
    }
  #
  if 'nbexecute' not in nb.metadata['appyter']:
    nb.metadata['appyter']['nbexecute'] = {
      'version': __version__,
    }
  #
  if 'execution_info' in nb.metadata:
    logger.warning('detected legacy format, upgrading..')
    nb.metadata['appyter']['nbexecute'].update(
      version='unknown',
      started=nb.metadata['execution_info'].get('started'),
      completed=nb.metadata['execution_info'].get('completed'),
    )
    del nb.metadata['execution_info']
  #
  if 'completed' in nb.metadata['appyter']['nbexecute']:
    emit_sync({ 'type': 'error', 'data': f"Execution already completed at {nb.metadata['appyter']['nbexecute']['completed']}" })
    emit_sync({ 'type': 'end', 'data': { 'completed': True } })
    return
  elif 'started' in nb.metadata['appyter']['nbexecute']:
    # another execution is (or was) running, we don't end its event stream
    emit_sync({ 'type': 'error', 'data': f"Execution already started at {nb.metadata['appyter']['nbexecute']['started']}" })
    return
  #
  emit_sync({ 'type': 'status', 'data': 'Starting' })
  state = dict(progress=0, status='Starting')
  #
  try:
    files = nb.metadata['appyter']['nbconstruct'].get('files')
    logger.debug(f"{cwd=} {files=}")
    # writes through a fuse mount need a seekable local write cache (fsspec remote files only seek in read mode)
    with url_to_chroot_fs(cwd, pathmap=files, cached=fuse) as fs:
      with fs.mount(fuse=fuse) as mnt:
        # setup execution_info with start time
        nb.metadata['appyter']['nbexecute']['started'] = datetime.datetime.now().replace(tzinfo=datetime.timezone.utc).isoformat()
        with (mnt/ipynb).open('w') as fw:
          nb_to_ipynb_io(nb, fw)
        exc, ret = ensure_sync(nbexecute_async_inner)(nb, mnt, emit=emit, subscribe=subscribe)
        nb = ret['nb']
        state = ret['state']
        if exc:
          logger.info(f"execution error: {exc!r}")
          emit_sync({ 'type': 'error', 'data': str(exc) })
        # Save execution completion time
        logger.info('saving')
        nb.metadata['appyter']['nbexecute']['completed'] = datetime.datetime.now().replace(tzinfo=datetime.timezone.utc).isoformat()
        # save additional files
        # TODO: in the future we should individual files and include the original urls here
        nb.metadata['appyter']['nbexecute']['files'] = {
          path: path
          for path in (
            str(p.relative_to(mnt))
            for p in mnt.rglob('*')
            if p.is_file()
          )
          if path not in (files.keys()|{ipynb})
        }
        #
        with (mnt/ipynb).open('w') as fw:
          nb_to_ipynb_io(nb, fw)
        #
        logger.info('finalized')
      if fuse:
        ensure_saved(fs, ipynb, nb)
    # the mount is closed now so everything has been written to storage
    if not exc and state['status'] == 'Saving...':
      state['status'] = 'Success'
      emit_sync({ 'type': 'status', 'data': state['status'] })
    emit_sync({ 'type': 'end', 'data': { 'completed': True } })
  except Exception:
    logger.error(traceback.format_exc())
    if state['status'] not in {'Saving...', 'Success'}:
      emit_sync({ 'type': 'error', 'data': f"Error occured while executing" })
    else:
      emit_sync({ 'type': 'error', 'data': f"Error occured while finalizing" })
    emit_sync({ 'type': 'end', 'data': { 'completed': False } })
    raise
  finally:
    logger.info('complete')

async def nbexecute_async_inner(nb, mnt, emit=None, subscribe=None):
  state = dict(progress=0, status='Starting')
  try:
    logger.info('initializing')
    if callable(subscribe):
      await subscribe(lambda: dict(nb=nb_to_json(nb), **state))
    iopub_hook = iopub_hook_factory(nb, emit)
    client = NotebookClientIOPubHook(
      nb,
      allow_errors=True,
      timeout=None,
      # kernels can take well over nbclient's default (60s) to start, e.g. when emulated
      #  (amd64 images on arm64 machines)
      startup_timeout=int(os.environ.get('APPYTER_KERNEL_STARTUP_TIMEOUT', 300)),
      kernel_name='python3',
      resources={ 'metadata': {'path': str(mnt) } },
      iopub_hook=iopub_hook,
    )
    await emit({ 'type': 'nb', 'data': nb_to_json(nb) })
    try:
      async with client.async_setup_kernel(
        env=dict(
          { k: v for k, v in os.environ.items() if not k.startswith('APPYTER_') },
          PYTHONPATH=':'.join(sys.path),
        ),
      ):
        logger.info('executing')
        state.update(status='Executing...', progress=0)
        await emit({ 'type': 'status', 'data': state['status'] })
        await emit({ 'type': 'progress', 'data': state['progress'] })
        client.set_widgets_metadata()
        n_cells = len(nb.cells)
        exec_count = 1
        for index, cell in enumerate(nb.cells):
          logger.debug(f"executing cell {index}")
          cell = await client.async_execute_cell(
            cell, index,
            execution_count=exec_count,
          )
          if cell_is_code(cell):
            if cell_has_error(cell):
              raise Exception('Cell execution error on cell %d' % (exec_count))
            exec_count += 1
          if index < n_cells-1:
            state['progress'] = index + 1
            await emit({ 'type': 'progress', 'data': state['progress'] })
          else:
            # 'Success' is only reported once the results are saved, see nbexecute_sync
            state['status'] = 'Saving...'
            await emit({ 'type': 'status', 'data': state['status'] })
    finally:
      client.set_widgets_metadata()
  except Exception as exc:
    return exc, dict(nb=nb, state=state)
  else:
    return None, dict(nb=nb, state=state)

nbexecute_async = ensure_async(nbexecute_sync)

@cli.command(help='Execute a jupyter notebook on the command line asynchronously')
@click.option('-s', type=str, metavar='URI', default='file:///dev/stdout', help='Status stream (file://... for json lines, storage://events/{id}/ for an event log)')
@click.option('-w', type=str, metavar='DIR', default='storage://', help='Working directory')
@click_option_setenv('--data-dir', envvar='APPYTER_DATA_DIR', default=None, help='The directory that storage:// uris correspond to')
@click_option_setenv('--fuse', envvar='APPYTER_FUSE', default=False, help='Use fuse for execution')
@click_argument_setenv('ipynb', envvar='APPYTER_IPYNB')
def nbexecute(ipynb, s=None, w=None, fuse=False, data_dir=None):
  from appyter.ext.emitter import url_to_emitter
  from appyter.ext.asyncio.event_loop import with_event_loop
  from appyter.ext.fsspec.storage import ensure_storage
  if data_dir is None:
    p = pathlib.Path(ipynb)
    data_dir = str(p.parent)
    ipynb = p.name
  with with_event_loop():
    # storage first: the emitter may write to it (`-s storage://events/...`)
    with ensure_sync(ensure_storage(data_dir)):
      with ensure_sync(url_to_emitter(s)) as emitter:
        ensure_sync(nbexecute_async(
          ipynb=ipynb,
          emit=emitter,
          cwd=w,
          fuse=fuse,
        ))
