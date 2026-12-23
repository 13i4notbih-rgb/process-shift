"""Own only this checkout's disposable demo processes and temporary files."""

import json
import signal
import sys
import time

import psycopg

from integration.service.runtime import eventually, local_demo
from integration.service.stand import ACTIVE, ROOT


def supervise(port: int, registration=ACTIVE):
    stopped = False

    def request_stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    registered = False
    try:
        with local_demo(port=port) as demo:
            worker = demo.worker()
            with psycopg.connect(demo.db.dsn("ps_migrate"), autocommit=True) as db:

                def connected():
                    if worker.poll() is not None:
                        raise RuntimeError("Worker startup failed")
                    return db.execute("""
                        SELECT 1 FROM pg_stat_activity
                        WHERE usename='ps_worker' AND datname=current_database()
                    """).fetchone()

                eventually(connected)
            home = demo.db.home
            credentials = home / "tokens.env"
            credentials.touch(mode=0o600)
            credentials.write_text("".join(f"export {k}={v}\n" for k, v in demo.tokens.items()))
            dsn = home / "import.dsn"  # Insert-only role for the import command
            dsn.touch(mode=0o600)
            dsn.write_text(demo.db.dsn("ps_import"))
            info = home / "info.json"
            info.write_text(json.dumps({"root": str(ROOT), "home": str(home), "port": demo.port}))
            # One registration per checkout. A second launcher cannot take ownership.
            registration.symlink_to(info)
            registered = True
            while not stopped and not (home / "stop").exists():
                if demo.api.poll() is not None:
                    break
                if demo.db.process.poll() is not None:
                    demo.db.stop()
                    demo.db.start()  # Reopen the same cluster, never reinitialize it.
                if worker.poll() is not None:
                    demo.children.remove(worker)
                    worker = demo.worker()  # An existing lease still has to expire.
                time.sleep(0.1)
    finally:
        if registered and registration.is_symlink() and registration.readlink() == info:
            registration.unlink(missing_ok=True)


if __name__ == "__main__":
    supervise(int(sys.argv[1]))
