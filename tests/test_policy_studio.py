"""Test Policy Engine UI, Dry-Run Simulator, and Soul/Role Studio (P1 #5, #6)."""

import asyncio
import importlib

import pytest

from security.policy_engine import evaluate_tool_policy


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("OPENCLAWN_DB", str(db_file))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("OPENCLAWN_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("OPENCLAWN_OIDC_ISSUER", raising=False)
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    with TestClient(web_main.app) as c:
        yield c


def test_evaluate_tool_policy_cases():
    unknown_role = evaluate_tool_policy("../evil", "file_read", {})
    assert unknown_role["ok"] is False
    assert unknown_role["effective_decision"] == "deny"

    unknown_tool = evaluate_tool_policy("dev", "no_such_tool", {})
    assert unknown_tool["effective_decision"] == "deny"

    allow = evaluate_tool_policy("dev", "file_read", {"path": "README.md"})
    assert allow["effective_decision"] == "allow"

    approval = evaluate_tool_policy("dev", "code_run", {"code": "print(1)"})
    assert approval["effective_decision"] == "require_approval"


def test_policy_page_and_simulate_endpoint(client):
    assert client.get("/policy").status_code == 200

    res = client.post(
        "/policy/simulate",
        json={"role": "dev", "tool_name": "file_read", "tool_input": {"path": "a.py"}},
    )
    assert res.status_code == 200
    assert res.json()["effective_decision"] == "allow"

    bad = client.post(
        "/policy/simulate",
        json={"role": "../../etc", "tool_name": "file_read", "tool_input": {}},
    )
    assert bad.status_code == 400
    assert bad.json()["effective_decision"] == "deny"


def test_policy_apply_yaml_dry_run(client):
    manifest = "team:\n  dev:\n    policy: {}\n"
    resp = client.post(
        "/policy/apply-yaml",
        data={"manifest_yaml": manifest, "dry_run": "1"},
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "dry_run": True, "roles": ["dev"]}


def test_studio_page_roles_and_manifest(client):
    from tools import TOOL_REGISTRY

    studio_resp = client.get("/studio")
    assert studio_resp.status_code == 200
    assert f"{len(TOOL_REGISTRY)} / {len(TOOL_REGISTRY)}" in studio_resp.text
    assert f"{len(TOOL_REGISTRY) + 1} / {len(TOOL_REGISTRY)}" not in studio_resp.text

    roles_resp = client.get("/studio/roles")
    assert roles_resp.status_code == 200
    data = roles_resp.json()

    assert len(data["all_tools"]) == len(TOOL_REGISTRY)
    dev = [r for r in data["roles"] if r["role"] == "dev"][0]
    assert dev["identity"].startswith("dev@")
    assert len(dev["config_hash"]) == 64
    assert dev["builtin_tools_count"] == len(TOOL_REGISTRY)
    assert "mcp__connector__*" in dev["mcp_patterns"]

    manifest_resp = client.get("/studio/manifest.yaml")
    assert manifest_resp.status_code == 200
    assert "team:" in manifest_resp.text


def test_policy_and_studio_admin_gates(tmp_path, monkeypatch):
    from tests.test_rbac_web import _bootstrap_admin_and_get_id, _login_via_oidc, _make_client_oidc

    with _make_client_oidc(tmp_path, monkeypatch) as c:
        asyncio.run(_bootstrap_admin_and_get_id())
        _login_via_oidc(c, "user-bob")
        csrf = c.cookies.get("openclawn_csrf")
        assert c.get("/studio/manifest.yaml").status_code == 403
        assert (
            c.post(
                "/policy/apply-yaml",
                data={"manifest_yaml": "team: {}", "csrf_token": csrf},
            ).status_code
            == 403
        )
