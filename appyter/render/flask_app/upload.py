import re
import posixpath
import traceback
import urllib.parse
import logging
import shutil
import tempfile
from fsspec.core import url_to_fs
from flask import request, jsonify, abort
from appyter.ext.asyncio.helpers import ensure_async, ensure_sync

from appyter.ext.fsspec.core import url_to_chroot_fs
from appyter.ext.urllib import URI
from appyter.render.flask_app.constants import get_input_fs
logger = logging.getLogger(__name__)

from appyter.render.flask_app.core import core
from appyter.render.flask_app.socketio import socketio, on_disconnect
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

# uploads a client may have in progress at once (each one is an open file)
MAX_CONCURRENT_UPLOADS = 16

def max_upload_size():
  ''' The maximum size of a file uploaded over socket.io (APPYTER_MAX_UPLOAD_SIZE bytes, no limit by default)
  '''
  import os
  size = os.environ.get('APPYTER_MAX_UPLOAD_SIZE')
  return int(size) if size else None

# upload from client
@socketio.on("siofu_start")
async def siofu_start(sid, data):
  try:
    assert isinstance(data, dict) and isinstance(data.get('id'), int), 'Invalid upload'
    filename = secure_filepath(data.get('name'))
    async with socketio.session(sid) as sess:
      if 'file_%d' % (data['id']) in sess:
        sess.pop('file_%d' % (data['id']))['fh'].close()
      assert len([k for k in sess if k.startswith('file_')]) < MAX_CONCURRENT_UPLOADS, 'Too many uploads in progress'
      # an anonymous temporary file on disk: it's removed as soon as it's closed
      #  (or garbage collected, e.g. when the client disconnects mid-upload)
      sess['file_%d' % (data.get('id'))] = dict(
        data,
        name=filename,
        bytesLoaded=0,
        fh=tempfile.TemporaryFile(),
      )
    await socketio.emit(
      'siofu_ready',
      {
        'id': data.get('id'),
        'name': None,
      },
      to=sid,
    )
  except Exception as e:
    logger.error(traceback.format_exc())
    await socketio.emit('siofu_error', str(e), to=sid)

@socketio.on("siofu_progress")
async def siofu_progress(sid, evt):
  async with socketio.session(sid) as sess:
    fid = 'file_%d' % (evt['id'])
    file = sess[fid]
    if not isinstance(evt.get('content'), bytes): return
    file['bytesLoaded'] += len(evt['content'])
    limit = max_upload_size()
    if limit is not None and file['bytesLoaded'] > limit:
      sess.pop(fid)['fh'].close()
      await socketio.emit('siofu_error', f"The file is too large (the limit is {limit} bytes)", to=sid)
      return
    file['fh'].write(evt['content'])
  logger.debug(f"progress: {evt['id']} {file['bytesLoaded']}")
  await socketio.emit("siofu_chunk", dict(
    id=evt['id'],
  ), to=sid)

@socketio.on("siofu_done")
async def siofu_done(sid, evt):
  async with socketio.session(sid) as sess:
    fid = 'file_%d' % (evt['id'])
    file = sess[fid]
    input_fs = get_input_fs()
    try:
      file_uri = await ensure_async(organize_file_io)(input_fs, file['fh'], file['name'])
    finally:
      file['fh'].close()
    #
    if 'catalog-integration' in sess['config']['EXTRAS']:
      # if you upload a file in a request, it should get registered
      try:
        from appyter.extras.catalog_integration.uploads import FileInfo, add_file
        file_uri_parsed = URI(file_uri)
        await add_file(
          FileInfo(
            file=str(file_uri_parsed.with_fragment(None)),
            filename=file_uri_parsed.fragment,
            metadata=dict(
              size=file['size'],
            ),
          ),
          auth=file.get('meta', {}).get('auth'),
          config=sess['config'],
        )
      except:
        logger.warning(traceback.format_exc())
    #
    del sess[fid]
  #
  await socketio.emit('siofu_complete', dict(
    id=evt['id'],
    detail=dict(full_filename=file_uri)
  ), to=sid)

@on_disconnect
async def siofu_cleanup(sid):
  ''' Close temporary files of incomplete uploads when the client goes away
  '''
  async with socketio.session(sid) as sess:
    for fid in [k for k in sess if k.startswith('file_')]:
      try: sess.pop(fid)['fh'].close()
      except Exception: logger.warning(traceback.format_exc())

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
