"""One-command local start, acceptance, isolated tests and targeted shutdown."""

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import venv
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "integration/service"
OUT = ROOT / "out/backend-v1"
ACTIVE = OUT / "active.json"
ORACLE = "acceptance/backend/check.py"
HISTORY_ORACLE = "acceptance/history/check.py"


def run(*args, label=None, **kwargs):
    started = time.monotonic()
    subprocess.run(args, cwd=ROOT, check=True, **kwargs)
    name = label or " ".join([Path(args[0]).name, *map(str, args[1:])])
    print(f"PASS {name} ({time.monotonic() - started:.2f}s)", flush=True)


def environment():
    files = [ROOT / "service/requirements.txt", HERE / "requirements.txt"]
    revision = hashlib.sha256(b"".join(f.read_bytes() for f in files)).hexdigest()[:16]
    target = OUT / ("env-" + revision)
    python = target / "bin/python"
    if not (target / ".installed").exists():
        print("Preparing isolated Python 3.12 environment...", flush=True)
        venv.EnvBuilder(with_pip=True, symlinks=True).create(target)
        pip = [python, "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input"]
        run(
            *pip,
            "install",
            "-q",
            "--only-binary=:all:",
            "--no-cache-dir",
            "-r",
            files[-1],
            label="install pinned dependencies",
        )
        run(*pip, "check")
        (target / ".installed").touch()
    return python


def active():
    try:
        state = json.loads(ACTIVE.read_text())
    except FileNotFoundError:
        return None
    home = Path(state["home"])
    if (
        state["root"] != str(ROOT)
        or home.parent != Path("/tmp")
        or not home.name.startswith("ps-db-")
        or home.is_symlink()
        or not home.is_dir()
        or home.stat().st_uid != os.getuid()
        or ACTIVE.resolve() != (home / "info.json").resolve()
    ):
        raise SystemExit("Invalid stand state. Check out/backend-v1/active.json.")
    return home, state["port"]


def start(python, port):
    if ACTIVE.exists():
        raise SystemExit("Stand already registered. Use stop first.")
    if ACTIVE.is_symlink():  # dangling after cleanup of /tmp on reboot
        ACTIVE.unlink()
    process = subprocess.Popen(
        [python, "-B", "-m", "integration.service.supervisor", str(port)],
        cwd=ROOT,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 40
    while not ACTIVE.exists():
        if process.poll() is not None:
            raise SystemExit(
                "Stand failed to start. Check the loopback port and PostgreSQL binaries."
            )
        if time.monotonic() > deadline:
            process.terminate()
            raise SystemExit("Timed out starting the local stand")
        time.sleep(0.1)
    home, bound = active()
    print(f"Ready at http://127.0.0.1:{bound}/ready")
    print(f"Open http://127.0.0.1:{bound}/operator/")
    print(f"Use the PS_A_TOKEN value from your private file {home / 'tokens.env'}")
    print("Run python3 -B integration/service/stand.py check")


def load(python, path, dataset, tenant):
    """Import through the insert-only role. Nothing is uploaded over HTTP."""
    current = active()
    if not current:
        raise SystemExit("Start the stand first")
    home, _ = current
    with TemporaryDirectory(dir=home) as directory:
        if path is None:
            dataset = dataset or "mini-01"
            path = Path(directory) / "mini.xes.gz"
            run(
                *(sys.executable, "-B", HISTORY_ORACLE, "--write-mini", path),
                label="generate mini-01",
                stdout=subprocess.DEVNULL,
            )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "PS_"))}
        env["PS_DSN"] = (home / "import.dsn").read_text()
        command = [python, "-B", "-m", "service.history.importer", path.resolve()]
        result = subprocess.run(
            [*command, "--dataset", dataset or "bpi-2019", "--tenant", tenant], cwd=ROOT, env=env
        )
    if result.returncode:
        raise SystemExit(result.returncode)


def stop():
    current = active()
    if not current:
        print("No stand registered for this checkout")
        return
    home, _ = current
    (home / "stop").touch(mode=0o600)
    deadline = time.monotonic() + 30
    while ACTIVE.is_symlink():
        if time.monotonic() > deadline:
            raise SystemExit("Supervisor did not confirm shutdown")
        time.sleep(0.1)
    print("Stopped this stand and removed its temporary database and credentials")


def check():
    current = active()
    if not current:
        raise SystemExit("Start the stand first")
    home, port = current
    env = os.environ.copy()
    for line in (home / "tokens.env").read_text().splitlines():
        key, value = line.removeprefix("export ").split("=", 1)
        if key in ("PS_A_TOKEN", "PS_B_TOKEN", "PS_VIEW_TOKEN"):
            env[key] = value
    run(sys.executable, "-B", ORACLE, "--port", str(port), env=env)
    run(
        *(sys.executable, "-B", HISTORY_ORACLE, "--port", str(port)),
        env=env,
        stdout=subprocess.DEVNULL,
        label="history oracle over HTTP",
    )


def tests(python):
    run(
        python,
        "-B",
        "-c",
        "import sys, fastapi, pydantic, psycopg, uvicorn; "
        "print('Python',sys.version.split()[0], 'FastAPI',fastapi.__version__,"
        "'Pydantic',pydantic.__version__, 'psycopg',psycopg.__version__, 'uvicorn',uvicorn.__version__)",
        label="application versions",
    )
    run(
        python,
        "-B",
        "-c",
        "from service.storage.tests.database import binaries; import subprocess; "
        "subprocess.run([binaries() / 'postgres','--version'], check=True)",
        label="PostgreSQL binary",
    )
    for folder in (
        "service/api/tests",
        "service/worker/tests",
        "service/storage/tests",
        "service/history/tests",
        "integration/service",
    ):
        run(python, "-B", "-m", "unittest", "discover", "-s", folder, "-v")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("start").add_argument("--port", type=int, default=8000)
    for name in ("check", "browser", "stop"):
        commands.add_parser(name)
    commands.add_parser("test").add_argument(
        "--browser", action="store_true", help="Also run the isolated UI and live Chromium suites"
    )
    importing = commands.add_parser("import", help="Add a purchase history to the running stand")
    importing.add_argument("path", nargs="?", type=Path, help="Local XES log, default mini-01")
    importing.add_argument("--dataset", help="Name, default bpi-2019 for a file")
    importing.add_argument("--tenant", choices=("A", "B"), default="A")
    args = parser.parse_args()
    start_time = time.monotonic()
    if args.action in ("start", "test", "browser") and os.geteuid() == 0:
        raise SystemExit("Use a regular account. PostgreSQL rejects root.")
    if args.action in ("start", "test", "browser", "import") and sys.version_info[:2] != (3, 12):
        python = shutil.which("python3.12")
        if not python:
            raise SystemExit("Install CPython 3.12 with venv first")
        os.execv(python, [python, "-B", *sys.argv])
    if args.action == "test":
        run(sys.executable, "-B", ORACLE)
    OUT.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (OUT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "stop":
            return stop()
        if args.action == "check":
            return check()
        python = environment()
        if args.action == "start":
            start(python, args.port)
            return load(python, None, None, "A")
        if args.action == "import":
            return load(python, args.path, args.dataset, args.tenant)
    if args.action == "test":
        tests(python)
    if args.action == "browser" or args.browser:
        run(python, "-B", "-m", "integration.service.browser")
    print(f"All requested suites passed in {time.monotonic() - start_time:.2f}s")


if __name__ == "__main__":
    main()
