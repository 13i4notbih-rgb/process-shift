"""Local process boundary shared by the demo and its acceptance tests."""

import errno
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from service.config import HOST, TOKEN_NAMES
from service.storage.migrate import migrate
from service.storage.tests.database import Database, isolated_env, temporary_database

ROOT = Path(__file__).resolve().parents[2]


def eventually(probe, *, seconds=15):
    deadline = time.monotonic() + seconds
    while True:
        result = probe()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise TimeoutError("Local condition did not become true in time")
        time.sleep(0.05)


def terminate(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class Demo:
    def __init__(self, db: Database):
        self.db = db
        self.tokens = {key: secrets.token_urlsafe(32) for key in TOKEN_NAMES}
        self.children = []
        self.client = None

    def _spawn(self, module, role, *args, api_socket=None):
        env = isolated_env() | {"PS_DSN": self.db.dsn(role)}
        fds = ()
        if api_socket is not None:
            fds = (api_socket.fileno(),)
            env.update(self.tokens)
        with (self.db.home / "service.log").open("ab") as log:
            process = subprocess.Popen(
                [sys.executable, "-B", "-m", module, *args],
                env=env,
                cwd=ROOT,
                pass_fds=fds,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        self.children.append(process)
        return process

    def start_api(self, port=0, expected=200):
        # Pass the bound socket directly to uvicorn. No port selection race or
        # readiness probe against an unrelated server already using that port.
        if port:
            # SO_REUSEADDR would let macOS share the port with a server on all addresses.
            with socket.socket() as probe:
                if probe.connect_ex((HOST, port)) == 0:
                    raise OSError(errno.EADDRINUSE, f"Port {port} is in use")
        with socket.socket() as sock:
            # Old connections of a stopped stand must not block the next start.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((HOST, port))
            self.port = sock.getsockname()[1]
            self.api = self._spawn(
                "service.api", "ps_api", "--fd", str(sock.fileno()), api_socket=sock
            )
        self.client = httpx.Client(
            base_url=f"http://{HOST}:{self.port}", trust_env=False, timeout=8
        )
        self.wait_ready(expected)

    def wait_ready(self, expected=200):
        def probe():
            if self.client is None or self.api.poll() is not None:
                raise RuntimeError("API stopped during startup")
            try:
                reply = self.client.get("/ready")
            except httpx.TransportError:
                return False
            if reply.status_code == expected:
                return reply
            return False

        return eventually(probe)

    def worker(self):
        return self._spawn("service.worker", "ps_worker")

    def oracle(self):
        subprocess.run(
            [sys.executable, "-B", "acceptance/backend/check.py", "--port", str(self.port)],
            env=isolated_env() | self.tokens,
            cwd=ROOT,
            check=True,
            timeout=140,
        )

    def close(self):
        if self.client is not None:
            self.client.close()
        for child in reversed(self.children):
            terminate(child)


@contextmanager
def local_demo(*, port=0, migrated=True):
    with temporary_database() as db:
        demo = Demo(db)
        try:
            if migrated:
                migrate(db.dsn("ps_migrate"))
            demo.start_api(port, expected=200 if migrated else 503)
            yield demo
        finally:
            demo.close()
