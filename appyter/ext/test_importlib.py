import sys
from appyter.ext.importlib import importdir, importdir_deep

def test_importdir_skips_tests(tmp_path, monkeypatch):
  pkg = tmp_path / 'importdir_pkg'
  pkg.mkdir()
  (pkg / '__init__.py').write_text('')
  (pkg / 'mod.py').write_text('X = 1\n')
  (pkg / 'test_mod.py').write_text('import a_test_only_dependency\n')
  (pkg / 'conftest.py').write_text('import a_test_only_dependency\n')
  (pkg / 'notes.txt').write_text('')
  monkeypatch.syspath_prepend(str(tmp_path))
  try:
    modules, members = {}, {}
    importdir(str(pkg), 'importdir_pkg', modules)
    importdir_deep(str(pkg), 'importdir_pkg', members)
    assert list(modules) == ['mod']
    assert members == dict(X=1)
  finally:
    for name in [name for name in sys.modules if name.startswith('importdir_pkg')]:
      del sys.modules[name]
