"""Private subprocess fixture. No worker or API imports this file."""

import json
import os
import signal
import sys
import time
from pathlib import Path


def open_fds():
    for fd in range(3, 256):
        try:
            os.fstat(fd)
        except OSError:
            continue
        yield fd


mode, location, source = sys.argv[1:]
if mode not in {"stopped", "closed", "guardian_death"}:
    from service.worker.child import main, snapshot

marker = Path(location)
if mode == "stop_second" and marker.exists():
    mode = "stopped"
info = {"guardian": os.getppid(), "calculation": os.getpid()}
if mode == "isolation":
    info["inherited"] = sorted(k for k in os.environ if k.startswith("PS_"))
    info["fds"] = list(open_fds())
    info["imports"] = sorted({"pydantic", "psycopg"} & set(sys.modules))
info["started"] = time.monotonic()
temporary = marker.with_suffix(".tmp")
temporary.write_text(json.dumps(info))
temporary.replace(marker)

if mode == "slow":
    time.sleep(0.3)
elif mode == "truncated":
    sys.stdout.write('{"code":"INVALID_SOUR')
    sys.exit(0)
elif mode == "incomplete":
    reply = snapshot(json.load(sys.stdin), Path(source))
    reply["decisions"].pop()
    json.dump(reply, sys.stdout)
    sys.exit(0)
elif mode == "oversized":
    sys.stdout.write(" " * 65536)
elif mode == "guardian_death":
    # Only signal our own supervisor, the leader of this isolated session.
    guardian = os.getppid()
    if guardian <= 1 or guardian != os.getpgrp():
        sys.exit(1)
    os.kill(guardian, signal.SIGKILL)
    os.kill(os.getpid(), signal.SIGSTOP)
    sys.exit(1)
elif mode in {"stopped", "closed"}:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    sys.stdout.write('{"partial":')
    sys.stdout.flush()
    if mode == "closed":
        os.close(1)
    os.kill(os.getpid(), signal.SIGSTOP)
    sys.exit(1)

main(Path(source))
if mode == "crash":
    sys.stdout.flush()
    os._exit(7)
