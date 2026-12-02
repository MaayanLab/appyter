import asyncio
import logging
logger = logging.getLogger(__name__)

async def stream_readline_to_queue(stream, queue, chunk_size=65536):
  ''' Safely yield lines without running into buffer limit
  '''
  try:
    linebuf = b''
    while True:
      buf = await stream.read(chunk_size)
      if not buf: break
      linebuf += buf
      while True:
        msg, nl, rest = linebuf.partition(b'\n')
        if nl:
          await queue.put((msg + nl, False))
          linebuf = rest
        else:
          break
    if linebuf: await queue.put((linebuf, False))
  except Exception as e:
    await queue.put((e, True))
  else:
    await queue.put((None, True))

async def ensure_terminated(proc: asyncio.subprocess.Process, grace=5):
  ''' Terminate the process, kill it if it's still running after `grace` seconds
  '''
  try:
    if proc.returncode is None:
      proc.terminate()
      try:
        await asyncio.wait_for(proc.wait(), grace)
      except asyncio.TimeoutError:
        pass
  finally:
    if proc.returncode is None:
      proc.kill()
      try:
        await asyncio.wait_for(proc.wait(), grace)
      except asyncio.TimeoutError:
        logger.warning(f"process {proc.pid} didn't exit after being killed")
      except RuntimeError:
        # the event loop is gone (e.g. we're shutting down), the process was killed regardless
        pass

async def _end_after_exit(proc, reader, queue, grace):
  ''' Once the process exits, stop reading its stdout after a grace period: processes it left
  behind (e.g. if it was killed) may have inherited stdout, then EOF would never come.
  '''
  await proc.wait()
  try:
    await asyncio.wait_for(asyncio.shield(reader), grace)
  except asyncio.TimeoutError:
    logger.warning(f"process exited ({proc.returncode}) but its stdout is still open, ignoring the rest")
    reader.cancel()
    await queue.put((None, True))

async def sh(*args, chunk_size=65536, exit_grace=5, **kwargs):
  ''' An opinionated asyncio shell that logs stderr & yields stdout, done
  Unlike standard create_subprocess_exec: LimitOverrunError should not be possible.
  '''
  stdout_queue = asyncio.Queue()
  logger.debug(' '.join(repr(arg) if ' ' in arg else arg for arg in args))
  proc = await asyncio.create_subprocess_exec(
    *args,
    stdout=asyncio.subprocess.PIPE,
    limit=chunk_size * 2,
    **kwargs,
  )
  reader = asyncio.create_task(stream_readline_to_queue(proc.stdout, stdout_queue, chunk_size=chunk_size))
  watcher = asyncio.create_task(_end_after_exit(proc, reader, stdout_queue, exit_grace))
  try:
    while True:
      msg, done = await stdout_queue.get()
      if isinstance(msg, bytes):
        yield msg, False
      elif isinstance(msg, Exception):
        raise msg
      stdout_queue.task_done()
      if done: break
    yield await proc.wait(), True
  finally:
    watcher.cancel()
    if not reader.done(): reader.cancel()
    asyncio.create_task(ensure_terminated(proc))
