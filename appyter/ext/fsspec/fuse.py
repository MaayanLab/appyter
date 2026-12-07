import contextlib
import logging
import multiprocessing as mp

logger = logging.getLogger(__name__)

def _fuser_class():
  ''' fsspec's FUSEr treats any open without O_WRONLY as a read-only open, so
  files opened for reading and writing (e.g. python's `open(f, 'w+b')`, used by PIL)
  can't be written once they exist, and newly created files can't be read back
  while they're open (as HDF5 does). It also truncates the stored file without
  truncating handles which are already open on it, which the kernel relies on
  when it sends O_TRUNC as a separate truncate after the open.
  '''
  import io
  import os
  import errno
  import traceback
  from fuse import FuseOSError
  from fsspec.fuse import FUSEr
  class AppyterFUSEr(FUSEr):
    def __init__(self, *args, **kwargs):
      super().__init__(*args, **kwargs)
      self._writers = {} # fh -> path of handles open for writing

    def _fn(self, path):
      return ''.join([self.root, path.lstrip('/')])

    def _open_writable(self, fn, readable=True):
      # files opened O_RDWR (e.g. by HDF5) get read back while they're being written
      if readable:
        try:
          return self.fs.open(fn, 'wb+')
        except (ValueError, NotImplementedError, io.UnsupportedOperation, PermissionError):
          pass
      return self.fs.open(fn, 'wb')

    def create(self, path, mode, fi=None):
      # fusepy doesn't give us the open flags here, so we assume the file may be read back
      logger.debug(f"create {path} {oct(mode)}")
      fn = self._fn(path)
      self.fs.touch(fn) # OS will want to get attributes immediately
      fh = self.counter
      self.cache[fh] = self._open_writable(fn)
      self.counter += 1
      self._writers[fh] = fn
      return fh

    def open(self, path, flags):
      logger.debug(f"open {path} {oct(flags)}")
      fn = self._fn(path)
      access = flags & os.O_ACCMODE
      if access == os.O_RDONLY:
        f = self.fs.open(fn, 'rb')
      elif flags & os.O_APPEND:
        f = self.fs.open(fn, 'ab')
      elif flags & os.O_TRUNC:
        f = self._open_writable(fn, access == os.O_RDWR)
      else:
        # the kernel usually sends O_TRUNC as a separate truncate after the open,
        #  so we must preserve the existing contents for in-place edits;
        #  filesystems which can't do that fall back to overwriting the file
        try:
          f = self.fs.open(fn, 'rb+')
        except (ValueError, NotImplementedError, io.UnsupportedOperation, PermissionError):
          f = self._open_writable(fn, access == os.O_RDWR)
      fh = self.counter
      self.cache[fh] = f
      self.counter += 1
      if access != os.O_RDONLY:
        self._writers[fh] = fn
      return fh

    def truncate(self, path, length, fh=None):
      logger.debug(f"truncate {path} {length} {fh}")
      fn = self._fn(path)
      writers = [self.cache[h] for h, p in self._writers.items() if p == fn and h in self.cache]
      if writers:
        # the open handles get committed when they're released, so they must be truncated
        for f in writers:
          f.truncate(length)
      elif length == 0:
        self.fs.touch(fn)
      else:
        with self.fs.open(fn, 'rb+') as f:
          f.truncate(length)

    def flush(self, path, fh):
      ''' Upload what was written before close(2) returns. FUSE sends RELEASE (where fsspec
      commits files) asynchronously after the close, so a file can still be on its way to the
      store when its writer is done, or never get there at all if the mount is taken down before
      the RELEASE is handled. FLUSH is synchronous, and its errors reach the writer.
      '''
      f = self.cache.get(fh)
      if f is None or fh not in self._writers: return 0
      try:
        if hasattr(f, 'sync'):
          f.sync()
        else:
          f.flush()
      except Exception:
        logger.error(f"failed to store {path}\n{traceback.format_exc()}")
        raise FuseOSError(errno.EIO)
      return 0

    def fsync(self, path, datasync, fh):
      return self.flush(path, fh)

    def release(self, path, fh):
      self._writers.pop(fh, None)
      f = self.cache.pop(fh, None)
      if f is not None:
        try:
          f.close()
        except Exception:
          logger.error(f"failed to store {path}\n{traceback.format_exc()}")
      return 0

    def destroy(self, path):
      ''' The filesystem is being unmounted: commit files whose RELEASE we never got
      '''
      for fh, f in list(self.cache.items()):
        try:
          f.close()
        except Exception:
          logger.error(f"failed to store {self._writers.get(fh, fh)}\n{traceback.format_exc()}")
      self.cache.clear()
      self._writers.clear()
  return AppyterFUSEr

def _fuse_run(fs_json, fs_path, mount_dir):
  import fsspec.fuse
  import appyter.ext.fsspec
  import appyter.ext.asyncio.event_loop
  from appyter.ext.asyncio.event_loop import with_event_loop
  from appyter.ext.fsspec.spec.composable import ComposableAbstractFileSystem
  # a forked process inherits the parent's event loop but not the thread running it,
  #  so we start our own
  appyter.ext.asyncio.event_loop._LOOP = None
  with with_event_loop():
    fs = ComposableAbstractFileSystem.from_json(fs_json)
    logger.debug(f'preparing {fs}..')
    with fs as fs:
      logger.debug('launching fuse..')
      fsspec.fuse.run(fs, fs_path, mount_dir, ops_class=_fuser_class())
      logger.debug('teardown..')

# how long to wait for a fuse mount to be ready: starting the process (python, the filesystem's
#  imports & connection) can take several seconds on a busy node
MOUNT_TIMEOUT = 120

async def _wait_for(ready, proc, timeout, what):
  ''' Wait for `ready()` while the fuse process is alive, failing as soon as it exits
  '''
  import asyncio
  loop = asyncio.get_running_loop()
  deadline = loop.time() + timeout
  delay = 0.05
  while not ready():
    if not proc.is_alive():
      raise RuntimeError(f"fuse process exited ({proc.exitcode}) before {what}")
    if loop.time() > deadline:
      raise TimeoutError(f"{what} took more than {timeout}s")
    await asyncio.sleep(delay)
    delay = min(delay * 2, 1)

@contextlib.asynccontextmanager
async def fs_mount(fs, fs_path='', mount_dir=None):
  import os
  import signal
  import traceback
  from appyter.ext.asyncio.try_n_times import async_try_n_times
  from appyter.ext.asyncio.helpers import ensure_async
  from appyter.ext.tempfile import tempdir
  def assert_true(val): assert val
  with tempdir(mount_dir) as mount_dir:
    logger.debug(f'mounting {fs} onto {mount_dir}')
    proc = mp.Process(
      target=_fuse_run,
      args=(fs.to_json(), str(fs_path), str(mount_dir)),
    )
    proc.start()
    try:
      await _wait_for(mount_dir.is_mount, proc, MOUNT_TIMEOUT, f"mounting {mount_dir}")
      logger.debug(f"fs mount ready on {mount_dir}")
      yield mount_dir
    except Exception as e:
      logger.error(traceback.format_exc())
      raise
    finally:
      if proc.pid:
        logger.debug(f"unmounting fs from {mount_dir}")
        os.kill(proc.pid, signal.SIGINT) # SIGINT cleanly stops fsspec.fuse.run
        logger.debug(f"waiting for process to end")
        # files are stored as they're closed, this only waits for the teardown
        await ensure_async(proc.join)(30)
        if proc.is_alive():
          logger.warning(f"fuse process didn't stop, terminating it")
          os.kill(proc.pid, signal.SIGTERM) # SIGTERM unclean stop
          await ensure_async(proc.join)(10)
        await async_try_n_times(3, ensure_async(lambda path: assert_true(not path.is_mount())), mount_dir)
    logger.debug(f"done")
