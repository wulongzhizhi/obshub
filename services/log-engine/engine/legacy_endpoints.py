"""Resolve v0.002 middleware from the private operator profile, or use the local defaults."""
import base64
import functools
import http.client
import ipaddress
import json
import os
import re
import ssl
import stat
import time
from urllib.parse import urlsplit


def valid_host(host):
    if not isinstance(host, str) or not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return len(host) <= 253 and all(re.fullmatch(r'[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?', part)
                                        for part in host.rstrip('.').split('.'))


@functools.lru_cache(maxsize=4)
def _private(path, identity):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding='utf8') as stream:
        meta = os.fstat(stream.fileno())
        if (not stat.S_ISREG(meta.st_mode) or stat.S_IMODE(meta.st_mode) != 0o600 or
                meta.st_uid != os.geteuid() or meta.st_size > 65536 or
                (meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_ctime_ns) != identity):
            raise ValueError('角色配置须为当前服务账户持有的 0600 常规文件')
        cfg = json.load(stream)
    if not isinstance(cfg, dict):
        raise ValueError('角色配置必须为对象')
    return cfg


def private_profile(variable='RD_ROLES_CONFIG'):
    path = os.environ.get(variable)
    if path is None:
        return {}
    info = os.stat(path, follow_symlinks=False)
    return _private(path, (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))


def legacy_profile():
    if 'RD_LEGACY_CONFIG' in os.environ:
        cfg = private_profile('RD_LEGACY_CONFIG')
        if cfg.get('profile_type') != 'lca-legacy-v1':
            raise ValueError('RD_LEGACY_CONFIG 需要旧中间件运行配置')
        return cfg
    cfg = private_profile()
    return cfg if cfg.get('profile_type') == 'lca-legacy-v1' else {}


def kafka_options(default_brokers):
    cfg = legacy_profile()
    if not cfg:
        return {'bootstrap_servers': default_brokers}
    kafka = cfg['kafka']
    brokers = kafka['brokers']
    if not isinstance(brokers, list) or not brokers:
        raise ValueError('旧 Kafka broker 列表不能为空')
    for address in brokers:
        uri = urlsplit('//' + address)
        if (not valid_host(uri.hostname) or not uri.port or uri.username is not None or
                uri.password is not None or uri.path or uri.query or uri.fragment):
            raise ValueError('Kafka 地址要求 host:port')
    return {'bootstrap_servers': brokers}


def local_es_ports():
    configured = os.environ.get('RD_ES_PORTS')
    values = configured.split(',') if configured is not None else [os.environ.get('RD_ES_PORT', '18684')]
    ports = tuple(dict.fromkeys(int(value) for value in values))
    if any(not 1 <= port <= 65535 for port in ports):
        raise ValueError('ES 回环端口须为 1 至 65535')
    return ports


def es_profile_settings(es):
    if 'addresses' in es and 'url' in es:
        raise ValueError('ES 配置须使用一种端点格式')
    addresses = es.get('addresses', [es.get('url')])
    if not isinstance(addresses, list) or not addresses or not all(isinstance(url, str) for url in addresses):
        raise ValueError('ES 端点列表不能为空')
    nodes = []
    scheme = None
    for url in addresses:
        addr = urlsplit(url)
        if (addr.scheme not in ('https', 'http') or not valid_host(addr.hostname) or addr.port == 0 or
                addr.username is not None or addr.password is not None or addr.path not in ('', '/') or
                addr.query or addr.fragment):
            raise ValueError('ES 端点格式无效')
        if scheme is not None and scheme != addr.scheme:
            raise ValueError('同一 ES 集群的端点须使用相同协议')
        scheme = addr.scheme
        nodes.append((addr.hostname, addr.port or (443 if scheme == 'https' else 80)))

    headers = {}
    username, password = es.get('username'), es.get('password')
    if username or password:
        if (not isinstance(username, str) or not username or ':' in username or
                not isinstance(password, str) or not password):
            raise ValueError('ES 基本认证需要完整的账号和密码')
        secret = (username + ':' + password).encode()
        headers['Authorization'] = 'Basic ' + base64.b64encode(secret).decode('ascii')
    if es.get('ca_file') and scheme != 'https':
        raise ValueError('已设置 CA 时 ES 端点必须使用 HTTPS')
    context = ssl.create_default_context(cafile=es.get('ca_file')) if scheme == 'https' else None
    return tuple(dict.fromkeys(nodes)), headers, context


def es_connection(default_host, default_ports, timeout):
    cfg = legacy_profile()
    if cfg:
        nodes, headers, context = es_profile_settings(cfg['elasticsearch'])
    else:
        nodes = tuple((default_host, port) for port in default_ports)
        headers, context = {}, None
    deadline = time.monotonic() + timeout
    error = None
    for index, (host, port) in enumerate(nodes):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        # Leave part of the existing connect timeout for each subsequent candidate.
        budget = remaining / (len(nodes) - index)
        conn = (http.client.HTTPSConnection(host, port, timeout=budget, context=context) if context is not None
                else http.client.HTTPConnection(host, port, timeout=budget))
        try:
            conn.connect()
            conn.sock.settimeout(timeout)
        except ssl.SSLError:
            conn.close()
            raise
        except OSError as exc:
            conn.close()
            error = exc
        else:
            return conn, headers
    if error is not None:
        raise error
    raise TimeoutError('Elasticsearch connection timed out')
