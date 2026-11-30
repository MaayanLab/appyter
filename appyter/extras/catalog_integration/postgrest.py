import os
from appyter.ext.urllib import join_url, parent_url

def postgrest_url(config, path):
  ''' The catalog's postgrest api, served under the catalog at /postgrest by default.
  APPYTER_POSTGREST_URL can point elsewhere (e.g. postgrest's internal url in kubernetes).
  '''
  base = os.environ.get('APPYTER_POSTGREST_URL') or join_url(parent_url(config['PUBLIC_URL']), 'postgrest')
  return join_url(base, path)
