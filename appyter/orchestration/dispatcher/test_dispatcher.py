import time
import asyncio
import pytest
from aiohttp.test_utils import TestServer, TestClient

from appyter.execspec.spec import AbstractExecutor
from appyter.execspec.registry import register_implementation
from appyter.orchestration.dispatcher.core import create_core

RUNS = []

class FakeExecutor(AbstractExecutor):
  ''' fake::{image}, jobs control what happens: `sleep` (seconds), `fail` (raise)
  '''
  protocol = 'fake'
  async def _run(self, **job):
    RUNS.append(('start', job['id'], self.url, time.monotonic()))
    try:
      yield dict(type='status', data='running')
      await asyncio.sleep(job.get('sleep', 0))
      if job.get('fail'): raise Exception('fake failure')
    finally:
      RUNS.append(('end', job['id'], self.url, time.monotonic()))

register_implementation('fake', FakeExecutor)

def job(id, image='a', **kwargs):
  import hashlib
  return dict(dict(id=id, executor=f"fake::{image}", url=f"storage://events/{hashlib.sha1(id.encode()).hexdigest()}/", storage='memory://', cwd='output/x', ipynb='x.ipynb'), **kwargs)

async def _with_dispatcher(test, **config):
  RUNS.clear()
  app = create_core(dict(dict(JOBS=1, JOBS_PER_IMAGE=1, TIMEOUT=None, EXECUTOR_PATTERN=r'fake::.+'), **config))
  async def run():
    async with TestClient(TestServer(app)) as client:
      await test(client)
  # including the dispatcher's shutdown
  await asyncio.wait_for(run(), 20)

async def submit(client, job):
  async with client.post('/', json=job) as resp:
    assert resp.status == 200
    return await resp.json()

async def wait_until_idle(client, timeout=10):
  start = time.monotonic()
  while time.monotonic() - start < timeout:
    async with client.get('/') as resp:
      if not (await resp.json())['tasks']: return True
    await asyncio.sleep(0.05)
  return False

def started(id): return any(e == 'start' and i == id for e, i, *_ in RUNS)

def test_duplicate_submissions_dont_kill_workers():
  ''' A submission retried (e.g. its response was lost) shouldn't run twice, or stall the queue '''
  async def test(client):
    await submit(client, job('dup', sleep=0.2))
    await submit(client, job('dup', sleep=0.2))
    for n in range(3): await submit(client, job(f'after-{n}'))
    assert await wait_until_idle(client), 'the queue stalled'
    assert [e for e, i, *_ in RUNS if i == 'dup'] == ['start', 'end']
    assert all(started(f'after-{n}') for n in range(3))
  asyncio.run(_with_dispatcher(test))

def test_failing_executor_doesnt_stall():
  async def test(client):
    await submit(client, job('fails', fail=True))
    await submit(client, job('next'))
    assert await wait_until_idle(client)
    assert started('next')
  asyncio.run(_with_dispatcher(test))

def test_timeout_doesnt_stall():
  async def test(client):
    await submit(client, job('hangs', sleep=60))
    await submit(client, job('next'))
    assert await wait_until_idle(client)
    assert started('next')
  asyncio.run(_with_dispatcher(test, TIMEOUT=0.3))

def test_positions():
  ''' The position reported is the number of jobs which haven't started yet, up to & including this one '''
  async def test(client):
    assert await submit(client, job('running', sleep=1)) == 1
    await asyncio.sleep(0.1) # started
    assert await submit(client, job('second', sleep=0)) == 1
    assert await submit(client, job('third', sleep=0)) == 2
    assert await wait_until_idle(client)
  asyncio.run(_with_dispatcher(test))

def test_positions_with_jobs_per_image():
  ''' Jobs waiting for their image's slot are still ahead of later submissions '''
  async def test(client):
    await submit(client, job('a1', image='a', sleep=1.5))
    await asyncio.sleep(0.1) # a1 started
    await submit(client, job('a2', image='a', sleep=0)) # can't start until a1 is done
    await asyncio.sleep(0.3) # a2 has been picked up, it's waiting on a1's slot
    assert await submit(client, job('a3', image='a', sleep=0)) == 2
    assert await wait_until_idle(client)
    # a1 & a2 (same image) never overlapped
    a1_end = next(t for e, i, _, t in RUNS if e == 'end' and i == 'a1')
    a2_start = next(t for e, i, _, t in RUNS if e == 'start' and i == 'a2')
    assert a2_start >= a1_end
  asyncio.run(_with_dispatcher(test, JOBS=2, JOBS_PER_IMAGE=1))

def test_other_images_run_while_one_is_busy():
  async def test(client):
    await submit(client, job('a1', image='a', sleep=1))
    await submit(client, job('a2', image='a', sleep=0))
    await submit(client, job('b1', image='b', sleep=0))
    await asyncio.sleep(0.8)
    assert started('b1'), "b's job waited on a's"
    assert await wait_until_idle(client)
  asyncio.run(_with_dispatcher(test, JOBS=2, JOBS_PER_IMAGE=1))

def test_shutdown_doesnt_wait_for_the_queue():
  async def test(client):
    await submit(client, job('long', sleep=60))
    await submit(client, job('queued', sleep=60))
    await asyncio.sleep(0.1)
  start = time.monotonic()
  asyncio.run(_with_dispatcher(test))
  assert time.monotonic() - start < 5

def _notebook_fs(job):
  from appyter.ext.urllib import URI
  from appyter.ext.fsspec.core import url_to_chroot_fs
  return url_to_chroot_fs(str(URI(job['storage']).join(job['cwd'])))

def _write_notebook(job, **nbexecute):
  import nbformat
  nb = nbformat.v4.new_notebook()
  nb.metadata['appyter'] = dict(nbconstruct={}, **(dict(nbexecute=nbexecute) if nbexecute else {}))
  with _notebook_fs(job) as fs:
    with fs.open(job['ipynb'], 'w') as fw:
      nbformat.write(nb, fw)

def test_retry_after_the_job_finished():
  ''' A retried submission arriving after its notebook was executed (according to storage)
  doesn't execute it again
  '''
  import uuid
  quick = job('quick', storage=f'memory://{uuid.uuid4().hex}', cwd='output/quick', ipynb='quick.ipynb')
  _write_notebook(quick)
  async def test(client):
    assert await submit(client, quick) == 1
    assert await wait_until_idle(client)
    # (what nbexecute would have written)
    _write_notebook(quick, started='2026-01-01T00:00:00+00:00', completed='2026-01-01T00:00:01+00:00')
    assert await submit(client, quick) == 0
    await asyncio.sleep(0.3)
    assert [e for e, i, *_ in RUNS if i == 'quick'] == ['start', 'end']
  asyncio.run(_with_dispatcher(test))

def test_unexecuted_notebook_is_queued():
  ''' e.g. a previous attempt failed before the notebook started executing '''
  import uuid
  pending = job('pending', storage=f'memory://{uuid.uuid4().hex}', cwd='output/pending', ipynb='pending.ipynb')
  _write_notebook(pending)
  async def test(client):
    assert await submit(client, pending) == 1
    assert await wait_until_idle(client)
    assert started('pending')
  asyncio.run(_with_dispatcher(test))

def test_executor_allowed():
  from appyter.orchestration.dispatcher.core import _executor_allowed
  assert _executor_allowed('kube::maayanlab/appyter-x:1.0')
  assert _executor_allowed('kube::maayanlab/appyter-x:1.0#?fuse=false&resources.limits.memory=4Gi')
  assert _executor_allowed('docker::maayanlab/appyter-x:1.0')
  for executor in (
    'subprocess::', 'local::', 'fake::x', None, 'kube::',
    'docker::attacker/img#?flags.v=/:/host&flags.privileged=true',
    'kube::img#?privileged=true', 'kube::img#?namespace=kube-system', 'kube::img#?service_account=admin',
    'kube::img?x=1', 'kube::a::subprocess::',
  ):
    assert not _executor_allowed(executor), executor
  assert _executor_allowed('kube::maayanlab/appyter-x:1.0', r'kube::maayanlab/appyter-.+')
  assert not _executor_allowed('kube::attacker/x', r'kube::maayanlab/appyter-.+')

def test_rejects_invalid_jobs():
  async def test(client):
    for bad in (
      job('x', executor='subprocess::'),
      job('x', url='file:///tmp/x'),
      job('x', url='storage://events/../../output/'),
      job('x', url='http://127.0.0.1:9/socket.io/x'),
      dict(job('x'), storage=None),
      [1, 2],
    ):
      async with client.post('/', json=bad) as resp:
        assert resp.status == 400, bad
    assert not RUNS
  asyncio.run(_with_dispatcher(test))

def test_token_required():
  async def test(client):
    async with client.post('/', json=job('x')) as resp:
      assert resp.status == 401
    async with client.get('/') as resp:
      assert resp.status == 401
    async with client.post('/', json=job('x'), headers={'Authorization': 'Bearer wrong'}) as resp:
      assert resp.status == 401
    async with client.post('/', json=job('x'), headers={'Authorization': 'Bearer secret'}) as resp:
      assert resp.status == 200
    async with client.get('/', headers={'Authorization': 'Bearer secret'}) as resp:
      tasks = (await resp.json())['tasks']
      # no storage/url (credentials, tokens) in the listing
      assert all(set(task) <= {'id', 'executor', 'queued_ts', 'started_ts'} for task in tasks)
  asyncio.run(_with_dispatcher(test, TOKEN='secret'))

def test_queue_limit():
  async def test(client):
    await submit(client, job('a', sleep=1))
    await submit(client, job('b', sleep=1))
    async with client.post('/', json=job('c')) as resp:
      assert resp.status == 503
  asyncio.run(_with_dispatcher(test, MAX_QUEUED=2))
