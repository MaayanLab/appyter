def url_for(directory, public=False, **kwargs):
  from appyter.context import get_env
  from appyter.ext.urllib import join_url
  config = get_env()
  url = None
  if config['DEBUG']:
    # appyter debugging static serve mode in flask
    try:
      from flask import url_for as _url_for
      if directory == 'static':
        modified_directory = '__main__.static'
        # the static route is `/static/<path:filename>`, but `path=` is accepted as an alias (as it is outside of debug mode)
        flask_kwargs = dict(kwargs)
        if 'filename' not in flask_kwargs and 'path' in flask_kwargs:
          flask_kwargs['filename'] = flask_kwargs.pop('path')
      else:
        modified_directory = directory
        flask_kwargs = kwargs
      url = _url_for(modified_directory, **flask_kwargs).rstrip('/')
    except RuntimeError:
      pass
  #
  if url is None:
    # url_for outside of flask
    filename = kwargs.get('filename', kwargs.get('path'))
    assert filename is not None
    url = join_url(directory, filename)
  #
  if config['MODE'] == 'default' and public:
    # url_for public modifier -- return the public facing url
    try:
      from flask import request
      url = join_url(request.url_root, url)
    except RuntimeError:
      raise
    except:
      url = join_url(config['PREFIX'], url)
  elif not config['DEBUG']:
    url = join_url(config['PREFIX'], url)

  #
  if config['MODE'] == 'magic':
    # jupyter notebook magic mode
    if url.startswith('/'):
      url = url[1:]
  #
  return url
