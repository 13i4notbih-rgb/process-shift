"""One clean launcher for consecutive jobs. A fresh calculation for each request."""

import os
import select
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

from service.worker.guardian import MAX_REPLY

GUARDIAN = Path(__file__).resolve().with_name("guardian.py")


class Calculations:
    """Single in-flight request. Closing stdin cancels the job even on worker death."""

    def __init__(self):
        self.process: subprocess.Popen | None = None
        self.args: tuple[str, ...] = ()
        self.reply = bytearray()

    def start(self, deadline: float, args: tuple[str, ...], payload: bytes):
        # Only the fixed-schema command goes over this pipe. Never a lease or key.
        line = str(deadline).encode() + b" " + payload + b"\n"
        if len(line) > select.PIPE_BUF or b"\n" in payload:
            raise ValueError("Invalid calculation request")
        if self.process is not None and (args != self.args or self.process.poll() is not None):
            self.close()
        if self.process is None:
            self.args = args
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", GUARDIAN, *args],
                env={},
                close_fds=True,
                start_new_session=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        self.reply.clear()
        source = self.process.stdin
        if source is None or source.write(line) != len(line):
            raise ValueError("Incomplete calculation request")

    def read(self, timeout: float) -> bytes | None:
        """Read at most one chunk so the caller rechecks both clocks between reads."""
        if self.process is None or self.process.stdout is None:
            raise RuntimeError("Calculation not started")
        fd = self.process.stdout.fileno()
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        if not poller.poll(timeout * 1000):
            return None
        chunk = os.read(fd, MAX_REPLY + 4)
        if not chunk:
            return b""  # Interrupted reply, or the guardian enforced the deadline.
        self.reply.extend(chunk)
        if len(self.reply) < 4:
            return None
        size = int.from_bytes(self.reply[:4])
        if size > MAX_REPLY or len(self.reply) > size + 4:
            raise ValueError("Invalid calculation response")
        if len(self.reply) == size + 4:
            return bytes(self.reply[4:])
        return None

    def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                stream.close()
        try:
            status = process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            status = None
        if status not in (0, os.EX_TEMPFAIL):
            # Unexpected death or a frozen guardian. No other processes belong
            # to this session. Healthy guardians reap their own calculation.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=0.5)
