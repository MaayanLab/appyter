import pytest
from flask import Flask
from appyter.render.flask_app import upload

@pytest.fixture
def client():
  app = Flask(__name__)
  app.add_url_rule('/check/<path:path>', view_func=upload.check)
  return app.test_client()

def test_check(client, tmp_path):
  (tmp_path / 'example.txt').write_text('hello')
  res = client.get(f'/check/file://{tmp_path}/example.txt')
  assert res.status_code == 200 and res.json['size'] == 5
  assert client.get(f'/check/file://{tmp_path}/missing.txt').status_code == 404
  # merged slashes of a local path still work
  assert client.get(f'/check/file:{tmp_path}/example.txt').status_code == 200

@pytest.mark.parametrize('requested,expected', [
  ('https://example.com/a/b.txt?x=1', 'https://example.com/a/b.txt?x=1'),
  # proxies (e.g. traefik) may merge `//` in paths
  ('https:/example.com/a/b.txt?x=1', 'https://example.com/a/b.txt?x=1'),
  ('storage:/input/abc', 'storage://input/abc'),
])
def test_check_url(client, monkeypatch, requested, expected):
  urls = []
  class FS:
    def exists(self, path): return False
  monkeypatch.setattr(upload, 'url_to_fs', lambda url: (urls.append(url), (FS(), url))[1])
  assert client.get(f'/check/{requested}').status_code == 404
  assert urls == [expected]
