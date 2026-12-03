import asyncio
import logging
logger = logging.getLogger(__name__)

from appyter.execspec.spec import AbstractExecutor
from appyter.ext.asyncio.try_n_times import async_try_n_times
from appyter.ext.dict import dict_merge

# container waiting reasons which won't resolve on their own
FATAL_WAITING_REASONS = {'ErrImagePull', 'ImagePullBackOff', 'InvalidImageName', 'CreateContainerConfigError', 'CreateContainerError'}

def _current_namespace():
  try:
    with open('/var/run/secrets/kubernetes.io/serviceaccount/namespace', 'r') as fr:
      return fr.read().strip()
  except OSError:
    return 'default'

class KubernetesExecutor(AbstractExecutor):
  ''' Run executions as kubernetes jobs
  Example uri:
  kube::maayanlab/myimage:latest#?namespace=appyters&resources.limits.memory=8Gi

  Options:
    namespace: where to create the jobs (default: the namespace we're running in)
    resources: the execution container's resources (requests/limits)
    env: additional environment variables
    args: additional `appyter nbexecute` arguments
    labels: additional labels for the job & its pod
    node_selector: the pod's node selector
    service_account: the pod's service account
    fuse: whether to mount storage with fuse (requires a privileged pod, default: true)
    ttl: seconds to keep finished jobs (default: 600)
    poll_interval: seconds between job status checks (default: 5)

  The storage uri (which may contain credentials) is provided to the job through a secret
   owned by the job, so it's cleaned up along with it.
  '''
  protocol = 'kube'

  def __init__(self, url=None, **kwargs) -> None:
    super().__init__(url=url, **kwargs)
    from kubernetes import config
    try:
      config.load_incluster_config()
    except config.ConfigException:
      config.load_kube_config()
    self.namespace = self.executor_options.get('namespace') or _current_namespace()
    self.poll_interval = float(self.executor_options.get('poll_interval', 5))

  def _job_body(self, name, job):
    from kubernetes import client
    fuse = str(self.executor_options.get('fuse', True)).lower() in {'true', '1', 'yes'}
    labels = dict(
      {'app.kubernetes.io/name': 'appyter-execution', 'app.kubernetes.io/managed-by': 'appyter'},
      **self.executor_options.get('labels', {}),
    )
    container = client.V1Container(
      name='appyter',
      image=self.url,
      command=[
        'appyter', 'nbexecute',
        *(
          f"--{k}={v}" if len(k) > 1 else f"-{k}{v}"
          for k, v in dict_merge(
            {
              's': job['url'],
              'w': f"storage://{job['cwd']}",
              'fuse': 'true' if fuse else 'false',
            },
            **self.executor_options.get('args', {})
          ).items()
        ),
        job['ipynb'],
      ],
      env=[
        # nbexecute's --data-dir
        client.V1EnvVar(
          name='APPYTER_DATA_DIR',
          value_from=client.V1EnvVarSource(
            secret_key_ref=client.V1SecretKeySelector(name=name, key='APPYTER_DATA_DIR'),
          ),
        ),
        *(
          client.V1EnvVar(name=key, value=str(value))
          for key, value in self.executor_options.get('env', {}).items()
        ),
      ],
      resources=client.V1ResourceRequirements(**self.executor_options.get('resources', {})),
    )
    volumes = []
    if fuse:
      container.security_context = client.V1SecurityContext(
        privileged=True,
        capabilities=client.V1Capabilities(add=['SYS_ADMIN']),
        app_armor_profile=client.V1AppArmorProfile(type='Unconfined'),
      )
      container.volume_mounts = [client.V1VolumeMount(name='fuse', mount_path='/dev/fuse')]
      volumes.append(client.V1Volume(name='fuse', host_path=client.V1HostPathVolumeSource(path='/dev/fuse')))
    return client.V1Job(
      api_version='batch/v1',
      kind='Job',
      metadata=client.V1ObjectMeta(name=name, labels=labels),
      spec=client.V1JobSpec(
        # re-running a notebook isn't idempotent, failures are reported instead
        backoff_limit=0,
        ttl_seconds_after_finished=int(self.executor_options.get('ttl', 600)),
        template=client.V1PodTemplateSpec(
          metadata=client.V1ObjectMeta(labels=labels),
          spec=client.V1PodSpec(
            restart_policy='Never',
            containers=[container],
            volumes=volumes or None,
            node_selector=self.executor_options.get('node_selector') or None,
            service_account_name=self.executor_options.get('service_account') or None,
            automount_service_account_token=False,
          ),
        ),
      ),
    )

  def _submit(self, name, job):
    from kubernetes import client
    from kubernetes.client.exceptions import ApiException
    core, batch = client.CoreV1Api(), client.BatchV1Api()
    # (submission is retried, so these may already exist)
    secret = client.V1Secret(
      metadata=client.V1ObjectMeta(name=name),
      string_data={'APPYTER_DATA_DIR': job['storage']},
    )
    try:
      core.create_namespaced_secret(self.namespace, secret)
    except ApiException as e:
      if e.status != 409: raise
      core.replace_namespaced_secret(name, self.namespace, secret)
    try:
      created = batch.create_namespaced_job(self.namespace, self._job_body(name, job))
    except ApiException as e:
      if e.status != 409:
        core.delete_namespaced_secret(name, self.namespace)
        raise
      created = batch.read_namespaced_job(name, self.namespace)
    # the secret is garbage collected with the job
    core.patch_namespaced_secret(name, self.namespace, {'metadata': {'ownerReferences': [{
      'apiVersion': 'batch/v1', 'kind': 'Job', 'name': name, 'uid': created.metadata.uid,
    }]}})

  def _status(self, name):
    ''' Returns (state, message) where state is one of pending, running, succeeded, failed
    '''
    from kubernetes import client
    core, batch = client.CoreV1Api(), client.BatchV1Api()
    job = batch.read_namespaced_job_status(name, self.namespace)
    pods = core.list_namespaced_pod(self.namespace, label_selector=f"job-name={name}").items
    pod = pods[0] if pods else None
    container = next(iter((pod.status.container_statuses or []) if pod and pod.status else []), None)
    if job.status.succeeded:
      return 'succeeded', None
    if job.status.failed:
      reason = None
      if container and container.state and container.state.terminated:
        terminated = container.state.terminated
        reason = f"{terminated.reason or 'Error'}, exit code {terminated.exit_code}"
      return 'failed', reason
    if container and container.state:
      if container.state.running:
        return 'running', None
      if container.state.waiting:
        waiting = container.state.waiting
        if waiting.reason in FATAL_WAITING_REASONS:
          return 'failed', f"{waiting.reason}: {waiting.message or ''}".strip(': ')
        return 'pending', waiting.reason
    if pod and pod.status:
      for condition in pod.status.conditions or []:
        if condition.type == 'PodScheduled' and condition.status != 'True' and condition.message:
          return 'pending', condition.message
    return 'pending', None

  def _delete(self, name):
    from kubernetes import client
    try:
      client.BatchV1Api().delete_namespaced_job(name, self.namespace, propagation_policy='Background')
    except Exception:
      logger.warning(f"failed to delete job {name}", exc_info=True)

  async def _run(self, **job):
    name = f"appyter-{job['id']}"
    yield dict(type='status', data='Submitting appyter for execution..')
    await async_try_n_times(3, asyncio.to_thread, self._submit, name, job)
    yield dict(type='status', data='Queued successfully, your execution will begin when resources are available..')
    try:
      last = None
      while True:
        state, message = await asyncio.to_thread(self._status, name)
        if (state, message) != last:
          logger.debug(f"{name}: {state} {message}")
          last = (state, message)
          if state == 'pending' and message:
            yield dict(type='status', data=f"Waiting for resources: {message}")
          elif state == 'succeeded':
            break
          elif state == 'failed':
            yield dict(type='error', data=f"Execution failed{f' ({message})' if message else ''}")
            if message and 'exit code' not in message:
              # the pod never started (e.g. its image can't be pulled), don't leave it waiting
              await asyncio.to_thread(self._delete, name)
            break
          # once running, the execution reports its own progress
        await asyncio.sleep(self.poll_interval)
    except asyncio.CancelledError:
      # e.g. the dispatcher's job timeout
      await asyncio.to_thread(self._delete, name)
      raise
