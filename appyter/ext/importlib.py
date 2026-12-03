def _modname(f):
  ''' The module name of a file or package in a directory, None if it shouldn't be imported
  (not python, or tests: they may rely on test-only dependencies e.g. pytest)
  '''
  if f.is_file() and f.suffix == '.py':
    modname = f.stem
  elif f.is_dir():
    modname = f.name
  else:
    return None
  if modname.startswith('test_') or modname == 'conftest':
    return None
  return modname

def importdir(_dirname_, _package_, _globals_):
  import pathlib, importlib
  _dirname_ = pathlib.Path(_dirname_)
  for f in _dirname_.glob('[!_.]*'):
    modname = _modname(f)
    if modname is None: continue
    mod = importlib.import_module('.{}'.format(modname), _package_)
    _globals_.update(**{modname: mod})

def importdir_deep(_dirname_, _package_, _globals_, filter_mod=lambda m, k, v: not k.startswith('_')):
  import pathlib, importlib
  _dirname_ = pathlib.Path(_dirname_)
  for f in _dirname_.glob('[!_.]*'):
    modname = _modname(f)
    if modname is None: continue
    mod = importlib.import_module('.{}'.format(modname), _package_)
    _globals_.update(**{
      k: v
      for k, v in mod.__dict__.items()
      if filter_mod(mod, k, v)
    })
