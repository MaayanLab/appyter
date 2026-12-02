import re
import posixpath
import traceback
import urllib.parse
import logging
import shutil
import tempfile
from fsspec.core import url_to_fs
from flask import request, jsonify, abort
from appyter.ext.asyncio.helpers import ensure_sync

from appyter.ext.fsspec.core import url_to_chroot_fs
from appyter.ext.urllib import URI
from appyter.render.flask_app.constants import get_input_fs
logger = logging.getLogger(__name__)

from appyter.render.flask_app.core import core
from appyter.render.flask_app.prepare import prepare_storage, prepare_request
from appyter.ext.flask import secure_filepath, route_join_with_or_without_slash
from appyter.ext.hashlib import sha1sum_io

# organize file by content hash
def organize_file_content(data_fs, tmp_fs, tmp_path, filename=None):
  with tmp_fs.open(tmp_path, 'rb') as fr:
    content_hash = sha1sum_io(fr)
  if not data_fs.exists(content_hash):
    with tmp_fs.open(tmp_path, 'rb') as fr:
      with data_fs.open(content_hash, 'wb') as fw:
        shutil.copyfileobj(fr, fw)
  return f"storage://input/{content_hash}{('#' + filename) if filename else ''}"

def organize_file_io(data_fs, fr, filename=None):
  ''' Like organize_file_content but for a seekable binary stream (e.g. a local temporary file)
  '''
  fr.seek(0)
  content_hash = sha1sum_io(fr)
  if not data_fs.exists(content_hash):
    fr.seek(0)
    with data_fs.open(content_hash, 'wb') as fw:
      shutil.copyfileobj(fr, fw)
  return f"storage://input/{content_hash}{('#' + filename) if filename else ''}"

def _example_urls():
  ''' The examples of the appyter's (file) fields
  '''
  from appyter.render.flask_app.constants import get_deep_fields
  for field in get_deep_fields():
    examples = field.args.get('examples')
    if isinstance(examples, dict):
      for example in examples.values():
        if isinstance(example, str):
          yield example

def _example_url(url):
  ''' The appyter's example which the (requested) url corresponds to, if any, as the url to fetch.

  The path of the request is percent-decoded (e.g. an example's `%2C` arrives as `,`) so urls are
   compared decoded, the example's own url is then fetched as is. Relative examples are resolved by
   the browser (against the page) so for those we compare the path & query of an http(s) url.
  '''
  unquote = urllib.parse.unquote
  url_parsed = urllib.parse.urlsplit(url)
  for example in _example_urls():
    if url == example or ('://' in example and unquote(url) == unquote(example)):
      return example
    if '://' not in example and url_parsed.scheme in {'http', 'https'}:
      example_parsed = urllib.parse.urlsplit(example)
      example_path = posixpath.normpath('/' + unquote(example_parsed.path)).lstrip('/')
      if unquote(url_parsed.path).endswith('/' + example_path) and unquote(url_parsed.query) == unquote(example_parsed.query):
        return url
  return None

@route_join_with_or_without_slash(core, 'check', '<path:path>', methods=['GET'])
def check(path):
  ''' Check that an example file is available (the browser may not be able to, e.g. CORS)

  Only the appyter's examples can be checked, otherwise anyone could use this to probe
   any url (e.g. internal services or cloud metadata) or local file from the server.
  '''
  qs = request.query_string.decode()
  # proxies (e.g. traefik) may merge the slashes of `check/https://...` in the path: restore them
  #  (`file:/path` is a valid local path as is)
  path = re.sub(r'^(?!file:)([a-zA-Z][a-zA-Z0-9+.-]*):/(?!/)', r'\1://', path)
  url = path + (('?'+qs) if qs else '')
  url = _example_url(url)
  if url is None:
    abort(404)
  fs, fs_path = url_to_fs(url)
  if fs.exists(fs_path):
    info = fs.info(fs_path)
    return jsonify({k: info[k] for k in ('name', 'size', 'type') if k in info})
  else:
    abort(404)

def max_upload_size():
  ''' The maximum size of an uploaded file (APPYTER_MAX_UPLOAD_SIZE bytes), by default no limit
  (other than the proxy's, e.g. nginx's client_max_body_size)
  '''
  import os
  size = os.environ.get('APPYTER_MAX_UPLOAD_SIZE')
  return int(size) if size else None

# upload from client, the request body is the file's content
#  POST {PREFIX}/upload?filename=...
async def upload(request):
  import asyncio
  import hashlib
  from aiohttp import web
  from appyter.render.flask_app.execution import request_data
  try:
    filename = secure_filepath(request.query.get('filename', ''))
  except AssertionError:
    filename = None
  if not filename: raise web.HTTPBadRequest(reason='a valid filename is required')
  # (the body is the file, whatever its content type)
  data = await request_data(request, body=False)
  limit = max_upload_size()
  if limit is not None and request.content_length is not None and request.content_length > limit:
    raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
  sha1 = hashlib.sha1()
  size = 0
  # an anonymous temporary file on disk: it's removed as soon as it's closed
  with tempfile.TemporaryFile() as tmp:
    async for chunk in request.content.iter_chunked(1<<16):
      size += len(chunk)
      if limit is not None and size > limit:
        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=size)
      sha1.update(chunk)
      tmp.write(chunk)
    content_hash = sha1.hexdigest()
    def store():
      input_fs = get_input_fs()
      if not input_fs.exists(content_hash):
        tmp.seek(0)
        with input_fs.open(content_hash, 'wb') as fw:
          shutil.copyfileobj(tmp, fw)
    await asyncio.to_thread(store)
  file_uri = f"storage://input/{content_hash}#{filename}"
  #
  if 'catalog-integration' in data['_config']['EXTRAS']:
    # if you upload a file in a request, it should get registered
    try:
      from appyter.extras.catalog_integration.uploads import FileInfo, add_file
      await add_file(
        FileInfo(file=f"storage://input/{content_hash}", filename=filename, metadata=dict(size=size)),
        auth=data.get('_auth'),
        config=data['_config'],
      )
    except:
      logger.warning(traceback.format_exc())
  #
  return web.json_response(dict(full_filename=file_uri))

def register(app, prefix):
  from appyter.ext.urllib import join_slash
  app.router.add_post(join_slash(prefix, 'upload'), upload)
  app.router.add_put(join_slash(prefix, 'upload'), upload)

# upload from client with POST
def upload_from_request(req, fname, multiple=False):
  ret = []
  for fh in (req.files.getlist(fname) if multiple else [req.files.get(fname)]):
    if not fh:
      ret.append(None)
      continue
    filename = secure_filepath(fh.filename)
    if not filename:
      ret.append(None)
      continue
    data = prepare_request(req)
    with url_to_chroot_fs(str(URI(prepare_storage(data)).join('input'))) as input_fs:
      with tempfile.TemporaryFile() as tmp:
        fh.save(tmp)
        file_uri = organize_file_io(input_fs, tmp, filename)
    #
    if 'catalog-integration' in data['_config']['EXTRAS']:
      # if you upload a file in a request, it should get registered
      try:
        from appyter.extras.catalog_integration.uploads import FileInfo, add_file
        file_uri_parsed = URI(file_uri)
        ensure_sync(add_file(
          FileInfo(file=str(file_uri_parsed.with_fragment(None)), filename=file_uri_parsed.fragment),
          auth=data.get('_auth'),
          config=data.get('_config'),
        ))
      except:
        logger.warning(traceback.format_exc())
    #
    ret.append(file_uri)
  #
  return ret if multiple else ret[0]
