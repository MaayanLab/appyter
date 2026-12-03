import click
import yaml
from appyter import __version__
import logging.config as loggingConf
from appyter.ext.click import click_option_setenv, LazyDefaultGroup
from appyter.ext.dict import dict_merge

# command => the module which registers it, these are only imported when necessary
#  (many have heavy dependencies, e.g. nbexecute's jupyter kernel client)
LAZY_COMMANDS = {
  'commandify': 'appyter.helpers.commandify',
  'describe-field': 'appyter.context',
  'dockerize': 'appyter.helpers.dockerize',
  'fetch-and-serve': 'appyter.helpers.fetch_and_serve',
  'flask-app': 'appyter.render.flask_app',
  'init': 'appyter.helpers.init',
  'list-extras': 'appyter.extras',
  'list-fields': 'appyter.context',
  'list-profiles': 'appyter.profiles',
  'nbclean': 'appyter.helpers.nbclean',
  'nbconstruct': 'appyter.render.nbconstruct',
  'nbexecute': 'appyter.render.nbexecute',
  'nbinspect': 'appyter.render.nbinspect.cli',
  'orchestration': 'appyter.orchestration.cli',
  'serve': 'appyter.helpers.serve',
}

@click.group(cls=LazyDefaultGroup, default='flask-app', lazy_commands=LAZY_COMMANDS)
@click.version_option(
  prog_name='appyter',
  version=__version__,
)
@click_option_setenv('--debug', envvar='APPYTER_DEBUG', default=True, help='Debug or production')
@click_option_setenv('--logging', envvar='APPYTER_LOGGING', default='{}', help='Appyter logging config and/or file')
def cli(logging=None, debug=False):
  loggingConf.dictConfig(dict_merge({
    'version': 1,
    'disable_existing_loggers': True,
    'formatters': {
      'standard': {
        'format': '%(levelname)s:%(name)s: %(message)s',
      },
    },
    'handlers': {
      'console': {
        'level': 'DEBUG' if debug else 'INFO',
        'formatter': 'standard',
        'class': 'logging.StreamHandler',
        'stream': 'ext://sys.stderr',
      },
    },
    'loggers': {
      '': {
        'handlers': ['console'],
        'level': 'INFO',
        'propagate': False,
      },
      __package__: {
        'handlers': ['console'],
        'level': 'DEBUG',
        'propagate': False,
      },
    },
  }, **yaml.safe_load(logging)))
