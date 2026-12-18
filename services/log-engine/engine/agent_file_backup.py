"""Back up one operator-selected regular file under an assigned Agent task."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import time
import urllib.request
import uuid

import collector


MAX_BYTES = 1024 * 1024


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--agent-id", required=True, type=int)
    parser.add_argument("--task-id", required=True, type=int)
    parser.add_argument("--token-file", required=True, type=Path)
    parser.add_argument("--file", required=True, type=Path, help="the exact file approved by the operator and assigned in the task")
    parser.add_argument("--request-id", type=uuid.UUID, help="reuse this UUID to retry a transfer")
    args = parser.parse_args()
    start = time.monotonic()
    base = collector.base_url(args.base_url)
    if args.token_file.is_symlink() or args.token_file.stat().st_mode & 0o077:
        parser.error("the Agent token must be a private regular file (0600 or stricter)")
    if not stat.S_ISREG(args.token_file.stat().st_mode):
        parser.error("the Agent token must be a regular file")
    if args.file.is_symlink():
        parser.error("select the actual regular file")
    target = args.file.resolve(strict=True)
    handle, initial, target = collector.open_local(target, {target}, set())
    with handle:
        if os.path.samestat(initial, args.token_file.stat()):
            parser.error("the Agent token cannot be selected for backup")
        if initial.st_size > MAX_BYTES:
            parser.error("the selected file exceeds 1 MiB")
        data = handle.read(MAX_BYTES + 1)
        after = os.fstat(handle.fileno())
        if len(data) != initial.st_size or after.st_mtime_ns != initial.st_mtime_ns:
            parser.error("the selected file changed during the backup")
    digest = hashlib.sha256(data).hexdigest()
    payload = {"task_id": args.task_id, "path": str(target), "request_id": str(args.request_id or uuid.uuid4()),
               "duration_ms": round(1000*(time.monotonic()-start), 3), "size_bytes": len(data),
               "sha256": digest, "data": base64.b64encode(data).decode("ascii")}
    auth = {"agent_id":args.agent_id, "token":args.token_file.read_text().strip()}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), collector.NoRedirect())
    result = collector.post(opener, base, "agent-file-backup", auth, payload)
    if result.get("sha256") != digest or result.get("size_bytes") != len(data):
        raise RuntimeError("server receipt does not match local file")
    print(json.dumps({k:result[k] for k in ("id","filename","size_bytes","sha256","status","duplicate")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
