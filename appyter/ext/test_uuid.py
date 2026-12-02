from appyter.ext.uuid import sanitize_sha1sum

def test_sanitize_sha1sum():
  assert sanitize_sha1sum('a'*40) == 'a'*40
  assert sanitize_sha1sum('a'*40 + '\n') is None
  assert sanitize_sha1sum('A'*40) is None
  assert sanitize_sha1sum('a'*39) is None
  assert sanitize_sha1sum(None) is None
  assert sanitize_sha1sum(['a'*40]) is None
