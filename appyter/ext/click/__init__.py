import click
from appyter.ext.json import try_json_loads, try_json_dumps

class Json(click.ParamType):
  name = 'Json'

  def convert(self, value, param, ctx):
    return try_json_loads(value)

  def split_envvar_value(self, rv):
    v = try_json_loads(rv)
    return v if type(v) == list else [v]

def click_option_setenv(spec, envvar=None, **kwargs):
  ''' Like click.option but explicitly set os.environ as well.
  '''
  import os, re, functools
  m = re.match(r'^--(.+)$', spec)
  assert m
  var = m.group(1).replace('-', '_')
  def decorator(func):
    @click.option(spec, envvar=envvar, **kwargs)
    @functools.wraps(func)
    def wrapper(**kwargs):
      if kwargs.get(var) is not None:
        os.environ[envvar] = try_json_dumps(kwargs[var])
      return func(**kwargs)
    return wrapper
  return decorator

def click_argument_setenv(var, envvar=None, **kwargs):
  ''' Like click.argument but explicitly set os.environ as well.
  '''
  import os, re, functools
  def decorator(func):
    @click.argument(var, envvar=envvar, **kwargs)
    @functools.wraps(func)
    def wrapper(**kwargs):
      os.environ[envvar] = try_json_dumps(kwargs[var.replace('-', '_')])
      return func(**kwargs)
    return wrapper
  return decorator

from click_default_group import DefaultGroup

class LazyDefaultGroup(DefaultGroup):
  ''' A DefaultGroup whose commands are registered (e.g. with `@group.command`) by modules
  which are only imported once that command is needed.

  lazy_commands: { command_name: module_which_registers_it }
  '''
  def __init__(self, *args, lazy_commands=None, **kwargs):
    super().__init__(*args, **kwargs)
    self.lazy_commands = dict(lazy_commands or {})

  def _load(self, cmd_name):
    if cmd_name not in self.commands and cmd_name in self.lazy_commands:
      import importlib
      importlib.import_module(self.lazy_commands[cmd_name])

  def list_commands(self, ctx):
    return sorted(set(self.commands) | set(self.lazy_commands))

  def get_command(self, ctx, cmd_name):
    self._load(cmd_name)
    if cmd_name not in self.commands:
      # we'll fall back to the default command
      self._load(self.default_cmd_name)
    return super().get_command(ctx, cmd_name)
