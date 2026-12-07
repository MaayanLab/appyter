''' Files written through the fuse mount must be in the store once they're closed:
fuse sends RELEASE asynchronously after close(2) returns, so a file committed there can still
be on its way (or be lost) when the writer is done and the mount gets taken down.
'''
try:
  import appyter.ext.multiprocessing
except RuntimeError:
  pass # the fuse process imports this module for the filesystems below, its start method is set

import os
import time
import contextlib
from pathlib import Path
from fsspec.implementations.local import LocalFileSystem

from appyter.ext.fsspec.chroot import ChrootFileSystem
from appyter.ext.fsspec.writecache import WriteCacheFileSystem
from appyter.ext.fsspec.fuse import fs_mount
from appyter.ext.asyncio.helpers import ensure_sync

import pytest
from appyter.ext.asyncio.event_loop import with_event_loop
@pytest.fixture(scope="session", autouse=True)
def event_loop_fixture():
  with with_event_loop():
    yield

class SlowFileSystem(LocalFileSystem):
  ''' A store with slow uploads (e.g. s3 under load), importable by the fuse process '''
  protocol = 'slowtest'
  def put_file(self, lpath, rpath, **kwargs):
    time.sleep(0.5)
    return super().put_file(lpath, rpath, **kwargs)

class FailingFileSystem(LocalFileSystem):
  ''' A store which refuses uploads of `*.fail` files '''
  protocol = 'failtest'
  def put_file(self, lpath, rpath, **kwargs):
    if str(rpath).endswith('.fail'): raise RuntimeError('upload failed')
    return super().put_file(lpath, rpath, **kwargs)

@pytest.fixture
def store(tmp_path):
  return tmp_path

@contextlib.contextmanager
def _mount(fs_cls, store):
  fs = ChrootFileSystem(fs=WriteCacheFileSystem(fs=fs_cls()), fo=str(store))
  with ensure_sync(fs_mount(fs)) as mnt:
    yield mnt

def test_stored_on_close(store):
  with _mount(SlowFileSystem, store) as mnt:
    for i in range(3):
      (mnt/'nb.ipynb').write_text(f'save {i}')
      # no waiting: close(2) only returns once it's stored
      assert (store/'nb.ipynb').read_text() == f'save {i}'
    for i in range(5):
      (mnt/f'fig{i}.png').write_bytes(b'x' * i)
      assert (store/f'fig{i}.png').read_bytes() == b'x' * i
    # truncating opens are stored even if nothing gets written
    (mnt/'nb.ipynb').open('w').close()
    assert (store/'nb.ipynb').read_text() == ''

def test_stored_on_fsync(store):
  with _mount(SlowFileSystem, store) as mnt:
    with (mnt/'out.txt').open('w') as fw:
      fw.write('partial')
      fw.flush()
      os.fsync(fw.fileno())
      assert (store/'out.txt').read_text() == 'partial'
      fw.write(' & done')
    assert (store/'out.txt').read_text() == 'partial & done'

def test_reads_dont_upload(store):
  with _mount(SlowFileSystem, store) as mnt:
    (store/'in.txt').write_text('input')
    start = time.monotonic()
    for _ in range(3):
      assert (mnt/'in.txt').read_text() == 'input'
    assert time.monotonic() - start < 0.5

def test_store_failure_reaches_writer(store):
  with _mount(FailingFileSystem, store) as mnt:
    with pytest.raises(OSError):
      with (mnt/'out.fail').open('w') as fw:
        fw.write('data')
    (mnt/'out.ok').write_text('data')
    assert (store/'out.ok').read_text() == 'data'

def test_all_stored_before_unmounted(store):
  with _mount(SlowFileSystem, store) as mnt:
    for i in range(20):
      (mnt/f'fig{i}.png').write_bytes(b'x')
    (mnt/'nb.ipynb').write_text('final')
  assert (store/'nb.ipynb').read_text() == 'final'
  assert all((store/f'fig{i}.png').exists() for i in range(20))
