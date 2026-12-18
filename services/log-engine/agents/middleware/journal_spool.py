"""Copy an explicit set of systemd journals into acknowledged, bounded file spools."""
import argparse
import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import time


SEGMENT_BYTES = 16 * 1024 * 1024
MAX_SEGMENTS = 4
MAX_RECORD_BYTES = 64 * 1024 - 1
READ_BATCH = 256
EPOCH = datetime.datetime(1970, 1, 1)
UNIT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,126}\.service")
LEVELS = ("ERROR", "ERROR", "ERROR", "ERROR", "WARN", "NOTICE", "INFO", "DEBUG")


class SpoolError(RuntimeError):
    pass


def journal_command(unit):
    return ["journalctl", "--quiet", "--no-pager", "--output=json", "--unit", unit]


def load_units(directory):
    units = json.loads((directory / "etc" / "journal-units.json").read_text())
    if not isinstance(units, list) or not units or any(
        not isinstance(unit, str) or not UNIT_NAME.fullmatch(unit) for unit in units
    ) or len(set(units)) != len(units):
        raise SpoolError("invalid journal unit allowlist")
    return units


def sync_dir(path):
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def open_private(path, flags):
    fd = os.open(str(path), flags | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        os.close(fd)
        raise SpoolError("spool is not a private owned regular file")
    return fd


def atomic_json(path, payload):
    temporary = path.with_suffix(".pending")
    with os.fdopen(open_private(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY), "wb") as out:
        out.write(json.dumps(payload).encode("utf-8") + b"\n")
        out.flush()
        os.fsync(out.fileno())
    os.replace(str(temporary), str(path))
    sync_dir(path.parent)


def make_spool(path):
    fd = open_private(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY)
    os.close(fd)
    sync_dir(path.parent)


def decode(raw):
    return json.loads(raw.decode("utf-8", errors="replace"))


def baseline_for(unit):
    since = int(time.time())
    rows = subprocess.check_output(
        journal_command(unit) + ["--lines=1"], stderr=subprocess.DEVNULL, timeout=12,
    ).splitlines()
    if not rows:
        return {"initial_cursor": None, "since_epoch": since}
    cursor = decode(rows[-1]).get("__CURSOR")
    if not isinstance(cursor, str) or not cursor:
        raise SpoolError("journal did not provide an initial cursor")
    return {"initial_cursor": cursor, "since_epoch": since}


def seek_to_complete_tail(path):
    """Repair only the current incomplete spool record, never the source journal."""
    with os.fdopen(open_private(path, os.O_RDWR), "r+b") as handle:
        size = handle.seek(0, os.SEEK_END)
        if not size:
            return None
        start = max(0, size - 2 * (MAX_RECORD_BYTES + 1))
        handle.seek(start)
        chunk = handle.read()
        end = chunk.rfind(b"\n")
        if end < 0:
            if start:
                raise SpoolError("no complete record in spool tail")
            handle.truncate(0)
            handle.flush()
            os.fsync(handle.fileno())
            return None
        if start + end + 1 != size:
            handle.truncate(start + end + 1)
            handle.flush()
            os.fsync(handle.fileno())
        begin = chunk.rfind(b"\n", 0, end) + 1
        last = decode(chunk[begin:end])
        if not isinstance(last.get("cursor"), str) or not last["cursor"]:
            raise SpoolError("spool record missing cursor")
        return last["cursor"]


def message_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(type(x) is int and 0 <= x <= 255 for x in value):
        return bytes(value).decode("utf-8", errors="replace")
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def encode_record(unit, event):
    cursor = event.get("__CURSOR")
    if not isinstance(cursor, str) or not cursor:
        raise SpoolError("journal entry missing cursor")
    timestamp = EPOCH + datetime.timedelta(microseconds=int(event["__REALTIME_TIMESTAMP"]))
    try:
        priority = LEVELS[int(event.get("PRIORITY", "6"))]
    except (ValueError, TypeError, IndexError):
        priority = "INFO"
    record = {
        "cursor": cursor, "unit": unit, "message": message_text(event.get("MESSAGE")),
        "ts": timestamp.isoformat(timespec="microseconds") + "Z", "level": priority,
    }
    def serialize():
        return json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"

    raw = serialize()
    if len(raw) > MAX_RECORD_BYTES:
        message = record["message"]
        suffix = " [journal message truncated]"
        record["truncated"] = True
        limit = min(len(message), MAX_RECORD_BYTES // 2)
        while len(raw) > MAX_RECORD_BYTES and limit:
            record["message"] = message[:limit] + suffix
            raw = serialize()
            limit //= 2
    if len(raw) > MAX_RECORD_BYTES:
        raise SpoolError("journal metadata exceeds record limit")
    return raw, cursor


class UnitSpool:
    def __init__(self, directory, unit):
        self.unit = unit
        self.directory = directory
        self.path = directory / "state" / "spool" / (unit + ".log")
        self.baseline = self.path.with_suffix(".baseline.json")
        self.database = directory / "state" / "offsets.sqlite3"
        self.cursor = None
        self.since = None

    def prepare(self):
        if not self.baseline.exists():
            if self.path.exists() and self.path.stat().st_size:
                raise SpoolError("existing spool has no baseline")
            atomic_json(self.baseline, baseline_for(self.unit))
        make_spool(self.path)

    def archives(self):
        return sorted(
            path for path in self.path.parent.glob(self.path.name + ".*")
            if re.fullmatch(r"\d{20}", path.name.rsplit(".", 1)[1])
        )

    def resume(self):
        with os.fdopen(open_private(self.baseline, os.O_RDONLY), "r", encoding="utf-8") as handle:
            values = json.load(handle)
        self.since = int(values["since_epoch"])
        make_spool(self.path)
        for path in [self.path] + list(reversed(self.archives())):
            self.cursor = seek_to_complete_tail(path)
            if self.cursor:
                return
        self.cursor = values["initial_cursor"]

    def confirmed_position(self, info):
        identity = "{}:{}".format(info.st_dev, info.st_ino)
        uri = self.database.as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            pos = db.execute(
                "SELECT min(pos) FROM cursors WHERE path=? AND identity=?",
                (str(self.path), identity),
            ).fetchone()[0]
        return pos

    def rotate(self):
        # The collector must have discovered the current generation before it
        # moves away from the literal path watched by its discovery loop.
        if self.confirmed_position(self.path.stat()) is None:
            raise SpoolError("rotation waiting for collector to open current segment")
        archives = self.archives()
        next_id = int(archives[-1].name.rsplit(".", 1)[1]) + 1 if archives else 1
        while len(archives) >= MAX_SEGMENTS - 1:
            oldest = archives[0]
            info = oldest.stat()
            confirmed = self.confirmed_position(info)
            if confirmed is None or confirmed < info.st_size:
                raise SpoolError("rotation waiting for collector acknowledgement")
            oldest.unlink()
            archives.pop(0)
        os.replace(str(self.path), str(self.path.with_name(
            self.path.name + ".{:020d}".format(next_id)
        )))
        make_spool(self.path)

    def append(self, event):
        record, cursor = encode_record(self.unit, event)
        if self.path.stat().st_size + len(record) > SEGMENT_BYTES:
            self.rotate()
        with os.fdopen(open_private(self.path, os.O_APPEND | os.O_WRONLY), "ab") as handle:
            handle.write(record)
            handle.flush()
            os.fsync(handle.fileno())
        self.cursor = cursor

    def collect(self):
        command = journal_command(self.unit)
        if self.cursor:
            # Include and validate the saved cursor to detect a journal retention gap.
            command += ["--cursor", self.cursor]
        else:
            command += ["--since", "@{}".format(self.since)]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            if self.cursor:
                leading = process.stdout.readline()
                if not leading or decode(leading).get("__CURSOR") != self.cursor:
                    raise SpoolError("saved cursor unavailable in journal retention")
            count = 0
            while count < READ_BATCH:
                raw = process.stdout.readline()
                if not raw:
                    if process.wait(timeout=12):
                        raise SpoolError("journal read failed")
                    return count
                self.append(decode(raw))
                count += 1
            return count
        finally:
            process.stdout.close()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("action", choices=["prepare", "run"])
    args = parser.parse_args()
    os.umask(0o077)
    directory = args.dir.resolve()
    units = load_units(directory)
    spool = directory / "state" / "spool"
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(open_private(spool / "worker.lock", os.O_CREAT | os.O_RDWR), "wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        writers = [UnitSpool(directory, unit) for unit in units]
        if args.action == "prepare":
            for writer in writers:
                writer.prepare()
            print(json.dumps({"spools_prepared": units}), flush=True)
            return
        for writer in writers:
            writer.resume()
        print(json.dumps({"spools_active": units}), flush=True)
        recent = {}
        while True:
            progress = False
            for writer in writers:
                try:
                    progress |= writer.collect() == READ_BATCH
                except (SpoolError, OSError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError) as exc:
                    reason = str(exc) if isinstance(exc, SpoolError) else type(exc).__name__
                    key = (writer.unit, reason)
                    now = time.monotonic()
                    if recent.get(key, -60) + 60 < now:
                        print("journal spool waiting: {}: {}".format(writer.unit, reason), file=sys.stderr, flush=True)
                        recent[key] = now
            time.sleep(.05 if progress else 3)


if __name__ == "__main__":
    main()
