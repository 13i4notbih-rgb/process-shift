"""Linux-only reproduction of the single-pass synthetic test. Run from project root."""

import json
import platform
import resource
import time
from pathlib import Path

from starter.scan_xes import scan
from starter.synthetic import generate

path = Path("out/synthetic400k.xes.gz")
path.parent.mkdir(parents=True, exist_ok=True)
if path.exists():
    import hashlib

    if (
        hashlib.sha256(path.read_bytes()).hexdigest()
        != "e8ec007776077e3b84c88b57952be19fb9743061dbbff479fe2f3ab763336a44"
    ):
        raise SystemExit(
            "Existing archive differs. Move the file and retry in an empty out directory."
        )
else:
    generate(path, 400000)
t = time.perf_counter()
r = scan(path, Path("examples/mapping.json"))
seconds = round(time.perf_counter() - t, 3)
assert (
    r["counts"] == dict(PASS=320000, BLOCK=80000, EXCLUDED=0, REVIEW=0)
    and r["observed"]["events"] == 1600000
)
r.update(
    dataset="SYNTHETIC_2_PATHS_ONLY",
    wall_seconds=seconds,
    maxrss_KiB_linux=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    cpu=next(
        (
            x.split(":")[-1].strip()
            for x in Path("/proc/cpuinfo").read_text().splitlines()
            if x.startswith("model name")
        ),
        "unknown",
    ),
    python=platform.python_version(),
    platform=platform.system(),
    gzip_bytes=path.stat().st_size,
)
Path("out/synthetic-400k.json").write_text(json.dumps(r, indent=2, sort_keys=True) + "\n")
print(seconds, r["maxrss_KiB_linux"])
