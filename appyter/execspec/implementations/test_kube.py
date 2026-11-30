import pytest
pytest.importorskip('kubernetes')

def make_executor(monkeypatch, uri):
  from kubernetes import config
  monkeypatch.setattr(config, 'load_incluster_config', lambda: None)
  from appyter.execspec.core import url_to_executor
  return url_to_executor(uri)

JOB = dict(
  id='0b8a3c5e-0000-4000-8000-000000000000',
  url='http://appyter-x.ns.svc:5000/X/socket.io/0b8a3c5e',
  cwd='output/abc',
  ipynb='x.ipynb',
  storage='s3://bucket/#?key=k&secret=s',
)

def test_kube_job_body(monkeypatch):
  executor = make_executor(monkeypatch, 'kube::maayanlab/appyter-x:1.0#?namespace=appyters&resources.limits.memory=8Gi&ttl=60')
  assert executor.url == 'maayanlab/appyter-x:1.0'
  assert executor.namespace == 'appyters'
  body = executor._job_body('appyter-test', JOB)
  pod = body.spec.template.spec
  container, = pod.containers
  assert container.image == 'maayanlab/appyter-x:1.0'
  assert container.command[:2] == ['appyter', 'nbexecute']
  assert container.command[-1] == 'x.ipynb'
  assert set(container.command[2:-1]) == {f"-s{JOB['url']}", '-wstorage://output/abc', '--fuse=true'}
  # credentials are never part of the job spec, they come from the job's secret
  assert 'secret=s' not in str(body.to_dict())
  data_dir, = [e for e in container.env if e.name == 'APPYTER_DATA_DIR']
  assert data_dir.value_from.secret_key_ref.name == 'appyter-test'
  assert container.resources.limits == {'memory': '8Gi'}
  assert container.security_context.privileged
  assert pod.volumes[0].host_path.path == '/dev/fuse'
  assert body.spec.backoff_limit == 0
  assert body.spec.ttl_seconds_after_finished == 60
  assert pod.automount_service_account_token is False

def test_kube_job_body_without_fuse(monkeypatch):
  executor = make_executor(monkeypatch, 'kube::img:1#?fuse=false')
  container, = executor._job_body('appyter-test', JOB).spec.template.spec.containers
  assert '--fuse=false' in container.command
  assert container.security_context is None
