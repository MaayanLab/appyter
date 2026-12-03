def re_full(expr):
  ''' An expression which must match the whole value (e.g. for a jsonschema pattern),
  the group matters: `^a|b$` would match anything starting with `a` or ending with `b`
  '''
  return f"^(?:{expr})$"

def re_fullmatch(expr, value, flags=0):
  ''' Whether the whole value (a str) matches the expression (e.g. a field's constraint),
  unlike `re.match(re_full(expr))` a trailing newline isn't ignored
  '''
  import re
  return isinstance(value, str) and re.fullmatch(re_full(expr), value, flags) is not None

def slugify(s):
  import re
  return re.sub(r'[^a-zA-Z0-9]+', '_', s)
