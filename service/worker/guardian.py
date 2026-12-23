"""Single-threaded supervisor for isolated calculations on macOS and Linux.

The worker starts a fresh interpreter with no database descriptors or environment.
Only this clean interpreter forks. A pipe owned by the worker closes even on SIGKILL.
"""

import os
import select
import signal
import sys
import time

# The only registered snapshot has 31 events. Bound the IPC buffer independently.
MAX_REPLY = 64 * 1024


def supervise(pid: int, parent: int, output: int, deadline: float) -> int:
    reaped = False
    try:
        poller = select.poll()
        poller.register(parent, select.POLLIN)
        poller.register(output, select.POLLIN)
        reply = bytearray()
        eof = False
        while len(reply) <= MAX_REPLY:
            left = deadline - time.monotonic()
            if left <= 0:
                return os.EX_TEMPFAIL
            if eof:
                # A child can close stdout before exiting, or hang during exit.
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    reaped = True
                    if status != 0:
                        return os.EX_TEMPFAIL
                    # Publish exactly one frame, only after a clean child exit.
                    sys.stdout.buffer.write(len(reply).to_bytes(4) + reply)
                    sys.stdout.buffer.flush()
                    return 0

            ready = dict(poller.poll(2 if eof else int(left * 1000) + 1))
            if parent in ready:
                return os.EX_TEMPFAIL
            if output in ready:
                chunk = os.read(output, MAX_REPLY)
                if not chunk:
                    poller.unregister(output)
                    eof = True
                reply.extend(chunk)
        return os.EX_TEMPFAIL
    finally:
        if not reaped:
            # This child has no external side effects or cleanup to perform.
            # SIGKILL works even if it is stopped or ignores SIGTERM.
            os.kill(pid, signal.SIGKILL)
            until = time.monotonic() + 0.25
            while not os.waitpid(pid, os.WNOHANG)[0]:
                if time.monotonic() >= until:
                    raise RuntimeError("Calculation did not stop")
                time.sleep(0.002)


def main():
    import runpy
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    # Preload only stdlib and calculation code. This interpreter never imports
    # the database driver, the API, or the test fixture given in argv.
    from service.worker import child

    script = Path(sys.argv[1])
    direct = script == Path(child.__file__)
    parent = sys.stdin.fileno()
    while line := sys.stdin.buffer.readline(select.PIPE_BUF + 1):
        timestamp, payload = line.split(b" ", 1)
        deadline = float(timestamp)
        if not payload.endswith(b"\n") or time.monotonic() >= deadline:
            return os.EX_TEMPFAIL
        # The whole request fits in an empty pipe. The child sees EOF after it.
        source, sender = os.pipe()
        if os.write(sender, payload) != len(payload):
            return os.EX_TEMPFAIL
        os.close(sender)
        output, writer = os.pipe()
        pid = os.fork()
        if not pid:
            os.close(output)
            os.dup2(source, 0)
            os.dup2(writer, 1)
            os.close(source)
            os.close(writer)
            sys.argv = sys.argv[1:]
            if direct:
                child.main(Path(sys.argv[1]))
            else:
                runpy.run_path(sys.argv[0], run_name="__main__")
            # Flush only this child's result. Never run inherited interpreter
            # shutdown handlers or the supervisor loop in the forked process.
            sys.stdout.flush()
            os._exit(0)
        os.close(source)
        os.close(writer)
        try:
            status = supervise(pid, parent, output, deadline)
        finally:
            os.close(output)
        if status:
            return status
    return 0


if __name__ == "__main__":
    sys.exit(main())
