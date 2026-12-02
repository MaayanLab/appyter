from appyter.cli import cli
from appyter.ext.click import LazyDefaultGroup

@cli.group(cls=LazyDefaultGroup, default='nbtemplate-json', help='Serialize various formats from appyter inspection', lazy_commands={
  'cwl': 'appyter.render.nbinspect.cwl',
  'jsonschema': 'appyter.render.nbinspect.jsonschema',
  'nbtemplate-json': 'appyter.render.nbinspect.nbtemplate_json',
  'openapi': 'appyter.render.nbinspect.openapi',
})
def nbinspect():
  pass
