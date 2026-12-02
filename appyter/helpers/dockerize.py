import os
import re
import json
import click
from appyter.cli import cli
from appyter.context import get_env_from_kwargs, get_jinja2_env
from appyter.ext.click import click_option_setenv, click_argument_setenv

def dockerfile_context(cwd):
  ''' What the appyter in `cwd` has, which determines the steps of its Dockerfile
  '''
  isfile = lambda f: os.path.isfile(os.path.join(cwd, f))
  requirements_appyter = False
  if isfile('requirements.txt'):
    with open(os.path.join(cwd, 'requirements.txt'), 'r') as fr:
      requirements_appyter = any(re.match(r'^appyter\b', line) for line in fr)
  return dict(
    requirements=isfile('requirements.txt'),
    requirements_appyter=requirements_appyter,
    setup_r=isfile('setup.R'),
    deps_txt=isfile('deps.txt'),
    deps_dir=os.path.isdir(os.path.join(cwd, 'deps')),
  )

def render_dockerfile(config, output):
  env = get_jinja2_env(config=config)
  env.get_template('production/Dockerfile.j2').stream(
    dockerfile=dockerfile_context(config['CWD']),
  ).dump(output)

@cli.command(help='Dockerize an appyter for maximum reproducibility')
@click.option('-o', '--output', envvar='APPYTER_OUTPUT', default='-', type=click.File('w'), help='The output location of the serialized dockerfile')
@click_option_setenv('--cwd', envvar='APPYTER_CWD', default=os.getcwd(), help='The directory to treat as the current working directory for templates and execution')
@click_argument_setenv('ipynb', envvar='APPYTER_IPYNB', required=False)
def dockerize(ipynb, cwd, output, **kwargs):
  # the notebook, profile & extras default to those in the appyter's appyter.json
  appyter_json = {}
  if os.path.isfile(os.path.join(cwd, 'appyter.json')):
    with open(os.path.join(cwd, 'appyter.json'), 'r') as fr:
      appyter_json = json.load(fr).get('appyter', {})
  ipynb = ipynb or appyter_json.get('file')
  if not ipynb: raise click.UsageError('Missing the notebook (IPYNB argument or appyter.json)')
  config = dict(cwd=cwd, ipynb=ipynb, mode='dockerize')
  if 'profile' in appyter_json and 'APPYTER_PROFILE' not in os.environ: config['profile'] = appyter_json['profile']
  if 'extras' in appyter_json and 'APPYTER_EXTRAS' not in os.environ: config['extras'] = appyter_json['extras']
  render_dockerfile(get_env_from_kwargs(**config), output)
