"""Curated Grok source formats. Only packaged catalogue keys are executable."""
import functools
import json
import re
from pathlib import Path

_BASE = Path(__file__).resolve().parent
ROOT = (_BASE / "formats" / "elastic") if (_BASE / "formats" / "elastic").is_dir() else (_BASE.parent / "formats" / "elastic")
REFERENCE = re.compile(r"%\{([A-Za-z0-9_]+)(?::([A-Za-z0-9_-]+)(?::([A-Za-z0-9_]+))?)?\}")
KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")


@functools.lru_cache(maxsize=1)
def registry():
    return json.loads((ROOT / "catalog.json").read_text())


@functools.lru_cache(maxsize=1)
def definitions():
    return json.loads((ROOT / "definitions.json").read_text())


@functools.lru_cache(maxsize=128)
def compile_preset(name):
    import regex
    if name not in registry():
        raise ValueError("指定的内置格式不存在")
    fields = {}
    def expand(pattern, nesting=0):
        if nesting > 20:
            raise ValueError("内置格式嵌套过深")
        def reference(match):
            key, field, typ = match.groups()
            part = expand(definitions()[key], nesting + 1)
            if not field:
                return "(?:" + part + ")"
            group = "rdcapture" + str(len(fields))
            fields[group] = (field,typ)
            return "(?P<" + group + ">" + part + ")"
        return REFERENCE.sub(reference, pattern)
    pat = expand(registry()[name]["expression"])
    return regex.compile(pat), fields


def parse(name, line):
    if len(line) > 8192:
        raise ValueError("内置格式单行最多 8192 字符")
    try:
        compiled, keys = compile_preset(name)
        match = compiled.fullmatch(line, timeout=0.025)
    except TimeoutError:
        raise ValueError("内置格式解析超时")
    if not match:
        raise ValueError("日志行与所选内置格式不匹配")
    result = {}
    for group, value in match.groupdict().items():
        if value is None:
            continue
        key, typ = keys.get(group, (group, None))
        key = key.replace("-", "_")
        if not KEY.fullmatch(key):
            continue
        if typ == "int": value = int(value)
        if typ == "float": value = float(value)
        result[key] = value
    return {"message":line,"fields":result}
