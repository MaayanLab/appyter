import io
from appyter.context import get_env_from_kwargs
from appyter.helpers.dockerize import render_dockerfile

def _dockerfile(tmp_path, **files):
  (tmp_path / 'app.ipynb').write_text('{}')
  for name, content in files.items():
    (tmp_path / name.replace('_', '.')).write_text(content)
  out = io.StringIO()
  render_dockerfile(get_env_from_kwargs(cwd=str(tmp_path), ipynb='app.ipynb', mode='dockerize', profile='biojupies', extras=['toc']), out)
  return out.getvalue()

def test_dockerize_appyter_last(tmp_path):
  dockerfile = _dockerfile(tmp_path, requirements_txt='pandas\nappyter[production]\n')
  # everything but the appyter library is installed first, the appyter library right before the appyter's files
  assert dockerfile.index('-r base-requirements.txt') < dockerfile.index('-r requirements.txt') < dockerfile.index('COPY --chown=ubuntu:ubuntu . .')
  assert 'APPYTER_IPYNB="app.ipynb"' in dockerfile
  assert 'APPYTER_EXTRAS="[\\"toc\\"]"' in dockerfile
  assert 'rocker' not in dockerfile and 'APPYTER_VERSION' not in dockerfile

def test_dockerize_without_appyter_requirement(tmp_path):
  dockerfile = _dockerfile(tmp_path, setup_R='', deps_txt='jq\n')
  assert 'requirements' not in dockerfile
  assert 'RUN uv pip install --no-cache "${APPYTER_VERSION}"' in dockerfile
  assert 'FROM rocker/r-ver:${R_VERSION} AS r' in dockerfile and 'RUN Rscript setup.R' in dockerfile
  assert 'COPY deps.txt /tmp/deps.txt' in dockerfile
