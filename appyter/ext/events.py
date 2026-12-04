''' Execution event logs kept in storage.

The events of an execution are written to `events/{instance_id}/` in storage as immutable
 batches: each flush writes a new object exactly once, and nothing is ever appended to or
 rewritten. This works on object stores (e.g. S3) where writes are atomic but appends aren't
 possible, and lets several writers (e.g. the appyter and the execution's job) report
 concurrently without clobbering each other.

Readers list the directory and replay batches in name order (names start with a timestamp).

While they're open, writers which are quiet for a while overwrite their own heartbeat object
 (`heartbeat-{writer}`, an object store write is atomic), so readers can tell a long-running
 (silent) cell from an execution nobody is reporting on anymore (e.g. the process running or
 coordinating it died). Readers notice heartbeats by their changing modification time/etag in
 the listings they already make: when there's been nothing new (no batch, no heartbeat) for
 `STALE_TIMEOUT` seconds, the execution is considered failed.

Event messages are `{ 'type': ..., 'data': ... }` with the types:
  nb         the full notebook (at the start of the execution)
  cell       [cell, cell_index], an updated cell
  status     a status message
  progress   the index of the cell being executed
  error      an error message
  end        no more events will follow, `data.completed` is true when the
               executed notebook has been completely written to storage
'''
import os
import json
import time
import uuid
import asyncio
import posixpath
import traceback
import contextlib
import logging
logger = logging.getLogger(__name__)

from appyter.ext.asyncio.helpers import ensure_async

# how long a writer can be quiet before it writes a heartbeat
HEARTBEAT_INTERVAL = float(os.environ.get('APPYTER_EVENTS_HEARTBEAT_INTERVAL', 30))
# how long without anything new (not even a heartbeat) before an execution is considered failed
STALE_TIMEOUT = float(os.environ.get('APPYTER_EVENTS_STALE_TIMEOUT', 120))
FAILURE_MESSAGE = 'Our servers experienced an error, please try again later.'

def events_url(instance_id, root='storage://'):
  ''' The url (relative to storage) where an instance's events are written
  '''
  return f"{root}events/{instance_id}/"

def events_fs(storage, instance_id):
  ''' A filesystem rooted at the events directory of an instance in a given storage uri
  '''
  from appyter.ext.urllib import URI
  from appyter.ext.fsspec.core import url_to_chroot_fs
  return url_to_chroot_fs(str(URI(storage).join('events', instance_id)))

def url_to_events_fs(url, storage=None):
  ''' A filesystem rooted at an events url (storage://events/{instance_id}/),
  `storage` resolves `storage://` explicitly, otherwise the registered storage is used
  '''
  from appyter.ext.fsspec.core import url_to_chroot_fs
  if storage is not None and url.startswith('storage://'):
    from appyter.ext.urllib import URI
    return url_to_chroot_fs(str(URI(storage).join(url[len('storage://'):])))
  return url_to_chroot_fs(url)

def _write_batch(fs, name, content):
  try: fs.makedirs('', exist_ok=True)
  except Exception: pass # e.g. object stores without directories
  with fs.open(name, 'wb') as fw:
    fw.write(content)

HEARTBEAT_PREFIX = 'heartbeat-'

def _info_version(info):
  ''' Something which changes whenever an object is overwritten, if the listing tells us
  '''
  for key in ('ETag', 'etag', 'LastModified', 'last_modified', 'mtime', 'created'):
    if info.get(key) is not None:
      return (key, str(info[key]), info.get('size'))
  return None

def _info_time(info):
  ''' When an object was last written (in seconds since the epoch), if the listing tells us
  '''
  import datetime
  for key in ('LastModified', 'last_modified', 'mtime'):
    value = info.get(key)
    if isinstance(value, datetime.datetime): return value.timestamp()
    if isinstance(value, (int, float)): return float(value)
  return None

# listings are always refreshed: filesystems like s3fs cache them for the lifetime of the
#  (shared) filesystem instance, which would hide batches written by other processes
def _list(fs):
  ''' Returns (sorted batch names, { heartbeat name: info })
  '''
  try:
    infos = fs.ls('', detail=True, refresh=True)
  except FileNotFoundError:
    return [], {}
  batches, heartbeats = [], {}
  for info in infos:
    name = posixpath.basename(info['name'])
    if name.endswith('.json'): batches.append(name)
    elif name.startswith(HEARTBEAT_PREFIX): heartbeats[name] = info
  return sorted(batches), heartbeats

def _list_batches(fs):
  return _list(fs)[0]

def _heartbeat_versions(fs, heartbeats):
  ''' The version of each heartbeat, read from the objects themselves if listings don't say
  '''
  versions = {}
  for name, info in heartbeats.items():
    version = _info_version(info)
    if version is None:
      try: version = ('content', fs.cat_file(name))
      except FileNotFoundError: continue
    versions[name] = version
  return versions

def _remove(fs):
  try:
    for name in fs.ls('', detail=False, refresh=True):
      fs.rm(posixpath.basename(name))
    fs.rmdir('')
  except FileNotFoundError:
    pass

async def clear_events(fs):
  await ensure_async(_remove)(fs)

def _batch_time(name):
  ''' The (writer's) time a batch was written, in seconds since the epoch
  '''
  try: return int(name.split('-', 1)[0]) / 1e9
  except ValueError: return None

async def execution_log_state(fs, stale_timeout=None):
  ''' Summarize an event log (e.g. to decide whether an execution can be resubmitted):
  none     there are no events
  ended    the last event ended the stream, without the notebook being complete
  stale    nothing was written for (twice) `stale_timeout`, judged by the batch names (the
            writers' clocks) & heartbeats' modification times (the store's clock), hence the margin
  active   otherwise
  '''
  if stale_timeout is None: stale_timeout = STALE_TIMEOUT
  names, heartbeats = await ensure_async(_list)(fs)
  if not names and not heartbeats: return 'none'
  if names:
    try:
      last_batch = json.loads(await ensure_async(fs.cat_file)(names[-1]))
    except (ValueError, FileNotFoundError):
      last_batch = []
    if any(msg.get('type') == 'end' and not (msg.get('data') or {}).get('completed') for msg in last_batch):
      # writers remove their heartbeat when they're done, one which is still beating means an
      #  execution is still going (e.g. the end came from a duplicate), it mustn't be reset
      now = time.time()
      if not any(t is not None and now - t <= 2 * stale_timeout for t in map(_info_time, heartbeats.values())):
        return 'ended'
  written = [t for t in (
    *((_batch_time(names[-1]),) if names else ()),
    *map(_info_time, heartbeats.values()),
  ) if t is not None]
  if written and time.time() - max(written) > 2 * stale_timeout:
    return 'stale'
  return 'active'

async def write_events(fs, *msgs):
  ''' Write a batch of events immediately (e.g. to report a failure)
  '''
  writer = EventLogWriter(fs, heartbeat_interval=None)
  for msg in msgs: writer._add(msg)
  await writer.flush()

class EventLogWriter:
  ''' Write events to an event directory in batches.

  Events are flushed at most every `flush_interval` seconds, successive updates to the same
   cell within a batch are coalesced (cells are re-emitted in full on every output).
  While the writer is open, it overwrites its heartbeat object if it was quiet for
   `heartbeat_interval`, the object is removed when the writer is closed.
  Once the notebook is completely written (an `end` event with `completed`), the event
   directory is removed after `cleanup_delay` seconds, giving readers a chance to see it.
  '''
  def __init__(self, fs, flush_interval=1.0, cleanup_delay=5.0, heartbeat_interval=HEARTBEAT_INTERVAL):
    self.fs = fs
    self.flush_interval = flush_interval
    self.cleanup_delay = cleanup_delay
    self.heartbeat_interval = heartbeat_interval
    self._id = uuid.uuid4().hex[:8]
    self._seq = 0
    self._pending = []
    self._lock = asyncio.Lock()
    self._timer = None
    self._heartbeat = None
    self._heartbeat_name = f"{HEARTBEAT_PREFIX}{self._id}"
    self._heartbeat_written = False
    self._last_write = time.monotonic()
    self._closed = False

  async def __aenter__(self):
    if self.heartbeat_interval:
      self._heartbeat = asyncio.create_task(self._heartbeats())
    return self

  async def __aexit__(self, *args):
    self._stop_heartbeats()
    if self._timer is not None:
      self._timer.cancel()
      self._timer = None
    await self.flush()
    await self._remove_heartbeat()

  async def _remove_heartbeat(self):
    if not self._heartbeat_written: return
    self._heartbeat_written = False
    def remove():
      try: self.fs.rm(self._heartbeat_name)
      except FileNotFoundError: pass
      # if it was the last thing in the (cleaned up) directory
      try:
        if not self.fs.ls('', detail=False, refresh=True): self.fs.rmdir('')
      except (FileNotFoundError, OSError): pass
    try:
      await ensure_async(remove)()
    except Exception:
      logger.warning(traceback.format_exc())

  def _stop_heartbeats(self):
    if self._heartbeat is not None:
      self._heartbeat.cancel()
      self._heartbeat = None

  async def _heartbeats(self):
    while True:
      await asyncio.sleep(max(0.1, self._last_write + self.heartbeat_interval - time.monotonic()))
      if self._closed: return
      if time.monotonic() - self._last_write >= self.heartbeat_interval:
        try:
          async with self._lock:
            # overwritten every time (the content changes so that its etag does too)
            await ensure_async(_write_batch)(self.fs, self._heartbeat_name, str(time.time_ns()).encode())
            self._heartbeat_written = True
        except asyncio.CancelledError:
          raise
        except Exception:
          logger.warning(traceback.format_exc())
        self._last_write = time.monotonic()

  def _add(self, msg):
    if msg.get('type') == 'cell':
      index = msg['data'][1]
      for i in range(len(self._pending)-1, -1, -1):
        other = self._pending[i]
        if other.get('type') == 'nb': break
        if other.get('type') == 'cell' and other['data'][1] == index:
          self._pending[i] = msg
          return
    self._pending.append(msg)

  async def _delayed_flush(self):
    await asyncio.sleep(self.flush_interval)
    self._timer = None
    try:
      await self.flush()
    except asyncio.CancelledError:
      raise
    except Exception:
      logger.error(traceback.format_exc())

  async def flush(self):
    async with self._lock:
      if not self._pending: return
      batch, self._pending = self._pending, []
      name = f"{time.time_ns():020d}-{self._id}-{self._seq:06d}.json"
      self._seq += 1
      # a json array: unlike json lines, a partially written batch can never be valid
      await ensure_async(_write_batch)(self.fs, name, json.dumps(batch).encode())
      self._last_write = time.monotonic()

  async def emit(self, msg):
    if msg is None or self._closed: return
    self._add(msg)
    if msg.get('type') == 'end':
      # nothing (but maybe a late error) follows an end, no more heartbeats
      self._stop_heartbeats()
      if self._timer is not None:
        self._timer.cancel()
        self._timer = None
      await self.flush()
      if (msg.get('data') or {}).get('completed'):
        # the results are in the notebook now, the events are no longer necessary
        self._closed = True
        await asyncio.sleep(self.cleanup_delay)
        await clear_events(self.fs)
        self._heartbeat_written = False
    elif self._timer is None:
      self._timer = asyncio.create_task(self._delayed_flush())

  __call__ = emit

async def read_events(fs, is_complete=None, on_stale=None, poll_interval=1.0, complete_check_interval=5.0, complete_grace=30.0, stale_timeout=None):
  ''' Replay & follow the events in an event directory until an `end` event.

  `is_complete` is an async callable checked (at most every `complete_check_interval` seconds)
   when there's nothing new, it's true once the notebook was completely written. The writer
   saves the notebook *before* its last events (the final cells, success & `end`), so a
   complete notebook alone doesn't end the stream, we produce an `end` once:
  - the event directory is gone (it was cleaned up, or this is a late viewer), or
  - `complete_grace` seconds have passed without one (e.g. the writer died before ending it)

  If nothing new (no batch, no heartbeat) is written for `stale_timeout` seconds and the notebook
   isn't complete, nobody is reporting on the execution anymore (e.g. the process running it
   died): we report a failure. `on_stale` is an async callable which records it in the log
   (so every viewer sees it, and the execution can be resubmitted), we follow it from there.
   It decides (e.g. with the log's own times, rather than since when *we* are following it):
   it returns True when it recorded the failure, False when the execution isn't stale after
   all (we keep following), anything else when there's nothing to record it in (we report it).

  `None` is yielded when there was nothing new (e.g. to send keep-alives).
  '''
  if stale_timeout is None: stale_timeout = STALE_TIMEOUT
  seen = set()
  last_complete_check = None
  complete_since = None
  last_activity = time.monotonic()
  stale_reported = False
  heartbeat_versions = {}
  while True:
    listing, heartbeats = await ensure_async(_list)(fs)
    if heartbeats:
      versions = await ensure_async(_heartbeat_versions)(fs, heartbeats)
      if any(heartbeat_versions.get(name) != version for name, version in versions.items()):
        # a writer is (still) alive
        last_activity = time.monotonic()
      heartbeat_versions = versions
    names = [name for name in listing if name not in seen]
    for name in names:
      try:
        batch = json.loads(await ensure_async(fs.cat_file)(name))
      except (ValueError, FileNotFoundError):
        # not completely written yet, we'll try again (in order) next time
        break
      seen.add(name)
      last_activity = time.monotonic()
      for msg in batch:
        yield msg
        if msg.get('type') == 'end':
          return
    now = time.monotonic()
    if not names and is_complete is not None:
      if complete_since is None and (last_complete_check is None or now - last_complete_check >= complete_check_interval):
        last_complete_check = now
        if await is_complete():
          complete_since = now
      if complete_since is not None and (not listing or now - complete_since >= complete_grace):
        yield dict(type='end', data=dict(completed=True))
        return
    if not names and complete_since is None and not stale_reported and now - last_activity >= stale_timeout:
      logger.warning(f"no events for {now - last_activity:.0f}s, the execution is considered failed")
      failure = [dict(type='error', data=FAILURE_MESSAGE), dict(type='end', data=dict(completed=False, failed=True))]
      if on_stale is not None:
        try:
          recorded = await on_stale(*failure)
        except asyncio.CancelledError:
          raise
        except Exception:
          logger.warning(traceback.format_exc())
          recorded = None
        if recorded is True:
          stale_reported = True
          continue # we'll pick it up from the log
        elif recorded is False:
          last_activity = time.monotonic()
          yield None
          await asyncio.sleep(poll_interval)
          continue
      for msg in failure: yield msg
      return
    yield None
    await asyncio.sleep(poll_interval)

async def relay(messages, emit):
  ''' Relay messages from an executor to an emitter.

  If the execution fails without ending the event stream itself (e.g. the job could not
   be started, or the process running it died), we end it so that viewers stop waiting.
  '''
  ended = errored = False
  try:
    async for msg in messages:
      if msg is None: continue
      if msg.get('type') == 'end': ended = True
      elif msg.get('type') == 'error': errored = True
      await emit(msg)
  except asyncio.CancelledError:
    if not ended:
      async def report():
        with contextlib.suppress(Exception):
          await emit(dict(type='error', data='The execution was cancelled.'))
          await emit(dict(type='end'))
      # (e.g. while shutting down, we may be cancelled again before it's written)
      from appyter.ext.asyncio.helpers import finish_despite_cancellation
      await finish_despite_cancellation(report())
    raise
  except Exception:
    logger.error(traceback.format_exc())
    errored = True
    await emit(dict(type='error', data='An unhandled executor error occurred, please try again later.'))
  if errored and not ended:
    await emit(dict(type='end'))
