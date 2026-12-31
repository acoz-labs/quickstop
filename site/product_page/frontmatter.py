"""Reads the three frontmatter fields the page needs, without a YAML library.

It takes plain, quoted and block text, and refuses anything it would have to guess at.
"""
import json
import re

from . import Problem

FIELDS = ('name', 'description', 'disable-model-invocation')
BLOCK = re.compile(r'\A---\r?\n(.*?)\r?\n---[ \t]*\r?(?:\n|\Z)', re.DOTALL)
KEY = re.compile(r'([\w-]+):(?:[ \t]+(.*))?')
# What YAML may read as something other than text: an indicator, or a number, true or null.
NOT_PLAIN = re.compile(r'''[\[\]{},#&*!|>'"%@`]|[-?:](\s|$)''')
NOT_TEXT = re.compile(r'~|null|true|false|yes|no|on|off|[-+]?[\d_]*\.?\d*(e[-+]?\d+)?|0[xo][\da-f]+', re.IGNORECASE)


def read(text, path):
    """Return (name, description, disable-model-invocation) of one plugin part."""
    match = BLOCK.match(text)
    if not match:
        raise Problem(f'{path} has no frontmatter')

    def refuse(key, why):
        raise Problem(f'{path}: cannot read {key}: {why}; write it as quoted text on one line')

    found = {}
    lines = match.group(1).splitlines()
    while lines:
        line = lines.pop(0)
        if not line.strip() or line.startswith('#'):
            continue
        field = KEY.fullmatch(line)
        if not field:
            raise Problem(f'{path} has invalid frontmatter: {line.strip()[:60]!r}')
        key, value = field.group(1), (field.group(2) or '').strip()
        # Everything up to the next line at the margin belongs to this key.
        more = []
        while lines and (not lines[0].strip() or lines[0][0] in ' \t' or lines[0].startswith('- ')):
            more.append(lines.pop(0))
        if key in found:
            raise Problem(f'{path} has {key} twice')
        found[key] = None
        if key not in FIELDS:
            continue
        if re.fullmatch(r'[|>][-+]?', value):
            found[key] = block(value[0], more) or refuse(key, 'the block is empty or unevenly indented')
        elif any(item.strip() for item in more):
            refuse(key, 'it runs over several lines')
        elif re.fullmatch(r'"(?:[^"\\]|\\.)*"', value):
            try:
                found[key] = json.loads(value)
            except ValueError:
                refuse(key, 'an escape in it is not supported')
        elif re.fullmatch(r"'(?:[^']|'')*'", value):
            found[key] = value[1:-1].replace("''", "'")
        elif key == 'disable-model-invocation' and value in ('true', 'false'):
            found[key] = value == 'true'
        elif not value:
            continue
        elif NOT_PLAIN.match(value) or NOT_TEXT.fullmatch(value):
            refuse(key, 'it is not plain text')
        elif ': ' in value or value.endswith(':') or ' #' in value:
            refuse(key, '": " and " #" need quotes')
        else:
            found[key] = value
    for key in ('name', 'description'):
        if not (found.get(key) or '').strip():
            raise Problem(f'{path} has no {key}')
    typed = found.get('disable-model-invocation')
    if typed is not None and not isinstance(typed, bool):
        refuse('disable-model-invocation', 'it is neither true nor false')
    return found['name'], found['description'], bool(typed)


def block(style, lines):
    """A | or > block, or None if its lines aren't evenly indented."""
    indent = re.match(r' *', next((line for line in lines if line.strip()), '')).group()
    texts = []
    for line in lines:
        if line.strip() and (not indent or not line.startswith(indent) or line[len(indent)] in ' \t'):
            return None
        texts.append(line[len(indent):].rstrip())
    text = '\n'.join(texts).strip('\n')
    if style == '>':
        text = re.sub(r'\n+', lambda run: ' ' if len(run.group()) == 1 else '\n' * (len(run.group()) - 1), text)
    return text
