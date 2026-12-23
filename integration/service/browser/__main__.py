"""Run mocked UI tests and a live, disconnected-after-commit browser session."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

import psycopg

from integration.service.attempt import wait_reaped
from integration.service.runtime import ROOT, local_demo
from integration.service.stand import HISTORY_ORACLE, OUT
from service.history.importer import import_log

HERE = Path(__file__).resolve().parent
PROOF = OUT / "operator"


def environment():
    """Only browser tests need Node. Cache the pinned tools away from served files."""
    if not shutil.which("node") or not shutil.which("npm"):
        raise SystemExit("Install Node.js 22+ with npm to run the browser checks.")
    files = [HERE / "package.json", HERE / "package-lock.json"]
    revision = hashlib.sha256(b"".join(f.read_bytes() for f in files)).hexdigest()[:16]
    cache = OUT / f"browser-{revision}"
    cache.mkdir(exist_ok=True, mode=0o700)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in os.environ}
    env["NODE_PATH"] = str(cache / "node_modules")
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(cache / "browsers")
    installed = cache / ".installed"
    if not installed.exists():
        for path in files:
            shutil.copyfile(path, cache / path.name)
        subprocess.run(
            ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=cache,
            env=env,
            check=True,
            timeout=180,
        )
        installed.touch()
    if executable := os.getenv("PS_CHROMIUM_PATH"):
        env["PS_CHROMIUM_PATH"] = executable
    else:
        subprocess.run(
            ["node", "node_modules/playwright-core/cli.js", "install", "chromium", "--only-shell"],
            cwd=cache,
            env=env,
            check=True,
            timeout=300,
        )
    return env


def verify(demo, evidence):
    """Check actual stored rows after the browser is closed, including denied writes."""
    first = UUID(evidence["run_id"])
    second = UUID(evidence["empty_denominator_run_id"])
    with psycopg.connect(demo.db.dsn("ps_migrate")) as db:
        rows = db.execute("""
            SELECT r.tenant_id, r.run_id, r.state, r.summary->>'cases', j.generation,
                (SELECT count(*) FROM ps.decisions d WHERE d.run_id=r.run_id),
                (SELECT count(*) FROM ps.audit a WHERE a.run_id=r.run_id AND event='RUN_SUCCEEDED')
            FROM ps.runs r JOIN ps.jobs j USING (tenant_id,run_id)
        """).fetchall()
        assert len(rows) == 2 and set(rows) == {
            ("A", first, "SUCCEEDED", "10", 2, 10, 1),
            ("A", second, "SUCCEEDED", "1", 1, 1, 1),
        }
        history = db.execute(
            """
            SELECT event, actor, request_id FROM ps.audit WHERE run_id=%s ORDER BY seq
        """,
            (first,),
        ).fetchall()
        assert [row[0] for row in history] == evidence["audit"]
        assert len({row[1] for row in history[1:]}) == 1
        assert len({row[2] for row in history}) == 1
        [(version,)] = db.execute("SHOW server_version").fetchall()
        evidence["postgres"] = version
    wait_reaped(demo.db.home / "paused-1")
    logs = "".join(p.read_text() for p in demo.db.home.glob("*.log"))
    assert logs.count("Analysis timed out for " + str(first)) == 1
    assert not any(token in logs or token in str(evidence) for token in demo.tokens.values())


def live(env):
    PROOF.mkdir(exist_ok=True, mode=0o700)
    with TemporaryDirectory(dir=PROOF) as directory, local_demo() as demo:
        sample = Path(directory) / "mini.xes.gz"
        subprocess.run(
            [sys.executable, "-B", HISTORY_ORACLE, "--write-mini", sample],
            cwd=ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        import_log(demo.db.dsn("ps_import"), sample, "mini-01")
        worker = demo._spawn(
            "integration.service.attempt", "ps_worker", "hang-first", str(demo.db.home / "paused")
        )
        # No tokens in the environment, command line, captured evidence or browser launch.
        result = subprocess.run(
            ["node", HERE / "live.cjs", str(demo.port), directory],
            cwd=ROOT,
            env=env,
            input=json.dumps(demo.tokens),
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=180,
        )
        assert worker.poll() is None
        evidence = json.loads(result.stdout)
        verify(demo, evidence)
        for name in ("desktop.png", "mobile.png"):
            (Path(directory) / name).replace(PROOF / name)
        (PROOF / "browser.json").write_text(json.dumps(evidence, indent=2) + "\n")
        print("PASS live Chromium + PostgreSQL", json.dumps(evidence))
        print("Screenshots and assertions in out/backend-v1/operator/")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so validation remains enabled")
    env = environment()
    subprocess.run(
        ["node", "--test", *sorted((ROOT / "ui").rglob("*.test.cjs")), ROOT / "site/site.test.cjs"],
        cwd=ROOT,
        env=env,
        check=True,
        timeout=240,
    )
    live(env)
