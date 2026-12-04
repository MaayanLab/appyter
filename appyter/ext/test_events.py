import io
import time
import asyncio
from appyter.ext.events import EventLogWriter, read_events, execution_log_state, write_events, FAILURE_MESSAGE
from appyter.ext.asyncio.helpers import ensure_sync

import pytest
from appyter.ext.asyncio.event_loop import with_event_loop
@pytest.fixture(scope="session", autouse=True)
def event_loop_fixture():
  with with_event_loop():
    yield

class CachingFS:
  ''' A minimal in-memory filesystem which, like s3fs, caches listings unless `refresh=True`;
  instances sharing `store` behave like separate processes using the same object store
  '''
  def __init__(self, store):
    self.store = store
    self.listing = None
  def ls(self, path, detail=False, refresh=False):
    if refresh or self.listing is None:
      self.listing = sorted(self.store)
    if not self.listing: raise FileNotFoundError(path)
    if detail:
      # no modification times/etags: heartbeats are compared by content
      return [dict(name=name, type='file', size=len(self.store.get(name, b''))) for name in self.listing]
    return list(self.listing)
  def makedirs(self, path, exist_ok=False):
    pass
  def open(self, name, mode='rb'):
    fs = self
    class Writer(io.BytesIO):
      def close(self):
        fs.store[name] = self.getvalue()
        fs.listing = None # like s3fs, a process sees its own writes
        super().close()
    return Writer()
  def cat_file(self, name):
    if name not in self.store: raise FileNotFoundError(name)
    return self.store[name]
  def rm(self, name):
    self.store.pop(name, None)
    self.listing = None
  def rmdir(self, path):
    pass

async def _collect(fs, **kwargs):
  return [msg async for msg in read_events(fs, poll_interval=0.01, **kwargs) if msg is not None]

def _events(*statuses):
  return [dict(type='status', data=status) for status in statuses]

def test_read_events_written_by_another_process():
  ''' Events written by another process (e.g. the execution's job) are seen, even though
  the reader's filesystem listed (& cached) the directory before they were written
  '''
  store = {}
  async def run():
    reader_fs, writer_fs = CachingFS(store), CachingFS(store)
    async with EventLogWriter(CachingFS(store), flush_interval=0.01) as appyter:
      await appyter.emit(dict(type='status', data='Queued'))
    async def job():
      await asyncio.sleep(0.1)
      writer = EventLogWriter(writer_fs, flush_interval=0.01, cleanup_delay=0.1)
      for msg in _events('Starting', 'Executing', 'Success'):
        await writer.emit(msg)
      await writer.emit(dict(type='end', data=dict(completed=True)))
    _, events = await asyncio.gather(job(), asyncio.wait_for(_collect(reader_fs), 5))
    return events
  events = ensure_sync(run)()
  assert [e['data'] for e in events if e['type'] == 'status'] == ['Queued', 'Starting', 'Executing', 'Success']
  assert events[-1] == dict(type='end', data=dict(completed=True))

def test_read_events_complete_notebook_before_last_events():
  ''' The notebook is saved before the writer's last events, those must still be relayed
  rather than ending the stream as soon as the notebook is complete
  '''
  store = {}
  async def run():
    writer = EventLogWriter(CachingFS(store), flush_interval=0.01, cleanup_delay=0.1)
    await writer.emit(dict(type='status', data='Executing'))
    await writer.flush()
    async def job():
      # the notebook is saved (is_complete is true from here on), then the last events follow
      await asyncio.sleep(0.2)
      await writer.emit(dict(type='status', data='Success'))
      await writer.emit(dict(type='end', data=dict(completed=True)))
    async def is_complete():
      return True
    _, events = await asyncio.gather(job(), asyncio.wait_for(_collect(CachingFS(store), is_complete=is_complete, complete_check_interval=0.01), 5))
    return events
  events = ensure_sync(run)()
  assert [e['data'] for e in events if e['type'] == 'status'] == ['Executing', 'Success']
  assert events[-1] == dict(type='end', data=dict(completed=True))

def test_read_events_late_viewer():
  ''' The events were already cleaned up, the stream ends right away '''
  async def is_complete():
    return True
  start = time.monotonic()
  async def run():
    return await asyncio.wait_for(_collect(CachingFS({}), is_complete=is_complete, complete_check_interval=0.01), 5)
  events = ensure_sync(run)()
  assert events == [dict(type='end', data=dict(completed=True))]
  assert time.monotonic() - start < 1

def test_read_events_writer_died():
  ''' The notebook is complete but the writer never ended its events (nor cleaned them up),
  the stream ends after the grace period
  '''
  store = {}
  async def run():
    writer = EventLogWriter(CachingFS(store), flush_interval=0.01)
    await writer.emit(dict(type='status', data='Executing'))
    await writer.flush()
    async def is_complete():
      return True
    return await asyncio.wait_for(_collect(CachingFS(store), is_complete=is_complete, complete_check_interval=0.01, complete_grace=0.2), 5)
  events = ensure_sync(run)()
  assert [e['data'] for e in events if e['type'] == 'status'] == ['Executing']
  assert events[-1] == dict(type='end', data=dict(completed=True))

def test_read_events_not_complete_keeps_waiting():
  ''' Without events nor a complete notebook (e.g. still queued), the stream doesn't end '''
  async def is_complete():
    return False
  async def run():
    try:
      await asyncio.wait_for(_collect(CachingFS({}), is_complete=is_complete, complete_check_interval=0.01), 0.3)
    except asyncio.TimeoutError:
      return 'waiting'
  assert ensure_sync(run)() == 'waiting'

def test_read_events_heartbeats_keep_a_silent_execution_alive():
  ''' A writer which is quiet (e.g. a long-running cell) but alive isn't considered failed '''
  store = {}
  async def is_complete():
    return False
  async def run():
    async with EventLogWriter(CachingFS(store), flush_interval=0.01, heartbeat_interval=0.05) as writer:
      await writer.emit(dict(type='status', data='Executing'))
      try:
        await asyncio.wait_for(_collect(CachingFS(store), is_complete=is_complete, stale_timeout=0.3), 1)
      except asyncio.TimeoutError:
        return 'waiting'
  assert ensure_sync(run)() == 'waiting'

def test_read_events_stale_execution_fails():
  ''' Nobody reports on the execution anymore (e.g. the process running it died): the failure
  is recorded in the log, so other viewers see it too
  '''
  store = {}
  async def is_complete():
    return False
  async def run():
    async with EventLogWriter(CachingFS(store), flush_interval=0.01, heartbeat_interval=None) as writer:
      await writer.emit(dict(type='status', data='Executing'))
    async def on_stale(*failure):
      await write_events(CachingFS(store), *failure)
      return True
    first = await asyncio.wait_for(_collect(CachingFS(store), is_complete=is_complete, on_stale=on_stale, stale_timeout=0.2), 5)
    second = await asyncio.wait_for(_collect(CachingFS(store), is_complete=is_complete, stale_timeout=60), 5)
    return first, second, await execution_log_state(CachingFS(store))
  first, second, log_state = ensure_sync(run)()
  failure = [dict(type='error', data=FAILURE_MESSAGE), dict(type='end', data=dict(completed=False, failed=True))]
  assert first == _events('Executing') + failure
  assert second == first
  assert log_state == 'ended'

def test_read_events_stale_execution_fails_without_recording():
  async def run():
    return await asyncio.wait_for(_collect(CachingFS({}), stale_timeout=0.1), 5)
  assert ensure_sync(run)()[0] == dict(type='error', data=FAILURE_MESSAGE)

def test_execution_log_state():
  store = {}
  async def run():
    states = [await execution_log_state(CachingFS(store))]
    await write_events(CachingFS(store), dict(type='status', data='Queued'))
    states.append(await execution_log_state(CachingFS(store)))
    states.append(await execution_log_state(CachingFS(store), stale_timeout=-1))
    await write_events(CachingFS(store), dict(type='error', data='x'), dict(type='end'))
    states.append(await execution_log_state(CachingFS(store)))
    return states
  assert ensure_sync(run)() == ['none', 'active', 'stale', 'ended']

def test_heartbeat_is_one_object_removed_on_close():
  ''' A quiet writer overwrites a single heartbeat object rather than writing new batches '''
  store = {}
  async def run():
    async with EventLogWriter(CachingFS(store), flush_interval=0.01, heartbeat_interval=0.02) as writer:
      await writer.emit(dict(type='status', data='Executing'))
      await asyncio.sleep(0.3)
      during = sorted(store)
    return during, sorted(store)
  during, after = ensure_sync(run)()
  assert len([n for n in during if n.endswith('.json')]) == 1
  assert len([n for n in during if n.startswith('heartbeat-')]) == 1
  assert [n for n in after if n.startswith('heartbeat-')] == []

def test_execution_log_state_heartbeat_only():
  ''' A writer which only heartbeats (e.g. the dispatcher, for a queued job) is active '''
  store = {}
  async def run():
    async with EventLogWriter(CachingFS(store), heartbeat_interval=0.01) as writer:
      await asyncio.sleep(0.3)
      return await execution_log_state(CachingFS(store))
  assert ensure_sync(run)() == 'active'

def test_read_events_not_stale_after_all():
  ''' The reader only saw nothing for a while, but the log says otherwise: keep following '''
  store = {}
  async def run():
    calls = []
    async def on_stale(*failure):
      calls.append(failure)
      return False
    async def job():
      await asyncio.sleep(0.4)
      await write_events(CachingFS(store), dict(type='status', data='Executing'), dict(type='end', data=dict(completed=True)))
    _, events = await asyncio.gather(job(), asyncio.wait_for(_collect(CachingFS(store), on_stale=on_stale, stale_timeout=0.1), 5))
    return calls, events
  calls, events = ensure_sync(run)()
  assert calls
  assert events == _events('Executing') + [dict(type='end', data=dict(completed=True))]

def test_read_events_stale_nothing_to_record():
  ''' Nothing to record the failure in: it's reported to the viewer only '''
  async def run():
    async def on_stale(*failure):
      return None
    return await asyncio.wait_for(_collect(CachingFS({}), on_stale=on_stale, stale_timeout=0.1), 5)
  assert ensure_sync(run)()[0] == dict(type='error', data=FAILURE_MESSAGE)

def test_execution_log_state_ended_while_a_writer_still_beats():
  ''' An end (e.g. from a duplicate execution) while another writer is still alive '''
  store = {}
  class TimedFS(CachingFS):
    def ls(self, path, detail=False, refresh=False):
      listing = super().ls(path, detail=detail, refresh=refresh)
      if detail:
        for info in listing:
          if info['name'].startswith('heartbeat-'): info['mtime'] = time.time()
      return listing
  async def run():
    await write_events(CachingFS(store), dict(type='error', data='x'), dict(type='end'))
    ended = await execution_log_state(TimedFS(store))
    store['heartbeat-other'] = b'1'
    return ended, await execution_log_state(TimedFS(store))
  assert ensure_sync(run)() == ('ended', 'active')
