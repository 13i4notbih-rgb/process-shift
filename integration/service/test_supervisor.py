"""Test the actual background launcher, separate from the user's running stand."""

import json
import multiprocessing
import signal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
import psutil

from integration.service.attempt import wait_reaped
from integration.service.runtime import ROOT, Demo, eventually
from integration.service.supervisor import supervise


def supervise_paused(registry, marker):
    """Run the actual stand lifecycle with one private, paused worker."""

    def paused(demo):
        return demo._spawn("integration.service.attempt", "ps_worker", "pause", str(marker))

    with patch.object(Demo, "worker", paused):
        supervise(0, registry)


class Supervisor(TestCase):
    def test_stop_stand_while_calculation_is_suspended(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        registry, marker = work / "active.json", work / "reading"
        process = multiprocessing.get_context("spawn").Process(
            target=supervise_paused, args=(registry, marker)
        )
        process.start()
        self.addCleanup(self.shutdown, process, registry)
        eventually(registry.exists, seconds=30)
        info = json.loads(registry.read_text())
        home = Path(info["home"])
        token = next(
            line.split("=", 1)[1]
            for line in (home / "tokens.env").read_text().splitlines()
            if line.startswith("export PS_A_TOKEN=")
        )
        fixture = json.loads((ROOT / "acceptance/backend/acceptance.json").read_text())
        reply = httpx.post(
            f"http://127.0.0.1:{info['port']}/v1/runs",
            trust_env=False,
            timeout=8,
            headers={"Authorization": "Bearer " + token, "Idempotency-Key": "stop-test"},
            json=fixture["request"],
        )
        self.assertEqual(reply.status_code, 202)
        eventually(marker.exists)
        direct = psutil.Process(process.pid).children()
        self.assertGreaterEqual(len(direct), 3)
        (home / "stop").touch(mode=0o600)
        process.join(timeout=15)
        self.assertEqual(process.exitcode, 0)
        wait_reaped(marker)
        self.assertFalse(any(child.is_running() for child in direct))
        self.assertFalse(registry.is_symlink())
        self.assertFalse(home.exists())
        print(
            "PASS stand stop during suspended calculation removed all processes, credentials and DB"
        )

    def test_worker_and_database_replacement_preserve_published_run(self):
        registry = Path(self.enterContext(TemporaryDirectory())) / "active.json"
        process = multiprocessing.get_context("spawn").Process(target=supervise, args=(0, registry))
        process.start()
        self.addCleanup(self.shutdown, process, registry)
        eventually(registry.exists)
        info = json.loads(registry.read_text())
        home = Path(info["home"])
        self.assertEqual((home / "tokens.env").stat().st_mode & 0o777, 0o600)
        token = next(
            line.split("=", 1)[1]
            for line in (home / "tokens.env").read_text().splitlines()
            if line.startswith("export PS_A_TOKEN=")
        )
        client = self.enterContext(
            httpx.Client(
                base_url=f"http://127.0.0.1:{info['port']}",
                trust_env=False,
                timeout=8,
                headers={"Authorization": "Bearer " + token},
            )
        )
        fixture = json.loads((ROOT / "acceptance/backend/acceptance.json").read_text())

        def submit(key):
            response = client.post(
                "/v1/runs", headers={"Idempotency-Key": key}, json=fixture["request"]
            )
            self.assertEqual(response.status_code, 202)
            path = "/v1/runs/" + response.json()["run_id"]
            eventually(lambda: client.get(path).json().get("summary") == fixture["summary"])
            return path

        original = submit("before")
        history = client.get(original + "/audit").json()
        # Identify only direct children of the supervisor spawned by this test.
        parent = psutil.Process(process.pid)

        def child(role, previous=None):
            for entry in parent.children():
                try:
                    args = entry.cmdline()
                except psutil.NoSuchProcess:
                    continue
                if role in args and entry.pid != previous:
                    return entry
            return None

        worker = eventually(lambda: child("service.worker"))
        worker.kill()
        eventually(lambda: child("service.worker", worker.pid))
        submit("after-worker")
        server = eventually(lambda: child(str(home / "data")))
        server.send_signal(signal.SIGINT)
        eventually(lambda: child(str(home / "data"), server.pid))
        eventually(lambda: client.get("/ready").status_code == 200)
        self.assertEqual(client.get(original + "/audit").json(), history)
        self.assertEqual(client.get(original).json()["summary"], fixture["summary"])
        submit("after-db")
        (home / "stop").touch()
        process.join(timeout=15)
        self.assertEqual(process.exitcode, 0)
        self.assertFalse(registry.is_symlink())
        self.assertFalse(home.exists())
        print(
            "PASS supervisor replaced killed worker, restarted same DB, retained audit and cleaned up"
        )

    @staticmethod
    def shutdown(process, registry):
        if process.is_alive():
            if registry.exists():
                (registry.resolve().parent / "stop").touch()
            else:
                process.terminate()
            process.join(timeout=20)
