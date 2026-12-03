import pytest
from flask import Flask
from appyter.render.flask_app import upload

class FakeField:
  def __init__(self, **args):
    self.args = args

@pytest.fixture
def examples(monkeypatch):
  ''' The examples of the appyter's file fields '''
  examples = {}
  import appyter.render.flask_app.constants as constants
  monkeypatch.setattr(constants, 'get_deep_fields', lambda: [FakeField(name='f', examples=examples), FakeField(name='g')])
  return examples

@pytest.fixture
def client():
  app = Flask(__name__)
  app.add_url_rule('/check/<path:path>', view_func=upload.check)
  return app.test_client()

def test_check(client, examples, tmp_path):
  (tmp_path / 'example.txt').write_text('hello')
  examples.update(example=f'file://{tmp_path}/example.txt', missing=f'file://{tmp_path}/missing.txt')
  res = client.get(f'/check/file://{tmp_path}/example.txt')
  assert res.status_code == 200 and res.json['size'] == 5
  assert client.get(f'/check/file://{tmp_path}/missing.txt').status_code == 404

def test_check_only_examples(client, examples, tmp_path):
  ''' Anything other than an example can't be checked (e.g. local files, internal urls) '''
  (tmp_path / 'secret.txt').write_text('hello')
  examples.update(example='https://example.com/a.txt')
  for url in (f'file://{tmp_path}/secret.txt', f'file:{tmp_path}/secret.txt', 'http://169.254.169.254/latest/meta-data/', 'https://example.com/b.txt', f'simplecache::file://{tmp_path}/secret.txt'):
    assert client.get(f'/check/{url}').status_code == 404, url

@pytest.mark.parametrize('example,requested,expected', [
  ('https://example.com/a/b.txt?x=1', 'https://example.com/a/b.txt?x=1', 'https://example.com/a/b.txt?x=1'),
  # proxies (e.g. traefik) may merge `//` in paths
  ('https://example.com/a/b.txt?x=1', 'https:/example.com/a/b.txt?x=1', 'https://example.com/a/b.txt?x=1'),
  ('storage://input/abc', 'storage:/input/abc', 'storage://input/abc'),
  # relative examples are resolved by the browser
  ('static/b.txt', 'https://appyter.example.com/prefix/static/b.txt', 'https://appyter.example.com/prefix/static/b.txt'),
  ('/static/b.txt?x=1', 'http://localhost:5000/static/b.txt?x=1', 'http://localhost:5000/static/b.txt?x=1'),
  # the request's path is percent-decoded: the example is fetched as written
  ('https://example.com/a+b%2C+c.csv', 'https://example.com/a+b%2C+c.csv', 'https://example.com/a+b%2C+c.csv'),
  ('https://example.com/a%20b.csv', 'https:/example.com/a%20b.csv', 'https://example.com/a%20b.csv'),
  ('static/a%20b.txt', 'https://appyter.example.com/prefix/static/a%20b.txt', 'https://appyter.example.com/prefix/static/a b.txt'),
])
def test_check_url(client, examples, monkeypatch, example, requested, expected):
  examples.update(example=example)
  urls = []
  class FS:
    def exists(self, path): return False
  monkeypatch.setattr(upload, 'url_to_fs', lambda url: (urls.append(url), (FS(), url))[1])
  assert client.get(f'/check/{requested}').status_code == 404
  assert urls == [expected]

@pytest.mark.parametrize('example,requested', [
  ('static/b.txt', 'https://appyter.example.com/static/c.txt'),
  ('static/b.txt', 'file:///static/b.txt'),
  ('static/b.txt?x=1', 'https://appyter.example.com/static/b.txt?x=2'),
  ('https://example.com/a%2Cb.csv', 'https://example.com/a%2Cc.csv'),
])
def test_check_url_not_example(client, examples, monkeypatch, example, requested):
  examples.update(example=example)
  urls = []
  monkeypatch.setattr(upload, 'url_to_fs', lambda url: urls.append(url))
  assert client.get(f'/check/{requested}').status_code == 404
  assert urls == []
