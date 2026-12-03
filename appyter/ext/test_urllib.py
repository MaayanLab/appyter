from appyter.ext.urllib import URI
from appyter.ext.pytest import assert_eq

def test_uri_trailing_slash():
  ''' servers may treat `/a/` and `/a` differently (e.g. GEO's download endpoint), so we preserve it
  '''
  for url in [
    'https://www.ncbi.nlm.nih.gov/geo/download/?acc=GSE152418&format=file',
    'https://example.com/a/b/',
    'https://example.com/a/b',
    'http://example.com:5000',
    'http://example.com:5000/',
  ]:
    assert_eq(str(URI(url)), url)
  assert_eq(
    str(URI('https://example.com/a/?q=1').with_fragment('file.txt')),
    'https://example.com/a/?q=1#file.txt',
  )

def test_uri_root_without_fragment():
  assert_eq(str(URI('http://o:5000#?a=1').with_fragment(None)), 'http://o:5000')
  assert_eq(str(URI('http://o:5000/#?a=1').with_fragment(None)), 'http://o:5000/')

def test_executor_callback_url():
  from appyter.render.flask_app.execution import executor_callback_url
  url = 'https://appyters.example.com/MyAppyter/socket.io/'
  assert_eq(executor_callback_url(url), url)
  assert_eq(
    executor_callback_url(url, 'http://appyter-myappyter.ns.svc:5000'),
    'http://appyter-myappyter.ns.svc:5000/MyAppyter/socket.io/',
  )

def test_uri_join_escapes_query_and_fragment():
  ''' a joined part can't introduce a query string or fragment (e.g. fsspec options) '''
  base = URI('s3://bucket/root/#?anon=true')
  assert str(base.join('a#?anon=false')) == 's3://bucket/root/a%23%3Fanon=false#?anon=true'
  assert str(base.join('x?y=1')) == 's3://bucket/root/x%3Fy=1#?anon=true'
  assert str(base.join('..', '..', 'etc')) == 's3://bucket/root/etc#?anon=true'
  assert str(base.join('a', 'b.txt')) == 's3://bucket/root/a/b.txt#?anon=true'
