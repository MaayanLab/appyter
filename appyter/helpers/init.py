import os
import re
import json
import sys
import click
import pathlib
import logging
from nbformat.v4 import new_code_cell
from appyter.cli import cli
from appyter.context import get_env_from_kwargs
from appyter.helpers.dockerize import render_dockerfile
from appyter.parse.nb import nb_from_ipynb_io, nb_to_ipynb_io
from appyter.ext.click import click_argument_setenv

logger = logging.getLogger(__name__)

def write_dockerfile(outdir):
  ''' A Dockerfile for the new appyter (see `appyter dockerize`), it's a starting point: system packages,
  R packages (setup.R) or other build steps can be added to it
  '''
  config = json.loads((outdir / 'appyter.json').read_text())['appyter']
  with (outdir / 'Dockerfile').open('w') as fw:
    render_dockerfile(get_env_from_kwargs(
      cwd=str(outdir), ipynb=config['file'], mode='dockerize',
      profile=config.get('profile', 'biojupies'), extras=config.get('extras', []),
    ), fw)

@cli.command(help='Scaffold an appyter optionally with an existing Jupyter Notebook')
@click_argument_setenv('ipynb', envvar='APPYTER_IPYNB', required=False, type=click.Path(file_okay=True, path_type=str))
def init(ipynb, **kwargs):
  if ipynb is not None: ipynb = pathlib.Path(ipynb)
  try:
    from cookiecutter.main import cookiecutter
    if ipynb is None:
      outdir = pathlib.Path(cookiecutter(str(pathlib.Path(__file__).parent / 'cookiecutter')))
    else:
      if (pathlib.Path.cwd() / ipynb.stem).is_dir():
        from cookiecutter.exceptions import OutputDirExistsException
        raise OutputDirExistsException(f"Output directory '{ipynb.stem}' exists")
      outdir = pathlib.Path(cookiecutter(str(pathlib.Path(__file__).parent / 'cookiecutter'),
        extra_context={
          'project_name': ipynb.stem,
        },
      ))
      nb = nb_from_ipynb_io(ipynb.open('r'))
      if len(nb.cells) == 0 or not nb.cells[0]['source'].startswith('#%%appyter init'):
        nb.cells.insert(0, new_code_cell(
          '#%%appyter init\nfrom appyter import magic\nmagic.init(lambda _=globals: _())'
        ))
      nb_to_ipynb_io(nb, (outdir / ipynb.name).open('w'))
      # the appyter is the given notebook rather than the template's
      appyter_json = json.loads((outdir / 'appyter.json').read_text())
      if appyter_json['appyter']['file'] != ipynb.name:
        (outdir / appyter_json['appyter']['file']).unlink(missing_ok=True)
        appyter_json['appyter']['file'] = ipynb.name
        (outdir / 'appyter.json').write_text(json.dumps(appyter_json, indent=2) + '\n')
    write_dockerfile(outdir)
  except ImportError:
    logger.error("Cookiecutter must be installed to use `appyter init`")
    sys.exit(1)
