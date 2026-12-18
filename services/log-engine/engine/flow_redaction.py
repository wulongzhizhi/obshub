"""Optional ingress redaction for credential-shaped fields and common log/header forms."""

import json
import re

SCHEMA = """CREATE TABLE IF NOT EXISTS rdlog_redacted_stores(
 store_id INTEGER PRIMARY KEY REFERENCES rdlog_stores(id)
);"""
MARK = '[REDACTED]'
# Exact names (case-insensitive, underscores and hyphens interchangeable); no user-supplied expressions.
NAMES = (
    'password',
    'passwd',
    'secret',
    'client_secret',
    'token',
    'access_token',
    'refresh_token',
    'api_key',
    'apikey',
    'authorization',
    'proxy_authorization',
)
SECRET = frozenset(NAMES)
NAMES_PATTERN = '|'.join(re.escape(k).replace('_', '[-_]') for k in sorted(NAMES, key=len, reverse=True))
ASSIGNMENT = re.compile(
    r'''(?ix)(?<![\w-])(?P<label>['"]?(?:'''
    + NAMES_PATTERN
    + r''')['"]?[ \t]*[:=][ \t]*)
    (?P<value>\[REDACTED\]|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|(?:Bearer|Basic)[ \t]+[^\s&;,\]\}]+|[^\s&;,\]\}]+)'''
)
AUTH_VALUE = re.compile(r'(?i)\b(Bearer|Basic)[ \t]+[A-Za-z0-9._~+/=-]+')


def text(value):
    def replace(m):
        token = m['value']
        quote = token[0] if token[0] in ('"', "'") else ''
        return m['label'] + quote + MARK + quote

    return AUTH_VALUE.sub(lambda m: m[1] + ' ' + MARK, ASSIGNMENT.sub(replace, value))


def redact(value):
    if isinstance(value, dict):
        return {k: MARK if k.lower().replace('-', '_') in SECRET else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return text(value)
    return value


def normalized(record):
    ts, level, message, trace, fields, _ = record
    body = text(message)
    if message.lstrip().startswith(('{', '[')):
        try:
            structured = json.loads(message)
        except ValueError:
            pass
        else:
            safe = redact(structured)
            if safe != structured:
                body = json.dumps(safe, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

    attrs = json.dumps(redact(json.loads(fields)), ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return ts, level, body, trace, attrs, len(body.encode()) + len(attrs.encode())


def enable(db, sid):
    import logdata

    with db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM rdlog_stores WHERE id=?', (sid,)).fetchone():
            raise ValueError('unknown store')
        if db.execute('SELECT 1 FROM rdlog_redacted_stores WHERE store_id=?', (sid,)).fetchone():
            return False
        if (
            logdata.kafka_store(db, sid)
            or db.execute('SELECT 1 FROM rdlog_usage WHERE store_id=? LIMIT 1', (sid,)).fetchone()
            or db.execute('SELECT 1 FROM rdlog_events WHERE store_id=? LIMIT 1', (sid,)).fetchone()
        ):
            raise ValueError('this profile requires a new, unused store')
        db.execute('INSERT INTO rdlog_redacted_stores VALUES(?)', (sid,))
        return True
