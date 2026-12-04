import nbformat as nbf
from appyter.ext.fsspec.core import url_to_chroot_fs
from appyter.parse.nb import nb_to_ipynb_io, nb_from_ipynb_io
from appyter.render.nbexecute import ensure_saved

def _nb(**nbexecute):
  nb = nbf.v4.new_notebook()
  nb.cells.append(nbf.v4.new_markdown_cell('hello'))
  nb.metadata['appyter'] = dict(nbexecute=nbexecute)
  return nb

def _stored(fs):
  with fs.open('a.ipynb', 'r') as fr:
    return nb_from_ipynb_io(fr).metadata['appyter']['nbexecute']

def test_ensure_saved_rewrites_a_lost_notebook():
  ''' The final notebook didn't reach storage (e.g. its upload failed in the fuse process) '''
  with url_to_chroot_fs('memory://ensure_saved_lost', cached=True) as fs:
    with fs.open('a.ipynb', 'w') as fw: nb_to_ipynb_io(_nb(started='t0'), fw)
    ensure_saved(fs, 'a.ipynb', _nb(started='t0', completed='t1'))
    assert _stored(fs) == dict(started='t0', completed='t1')

def test_ensure_saved_leaves_a_saved_notebook():
  with url_to_chroot_fs('memory://ensure_saved_ok', cached=True) as fs:
    nb = _nb(started='t0', completed='t1')
    with fs.open('a.ipynb', 'w') as fw: nb_to_ipynb_io(nb, fw)
    writes = []
    orig_open = fs.open
    fs.open = lambda path, mode='rb', *a, **kw: (('w' in mode and writes.append(path)), orig_open(path, mode, *a, **kw))[1]
    ensure_saved(fs, 'a.ipynb', nb)
    assert writes == []
