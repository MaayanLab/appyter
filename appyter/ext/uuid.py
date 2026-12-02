
def sanitize_sha1sum(val):
  import re
  if not isinstance(val, str): return None
  m = re.fullmatch(r'[0-9a-f]{40}', val)
  return val if m else None

def generate_uuid():
  import uuid
  return str(uuid.uuid4())

def sanitize_uuid(val):
  import uuid
  try:
    return str(uuid.UUID(val))
  except ValueError:
    return None
