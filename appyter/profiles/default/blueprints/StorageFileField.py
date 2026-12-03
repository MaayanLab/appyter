'''
WARNING: This blueprint may open an XSS vulnerability, and is thus opt-in through the storage-file-field extra, use with caution.
'''
import logging
logger = logging.getLogger(__name__)

def StorageFileField(flask_app, url_prefix=None):
  if 'storage-file-field' in flask_app.config['EXTRAS']:
    logger.info("Enabling storage file field...")

    from flask import Blueprint, abort, jsonify, request
    import traceback
    from appyter.ext.fsspec.core import url_to_chroot_fs
    from appyter.ext.flask import route_join_with_or_without_slash

    blueprint = Blueprint('StorageFileField', __name__)

    def storage_fs(path):
      ''' Only the storages of the appyter's file fields can be browsed (chrooted to them), with
      their own options, otherwise anyone could list any url or local directory from the server
      '''
      import re
      from appyter.render.flask_app.constants import get_deep_fields
      # proxies may merge the slashes of `ls/s3://...` in the path: restore them
      path = re.sub(r'^([a-zA-Z][a-zA-Z0-9+.-]*):/(?!/)', r'\1://', path)
      for field in get_deep_fields():
        storage = field.args.get('storage')
        if isinstance(storage, str) and storage and path.startswith(storage):
          from appyter.ext.urllib import URI
          subpath = [p for p in path[len(storage):].split('/') if p]
          # (joining clamps `..`)
          return url_to_chroot_fs(str(URI(storage).join(*subpath)) if subpath else storage), '/'
      abort(404)

    @route_join_with_or_without_slash(blueprint, '', methods=['GET'])
    def index():
      abort(404)

    @route_join_with_or_without_slash(blueprint, 'ls', methods=['GET'])
    @route_join_with_or_without_slash(blueprint, 'ls', '<path:path>', methods=['GET'])
    def ls(path=''):
      fs, fs_path = storage_fs(path)
      try:
        return jsonify(fs.ls(fs_path))
      except KeyboardInterrupt:
        raise
      except Exception:
        logger.error(traceback.format_exc())
        abort(500)

    @route_join_with_or_without_slash(blueprint, 'info', methods=['GET'])
    @route_join_with_or_without_slash(blueprint, 'info', '<path:path>', methods=['GET'])
    def info(path=''):
      fs, fs_path = storage_fs(path)
      try:
        return jsonify(fs.info(fs_path))
      except KeyboardInterrupt:
        raise
      except Exception:
        logger.error(traceback.format_exc())
        abort(500)

    # @route_join_with_or_without_slash(blueprint, 'cat', methods=['GET'])
    # @route_join_with_or_without_slash(blueprint, 'cat', '<path:path>', methods=['GET'])
    # def cat(path=''):
    #   try:
    #     fs, fs_path = url_to_fs_ex(path + '#?' + request.query_string.decode())
    #     return fs.cat(fs_path)
    #   except KeyboardInterrupt:
    #     raise
    #   except Exception:
    #     logger.error(traceback.format_exc())
    #     abort(500)

    # @route_join_with_or_without_slash(blueprint, 'read_block', methods=['GET'])
    # @route_join_with_or_without_slash(blueprint, 'read_block', '<path:path>', methods=['GET'])
    # def read_block(path=''):
    #   try:
    #     m = re.match(r'^(bytes )?(\d+)-(\d+)$', request.headers['Range'])
    #     _, start, end = m.groups()
    #     fs, fs_path = url_to_fs_ex(path + '#?' + request.query_string.decode())
    #     return fs.read_block(fs_path, start, end - start)
    #   except KeyboardInterrupt:
    #     raise
    #   except Exception:
    #     logger.error(traceback.format_exc())
    #     abort(500)

    flask_app.register_blueprint(blueprint, url_prefix=url_prefix)
