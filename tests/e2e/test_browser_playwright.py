"""Browser E2E smoke test using Playwright against a real OpenClawn server + mock Ollama.

Cleanly skipped locally when `playwright` is not installed; runs in CI `browser-e2e` job.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parent.parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _MockOllamaHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/tags"):
            body = json.dumps({"models": [{"name": "gemma4:e4b"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            payload = {}
        messages = payload.get("messages") or []
        last_user = ""
        has_tool_result = False
        for m in messages:
            if m.get("role") == "user":
                last_user = str(m.get("content") or "")
            if m.get("role") == "tool":
                has_tool_result = True

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()

        if "judul" in last_user.lower() or "title" in last_user.lower():
            reply = "Mock Title"
        elif "write_probe" in last_user and not has_tool_result:
            frame = {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "file_write",
                                "arguments": {"path": "pw_probe.txt", "content": "hello-pw"},
                            }
                        }
                    ],
                },
                "done": False,
            }
            self.wfile.write((json.dumps(frame) + "\n").encode())
            self.wfile.write(
                (
                    json.dumps({"done": True, "prompt_eval_count": 10, "eval_count": 5}) + "\n"
                ).encode()
            )
            return

        reply = "Playwright tool approved!" if has_tool_result else "Hello from mock Ollama!"
        self.wfile.write(
            (
                json.dumps({"message": {"role": "assistant", "content": reply}, "done": False})
                + "\n"
            ).encode()
        )
        self.wfile.write(
            (json.dumps({"done": True, "prompt_eval_count": 8, "eval_count": 6}) + "\n").encode()
        )


def _wait_health(url: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as r:
                if r.status == 200:
                    return
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    raise TimeoutError(f"Server did not become healthy at {url}")


def test_browser_smoke_chat_approval_sessions_and_palette(tmp_path: Path) -> None:
    ollama_port = _free_port()
    app_port = _free_port()
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir()
    db_file = tmp_path / "pw_test.db"

    ollama = ThreadingHTTPServer(("127.0.0.1", ollama_port), _MockOllamaHandler)
    t = threading.Thread(target=ollama.serve_forever, daemon=True)
    t.start()

    env = {
        **os.environ,
        "OPENCLAWN_DB": str(db_file),
        "OPENCLAWN_WORKSPACE": str(ws_dir),
        "OLLAMA_BASE": f"http://127.0.0.1:{ollama_port}",
        "OPENCLAWN_AUTH_TOKEN": "",
        "OPENCLAWN_SEED_STARTER_SKILLS": "0",
        "OPENCLAWN_DATABASE_URL": "",
        "OPENCLAWN_OIDC_ISSUER": "",
        "OPENCLAWN_OIDC_CLIENT_ID": "",
        "OPENCLAWN_OIDC_CLIENT_SECRET": "",
        "ANTHROPIC_API_KEY": "",
        "GOOGLE_API_KEY": "",
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "web.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(app_port),
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        base_url = f"http://127.0.0.1:{app_port}"
        _wait_health(f"{base_url}/health")

        console_errors: list[str] = []
        page_errors: list[str] = []
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.on(
                "console", lambda m: console_errors.append(m.text) if m.type == "error" else None
            )
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            page.goto(base_url, wait_until="domcontentloaded")
            composer = page.locator("textarea").first
            composer.wait_for(state="visible", timeout=15000)
            page.wait_for_function("() => typeof sendMessage === 'function'", timeout=15000)

            chat_box = page.locator("#chat-box")
            stop_btn = page.locator("#stop-btn")

            # 1. Chat SSE streaming
            composer.fill("Hi mock")
            composer.press("Enter")
            chat_box.get_by_text("Hello from mock Ollama!").wait_for(timeout=15000)
            stop_btn.wait_for(state="hidden", timeout=15000)

            # 2. Inline HITL approval card
            composer.fill("Please run write_probe")
            composer.press("Enter")
            approve_btn = page.locator(".btn-approve").first
            approve_btn.wait_for(timeout=15000)
            approve_btn.click()
            chat_box.get_by_text("Playwright tool approved!").wait_for(timeout=15000)
            stop_btn.wait_for(state="hidden", timeout=15000)

            # 3. Command Palette (Ctrl+K / Cmd+K)
            page.keyboard.press("Control+k")
            palette = page.locator("#cmd-palette")
            if not palette.is_visible():
                page.keyboard.press("Meta+k")
            palette.wait_for(state="visible", timeout=5000)
            page.keyboard.press("Escape")
            palette.wait_for(state="hidden", timeout=5000)

            # 4. Create new session button (if present)
            new_btn = page.locator("#new-chat-btn, .new-chat-btn").first
            if new_btn.count() > 0:
                new_btn.click()

            browser.close()

        assert not page_errors, f"Page errors: {page_errors}"
        assert not console_errors, f"Console errors: {console_errors}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        ollama.shutdown()
