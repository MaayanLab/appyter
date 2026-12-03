import re
import aiohttp
from appyter.ext.fsspec.core import url_to_fs_ex
from appyter.ext.asyncio.event_loop import get_event_loop
from fsspec.asyn import AsyncFileSystem
from appyter.ext.fsspec.spec.sync_async import SyncAsyncFileSystem
from appyter.ext.urllib import URI, join_url

drs_matcher = re.compile(r'^drs://([^/]+)/(.+)$', re.IGNORECASE)

def _storage_is_local():
  ''' Whether the appyter's storage (see `appyter.ext.fsspec.storage`) is on the local filesystem
  '''
  from appyter.ext.fsspec.singleton import _singletons
  fs = _singletons.get('storage')
  # unwrap chroots, caches, etc.
  for _ in range(16):
    if fs is None: return False
    protocols = fs.protocol if isinstance(fs.protocol, (tuple, list)) else (fs.protocol,)
    if 'file' in protocols or 'local' in protocols: return True
    fs = getattr(fs, 'fs', None)
  return False

class DRSFileSystem(SyncAsyncFileSystem, AsyncFileSystem):
  protocol = 'drs'

  def __init__(self, *args, ssl_verify=True, **kwargs):
    super().__init__(*args, ssl_verify=ssl_verify, **kwargs)
    self.ssl_verify = ssl_verify

  @classmethod
  def _strip_protocol(cls, path):
    """For DRS, we always want to keep the full URL"""
    return path

  @classmethod
  def _parent(cls, path):
    # override, since _strip_protocol is different for URLs
    par = super()._parent(path)
    if len(par) > 6:  # "drs://..."
        return par
    return ""

  async def __aenter__(self):
    self._session_mgr = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=self.ssl_verify))
    self._session = await self._session_mgr.__aenter__()
    return self

  async def __aexit__(self, exc_type, exc_value, traceback):
    await self._session_mgr.__aexit__(exc_type, exc_value, traceback)

  async def _info(self, path, **kwargs):
    ''' Use DRS To find info about the object
    _id contains the DRS ID
    _url contains an fsspec compatible url
    '''
    # lookup DRS object
    async with self._session.get(drs_matcher.sub(r'https://\1/ga4gh/drs/v1/objects/\2', path)) as req:
      if req.status != 200:
        raise FileNotFoundError
      info = await req.json()
    # obtain first compatible access method
    local = _storage_is_local()
    acceptible_types = {'s3', 'gs', 'ftp', 'https'} | ({'file'} if local else set())
    access_method = None
    for access_method in info.get('access_methods', []):
      if access_method['type'] in acceptible_types:
        break
    if access_method is None: raise RuntimeError('Invalid DRS Implementation')
    elif access_method['type'] not in acceptible_types: raise NotImplementedError
    # obtain access url
    if access_method.get('access_url'):
      access_url = dict(url=access_method['access_url'])
    elif access_method.get('access_id'):
      async with self._session.get(join_url(
        drs_matcher.sub(r'https://\1/ga4gh/drs/v1/objects/\2/access/', path),
        access_method['access_id'],
      )) as req:
        if req.status != 200:
          raise RuntimeError('Invalid DRS Implementation')
        access_url = await req.json()
    else:
      raise RuntimeError('Invalid DRS Implementation')
    # convert access_url into fsspec url, the DRS server is a third party: it decides where the
    #  object is, but only with the expected schemes & options (headers): local files only if
    #  our storage is local too (e.g. in development), otherwise anyone's DRS server could point
    #  us at e.g. file:///proc/self/environ, (http as well as https e.g. for a development server)
    url = URI(access_url.get('url') if isinstance(access_url, dict) else None).with_fragment(None)
    if url.scheme not in (acceptible_types | {'http'}):
      raise RuntimeError(f"Invalid DRS access url scheme: {url.scheme}")
    if access_url.get('headers') and url.scheme in {'http', 'https'}:
      url = url.with_fragment_query({
        f"headers.{k}": str(v) for k, v in access_url['headers'].items()
      })
    if access_method.get('region'):
      url = url.update_fragment_query({
        f"{access_method['type']}.region": access_method['region']
      })
    #
    return {
      '_id': info['id'],
      '_url': str(url),
      'type': 'file',
      'name': path,
      'size': info['size'],
    }

  async def _ls(self, path, **kwargs):
    raise NotImplementedError

  def _open(self, path, mode="rb", **kwargs):
    ''' Open the path with the url prepared during `_info`
    '''
    if mode != "rb": raise NotImplementedError
    path_info = self.info(path)
    kwargs = dict(loop=get_event_loop())
    if path_info['_url'].startswith('https://'):
      kwargs.update(client_kwargs=dict(connector=aiohttp.TCPConnector(ssl=self.ssl_verify, loop=kwargs['loop'])))
    fs, fo = url_to_fs_ex(path_info['_url'], **kwargs)
    return fs.open(fo, mode)
