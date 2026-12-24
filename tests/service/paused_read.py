"""Test-only child that suspends a real processshift.rule.from_csv read."""

import json
import os
import signal
import sys
import time
from pathlib import Path

from service.worker.child import main


class PausedRead(Path):
    def read_bytes(self):
        data = Path(sys.argv[2]).read_bytes()
        info = {"calculation": os.getpid(), "guardian": os.getppid()}
        temp = self.with_suffix(".tmp")
        temp.write_text(json.dumps(info))
        temp.replace(self)
        if sys.argv[3] in {"slow", "long"}:
            time.sleep(1.7 if sys.argv[3] == "slow" else 65)
            return data
        os.kill(os.getpid(), signal.SIGSTOP)
        raise RuntimeError("Suspended calculation was resumed")


if __name__ == "__main__":
    main(PausedRead(sys.argv[1]))
