"""P0 1f2：uvicorn 部署入口烟测（``uvicorn app.api.main:app`` 可加载并响应）。"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    import uvicorn  # noqa: F401

    HAS_UVICORN = True
except ImportError:  # pragma: no cover
    HAS_UVICORN = False


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@unittest.skipUnless(HAS_UVICORN, "uvicorn not installed")
class UvicornSmokeTest(unittest.TestCase):
    def test_uvicorn_serves_health_and_openapi(self) -> None:
        port = _free_port()
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.api.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--lifespan",
                "off",
                "--log-level",
                "warning",
            ],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            deadline = time.time() + 25
            health = None
            spec = None
            while time.time() < deadline:
                if proc.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(base + "/health", timeout=2) as resp:
                        health = (resp.status, json.loads(resp.read()))
                    with urllib.request.urlopen(base + "/openapi.json", timeout=2) as resp:
                        spec = json.loads(resp.read())
                    break
                except Exception:
                    health = None
                    spec = None
                    time.sleep(0.25)
            if health is None or spec is None:
                proc.terminate()
                out, err = proc.communicate(timeout=5)
                self.fail(
                    "uvicorn did not become ready\n"
                    f"stdout: {out.decode('utf-8', 'replace')[-2000:]}\n"
                    f"stderr: {err.decode('utf-8', 'replace')[-2000:]}"
                )
            status, body = health
            self.assertEqual(status, 200)
            self.assertEqual(body.get("status"), "ok")
            paths = spec.get("paths", {})
            self.assertIn("/health", paths)
            self.assertIn("/api/chat/stream", paths)
            self.assertGreaterEqual(len(paths), 50)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                proc.kill()


if __name__ == "__main__":
    unittest.main()
