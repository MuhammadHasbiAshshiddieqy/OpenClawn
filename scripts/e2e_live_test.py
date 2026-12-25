"""Live end-to-end verification harness against a real uvicorn (uvloop + httptools) server.

Spawns two isolated live server processes against temporary SQLite databases:
  - Scenario A: default localhost mode (routes, gzip/ETag/304, i18n leak check,
    Bot Builder CRUD + TOML export, Policy simulator, Memory L2 CRUD,
    Settings KV cache live consistency, 30-request concurrent burst).
  - Scenario B: hardened auth + form CSRF + JSON X-CSRF-Token + Bearer metrics token
    + public A2A agent card.

Always cleans up server processes, temp DBs, and any `roles/e2e-*` test bot in `finally`.
"""

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from infra.version import APP_VERSION

ROOT = Path(__file__).resolve().parent.parent
ROLES_DIR = ROOT / "roles"
TEST_BOT_SLUG = "e2e-tester"

GET_200_ROUTES = (
    "/",
    "/bots",
    "/bots/list",
    "/prompts",
    "/prompts/list",
    "/tasks",
    "/tasks/list",
    "/approvals/center",
    "/approvals/summary",
    "/policy",
    "/studio",
    "/studio/roles",
    "/studio/manifest.yaml",
    "/admin/users",
    "/mcp",
    "/tools",
    "/tools/list",
    "/memory/facts",
    "/skills",
    "/skills/export?role=dev",
    "/skills/export?role=dev&format=skillmd",
    "/evals",
    "/evals/runs",
    "/triggers",
    "/notifications/list",
    "/control/status",
    "/tasks/checkpoints",
    "/compliance/agbom",
    "/compliance/report",
    "/autopilots",
    "/activity",
    "/conversations",
    "/metrics",
    "/metrics/trends",
    "/metrics/budget",
    "/events/stream?once=1",
    "/metrics/otel",
    "/metrics/prometheus",
    "/metrics/cost-savings",
    "/metrics/roles",
    "/metrics/identities",
    "/router",
    "/settings",
    "/.well-known/agent.json",
    "/v1/models",
)

RAW_I18N_KEY_RE = re.compile(
    r">\s*(?:bots|policy|nav|tasks|approvals|index|metrics|settings|studio|memory|skills|autopilots|activity|conversations|router|login|error|tools|vault|models|guardrails|budget|cmd|evals|triggers|control|compliance)\.[a-z0-9_]+\s*<"
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_server(port: int, extra_env: dict[str, str]) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env.update(extra_env)
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "web.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--loop",
        "uvloop",
        "--http",
        "httptools",
        "--ws",
        "none",
        "--log-level",
        "warning",
    ]
    return subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


async def _wait_for_health(
    base_url: str, proc: subprocess.Popen[str], timeout: float = 15.0
) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient(base_url=base_url, timeout=2.0) as client:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                _, err = proc.communicate(timeout=2)
                raise RuntimeError(f"uvicorn exited early (code={proc.returncode}): {err}")
            try:
                resp = await client.get("/health")
                if resp.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.15)
    raise RuntimeError(f"Server at {base_url} did not become healthy within {timeout}s")


def _stop_server(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def _assert_clean_html(route: str, text: str) -> None:
    assert "fonts.googleapis.com" not in text, f"{route} still links fonts.googleapis.com"
    assert "cdn.jsdelivr.net" not in text, f"{route} still links cdn.jsdelivr.net"
    assert "/static/style.css" not in text, f"{route} still links /static/style.css"
    assert "/bundle.css" in text, f"{route} missing /bundle.css"
    leaks = RAW_I18N_KEY_RE.findall(text)
    assert not leaks, f"{route} leaked raw i18n keys: {leaks[:5]}"


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


async def run_scenario_a(tmp_dir: str) -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    db_path = str(Path(tmp_dir) / "scenario_a.db")
    anchor_path = str(Path(tmp_dir) / "anchors_a.jsonl")
    proc = _start_server(
        port,
        {
            "OPENCLAWN_DB": db_path,
            "OPENCLAWN_WORKSPACE": tmp_dir,
            "OPENCLAWN_AUDIT_ANCHOR_PATH": anchor_path,
            "OPENCLAWN_AUTH_TOKEN": "",
            "OPENCLAWN_METRICS_TOKEN": "",
            "OPENCLAWN_A2A_TOKEN": "",
            "OPENCLAWN_OIDC_ISSUER": "",
            "OPENCLAWN_OIDC_CLIENT_ID": "",
            "OPENCLAWN_OIDC_CLIENT_SECRET": "",
        },
    )
    bot_dir = ROLES_DIR / TEST_BOT_SLUG
    try:
        await _wait_for_health(base_url, proc)
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
            # 1. Health warm cache check
            h1 = await client.get("/health")
            assert h1.status_code == 200 and h1.json()["ok"] is True
            assert h1.json()["database"] == "up"
            assert h1.json()["version"] == APP_VERSION
            t0 = time.perf_counter()
            h2 = await client.get("/health")
            warm_ms = (time.perf_counter() - t0) * 1000
            assert h2.status_code == 200 and h2.json()["ok"] is True

            # 2. Bundle CSS gzip + ETag + 304 + static Cache-Control
            css_gz = await client.get("/bundle.css", headers={"Accept-Encoding": "gzip"})
            assert css_gz.status_code == 200
            assert css_gz.headers.get("content-encoding") == "gzip"
            etag = css_gz.headers["etag"]
            css_raw = await client.get("/bundle.css", headers={"Accept-Encoding": "identity"})
            gz_wire = int(css_gz.headers["content-length"])
            raw_wire = len(css_raw.content)
            ratio = (1.0 - gz_wire / raw_wire) * 100
            assert ratio > 70.0, f"Expected >70% gzip reduction, got {ratio:.1f}%"

            css_304 = await client.get("/bundle.css", headers={"If-None-Match": etag})
            assert css_304.status_code == 304

            for static_js in (
                "/static/chat.js",
                "/static/chat-history.js",
                "/static/marked.min.js",
                "/static/purify.min.js",
            ):
                js_resp = await client.get(static_js)
                assert js_resp.status_code == 200, f"{static_js} returned {js_resp.status_code}"
                assert "max-age=3600" in js_resp.headers.get("cache-control", "")

            # 3. Full route sweep + HTML/i18n audit
            for route in GET_200_ROUTES:
                r = await client.get(route)
                assert r.status_code == 200, f"{route} returned {r.status_code}: {r.text[:200]}"
                if "text/html" in r.headers.get("content-type", ""):
                    _assert_clean_html(route, r.text)

            r404 = await client.get("/nonexistent-e2e-page")
            assert r404.status_code == 404
            _assert_clean_html("/nonexistent-e2e-page", r404.text)

            # 4. Orca Bot Builder CRUD + export TOML
            gen_en = await client.post(
                "/bots/generate", json={"prompt": "Create a SQL data analytics copilot"}
            )
            assert gen_en.status_code == 200 and gen_en.json()["ok"] is True

            gen_id = await client.post(
                "/bots/generate",
                json={"prompt": "Buatkan auditor keamanan read-only — jangan edit file"},
            )
            assert gen_id.status_code == 200
            gen_bot = gen_id.json()["bot"]
            assert "shell_run" not in gen_bot["tools"]
            assert "file_write" not in gen_bot["tools"]

            cr = await client.post(
                "/bots/create",
                data={
                    "slug": TEST_BOT_SLUG,
                    "name": "E2E Tester",
                    "description": "Initial live E2E bot",
                    "color": "#14b8a6",
                    "system_prompt": "Verify live endpoints.",
                    "tools": ["file_read", "list_dir"],
                    "prefer_local": "1",
                    "policy_preset": "readonly",
                },
                headers={"Accept": "application/json"},
            )
            assert cr.status_code == 200 and cr.json()["bot"]["slug"] == TEST_BOT_SLUG

            for check_route in ("/", "/bots/list", "/studio/roles", "/.well-known/agent.json"):
                resp = await client.get(check_route)
                assert resp.status_code == 200
                assert TEST_BOT_SLUG in resp.text, f"{TEST_BOT_SLUG} missing from {check_route}"

            exp = await client.get(f"/bots/{TEST_BOT_SLUG}/export")
            assert exp.status_code == 200
            assert tomllib.loads(exp.text)["meta"]["name"] == "E2E Tester"

            up = await client.post(
                f"/bots/{TEST_BOT_SLUG}/update",
                data={
                    "name": "E2E Tester",
                    "description": "Updated live E2E bot",
                    "color": "#06b6d4",
                    "system_prompt": "Verify live endpoints v2.",
                    "tools": ["file_read"],
                    "policy_preset": "readonly",
                },
                headers={"Accept": "application/json"},
            )
            assert up.status_code == 200
            assert up.json()["bot"]["description"] == "Updated live E2E bot"

            deny_del = await client.post("/bots/dev/delete", headers={"Accept": "application/json"})
            assert deny_del.status_code == 400

            ok_del = await client.post(
                f"/bots/{TEST_BOT_SLUG}/delete", headers={"Accept": "application/json"}
            )
            assert ok_del.status_code == 200 and ok_del.json()["ok"] is True
            assert not bot_dir.exists(), "Test bot directory still exists after delete"

            # 5. Policy simulator live
            p_allow = await client.post(
                "/policy/simulate",
                json={"role": "dev", "tool_name": "file_read", "tool_input": {"path": "README.md"}},
            )
            assert p_allow.status_code == 200
            assert p_allow.json()["effective_decision"] == "allow"

            p_appr = await client.post(
                "/policy/simulate",
                json={"role": "dev", "tool_name": "code_run", "tool_input": {"code": "print(1)"}},
            )
            assert p_appr.status_code == 200
            assert p_appr.json()["effective_decision"] == "require_approval"

            p_deny = await client.post(
                "/policy/simulate",
                json={"role": "pm", "tool_name": "shell_run", "tool_input": {"command": "ls"}},
            )
            assert p_deny.status_code == 200
            assert p_deny.json()["effective_decision"] == "deny"

            p_trav = await client.post(
                "/policy/simulate",
                json={"role": "../etc", "tool_name": "file_read", "tool_input": {}},
            )
            assert p_trav.status_code == 400

            # 6. Memory L2 live CRUD
            mf = await client.post(
                "/memory/facts",
                data={"role": "dev", "fact": "E2E live verification fact", "importance": "4"},
                headers={"Accept": "application/json"},
            )
            assert mf.status_code == 200 and mf.json()["ok"] is True
            facts_res = await client.get("/memory/facts")
            assert facts_res.status_code == 200
            facts = facts_res.json().get("facts", [])
            matched = [f for f in facts if "E2E live verification fact" in f.get("fact", "")]
            assert matched, "Inserted memory fact not found"
            del_res = await client.post(
                "/memory/facts/delete",
                data={"fact_id": str(matched[0]["id"])},
                headers={"Accept": "application/json"},
            )
            assert del_res.status_code == 200 and del_res.json()["ok"] is True
            facts_after = (await client.get("/memory/facts")).json().get("facts", [])
            assert not any("E2E live verification fact" in f.get("fact", "") for f in facts_after)

            # 7. Settings KV cache live consistency
            s_id = await client.post("/settings", data={"ui_locale": "id"}, follow_redirects=False)
            assert s_id.status_code in (200, 303)
            home_id = await client.get("/")
            assert 'lang="id"' in home_id.text

            s_en = await client.post("/settings", data={"ui_locale": "en"}, follow_redirects=False)
            assert s_en.status_code in (200, 303)
            home_en = await client.get("/")
            assert 'lang="en"' in home_en.text

            # 7b. Skill CRUD, Custom Tool CRUD + SSRF dry-run, Guardrails & Budget UI
            sk_ok = await client.post(
                "/skills/create",
                data={
                    "role": "dev",
                    "skill_name": "E2E Skill Check",
                    "skill_content": "Always run tests before shipping.",
                    "status": "draft",
                },
                headers={"Accept": "application/json"},
            )
            assert sk_ok.status_code == 200
            sk_id = sk_ok.json()["skill"]["id"]
            assert (
                await client.post(
                    f"/skills/{sk_id}/status",
                    data={"status": "active"},
                    headers={"Accept": "application/json"},
                )
            ).status_code == 200
            assert (
                await client.post(f"/skills/{sk_id}/delete", headers={"Accept": "application/json"})
            ).status_code == 200

            ct_ok = await client.post(
                "/tools/create",
                data={
                    "name": "e2e_probe",
                    "description": "E2E SSRF dry-run check",
                    "method": "GET",
                    "url_template": "http://127.0.0.1:9000/secret",
                    "headers_json": "{}",
                    "params_schema_json": '{"type":"object","properties":{}}',
                    "allowed_roles": ["dev"],
                    "requires_approval": "1",
                },
                headers={"Accept": "application/json"},
            )
            assert ct_ok.status_code == 200
            ct_id = ct_ok.json()["tool"]["id"]
            ct_test = await client.post(
                f"/tools/{ct_id}/test",
                json={"sample_input": {}, "execute": False},
            )
            assert ct_test.status_code == 400 and ct_test.json().get("ssrf_blocked") is True
            assert (
                await client.post(f"/tools/{ct_id}/delete", headers={"Accept": "application/json"})
            ).status_code == 200

            gr_res = await client.post(
                "/settings/guardrails",
                data={"rail_prompt_injection": "1", "rail_prompt_leak": "1", "rail_pii": "1"},
                headers={"Accept": "application/json"},
            )
            assert gr_res.status_code == 200 and all(gr_res.json()["enabled"].values())
            bd_res = await client.post(
                "/settings/budget",
                data={"daily_budget_usd": "3.00", "soft_warn_pct": "80", "budget_hard_stop": "1"},
                headers={"Accept": "application/json"},
            )
            assert bd_res.status_code == 200 and bd_res.json()["budget"]["daily_budget_usd"] == 3.0
            await client.post(
                "/settings/budget",
                data={"action": "reset"},
                headers={"Accept": "application/json"},
            )

            # 7c. Q1-Q4 2027 roadmap & Loops 2-10 live smoke checks
            ev_run = await client.post(
                "/evals/run", json={}, headers={"Accept": "application/json"}
            )
            ev_payload = ev_run.json()
            assert ev_run.status_code == 200 and ev_payload["ok"] is True
            run_id = ev_payload["run_id"]
            ev_detail = await client.get(f"/evals/runs/{run_id}")
            assert ev_detail.status_code == 200
            assert ev_detail.json()["run"]["cases"], "Expected non-empty eval cases"

            sm = await client.get("/skills/export?role=dev&format=skillmd")
            assert sm.status_code == 200 and sm.text.startswith("---\n")

            ks_on = await client.post("/control/kill-switch", json={"enabled": True})
            assert ks_on.status_code == 200 and ks_on.json()["kill_switch"] is True
            ks_off = await client.post("/control/kill-switch", json={"enabled": False})
            assert ks_off.status_code == 200 and ks_off.json()["kill_switch"] is False

            # Scoped NHI agent token mint + persistent revoke
            tok_mint = await client.post(
                "/studio/agent-token",
                data={"role": "dev", "ttl_sec": "900"},
                headers={"Accept": "application/json"},
            )
            assert tok_mint.status_code == 200
            mint_body = tok_mint.json()
            assert mint_body["ok"] is True
            minted_token = mint_body["token"]
            assert minted_token.startswith("agt_") and mint_body["claims"]["jti"]
            tok_rev = await client.post(
                "/studio/agent-token/revoke",
                data={"token": minted_token},
                headers={"Accept": "application/json"},
            )
            assert tok_rev.status_code == 200 and tok_rev.json()["ok"] is True

            card = await client.get("/.well-known/agent.json")
            assert card.status_code == 200 and card.json()["version"] == APP_VERSION

            agbom = await client.get("/compliance/agbom")
            assert agbom.status_code == 200
            agbom_body = agbom.json()
            assert agbom_body["app_version"] == APP_VERSION
            assert "hard_stop" in agbom_body["budget"]
            assert agbom_body["signature"]["alg"] == "HMAC-SHA256"
            assert agbom_body["signature"]["value"]

            # 8. 30-request concurrent burst
            burst_routes = ["/", "/bots/list", "/tasks/list", "/health", "/bundle.css", "/metrics"]

            async def _hit(idx: int) -> tuple[int, float]:
                target = burst_routes[idx % len(burst_routes)]
                start = time.perf_counter()
                r = await client.get(target, headers={"Accept-Encoding": "gzip"})
                return r.status_code, (time.perf_counter() - start) * 1000.0

            results = await asyncio.gather(*[_hit(i) for i in range(30)])
            codes = [c for c, _ in results]
            latencies = [ms for _, ms in results]
            assert all(c == 200 for c in codes), f"Burst had non-200 status codes: {codes}"

            print(
                f"[Scenario A PASS] {len(GET_200_ROUTES)} routes OK | "
                f"health warm={warm_ms:.2f}ms | css gzip={ratio:.1f}% | "
                f"burst30 p50={_percentile(latencies, 50):.2f}ms "
                f"p95={_percentile(latencies, 95):.2f}ms max={max(latencies):.2f}ms"
            )
    finally:
        if bot_dir.exists():
            shutil.rmtree(bot_dir)
        _stop_server(proc)


async def run_scenario_b(tmp_dir: str) -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    db_path = str(Path(tmp_dir) / "scenario_b.db")
    anchor_path = str(Path(tmp_dir) / "anchors_b.jsonl")
    proc = _start_server(
        port,
        {
            "OPENCLAWN_DB": db_path,
            "OPENCLAWN_WORKSPACE": tmp_dir,
            "OPENCLAWN_AUDIT_ANCHOR_PATH": anchor_path,
            "OPENCLAWN_AUTH_TOKEN": "e2e-secret-token",
            "OPENCLAWN_METRICS_TOKEN": "e2e-metrics-tok",
            "OPENCLAWN_A2A_TOKEN": "e2e-a2a-tok",
            "OPENCLAWN_OIDC_ISSUER": "",
            "OPENCLAWN_OIDC_CLIENT_ID": "",
            "OPENCLAWN_OIDC_CLIENT_SECRET": "",
        },
    )
    try:
        await _wait_for_health(base_url, proc)
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
            # 1. Unauthenticated access guards
            r_home = await client.get("/", follow_redirects=False)
            assert r_home.status_code == 303 and "/login" in r_home.headers.get("location", "")

            r_login = await client.get("/login")
            assert r_login.status_code == 200
            _assert_clean_html("/login", r_login.text)

            r_css = await client.get("/bundle.css")
            assert r_css.status_code == 200

            r_unauth_post = await client.post("/bots/generate", json={"prompt": "helper"})
            assert r_unauth_post.status_code == 401

            # 2. Bad login vs valid login
            bad_login = await client.post(
                "/login", data={"token": "wrong", "next": "/"}, follow_redirects=False
            )
            assert "openclawn_session" not in bad_login.cookies

            ok_login = await client.post(
                "/login", data={"token": "e2e-secret-token", "next": "/"}, follow_redirects=False
            )
            assert ok_login.status_code == 303
            assert "openclawn_session" in client.cookies
            csrf = client.cookies.get("openclawn_csrf")
            assert csrf

            # 3. Form CSRF enforcement + Starlette body preservation
            no_csrf_form = await client.post(
                "/settings", data={"ui_locale": "id"}, follow_redirects=False
            )
            assert no_csrf_form.status_code == 403

            ok_csrf_form = await client.post(
                "/settings",
                data={"csrf_token": csrf, "ui_locale": "id"},
                follow_redirects=False,
            )
            assert ok_csrf_form.status_code == 303
            home_id = await client.get("/")
            assert home_id.status_code == 200 and 'lang="id"' in home_id.text

            # 4. JSON X-CSRF-Token enforcement
            for route, payload in (
                ("/bots/generate", {"prompt": "helper bot"}),
                (
                    "/policy/simulate",
                    {"role": "dev", "tool_name": "file_read", "tool_input": {"path": "README.md"}},
                ),
            ):
                bad_json = await client.post(route, json=payload)
                assert bad_json.status_code == 403, f"{route} allowed missing X-CSRF-Token"

                ok_json = await client.post(route, json=payload, headers={"X-CSRF-Token": csrf})
                assert ok_json.status_code == 200, f"{route} rejected valid X-CSRF-Token"

            # Restore default English locale for shared PostgreSQL DB runs
            await client.post(
                "/settings",
                data={"csrf_token": csrf, "ui_locale": "en"},
                follow_redirects=False,
            )

            # 5. Bearer-gated metrics endpoints
            for mroute in ("/metrics/otel", "/metrics/prometheus"):
                unauth_m = await client.get(mroute)
                assert unauth_m.status_code == 401
                auth_m = await client.get(
                    mroute, headers={"Authorization": "Bearer e2e-metrics-tok"}
                )
                assert auth_m.status_code == 200

            # 6. Public A2A agent card
            card = await client.get("/.well-known/agent.json")
            assert card.status_code == 200
            card_json = card.json()
            schemes = str(card_json.get("authentication", {}))
            assert "bearer" in schemes.lower() and "sessioncookie" in schemes.lower()

            print(
                "[Scenario B PASS] Auth redirects/401, form CSRF + body replay, "
                "JSON X-CSRF-Token, Bearer metrics, public A2A card OK"
            )
    finally:
        _stop_server(proc)


class _MockOllamaHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002 — stdlib signature
        return

    def _send_ndjson(self, lines: list[dict]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        for item in lines:
            raw = (json.dumps(item) + "\n").encode("utf-8")
            self.wfile.write(raw)
            self.wfile.flush()

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/tags"):
            body = json.dumps(
                {
                    "models": [
                        {"name": "gemma4:e4b"},
                        {"name": "deepseek-r1:latest"},
                        {"name": "qwen3.5:9b"},
                    ]
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        if not self.path.startswith("/api/chat"):
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        messages = payload.get("messages") or []
        sys_text = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
        last_user = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                last_user = str(m.get("content") or "")
                break
        tool_msgs = [m for m in messages if m.get("role") == "tool"]

        if "Generate a JSON object describing a specialized AI bot" in sys_text:
            bot_json = json.dumps(
                {
                    "name": "Live Mock Bot",
                    "slug": "live-mock-bot",
                    "description": "Generated via mock Ollama LLM",
                    "color": "#06b6d4",
                    "system_prompt": "Be accurate and read-only.",
                    "tools": ["file_read", "git_diff", "malicious_fake_tool"],
                    "prefer_local": True,
                    "upgrade_keywords": ["security", "review"],
                    "policy_preset": "readonly",
                }
            )
            self._send_ndjson(
                [
                    {"message": {"role": "assistant", "content": bot_json}, "done": False},
                    {
                        "message": {"role": "assistant", "content": ""},
                        "done": True,
                        "prompt_eval_count": 40,
                        "eval_count": 35,
                    },
                ]
            )
            return

        if "e2e_note.txt" in last_user:
            if not tool_msgs:
                self._send_ndjson(
                    [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "function": {
                                            "name": "file_read",
                                            "arguments": {"path": "e2e_note.txt"},
                                        }
                                    }
                                ],
                            },
                            "done": True,
                            "prompt_eval_count": 45,
                            "eval_count": 12,
                        }
                    ]
                )
                return
            tool_content = str(tool_msgs[-1].get("content") or "")
            self._send_ndjson(
                [
                    {
                        "message": {
                            "role": "assistant",
                            "content": f"Read verified: {tool_content}",
                        },
                        "done": False,
                    },
                    {
                        "message": {"role": "assistant", "content": ""},
                        "done": True,
                        "prompt_eval_count": 80,
                        "eval_count": 20,
                    },
                ]
            )
            return

        if "e2e_trigger_code_run" in last_user:
            if not tool_msgs:
                self._send_ndjson(
                    [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "function": {
                                            "name": "code_run",
                                            "arguments": {"code": "print(42)"},
                                        }
                                    }
                                ],
                            },
                            "done": True,
                            "prompt_eval_count": 42,
                            "eval_count": 10,
                        }
                    ]
                )
                return
            self._send_ndjson(
                [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Understood, code execution was rejected safely.",
                        },
                        "done": False,
                    },
                    {
                        "message": {"role": "assistant", "content": ""},
                        "done": True,
                        "prompt_eval_count": 68,
                        "eval_count": 14,
                    },
                ]
            )
            return

        self._send_ndjson(
            [
                {
                    "message": {"role": "assistant", "thinking": "Analyzing request..."},
                    "done": False,
                },
                {
                    "message": {"role": "assistant", "content": "Hello from live "},
                    "done": False,
                },
                {
                    "message": {"role": "assistant", "content": "mock Ollama! **Verified**."},
                    "done": False,
                },
                {
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "prompt_eval_count": 32,
                    "eval_count": 14,
                },
            ]
        )


def _start_mock_ollama() -> tuple[ThreadingHTTPServer, str]:
    port = _free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), _MockOllamaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _parse_sse_block(lines: list[str]) -> tuple[str, str] | None:
    ev_name = ""
    data_lines: list[str] = []
    for raw in lines:
        if raw.startswith(":"):
            continue
        if raw.startswith("event:"):
            ev_name = raw[6:].strip()
        elif raw.startswith("data:"):
            data_lines.append(raw[5:].strip())
    if not ev_name and not data_lines:
        return None
    return ev_name or "message", "\n".join(data_lines)


async def _consume_sse(
    client: httpx.AsyncClient,
    url: str,
    data: dict,
    headers: dict[str, str] | None = None,
    on_event=None,
) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    buf: list[str] = []
    async with client.stream("POST", url, data=data, headers=headers or {}) as resp:
        assert resp.status_code == 200, f"{url} returned {resp.status_code}"
        assert "text/event-stream" in resp.headers.get("content-type", "")
        assert resp.headers.get("content-encoding") != "gzip", "SSE must not be gzipped!"
        async for line in resp.aiter_lines():
            if line == "":
                parsed = _parse_sse_block(buf)
                buf = []
                if parsed is not None:
                    events.append(parsed)
                    if on_event is not None:
                        await on_event(*parsed)
            else:
                buf.append(line)
    if buf:
        parsed = _parse_sse_block(buf)
        if parsed is not None:
            events.append(parsed)
            if on_event is not None:
                await on_event(*parsed)
    return events


async def run_scenario_c(tmp_dir: str) -> None:
    mock_server, mock_url = _start_mock_ollama()
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    db_path = str(Path(tmp_dir) / "scenario_c.db")
    anchor_path = str(Path(tmp_dir) / "anchors_c.jsonl")
    note_path = Path(tmp_dir) / "e2e_note.txt"
    note_path.write_text("OPENCLAWN_LIVE_SECRET_9942", encoding="utf-8")

    proc = _start_server(
        port,
        {
            "OPENCLAWN_DB": db_path,
            "OPENCLAWN_WORKSPACE": tmp_dir,
            "OPENCLAWN_AUDIT_ANCHOR_PATH": anchor_path,
            "OLLAMA_BASE": mock_url,
            "ANTHROPIC_API_KEY": "",
            "GOOGLE_API_KEY": "",
            "OPENCLAWN_AUTH_TOKEN": "",
            "OPENCLAWN_METRICS_TOKEN": "",
            "OPENCLAWN_A2A_TOKEN": "e2e-a2a-tok",
            "OPENCLAWN_OIDC_ISSUER": "",
            "OPENCLAWN_OIDC_CLIENT_ID": "",
            "OPENCLAWN_OIDC_CLIENT_SECRET": "",
        },
    )
    try:
        await _wait_for_health(base_url, proc)
        async with httpx.AsyncClient(base_url=base_url, timeout=20.0) as client:
            # 1. Health sees mock Ollama as UP
            health = (await client.get("/health")).json()
            assert health["ok"] is True and health["ollama"] == "up", f"health={health}"

            # 2. Single-agent SSE + evidence + feedback + session history CRUD
            run_sfx = uuid.uuid4().hex[:8]
            sid1 = f"e2e-sse-session-{run_sfx}"
            a2a_task_id = f"e2e-a2a-task-{run_sfx}"
            evs1 = await _consume_sse(
                client,
                "/chat/stream",
                data={"role": "pm", "session_id": sid1, "message": "Hello live test"},
                headers={"Accept-Encoding": "gzip"},
            )
            statuses1 = [json.loads(d) for e, d in evs1 if e == "status"]
            thinking1 = "".join(json.loads(d) for e, d in evs1 if e == "thinking")
            tokens1 = "".join(json.loads(d) for e, d in evs1 if e == "token")
            usage1 = [json.loads(d) for e, d in evs1 if e == "usage"]
            assert any(s.get("text") == "routing" for s in statuses1)
            assert not any(e == "error" for e, _ in evs1), f"Unexpected SSE error in evs1: {evs1}"
            assert "Analyzing" in thinking1
            assert "Hello from live mock Ollama! **Verified**." == tokens1
            assert usage1 and isinstance(usage1[-1].get("event_id"), int)
            assert usage1[-1]["tokens_in"] > 0 and usage1[-1]["tokens_out"] > 0
            assert any(e == "done" and d == "[DONE]" for e, d in evs1)

            event_id = usage1[-1]["event_id"]
            ev_resp = await client.get(f"/evidence/{event_id}")
            assert ev_resp.status_code == 200
            ev_data = ev_resp.json()["evidence"]
            assert ev_data and ev_data.get("policy") and ev_data.get("guardrail")

            fb = await client.post(f"/feedback/{event_id}", data={"rating": "5"})
            assert fb.status_code == 200 and fb.json()["rating"] == 5

            sessions = (await client.get("/chat-sessions")).json()["sessions"]
            assert any(s["session_id"] == sid1 for s in sessions)
            turns = (await client.get(f"/chat-sessions/{sid1}/turns")).json()["turns"]
            assert len(turns) >= 2
            del_s = await client.delete(f"/chat-sessions/{sid1}")
            assert del_s.status_code == 200
            sessions_after = (await client.get("/chat-sessions")).json()["sessions"]
            assert not any(s["session_id"] == sid1 for s in sessions_after)

            # 3. Live tool execution over SSE (file_read)
            sid2 = "e2e-tool-session-2"
            evs2 = await _consume_sse(
                client,
                "/chat/stream",
                data={"role": "dev", "session_id": sid2, "message": "Please read e2e_note.txt"},
            )
            statuses2 = [json.loads(d) for e, d in evs2 if e == "status"]
            tokens2 = "".join(json.loads(d) for e, d in evs2 if e == "token")
            assert any(
                s.get("text") == "tool" and "file_read" in (s.get("detail") or "")
                for s in statuses2
            )
            assert not any(e == "error" for e, _ in evs2), f"Unexpected SSE error in evs2: {evs2}"
            assert "OPENCLAWN_LIVE_SECRET_9942" in tokens2, f"tokens2={tokens2!r}"

            # 4. Live HITL approval pause -> inspect -> reject -> resume over SSE
            approval_seen: dict[str, str] = {}

            async def _on_approval_event(ev_name: str, data_str: str) -> None:
                if ev_name != "status":
                    return
                payload = json.loads(data_str)
                if payload.get("text") == "approval":
                    aid = payload["approval_id"]
                    approval_seen["id"] = aid
                    approval_seen["preview"] = payload.get("preview") or ""
                    async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as c2:
                        summary = (await c2.get("/approvals/summary")).json()
                        assert summary["live"] >= 1 and summary["total_pending"] >= 1
                        res = await c2.post(
                            "/approve", data={"approval_id": aid, "decision": "reject"}
                        )
                        assert res.status_code == 200 and res.json()["ok"] is True

            evs3 = await _consume_sse(
                client,
                "/chat/stream",
                data={
                    "role": "dev",
                    "session_id": "e2e-hitl-session-3",
                    "message": "Please e2e_trigger_code_run",
                },
                on_event=_on_approval_event,
            )
            tokens3 = "".join(json.loads(d) for e, d in evs3 if e == "token")
            assert approval_seen.get("id"), "HITL approval event never emitted"
            assert "print(42)" in approval_seen["preview"]
            assert "rejected safely" in tokens3
            assert not any(e == "error" for e, _ in evs3), f"Unexpected SSE error in evs3: {evs3}"
            assert any(e == "done" and d == "[DONE]" for e, d in evs3)
            ap_status = (await client.get(f"/approval/{approval_seen['id']}")).json()
            assert ap_status["decision"] == "rejected"

            # 5. Live multi-agent pipeline SSE
            evs4 = await _consume_sse(
                client,
                "/converse/stream",
                data={
                    "pattern": "pipeline",
                    "participants": "pm,dev",
                    "message": "Design a small API",
                    "session_id": "e2e-convo-4",
                },
            )
            turn_roles = {json.loads(d)["role"] for e, d in evs4 if e == "turn"}
            token_roles = {json.loads(d)["role"] for e, d in evs4 if e == "token"}
            assert {"pm", "dev"}.issubset(turn_roles), f"turn_roles={turn_roles}"
            assert {"pm", "dev"}.issubset(token_roles), f"token_roles={token_roles}"
            assert not any(e == "error" for e, _ in evs4), f"Unexpected SSE error in evs4: {evs4}"
            assert any(e == "conversation_end" for e, _ in evs4)
            assert any(e == "done" and d == "[DONE]" for e, d in evs4)
            assert (await client.get("/conversations")).status_code == 200
            assert (await client.get("/activity")).status_code == 200

            # 6. Orca Bot Builder LLM mode (mock Ollama JSON + tool sanitization)
            gen_llm = await client.post(
                "/bots/generate",
                json={"prompt": "Create a read-only reviewer", "use_llm": True},
            )
            assert gen_llm.status_code == 200
            bot_llm = gen_llm.json()["bot"]
            assert bot_llm["source"] == "llm"
            assert "file_read" in bot_llm["tools"] and "git_diff" in bot_llm["tools"]
            assert "malicious_fake_tool" not in bot_llm["tools"]

            # 7. A2A Protocol Gateway JSON-RPC 2.0
            a2a_res = await client.post(
                "/a2a/tasks/send",
                headers={"Authorization": "Bearer e2e-a2a-tok"},
                json={
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tasks/send",
                    "params": {
                        "id": a2a_task_id,
                        "role": "dev",
                        "message": {"parts": [{"type": "text", "text": "Ping A2A"}]},
                    },
                },
            )
            assert a2a_res.status_code == 200
            rpc_task = a2a_res.json()["result"]
            assert rpc_task["status"]["state"] == "completed"
            art_text = rpc_task["artifacts"][0]["parts"][0]["text"]
            assert "mock Ollama" in art_text
            get_a2a = await client.get(
                f"/a2a/tasks/{a2a_task_id}",
                headers={"Authorization": "Bearer e2e-a2a-tok"},
            )
            assert get_a2a.status_code == 200
            assert "mock Ollama" in get_a2a.json()["artifacts"][0]["parts"][0]["text"]

            # 8. OTel GenAI, Prometheus & Audit Chain Integrity
            otel = (await client.get("/metrics/otel")).json()
            assert len(otel["recent_spans"]) >= 4
            tok_in_sum = sum(
                p["value"]
                for m in otel["metrics"]
                if m["name"] == "gen_ai.client.token.usage"
                for p in m["data_points"]
                if p["attributes"].get("gen_ai.token.type") == "input"
            )
            assert tok_in_sum > 0

            prom = (await client.get("/metrics/prometheus")).text
            assert "openclawn_routing_events_total" in prom

            audit = (await client.get("/audit/verify")).json()
            assert audit["ok"] is True and audit["checked"] >= 4

            print(
                f"[Scenario C PASS] Mock Ollama UP | SSE+thinking+evidence+feedback OK | "
                f"file_read tool OK | HITL approval pause/reject/resume OK | "
                f"pipeline pm->dev OK | bot LLM sanitize OK | A2A JSON-RPC OK | "
                f"OTel spans={len(otel['recent_spans'])} tok_in={tok_in_sum} | "
                f"audit_chain checked={audit['checked']}"
            )
    finally:
        _stop_server(proc)
        mock_server.shutdown()
        mock_server.server_close()


async def serve_demo() -> None:
    """Start isolated mock Ollama + uvicorn server until terminated (for browser testing)."""
    tmp_dir = tempfile.mkdtemp(prefix="openclawn_demo_")
    mock_server, mock_url = _start_mock_ollama()
    port = int(os.environ.get("OPENCLAWN_DEMO_PORT") or _free_port())
    proc = _start_server(
        port,
        {
            "OPENCLAWN_DB": str(Path(tmp_dir) / "demo.db"),
            "OPENCLAWN_WORKSPACE": tmp_dir,
            "OPENCLAWN_AUDIT_ANCHOR_PATH": str(Path(tmp_dir) / "demo_anchors.jsonl"),
            "OLLAMA_BASE": mock_url,
            "ANTHROPIC_API_KEY": "",
            "GOOGLE_API_KEY": "",
            "OPENCLAWN_AUTH_TOKEN": "",
            "OPENCLAWN_METRICS_TOKEN": "",
            "OPENCLAWN_A2A_TOKEN": "",
            "OPENCLAWN_OIDC_ISSUER": "",
            "OPENCLAWN_OIDC_CLIENT_ID": "",
            "OPENCLAWN_OIDC_CLIENT_SECRET": "",
        },
    )
    try:
        await _wait_for_health(f"http://127.0.0.1:{port}", proc)
        print(f"DEMO_READY http://127.0.0.1:{port}", flush=True)
        while proc.poll() is None:
            await asyncio.sleep(0.5)
    finally:
        _stop_server(proc)
        mock_server.shutdown()
        mock_server.server_close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def main() -> None:
    if "--serve-demo" in sys.argv:
        await serve_demo()
        return
    with tempfile.TemporaryDirectory(prefix="openclawn_e2e_") as tmp_dir:
        await run_scenario_a(tmp_dir)
        await run_scenario_b(tmp_dir)
        await run_scenario_c(tmp_dir)
    print("ALL LIVE E2E SCENARIOS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
