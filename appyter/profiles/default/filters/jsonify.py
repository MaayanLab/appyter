import json

def jsonify(v):
  ''' JSON which is also safe to embed in html (e.g. a `<script>`, which a `</script>` in a value
  would otherwise end), `<`, `>` & `&` only occur in strings where their escapes are equivalent
  '''
  return json.dumps(v).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
