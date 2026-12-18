"""MySQL runtime connection and compilation of the application's internal SQL."""
import contextlib
import functools
import itertools
import os
import queue
import re
import threading
import time
from decimal import Decimal

import pymysql
import sqlglot
from pymysql.constants import CLIENT, SERVER_STATUS
from sqlglot import exp
from sqlglot.tokens import TokenType


Error = pymysql.MySQLError
IntegrityError = pymysql.IntegrityError
OperationalError = pymysql.OperationalError
DatabaseError = pymysql.DatabaseError

DIALECT = sqlglot.Dialect.get_or_raise("sqlite")
BIND = re.compile(r":_yxl_parameter_([0-9]+)\b")
SAVEPOINT = re.compile(r"(SAVEPOINT|ROLLBACK TO|RELEASE)(?: SAVEPOINT)? ([A-Za-z_][A-Za-z0-9_]*)", re.I)
WRITE = (exp.Insert, exp.Update, exp.Delete, exp.Merge)
TEXT_TYPES = {exp.DataType.Type.TEXT, exp.DataType.Type.LONGTEXT, exp.DataType.Type.MEDIUMTEXT}
KEY_CONSTRAINTS = (exp.PrimaryKeyColumnConstraint, exp.UniqueColumnConstraint, exp.Reference)
LOCK_SQL = "SELECT id FROM rd_app_write_lock WHERE id=1 FOR UPDATE"
SHORT_VARCHAR_COLS = {
    "role": 64, "scope": 64, "actor_scope": 64, "status": 64, "state": 64, "level": 32,
    "severity": 32, "kind": 64, "mode": 64, "format": 64, "source": 64, "provider": 64,
    "day": 32, "ts": 64, "at": 64, "received_at": 64, "created_at": 64, "updated_at": 64,
    "version": 64, "executor": 64, "period": 32, "protocol": 32, "ip": 64,
    "digest": 96, "sha256": 96, "rows_sha256": 96, "token_hash": 96, "key_hash": 128,
    "username": 255, "actor": 255, "action": 255, "result": 255, "skill": 255, "base_skill": 255,
    "department": 255, "post": 255, "nickname": 255, "email": 255, "host": 255,
    "assignee": 255, "approver": 255, "model": 255, "batch_id": 255,
}

_POOLS_GUARD = threading.Lock()
_POOLS = {}


def _pool_key(config):
    return (
        config["host"],
        int(config["port"]),
        config["database"],
        config["username"],
        config["password"],
    )


def _get_pool(key):
    maxsize = max(4, min(128, int(os.environ.get("RD_MYSQL_POOL_SIZE", "24"))))
    with _POOLS_GUARD:
        pool = _POOLS.get(key)
        if pool is None or pool.maxsize != maxsize:
            pool = queue.LifoQueue(maxsize=maxsize)
            _POOLS[key] = pool
        return pool


def _open_raw(config):
    raw = pymysql.connect(
        host=config["host"], port=config["port"], database=config["database"],
        user=config["username"], password=config["password"], charset="utf8mb4",
        connect_timeout=3, read_timeout=12, write_timeout=12, autocommit=True,
        client_flag=CLIENT.FOUND_ROWS,
    )
    if isinstance(raw, pymysql.connections.Connection):
        with raw.cursor() as cursor:
            cursor.execute("SET time_zone='+00:00'")
            cursor.execute("SET SESSION sql_mode=REPLACE(@@sql_mode,'ONLY_FULL_GROUP_BY','')")
    return raw


def _checkout_raw(config):
    pool = _get_pool(_pool_key(config))
    now = time.monotonic()
    while True:
        try:
            raw, returned_at = pool.get_nowait()
        except queue.Empty:
            return _open_raw(config), pool
        if getattr(raw, "_closed", False):
            continue
        try:
            if now - returned_at > 25.0:
                raw.ping(reconnect=True)
                with raw.cursor() as cursor:
                    cursor.execute("SET time_zone='+00:00'")
                    cursor.execute("SET SESSION sql_mode=REPLACE(@@sql_mode,'ONLY_FULL_GROUP_BY','')")
            elif raw.server_status & SERVER_STATUS.SERVER_STATUS_IN_TRANS:
                raw.rollback()
            raw.autocommit(True)
            return raw, pool
        except Exception:
            with contextlib.suppress(Exception):
                raw.close()


def _checkin_raw(raw, pool, *, importing_dirty=False):
    if pool is None or not isinstance(raw, pymysql.connections.Connection) or getattr(raw, "_closed", False):
        with contextlib.suppress(Exception):
            raw.close()
        return
    try:
        if raw.server_status & SERVER_STATUS.SERVER_STATUS_IN_TRANS:
            raw.rollback()
        if importing_dirty:
            with raw.cursor() as cursor:
                cursor.execute("SET @yxl_importing=0")
        raw.autocommit(True)
        pool.put_nowait((raw, time.monotonic()))
    except Exception:
        with contextlib.suppress(Exception):
            raw.close()


def qmark_sql(source, *, numbered):
    points = [token for token in DIALECT.tokenize(source)
              if token.token_type == TokenType.PLACEHOLDER and token.text == "?"]
    for index, token in reversed(list(enumerate(points))):
        marker = f":_yxl_parameter_{index}" if numbered else "%s"
        source = source[:token.start] + marker + source[token.end + 1:]
    return source, len(points)


def native_parameters(sql):
    converted, count = qmark_sql(sql.replace("%", "%%"), numbered=False)
    return (converted if count else sql), count


def function(name, *args):
    return exp.Anonymous(this=name, expressions=list(args))


def comparison_filter(node):
    condition = node.expression.this.copy()
    value = node.this
    if isinstance(value, exp.Count) and isinstance(value.this, exp.Star):
        return function("COUNT", exp.If(this=condition, true=exp.Literal.number(1)))
    if not isinstance(value, exp.AggFunc) or value.this is None:
        raise ValueError("unsupported aggregate filter")
    filtered = value.copy()
    filtered.set("this", exp.If(this=condition, true=value.this.copy()))
    return filtered


def to_mysql(node):
    if isinstance(node, exp.Column) and node.table.lower() == "excluded":
        return function("VALUES", exp.column(node.name))
    if isinstance(node, exp.Filter):
        return comparison_filter(node)
    if isinstance(node, exp.Glob):
        if not isinstance(node.expression, exp.Literal) or node.expression.this != "[0-9][0-9][0-9]":
            raise ValueError("unsupported internal glob expression")
        return exp.RegexpLike(this=node.this.copy(), expression=exp.Literal.string("^[0-9]{3}$"))
    if isinstance(node, exp.Typeof):
        field = node.this.copy()
        if not isinstance(field, exp.JSONExtract):
            field = function("JSON_EXTRACT", function("JSON_ARRAY", field), exp.Literal.string("$[0]"))
        value = function("JSON_TYPE", field)
        return exp.Case(this=value, ifs=[
            exp.If(this=exp.Literal.string("DOUBLE"), true=exp.Literal.string("real")),
            exp.If(this=exp.Literal.string("INTEGER"), true=exp.Literal.string("integer")),
            exp.If(this=exp.Literal.string("STRING"), true=exp.Literal.string("text")),
        ])
    parent = node.parent
    json_parent = isinstance(parent, (exp.Typeof, exp.JSONType)) or (
        isinstance(parent, exp.Anonymous) and parent.name.upper() in ("JSON_LENGTH", "JSON_TYPE", "JSON_UNQUOTE")
    )
    if isinstance(node, exp.JSONExtract) and not json_parent:
        return exp.Case(ifs=[exp.If(
            this=exp.EQ(this=function("JSON_TYPE", node.copy()), expression=exp.Literal.string("NULL")),
            true=exp.Null(),
        )], default=function("JSON_UNQUOTE", node.copy()))
    if isinstance(node, exp.Anonymous):
        name = node.name.lower()
        args = [arg.copy().transform(to_mysql) for arg in node.expressions]
        names = {"unixepoch": "UNIX_TIMESTAMP", "json_group_array": "JSON_ARRAYAGG"}
        if name in names:
            return function(names[name], *args)
        if name == "datetime" and len(args) == 2 and args[1].this == "unixepoch":
            return function("DATE_FORMAT", function("FROM_UNIXTIME", args[0]),
                            exp.Literal.string("%Y-%m-%d %H:%i:%s"))
        if name == "rdlog_derive":
            value, kind = args
            text = exp.Cast(this=value.copy(), to=exp.DataType.build("CHAR", dialect="mysql"))
            status = exp.If(
                this=function("REGEXP_LIKE", text.copy(), exp.Literal.string("^[1-5][0-9]{2}$")),
                true=function("CONCAT", function("LEFT", text.copy(), exp.Literal.number(1)), exp.Literal.string("xx")),
            )
            path = function("SUBSTRING_INDEX", function("SUBSTRING_INDEX", text, exp.Literal.string("?"),
                            exp.Literal.number(1)), exp.Literal.string("#"), exp.Literal.number(1))
            normalized = function("REGEXP_REPLACE", path, exp.Literal.string("(^|/)[0-9]+(?=/|$)"),
                                  exp.Literal.string("$1:id"))
            return exp.Case(this=kind, ifs=[exp.If(this=exp.Literal.string(label), true=expr)
                            for label, expr in (("copy", value), ("status_class", status), ("path_normalize", normalized))])
    if isinstance(node, exp.Table):
        if node.args.get("indexed"):
            node.set("indexed", None)
        if isinstance(node.this, exp.Anonymous) and node.this.name.lower() == "json_each":
            args = node.this.expressions
            body = args[0].sql(dialect="mysql", identify=True)
            path = args[1].this if len(args) > 1 and isinstance(args[1], exp.Literal) else "$"
            if not re.fullmatch(r"\$(?:\.[A-Za-z_][A-Za-z_0-9]*)*", path):
                raise ValueError("unsupported internal JSON array path")
            alias = node.alias or "yxl_json_items"
            return sqlglot.parse_one(
                f"SELECT * FROM JSON_TABLE({body}, '{path}[*]' COLUMNS (`value` JSON PATH '$')) AS `{alias}`",
                read="mysql",
            ).args["from_"].this
    return node


@functools.lru_cache(maxsize=2048)
def compile_sql(source):
    normalized, count = qmark_sql(source, numbered=True)
    tree = sqlglot.parse_one(normalized, read="sqlite", error_level=sqlglot.ErrorLevel.RAISE)
    if isinstance(tree, exp.Command):
        raise ValueError("unsupported internal database statement")
    if isinstance(tree, exp.Insert):
        alternative = tree.args.get("alternative")
        conflict = tree.args.get("conflict")
        tree.set("alternative", None)
        if alternative == "IGNORE" or conflict and conflict.args["action"].this == "DO NOTHING":
            tree.set("ignore", True)
            tree.set("conflict", None)
        elif conflict:
            conflict.set("action", exp.Var(this="UPDATE"))
            conflict.set("duplicate", True)
            conflict.set("conflict_keys", None)
            condition = conflict.args.get("where")
            if condition:
                for assignment in conflict.expressions:
                    assignment.set("expression", exp.If(
                        this=condition.this.copy(), true=assignment.expression.copy(), false=assignment.this.copy(),
                    ))
                conflict.set("where", None)
    else:
        alternative = None
    tree = tree.transform(to_mysql, copy=False)
    statement = tree.sql(dialect="mysql", identify=True, unsupported_level=sqlglot.ErrorLevel.RAISE)
    if alternative == "REPLACE":
        statement = "REPLACE" + statement[len("INSERT"):]
    order = tuple(int(index) for index in BIND.findall(statement))
    if set(order) != set(range(count)):
        raise ValueError("internal SQL parameter translation lost a value")
    return BIND.sub("%s", statement.replace("%", "%%")) if count else statement, order, isinstance(tree, WRITE)


def value_type(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


class Row:
    def __init__(self, names, values):
        self.names = names
        self.values = tuple(map(value_type, values))

    def keys(self):
        return self.names

    def __iter__(self):
        return iter(self.values)

    def __len__(self):
        return len(self.values)

    def __getitem__(self, key):
        if isinstance(key, str):
            key = self.names.index(key)
        return self.values[key]


class Result:
    def __init__(self, cursor=None):
        self.lastrowid = cursor.lastrowid if cursor else None
        self.rowcount = cursor.rowcount if cursor else 0
        self.description = cursor.description if cursor else None
        self.names = tuple(column[0] for column in (self.description or ()))
        self.rows = iter(cursor.fetchall()) if self.names else iter(())

    def __iter__(self):
        return (Row(self.names, values) for values in self.rows)

    def fetchone(self):
        return next(iter(self), None)

    def fetchall(self):
        return list(self)


class Connection:
    dialect = "mysql"

    def __init__(self, connection, *, pool=None):
        self.raw = connection
        self._pool = pool
        self._closed = False
        self._importing_dirty = False
        if pool is None:
            with self.raw.cursor() as cursor:
                cursor.execute("SET time_zone='+00:00'")
                cursor.execute("SET SESSION sql_mode=REPLACE(@@sql_mode,'ONLY_FULL_GROUP_BY','')")

    @property
    def in_transaction(self):
        return bool(self.raw.server_status & SERVER_STATUS.SERVER_STATUS_IN_TRANS)

    def execute_native(self, sql, params=()):
        statement, count = native_parameters(sql)
        if len(params) != count:
            raise ValueError("invalid MySQL parameter count")
        with self.raw.cursor() as cursor:
            cursor.execute(statement, tuple(params) if count else None)
            return Result(cursor)

    def __enter__(self):
        return self

    def __exit__(self, exception, *_):
        if exception is None:
            self.commit()
        else:
            self.rollback()
        return False

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        if self._closed:
            return
        self._closed = True
        _checkin_raw(self.raw, self._pool, importing_dirty=self._importing_dirty)

    def begin(self, *, catalog_lock=False):
        if not self.in_transaction:
            self.raw.begin()
        if catalog_lock:
            self.execute_native(LOCK_SQL)

    def acquire_catalog_lock(self):
        """Serialize rare store ID allocation and store removal without blocking hot-path row writes."""
        self.begin(catalog_lock=True)

    def execute(self, source, params=()):
        control = source.strip().upper()
        if control in ("BEGIN", "BEGIN IMMEDIATE"):
            self.begin()
            return self.execute_native("SELECT 1 WHERE FALSE")
        if control.startswith(("SAVEPOINT ", "ROLLBACK TO ", "RELEASE ")):
            match = SAVEPOINT.fullmatch(source.strip())
            if not match:
                raise ValueError("invalid internal savepoint")
            command, name = match.groups()
            command = command.upper()
            if command != "SAVEPOINT":
                command += " SAVEPOINT"
            if not self.in_transaction:
                self.begin()
            return self.execute_native(f"{command} `{name}`")
        sql, order, writes = compile_sql(source)
        if writes and not self.in_transaction:
            self.begin()
        with self.raw.cursor() as cursor:
            cursor.execute(sql, tuple(params[index] for index in order) if order else None)
            return Result(cursor)

    def executemany(self, source, params):
        sql, order, writes = compile_sql(source)
        values = (tuple(row[index] for index in order) for row in params)
        first = next(values, None)
        if first is None:
            return Result()
        if writes and not self.in_transaction:
            self.begin()
        with self.raw.cursor() as cursor:
            cursor.executemany(sql, itertools.chain((first,), values))
            return Result(cursor)

    def executescript(self, schema):
        install_schema(self, (schema,))

    @contextlib.contextmanager
    def store_cursor(self, *, write=False):
        if write and not self.in_transaction:
            self.begin()
        with self.raw.cursor() as cursor:
            yield cursor

    @contextlib.contextmanager
    def maintenance_batch(self, *, suppress_triggers=True):
        """Run a short maintenance transaction using InnoDB row locks without rd_app_write_lock."""
        if self.in_transaction:
            self.commit()
        if suppress_triggers:
            self._importing_dirty = True
            self.execute_native("SET @yxl_importing=1")
        self.raw.begin()
        try:
            yield
        except BaseException:
            self.raw.rollback()
            raise
        else:
            self.raw.commit()
        finally:
            if suppress_triggers:
                with contextlib.suppress(Error):
                    self.execute_native("SET @yxl_importing=0")
                    self._importing_dirty = False


def connect(config):
    raw, pool = _checkout_raw(config)
    if not isinstance(raw, pymysql.connections.Connection):
        return Connection(raw, pool=None)
    return Connection(raw, pool=pool)


def schema_statements(schema):
    # Runtime owners install MySQL triggers separately, including their transaction rules.
    schema = re.sub(r"CREATE TRIGGER\b.*?\bEND\s*;", "", schema, flags=re.I | re.S)
    return sqlglot.parse(schema, read="sqlite", error_level=sqlglot.ErrorLevel.RAISE)


def secondary_index(statement):
    index = statement.this
    return index.args["table"].name, index.this.name, index.args["params"]


def index_columns(parameters):
    return {value.this.name for value in parameters.args.get("columns", ())}


def build_table(tree, secondary):
    schema = tree.this
    table = schema.this.name
    definitions = schema.expressions
    keys = set(secondary.get(table, ()))
    for definition in definitions:
        if isinstance(definition, (exp.PrimaryKey, exp.UniqueColumnConstraint)):
            keys.update(item.name if isinstance(item, exp.Identifier) else item.this.name
                        for item in definition.walk() if isinstance(item, (exp.Column, exp.Identifier)))
    explicit_foreign = []
    for item in definitions:
        if not isinstance(item, exp.ColumnDef):
            continue
        datatype = item.kind
        constraints = item.args.get("constraints") or []
        kinds = [constraint.kind for constraint in constraints]
        name = item.name
        key = name in keys or any(isinstance(kind, KEY_CONSTRAINTS) for kind in kinds)
        if datatype.this in TEXT_TYPES:
            short_len = SHORT_VARCHAR_COLS.get(name)
            target_type = "VARCHAR(255)" if key else (f"VARCHAR({short_len})" if short_len else "LONGTEXT")
            item.set("kind", exp.DataType.build(target_type, dialect="mysql"))
            if not key and target_type == "LONGTEXT":
                for kind in kinds:
                    if isinstance(kind, exp.DefaultColumnConstraint) and isinstance(kind.this, exp.Literal):
                        kind.set("this", exp.Paren(this=kind.this.copy()))
        elif datatype.this == exp.DataType.Type.INT:
            item.set("kind", exp.DataType.build("BIGINT", dialect="mysql"))
            if (name == "id" and any(isinstance(kind, exp.PrimaryKeyColumnConstraint) for kind in kinds)
                    and not any(isinstance(kind, (exp.CheckColumnConstraint, exp.AutoIncrementColumnConstraint, exp.Reference))
                                for kind in kinds)):
                constraints.append(exp.ColumnConstraint(kind=exp.AutoIncrementColumnConstraint()))
        elif datatype.this == exp.DataType.Type.FLOAT:
            item.set("kind", exp.DataType.build("DOUBLE", dialect="mysql"))
        elif datatype.this in (exp.DataType.Type.BINARY, exp.DataType.Type.BLOB, exp.DataType.Type.VARBINARY):
            item.set("kind", exp.DataType.build("LONGBLOB", dialect="mysql"))
        for constraint in list(constraints):
            if isinstance(constraint.kind, exp.Reference):
                explicit_foreign.append(exp.ForeignKey(expressions=[item.this.copy()], reference=constraint.kind.copy()))
                constraints.remove(constraint)
        item.set("constraints", constraints)
    schema.set("expressions", definitions + explicit_foreign)
    return tree.sql(dialect="mysql", identify=True) + " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin"


def install_schema(db, schemas):
    parsed = [statement for schema in schemas for statement in schema_statements(schema) if statement is not None]
    tables, indexes, seeds, secondary = [], [], [], {}
    for statement in parsed:
        if isinstance(statement, exp.Create) and statement.kind == "TABLE":
            tables.append(statement)
        elif isinstance(statement, exp.Create) and statement.kind == "INDEX":
            table, _, parameters = secondary_index(statement)
            if parameters.args.get("where"):
                continue  # MySQL installs these constraints under the owning module.
            secondary.setdefault(table, set()).update(index_columns(parameters))
            indexes.append(statement)
        elif isinstance(statement, exp.Insert):
            seeds.append(statement)
        else:
            raise ValueError(f"unsupported internal schema statement ({statement.key})")
    db.execute_native("SET SESSION foreign_key_checks=0")
    try:
        for statement in tables:
            db.execute_native(build_table(statement, secondary))
        for statement in indexes:
            table, name, _ = secondary_index(statement)
            if db.execute_native("""SELECT 1 FROM information_schema.STATISTICS
                WHERE table_schema=DATABASE() AND table_name=? AND index_name=? LIMIT 1""", (table, name)).fetchone():
                continue
            statement.set("exists", False)
            db.execute_native(statement.sql(dialect="mysql", identify=True))
    finally:
        db.execute_native("SET SESSION foreign_key_checks=1")
    if seeds:
        with db:
            for statement in seeds:
                db.execute(statement.sql(dialect="sqlite", identify=True))


def table_exists(db, name):
    return db.execute_native("""SELECT 1 FROM information_schema.TABLES
        WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? LIMIT 1""", (name,)).fetchone() is not None


@contextlib.contextmanager
def schema_lock(db):
    if db.execute_native("SELECT GET_LOCK(CONCAT(DATABASE(),'/yxl-schema'),30)").fetchone()[0] != 1:
        raise OperationalError("timed out waiting for MySQL schema initialization")
    try:
        db.execute_native("CREATE TABLE IF NOT EXISTS rd_app_write_lock (id BIGINT PRIMARY KEY) ENGINE=InnoDB")
        db.execute_native("INSERT IGNORE INTO rd_app_write_lock VALUES(1)")
        yield
    finally:
        db.execute_native("SELECT RELEASE_LOCK(CONCAT(DATABASE(),'/yxl-schema'))")
