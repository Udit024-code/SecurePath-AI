"""Run with python -m unittest discover -s backend/tests -v from the repo root."""

import multiprocessing
import os
import socket
import sys
import threading
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

import httpx
import uvicorn
from sqlalchemy import create_engine

BACKEND = Path(__file__).resolve().parents[1]
ADMIN = {"X-Admin-Key": "test-only"}
OLD = "https://example.test/original?item=1"
NEW = "https://example.test/new"


def run_server(db_url, port, stop):
    # Set test configuration before importing the application in this child.
    os.environ.update(DATABASE_URL=db_url, ADMIN_API_KEY=ADMIN["X-Admin-Key"],
                      GEMINI_API_KEY="", PUBLIC_BASE_URL=f"http://127.0.0.1:{port}",
                      PYTHON_DOTENV_DISABLED="1",
                      RENDER="true" if db_url.startswith("postgresql") else "false")
    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))
    server = uvicorn.Server(uvicorn.Config("main:app", host="127.0.0.1", port=port,
                                           log_level="warning"))

    def shutdown():
        stop.wait()
        server.should_exit = True

    threading.Thread(target=shutdown, daemon=True).start()
    server.run()


class DashboardTests(unittest.TestCase):
    def setUp(self):
        # Never use the developer's DATABASE_URL or contact the deployed service.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_url = "sqlite:///" + (Path(directory.name) / "urls.db").as_posix()
        self.engine = create_engine(self.db_url)
        self.addCleanup(self.engine.dispose)

    @contextmanager
    def server(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        context = multiprocessing.get_context("spawn")
        stop = context.Event()
        process = context.Process(target=run_server, args=(self.db_url, port, stop))
        process.start()
        try:
            with httpx.Client(base_url=base, trust_env=False, follow_redirects=False) as client:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    if not process.is_alive():
                        self.fail("Uvicorn stopped during startup")
                    try:
                        if client.get("/health").is_success:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.1)
                else:
                    self.fail("Uvicorn startup timed out")
                yield client
        finally:
            stop.set()
            process.join(timeout=10)
            if process.is_alive():
                process.terminate()
                process.join()
                self.fail("Server shutdown timed out")
            self.assertEqual(process.exitcode, 0)

    def assert_redirect(self, client, slug, target):
        response = client.get("/" + slug)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], target)

    def test_clear_create_and_restart(self):
        with self.server() as client:
            first = client.post("/shorten", json={"custom_alias": "shared", "original_url": OLD})
            self.assertEqual(first.status_code, 200)
            self.assertEqual(client.post("/clear-all").status_code, 401)
            self.assertEqual(client.get("/analytics").json()[0]["short_code"], "shared")
            for _ in range(2):
                self.assertEqual(client.post("/clear-all", headers=ADMIN).status_code, 200)
                self.assertEqual(client.get("/analytics").json(), [])
            self.assert_redirect(client, "shared", OLD)
            conflict = client.post("/shorten", json={"custom_alias": "shared", "original_url": NEW})
            self.assertEqual(conflict.status_code, 400)
            self.assertIn("already taken", conflict.json()["detail"])
            code = client.post("/shorten", json={"original_url": NEW}).json()["short_code"]
            self.assertEqual([r["short_code"] for r in client.get("/analytics").json()], [code])
            self.assert_redirect(client, "shared", OLD)
            self.assert_redirect(client, code, NEW)

        # Start a different process with the same database.
        with self.server() as client:
            self.assertEqual([r["short_code"] for r in client.get("/analytics").json()], [code])
            self.assert_redirect(client, "shared", OLD)
            self.assert_redirect(client, code, NEW)
            missing = client.get("/never-created")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["detail"], "Short URL not found")

    def test_legacy_schema_and_cached_dashboard(self):
        with self.engine.begin() as db:
            db.exec_driver_sql("""
                CREATE TABLE urls (
                    id INTEGER PRIMARY KEY, original_url VARCHAR NOT NULL,
                    short_code VARCHAR UNIQUE NOT NULL, clicks INTEGER,
                    safety_status VARCHAR, safety_reason VARCHAR
                )
            """)
            db.exec_driver_sql("""
                INSERT INTO urls VALUES
                    (7, 'https://example.test/legacy', 'legacy', 42, 'Safe', 'prior verdict')
            """)
        with self.server() as client:
            self.assertEqual(client.get("/analytics").json(), [{
                "id": 7, "original_url": "https://example.test/legacy", "short_code": "legacy",
                "clicks": 42, "safety_status": "Safe", "safety_reason": "prior verdict",
                "hidden": False,
            }])
            self.assertEqual(client.delete("/clear-all", headers=ADMIN).status_code, 200)
            self.assertEqual(client.get("/analytics").json(), [])
            self.assert_redirect(client, "legacy", "https://example.test/legacy")
        with self.engine.connect() as db:
            row = db.exec_driver_sql("SELECT hidden, clicks, safety_reason FROM urls").one()
            self.assertEqual(tuple(row), (True, 43, "prior verdict"))
