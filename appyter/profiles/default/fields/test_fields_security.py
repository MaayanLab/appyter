''' Submitted values can't get around a field's constraints (they end up in executed code)
'''
import os
import json
import pytest
from appyter.context import get_env, get_jinja2_env
from appyter.fields import FieldConstraintException

@pytest.fixture(scope='module')
def env():
  example = os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'example')
  config = get_env(cwd=os.path.abspath(example), ipynb='example.ipynb', mode='construct', safe_mode=True, profile='default', public_url='https://appyter.example.com')
  return get_jinja2_env(config=config, context={})

def value(env, field, **kwargs):
  return env.globals[field](name='field', **kwargs).value

@pytest.mark.parametrize('constraint,val', [
  # alternation shouldn't only anchor its first/last branch
  (r'[a-z]+|[0-9]+', "abc'); import os #"),
  (r'[a-z]+|[0-9]+', "# 123"),
  # a trailing newline isn't ignored
  (r'[a-z]+', 'abc\n'),
])
def test_string_constraint(env, constraint, val):
  with pytest.raises(FieldConstraintException):
    value(env, 'StringField', constraint=constraint, value=val)

def test_string_constraint_valid(env):
  assert value(env, 'StringField', constraint=r'[a-z]+|[0-9]+', value='123') == '123'

def test_text_constraint_whole_value(env):
  with pytest.raises(FieldConstraintException):
    value(env, 'TextField', constraint=r'[a-z]+', value="abc\n__import__('os')")
  assert value(env, 'TextField', constraint=r'[a-z\n]+', value='abc\ndef') == 'abc\ndef'

def test_textlist_choices(env):
  with pytest.raises(FieldConstraintException):
    value(env, 'TextListField', choices=['A', 'B'], value=['A', 'ZZZ'])
  assert value(env, 'TextListField', choices=['A', 'B'], value=['A']) == ['A']

@pytest.mark.parametrize('val', ['nan', 'inf', '-inf'])
def test_float_finite(env, val):
  with pytest.raises(FieldConstraintException):
    value(env, 'FloatField', value=val)

def test_file_fragment_stays_relative(env):
  assert value(env, 'FileField', value='https://example.com/a.csv#/etc/passwd') == 'etc/passwd'
  with pytest.raises(AssertionError):
    value(env, 'FileField', value='gs://bucket/object#../../root/.ssh/id_rsa')

def test_file_fragment_options_only_from_author(env):
  field = env.globals['FileField'](name='field', value='http://169.254.169.254/x#x.json?headers.Metadata-Flavor=Google')
  assert str(field.uri) == 'http://169.254.169.254/x#x.json'
  default = 's3://bucket/x.csv#x.csv?anon=true'
  field = env.globals['FileField'](name='field', default=default, value=default)
  assert str(field.uri) == default

def test_render_value_escaped(env):
  assert str(env.globals['StringField'](name='field', value='<img src=x onerror=alert(1)>').render_value) == '&lt;img src=x onerror=alert(1)&gt;'

def test_jsonify_html_safe(env):
  value = {'a': '</script><script>alert(1)</script>&'}
  rendered = env.filters['jsonify'](value)
  assert '<' not in rendered and '>' not in rendered and json.loads(rendered) == value
