''' Endpoints for exporting results
'''
import io
import shutil
import tempfile
import zipfile
from flask import request, current_app, send_file, abort

from appyter.ext.fsspec.core import url_to_chroot_fs
from appyter.render.flask_app.constants import get_base_files, get_html_exporer
from appyter.render.flask_app.core import core
from appyter.render.flask_app.prepare import prepare_storage, prepare_request
from appyter.ext.urllib import URI
from appyter.ext.flask import route_join_with_or_without_slash
from appyter.parse.nb import nb_from_ipynb_io

@route_join_with_or_without_slash(core, 'export', '<path:path>', methods=['GET'])
def export(path):
  from appyter.ext.uuid import sanitize_sha1sum
  if path.endswith('/') and sanitize_sha1sum(path[:-1]) is not None:
    data = dict(_id=path, _config=current_app.config)
    data.update(prepare_request(data))
    format = request.args.get('format', 'html')
    storage = URI(prepare_storage(data))
    with url_to_chroot_fs(str(storage.join('output', path))) as data_fs:
      nbpath = data['_config']['IPYNB']
      if data_fs.exists(nbpath):
        with data_fs.open(nbpath, 'rb') as fr:
          nb = nb_from_ipynb_io(fr)
        if format == 'html':
          exporter = get_html_exporer()
          body, _rcs = exporter.from_notebook_node(nb)
          return send_file(io.BytesIO(body.encode()), mimetype='text/html', as_attachment=True, download_name='output.html')
        elif format == 'zip':
          metadata = nb.get('metadata', {}).get('appyter', {})
          files = metadata.get('nbexecute', {}).get('files', metadata.get('nbconstruct', {}).get('files', {}))
          # an anonymous temporary file on disk, removed when send_file closes it after the response
          tmp = tempfile.TemporaryFile()
          try:
            with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED, False) as zf:
              for f, b in get_base_files().items():
                zf.writestr(f, b)
              for f in (nbpath, *files):
                if data_fs.exists(f):
                  with data_fs.open(f, 'rb') as fr:
                    with zf.open(f, 'w') as zfw:
                      shutil.copyfileobj(fr, zfw)
            tmp.seek(0)
          except:
            tmp.close()
            raise
          return send_file(tmp, mimetype='application/zip', as_attachment=True, download_name='output.zip')
  abort(404)
