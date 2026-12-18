"""Optional shared console sessions, permission revocation and scheduler leadership.

RD_ROLES_CONFIG enables the dedicated local Redis role. The relational store
remains authoritative for the account, expiry and permissions on every request.
"""
import contextlib
import functools
import os
import re
import secrets
import stat
import threading


class Unavailable(RuntimeError):
    """The required shared state could not be checked."""


def enabled():
    return "RD_ROLES_CONFIG" in os.environ


def _private(info):
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid()):
        raise Unavailable("Redis 配置必须是当前服务用户拥有的 0600 常规文件")


@functools.lru_cache(maxsize=2)
def _load(path, identity):
    try:
        import redis

        from legacy_endpoints import private_profile, valid_host
        profile = private_profile()
        config = profile["redis"]
        legacy = profile.get("profile_type") == "lca-legacy-v1"
        database = config.get("db", 0)
        user, password = config.get("username"), config.get("password")
        if (not valid_host(config["host"]) or type(config["port"]) is not int
                or not 0 < config["port"] < 65536 or type(database) is not int or database < 0
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", config["prefix"])
                or not isinstance(password, str) or (user is not None and not isinstance(user, str))):
            raise ValueError("invalid Redis settings")
        if not legacy and (config["host"] != "127.0.0.1" or database != 0 or not password
                           or not isinstance(user,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",user)):
            raise ValueError("invalid isolated Redis profile")
        client = redis.Redis(host=config["host"], port=config["port"], db=database,
                             username=user or None, password=password or None, decode_responses=True,
                             socket_connect_timeout=1, socket_timeout=1.25, max_connections=64,
                             lib_name=None, lib_version=None)
        return client, config["prefix"], redis.RedisError
    except (ImportError, OSError, TypeError, KeyError, ValueError) as exc:
        raise Unavailable("无法加载 Redis 运行配置") from exc


def _state():
    if not enabled():
        return None
    path = os.environ["RD_ROLES_CONFIG"]
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        raise Unavailable("无法读取 Redis 运行配置") from exc
    _private(info)
    return _load(path, (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))


def _call(state, method, *args, **kwargs):
    client, _, error = state
    try:
        return getattr(client, method)(*args, **kwargs)
    except (error, OSError) as exc:
        raise Unavailable("共享会话与调度状态暂时不可用") from exc


def ready():
    state = _state()
    return bool(_call(state, "ping")) if state else True


def _uid(uid):
    if type(uid) is not int or uid <= 0:
        raise ValueError("invalid user id")
    return str(uid)


def _session_key(prefix, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("expected session token SHA-256 hex digest")
    return f"{prefix}:session:{digest}"


# A random generation (rather than a numeric default) also invalidates
# surviving session keys if Redis loses just one user's generation key.
_ISSUE = """
local generation = redis.call('GET', KEYS[2])
if not generation then
    generation = ARGV[3]
    redis.call('SET', KEYS[2], generation)
end
redis.call('SET', KEYS[1], ARGV[1] .. ':' .. generation, 'EX', ARGV[2])
return 1
"""
_VALID = """
local generation = redis.call('GET', KEYS[2])
if not generation then return 0 end
return redis.call('GET', KEYS[1]) == ARGV[1] .. ':' .. generation and 1 or 0
"""


def issue_session(digest, uid, ttl_seconds):
    state = _state()
    if state:
        user = _uid(uid)
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 31 * 86400:
            raise ValueError("invalid session lifetime")
        prefix = state[1]
        _call(state, "eval", _ISSUE, 2, _session_key(prefix, digest),
              f"{prefix}:user-version:{user}", user, ttl_seconds, secrets.token_hex(16))


def valid_session(digest, uid):
    state = _state()
    if not state:
        return True
    user = _uid(uid)
    prefix = state[1]
    return bool(_call(state, "eval", _VALID, 2, _session_key(prefix, digest),
                      f"{prefix}:user-version:{user}", user))


def drop_session(digest):
    state = _state()
    if state:
        _call(state, "delete", _session_key(state[1], digest))


def revoke_user(uid):
    state = _state()
    if state:
        _call(state, "set", f"{state[1]}:user-version:{_uid(uid)}", secrets.token_hex(16))


# A running process keeps a stable identity across completed ticks. During a
# tick the background renewer protects slow modules. After each tick the lease
# remains to prevent another scheduler running the same interval back-to-back.
_ACQUIRE = """
local owner = redis.call('GET', KEYS[1])
if owner == ARGV[1] then return redis.call('EXPIRE', KEYS[1], ARGV[2]) end
if owner then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return 1
"""
_RENEW = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('EXPIRE', KEYS[1], ARGV[2])
"""
_RELEASE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('DEL', KEYS[1])
"""
_PROCESS_NONCE = secrets.token_hex(24)
_LEASE_GUARD = threading.Lock()
_LOCAL_LEASES = set()


def _lease_key(state, name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", name):
        raise ValueError("invalid lease name")
    return f"{state[1]}:lease:{name}"


def _owner():
    return f"{os.getpid()}:{_PROCESS_NONCE}"


def release_scheduler(name):
    """Optional graceful shutdown after stopping that scheduler's worker."""
    state = _state()
    if state:
        return bool(_call(state, "eval", _RELEASE, 1, _lease_key(state, name), _owner()))
    return True


@contextlib.contextmanager
def scheduler_lease(name, ttl=90):
    """Yield a function to recheck leadership immediately before each new job.

    Redis disconnection raises Unavailable. Loss of ownership returns False.
    Already-issued external I/O uses the job queue's existing idempotency rules.
    Keep the TTL longer than the idle time between consecutive scheduler ticks.
    """
    state = _state()
    if not state:
        yield lambda: True
        return
    if type(ttl) is not int or not 2 <= ttl <= 3600:
        raise ValueError("invalid scheduler lease lifetime")
    key = _lease_key(state, name)
    with _LEASE_GUARD:
        busy = key in _LOCAL_LEASES
        if not busy:
            _LOCAL_LEASES.add(key)
    if busy:
        yield lambda: False
        return
    stop = threading.Event()
    lost = threading.Event()
    thread = None
    owner = _owner()

    def check():
        if stop.is_set() or lost.is_set():
            return False
        try:
            ok = bool(_call(state, "eval", _RENEW, 1, key, owner, ttl))
        except Unavailable:
            lost.set()
            raise
        if not ok:
            lost.set()
        return ok

    def renew():
        while not stop.wait(ttl / 3):
            try:
                if not check():
                    return
            except Unavailable:
                return

    try:
        if not _call(state, "eval", _ACQUIRE, 1, key, owner, ttl):
            yield lambda: False
            return
        thread = threading.Thread(target=renew, name="rd-redis-lease", daemon=True)
        thread.start()
        yield check
    finally:
        stop.set()
        if thread:
            thread.join()
        with _LEASE_GUARD:
            _LOCAL_LEASES.discard(key)
