"""Private, disposable PostgreSQL for storage tests and the local stand only."""

import os
import secrets
import signal
import subprocess
import time
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo


def isolated_env():
    return {k: v for k, v in os.environ.items() if not k.startswith(("PG", "PS_"))}


def binaries() -> Path:
    if os.getenv("PS_PG_BIN"):
        return Path(os.environ["PS_PG_BIN"]).resolve()
    package = find_spec("pgserver")
    if not package or not package.origin:
        raise RuntimeError("Install the test requirements or set PS_PG_BIN")
    return Path(package.origin).parent / "pginstall" / "bin"


class Database:
    """Never use a supplied DSN, listen on TCP, or stop another cluster."""

    def __init__(self, path: Path):
        self.home = path
        self.bin = binaries()
        self.process = None
        self._passwords = {
            user: secrets.token_urlsafe(32)
            for user in ("bootstrap", "ps_migrate", "ps_api", "ps_worker", "ps_import")
        }

    def dsn(self, user: str) -> str:
        return make_conninfo(
            dbname="postgres" if user == "bootstrap" else "processshift",
            host=str(self.home),
            port=5432,
            user=user,
            password=self._passwords[user],
            connect_timeout=2,
        )

    def init(self):
        pwfile = self.home / "pw"
        pwfile.touch(mode=0o600)
        try:
            pwfile.write_text(self._passwords["bootstrap"] + "\n")
            subprocess.run(
                [
                    self.bin / "initdb",
                    "-D",
                    self.home / "data",
                    "--locale=C",
                    "--encoding=UTF8",
                    "--auth-host=reject",
                    "--auth-local=scram-sha-256",
                    "--username=bootstrap",
                    "--pwfile",
                    pwfile,
                ],
                env=isolated_env(),
                check=True,
                stdout=subprocess.DEVNULL,
            )
        finally:
            pwfile.unlink()
        self.start()
        with psycopg.connect(self.dsn("bootstrap"), autocommit=True) as db:
            for role, password in self._passwords.items():
                if role != "bootstrap":
                    db.execute(
                        sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                            sql.Identifier(role), sql.Literal(password)
                        )
                    )
            db.execute("CREATE DATABASE processshift OWNER ps_migrate")
            db.execute("REVOKE ALL ON DATABASE processshift FROM PUBLIC")
            db.execute("GRANT CONNECT ON DATABASE processshift TO ps_api, ps_worker, ps_import")
            db.execute("REVOKE CONNECT ON DATABASE postgres FROM PUBLIC")

    def start(self):
        if self.process is not None:
            raise RuntimeError("Database already started")
        with (self.home / "postgres.log").open("ab") as log:
            self.process = subprocess.Popen(
                [
                    self.bin / "postgres",
                    "-D",
                    self.home / "data",
                    "-k",
                    self.home,
                    "-h",
                    "",
                    "-p",
                    "5432",
                    "-c",
                    "log_min_error_statement=panic",
                    "-c",
                    "timezone=UTC",
                ],
                env=isolated_env(),
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 15
        while self.process.poll() is None and time.monotonic() < deadline:
            try:
                with psycopg.connect(self.dsn("bootstrap")):
                    return
            except psycopg.OperationalError:
                time.sleep(0.05)
        raise RuntimeError("Private PostgreSQL did not start")

    def stop(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.send_signal(signal.SIGINT)  # PostgreSQL fast shutdown
            self.process.wait(timeout=15)
            self.process = None


@contextmanager
def temporary_database():
    if os.geteuid() == 0:
        raise RuntimeError("Run as a regular user. PostgreSQL rejects root.")
    # Keep libpq service/host overrides out of this process, including the first connection.
    previous = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("PG")}
    try:
        with TemporaryDirectory(prefix="ps-db-", dir="/tmp") as directory:
            database = Database(Path(directory))
            try:
                database.init()
                yield database
            finally:
                database.stop()
    finally:
        os.environ.update(previous)
