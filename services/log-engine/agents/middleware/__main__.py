import argparse
import contextlib
import glob
import json
import os
from pathlib import Path
import sqlite3
import time

import remote_agent


def initialize(directory, rules):
    database = directory / 'state' / 'offsets.sqlite3'
    if database.exists():
        raise SystemExit('Existing cursor database; activation aborted')
    report = {'time': int(time.time()), 'sources': []}
    temporary = database.with_suffix('.starting')
    if temporary.exists():
        raise SystemExit('Interrupted initialization requires inspection')
    with contextlib.closing(sqlite3.connect(str(temporary))) as db:
        db.executescript(remote_agent.SCHEMA)
        with db:
            for rule in rules:
                names = sorted(glob.glob(rule['path']))
                if not names:
                    raise ValueError('No physical source for ' + rule['service'])
                for name in names:
                    with remote_agent.opened(name, rule) as handle:
                        st = os.fstat(handle.fileno())
                        identity = remote_agent.file_id(st)
                        pos = st.st_size
                        skip = int(not remote_agent.boundary(handle, pos, pos))
                    db.execute('INSERT INTO cursors VALUES(?,?,?,?,?)',
                               (rule['task_id'], name, identity, pos, skip))
                    report['sources'].append(dict(task_id=rule['task_id'], path=name,
                                                  identity=identity, pos=pos, size=pos, skip_fragment=skip))
            db.execute("INSERT INTO meta VALUES('rules',?)", (remote_agent.encoded(rules),))
            db.execute("INSERT INTO meta VALUES('cutover',?)", (remote_agent.encoded(report),))
    os.link(str(temporary), str(database))
    temporary.unlink()
    print(remote_agent.encoded(report))


def main():
    import sys
    if len(sys.argv) >= 2 and sys.argv[-1] == 'init-eof':
        parser = argparse.ArgumentParser()
        parser.add_argument('--dir', required=True, type=Path)
        args = parser.parse_args(sys.argv[1:-1])
        os.umask(0o077)
        directory = args.dir.resolve()
        initialize(directory, remote_agent.rules_at(directory))
    else:
        remote_agent.main()


if __name__ == '__main__':
    main()
