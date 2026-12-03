import time
import pytest
from appyter.ext.asyncio.helpers import ensure_sync
from appyter.ext.asyncio.event_loop import with_event_loop
from appyter.ext.fsspec.fuse import _wait_for

@pytest.fixture(scope="session", autouse=True)
def event_loop_fixture():
  with with_event_loop():
    yield

class FakeProcess:
  def __init__(self, alive_for=None, exitcode=1):
    self.start, self.alive_for, self.exitcode = time.monotonic(), alive_for, exitcode
  def is_alive(self):
    return self.alive_for is None or time.monotonic() - self.start < self.alive_for

def test_wait_for_slow_mount():
  ''' A mount which takes longer than a few seconds (e.g. on a busy node) is waited for '''
  start = time.monotonic()
  ready = lambda: time.monotonic() - start > 4
  ensure_sync(_wait_for)(ready, FakeProcess(), 10, 'mounting')
  assert 4 < time.monotonic() - start < 6

def test_wait_for_process_exited():
  ''' The fuse process died: fail right away rather than waiting for the timeout '''
  start = time.monotonic()
  with pytest.raises(RuntimeError, match=r'exited \(1\) before mounting'):
    ensure_sync(_wait_for)(lambda: False, FakeProcess(alive_for=0.2), 10, 'mounting')
  assert time.monotonic() - start < 2

def test_wait_for_timeout():
  with pytest.raises(TimeoutError, match='mounting took more than 0.5s'):
    ensure_sync(_wait_for)(lambda: False, FakeProcess(), 0.5, 'mounting')
