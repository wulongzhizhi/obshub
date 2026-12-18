"""Run the native single-host service roles with independent lifetimes."""
import contextlib
import os
import mysql_db
import time

import sysinput

SCHEMA="""
CREATE TABLE IF NOT EXISTS rd_runtime_mode(id INTEGER PRIMARY KEY CHECK(id=1));
CREATE TABLE IF NOT EXISTS rd_runtime_services(
 role TEXT PRIMARY KEY, pid INTEGER NOT NULL, heartbeat INTEGER NOT NULL, udp INTEGER NOT NULL, tcp INTEGER NOT NULL);
"""

def listener_alive(protocol):
    entry=sysinput.LISTENERS.get(protocol)
    return bool(entry and entry[0].is_alive() and entry[1].fileno()>=0)

def heartbeat(connect, role, stop):
    pid=os.getpid()
    try:
        while not stop.is_set():
            try:
                with contextlib.closing(connect()) as db,db:
                    db.execute("""INSERT INTO rd_runtime_services VALUES(?,?,?,?,?) ON CONFLICT(role)
                              DO UPDATE SET pid=excluded.pid,heartbeat=excluded.heartbeat,udp=excluded.udp,tcp=excluded.tcp""",
                           (role,pid,int(time.time()),int(listener_alive("udp")),int(listener_alive("tcp"))))
            except mysql_db.OperationalError:
                # Transient SQLite writer contention should not terminate a listening service.
                pass
            stop.wait(2)
    finally:
        with contextlib.closing(connect()) as db,db:
            db.execute("DELETE FROM rd_runtime_services WHERE role=? AND pid=?",(role,pid))

def recent_service(db, role):
    row=db.execute("SELECT * FROM rd_runtime_services WHERE role=? AND heartbeat>=unixepoch()-6",(role,)).fetchone()
    if not row:return None
    try:os.kill(row["pid"],0)
    except ProcessLookupError:return None
    return row

def remote_listener(db, protocol):
    row=recent_service(db,"syslog")
    return bool(row and row[protocol])
