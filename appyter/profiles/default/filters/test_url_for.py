import pytest
from flask import Flask, Blueprint
from appyter.profiles.default.filters.url_for import url_for

def _app():
  core = Blueprint('__main__', __name__)
  @core.route('/static/<path:filename>')
  def static(filename): return filename
  app = Flask(__name__)
  app.register_blueprint(core)
  return app

@pytest.mark.parametrize('debug', [True, False])
@pytest.mark.parametrize('kwargs,expected', [
  (dict(filename=''), '/static'),
  (dict(path=''), '/static'),
  (dict(filename='js/a.js'), '/static/js/a.js'),
  (dict(path='js/a.js'), '/static/js/a.js'),
])
def test_url_for_static(monkeypatch, debug, kwargs, expected):
  ''' `url_for('static', ...)` accepts both `filename=` and `path=`, in and out of debug mode '''
  import appyter.context
  appyter.context.get_env_from_kwargs()
  for key, value in dict(DEBUG=debug, MODE='default', PREFIX='/').items():
    monkeypatch.setitem(appyter.context._config, key, value)
  with _app().test_request_context('/'):
    assert url_for('static', **kwargs) == expected
