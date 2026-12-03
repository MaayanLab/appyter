from appyter.cli import cli
from appyter.ext.click import LazyDefaultGroup

@cli.group(cls=LazyDefaultGroup, default='dispatcher', help='Helpers for orchestrating appyters using different runtimes', lazy_commands={
  'dispatcher': 'appyter.orchestration.dispatcher',
})
def orchestration():
  pass
