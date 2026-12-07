import asyncio
from appyter.execspec.implementations.wes import WESExecutor
from appyter.execspec.implementations.cavatica import CavaticaExecutor

def _fake_run(cls, states, finalize_error=None, **kwargs):
  ''' Run the executor's `_run` against a fake WES reporting `states` (without any network access)
  '''
  finalized = []
  class FakeExecutor(cls):
    async def _prepare(self, job): return dict(workflow_params=dict(inputs=dict(w='tmp')))
    async def _submit(self, wes_job): return 'run-1'
    async def _watch_state(self, run_id):
      for state in states: yield state
    async def _finalize(self, job, wes_job):
      finalized.append(job['session'])
      if finalize_error: raise finalize_error
  executor = FakeExecutor(**kwargs)
  async def collect():
    return [msg async for msg in executor._run(session='abc')]
  return executor, asyncio.run(collect()), finalized

def test_wes_complete_finalizes():
  _, msgs, finalized = _fake_run(WESExecutor, ['QUEUED', 'RUNNING', 'COMPLETE'], url='wes://example.com')
  assert finalized == ['abc']
  assert msgs[-1] == dict(type='status', data='Task completed')
  assert not any(msg['type'] == 'error' for msg in msgs)

def test_wes_finalize_error_reported():
  _, msgs, _ = _fake_run(WESExecutor, ['COMPLETE'], finalize_error=FileNotFoundError('tmp'), url='wes://example.com')
  assert msgs[-1] == dict(type='error', data='Task failed to finalize')

def test_wes_failed_states_do_not_finalize():
  ''' A task which didn't complete has nothing to finalize: the error is the last thing reported (#126) '''
  for state in ['UNKNOWN', 'EXECUTOR_ERROR', 'SYSTEM_ERROR', 'CANCELED', 'CANCELING', 'PREEMPTED', 'SOMETHING_NEW']:
    _, msgs, finalized = _fake_run(WESExecutor, ['QUEUED', state, 'COMPLETE'], url='wes://example.com')
    assert finalized == [], state
    assert msgs[-1]['type'] == 'error', state
    assert sum(msg['type'] == 'error' for msg in msgs) == 1, state
    assert 'finalize' not in msgs[-1]['data'], state
    assert 'Task completed' not in [msg['data'] for msg in msgs], state

def test_wes_paused_keeps_waiting():
  _, msgs, finalized = _fake_run(WESExecutor, ['RUNNING', 'PAUSED', 'RUNNING', 'COMPLETE'], url='wes://example.com')
  assert finalized == ['abc']
  assert msgs[-1] == dict(type='status', data='Task completed')

def test_wes_describe_failure_errors_are_not_fatal():
  class Executor(WESExecutor):
    async def _describe_failure(self, run_id, state): raise RuntimeError('unreachable')
  _, msgs, _ = _fake_run(Executor, ['UNKNOWN'], url='wes://example.com')
  assert msgs[-1] == dict(type='error', data='The task did not start or complete (state reported by WES: UNKNOWN).')

class _FakeResponse:
  def __init__(self, status, body): self.status, self.body = status, body
  async def __aenter__(self): return self
  async def __aexit__(self, *args): pass
  async def json(self): return self.body

class _FakeSession:
  def __init__(self, responses): self.responses, self.requested = responses, []
  def get(self, url):
    self.requested.append(url)
    return _FakeResponse(*self.responses.get(url, (404, None)))

def _cavatica_run(states, responses):
  class Executor(CavaticaExecutor):
    async def _describe_failure(self, run_id, state):
      self.session = _FakeSession(responses)
      return await super()._describe_failure(run_id, state)
  executor, msgs, finalized = _fake_run(Executor, states, project='me/my-project', auth_token='TOKEN', cwl='x.cwl')
  return msgs, finalized

TASK_URL = 'https://cavatica-api.sbgenomics.com/v2/tasks/run-1'

def test_cavatica_draft_task_explained():
  ''' Insufficient funds leaves the task a draft, reported by WES as UNKNOWN (#126) '''
  msgs, finalized = _cavatica_run(['UNKNOWN'], {
    TASK_URL: (200, dict(id='run-1', status='DRAFT', execution_status=dict(message='DRAFT'))),
  })
  assert finalized == []
  error = msgs[-1]
  assert error['type'] == 'error'
  assert 'insufficient funds' in error['data']
  assert 'https://cavatica.sbgenomics.com/u/me/my-project/tasks/run-1/' in error['data']
  # the message isn't repeated when it's just the status
  assert 'reports: DRAFT' not in error['data']
  assert 'TOKEN' not in error['data']

def test_cavatica_task_errors_reported():
  msgs, _ = _cavatica_run(['EXECUTOR_ERROR'], {
    TASK_URL: (200, dict(id='run-1', status='FAILED', execution_status=dict(message='Out of memory'), errors=[dict(type='x', message='bad input')])),
  })
  assert msgs[-1]['data'].startswith('Task had an error and did not complete successfully! CAVATICA task status: FAILED.')
  assert 'CAVATICA reports: Out of memory' in msgs[-1]['data']
  assert 'CAVATICA reports: bad input' in msgs[-1]['data']
  assert 'insufficient funds' not in msgs[-1]['data']

def test_cavatica_task_lookup_failure_falls_back():
  msgs, _ = _cavatica_run(['UNKNOWN'], {})
  assert msgs[-1] == dict(type='error', data='The task did not start or complete (state reported by WES: UNKNOWN).')
