from flask import Flask
from appyter.render.flask_app import proxy_fix
from appyter.profiles.default.filters.url_for import url_for

def _client(fix):
  app = Flask(__name__)
  app.testing = True
  @app.route('/url')
  def url():
    return url_for('static', path='data/x.csv', public=True)
  if fix: proxy_fix(app)
  return app.test_client()

def test_url_for_public_behind_proxy(monkeypatch):
  ''' Behind a proxy terminating TLS, public urls keep the scheme of the original request '''
  # as in production (the config is cached by appyter.context)
  import appyter.context
  appyter.context.get_env_from_kwargs()
  for key, value in dict(DEBUG=False, MODE='default', PREFIX='').items():
    monkeypatch.setitem(appyter.context._config, key, value)
  assert _client(fix=True).get('/url', headers={'X-Forwarded-Proto': 'https'}).text == 'https://localhost/static/data/x.csv'
  assert _client(fix=True).get('/url').text == 'http://localhost/static/data/x.csv'
  assert _client(fix=False).get('/url', headers={'X-Forwarded-Proto': 'https'}).text == 'http://localhost/static/data/x.csv'
