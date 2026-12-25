"""Package 2/4 tests: Multimodal Vision (#5) & OpenAI-Compatible Governed Gateway (#1)."""

from __future__ import annotations

import base64
import json
from dataclasses import replace

import httpx
import pytest

import web.main as wm
from core.agent_loop import AgentEvent
from core.compactor import ContextCompactor
from core.llm_client import (
    to_anthropic_messages,
    to_gemini_contents,
    to_ollama_messages,
    to_openai_messages,
)
from core.vision import (
    MAX_IMAGE_BYTES,
    MAX_IMAGES_PER_TURN,
    extract_openai_content_and_images,
    normalize_images,
)
from infra.database import DatabaseManager
from security.agent_token import issue_agent_token

# Minimal valid 1x1 PNG bytes
_TINY_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


def test_normalize_images_valid_and_data_url_prefix():
    imgs = normalize_images(
        [
            {"name": "../../evil/path/cat.png", "data": f"data:image/png;base64,{_TINY_PNG_B64}"},
            {"mime_type": "image/jpeg", "data": _TINY_PNG_B64},
        ]
    )
    assert len(imgs) == 2
    assert imgs[0]["mime_type"] == "image/png"
    assert imgs[0]["data"] == _TINY_PNG_B64
    assert imgs[0]["name"] == "cat.png"
    assert imgs[1]["mime_type"] == "image/jpeg"
    assert imgs[1]["name"] == "image"


def test_normalize_images_rejections():
    # Unsupported MIME
    with pytest.raises(ValueError, match="Unsupported image MIME"):
        normalize_images([{"mime_type": "image/svg+xml", "data": _TINY_PNG_B64}])

    # Too many images
    with pytest.raises(ValueError, match="Too many images"):
        normalize_images(
            [{"mime_type": "image/png", "data": _TINY_PNG_B64}] * (MAX_IMAGES_PER_TURN + 1)
        )

    # Invalid base64
    with pytest.raises(ValueError, match="Invalid base64"):
        normalize_images([{"mime_type": "image/png", "data": "%%%not-base64%%%"}])

    # Exceeds byte limit
    oversized_b64 = base64.b64encode(b"x" * (MAX_IMAGE_BYTES + 1)).decode("ascii")
    with pytest.raises(ValueError, match="exceeds"):
        normalize_images([{"mime_type": "image/png", "data": oversized_b64}])


def test_extract_openai_content_and_ssrf_block():
    text, images = extract_openai_content_and_images(
        [
            {"type": "text", "text": "Describe this diagram"},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{_TINY_PNG_B64}"},
            },
        ]
    )
    assert text == "Describe this diagram"
    assert len(images) == 1
    assert images[0]["mime_type"] == "image/png"
    assert images[0]["data"] == _TINY_PNG_B64

    # SSRF guard: reject http/https/file URLs
    for bad_url in (
        "https://example.com/image.png",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
    ):
        with pytest.raises(ValueError, match="Only base64 data: URLs"):
            extract_openai_content_and_images(
                [{"type": "image_url", "image_url": {"url": bad_url}}]
            )


def test_all_four_provider_vision_adapters():
    msgs = [
        {"role": "system", "content": "You are helpful."},
        {
            "role": "user",
            "content": "What is in this picture?",
            "images": [{"mime_type": "image/png", "data": _TINY_PNG_B64, "name": "pic.png"}],
        },
    ]

    anthropic = to_anthropic_messages(msgs)
    assert len(anthropic) == 1
    assert anthropic[0]["role"] == "user"
    assert anthropic[0]["content"][0] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": _TINY_PNG_B64},
    }
    assert anthropic[0]["content"][1] == {"type": "text", "text": "What is in this picture?"}

    gemini = to_gemini_contents(msgs)
    assert len(gemini) == 1
    assert gemini[0]["role"] == "user"
    assert gemini[0]["parts"][0] == {"inlineData": {"mimeType": "image/png", "data": _TINY_PNG_B64}}
    assert gemini[0]["parts"][1] == {"text": "What is in this picture?"}

    ollama = to_ollama_messages(msgs)
    assert ollama[1]["role"] == "user"
    assert ollama[1]["content"] == "What is in this picture?"
    assert ollama[1]["images"] == [_TINY_PNG_B64]

    openai = to_openai_messages(msgs)
    assert openai[1]["role"] == "user"
    assert openai[1]["content"] == [
        {"type": "text", "text": "What is in this picture?"},
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{_TINY_PNG_B64}"},
        },
    ]


def test_compactor_estimates_image_tokens():
    comp = ContextCompactor(max_tokens=4000)
    base = comp.estimate_context_tokens([{"role": "user", "content": "hi"}])
    with_img = comp.estimate_context_tokens(
        [
            {
                "role": "user",
                "content": "hi",
                "images": [{"mime_type": "image/png", "data": _TINY_PNG_B64}],
            }
        ]
    )
    assert with_img == base + 256
    # Ensure list-structured multimodal content doesn't crash
    list_est = comp.estimate_context_tokens(
        [{"role": "user", "content": [{"type": "text", "text": "abcdefgh"}]}]
    )
    assert list_est == 2


@pytest.mark.asyncio
async def test_chat_stream_forwards_images_and_rejects_bad_mime(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_chat_vision.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    captured: list[dict] = []

    class FakeAgentLoop:
        def __init__(self, cfg, db=None, approval=None, question_gate=None):
            self.cfg = cfg

        async def run(self, user_message, *, images=None):
            captured.append({"cfg": self.cfg, "message": user_message, "images": images})
            yield AgentEvent(type="token", text="Saw the image!")

    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(wm, "AgentLoop", FakeAgentLoop)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            # Valid image-only message (empty text allowed when image attached)
            resp = await client.post(
                "/chat/stream",
                data={
                    "role": "pm",
                    "session_id": "vis-sess-1",
                    "message": "",
                    "images_json": json.dumps(
                        [{"name": "snap.png", "mime_type": "image/png", "data": _TINY_PNG_B64}]
                    ),
                },
            )
            assert resp.status_code == 200
            assert "Saw the image!" in resp.text
            assert len(captured) == 1
            assert captured[0]["message"] == "Analyze the attached image(s)."
            assert captured[0]["images"][0]["name"] == "snap.png"

            # Ensure base64 image was never written into session_turns or run_checkpoints
            turns = await test_db.fetchall("SELECT content FROM session_turns")
            assert all(_TINY_PNG_B64 not in (r["content"] or "") for r in turns)

            # Invalid MIME rejected with 400
            bad = await client.post(
                "/chat/stream",
                data={
                    "role": "pm",
                    "session_id": "vis-sess-2",
                    "message": "look",
                    "images_json": json.dumps(
                        [{"mime_type": "image/svg+xml", "data": _TINY_PNG_B64}]
                    ),
                },
            )
            assert bad.status_code == 400
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_openai_gateway_models_auth_and_completions(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_openai_gw.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    captured: list[dict] = []

    class FakeAgentLoop:
        def __init__(self, cfg, db=None, approval=None, question_gate=None):
            self.cfg = cfg

        async def run(self, user_message, *, images=None):
            captured.append({"cfg": self.cfg, "message": user_message, "images": images})
            yield AgentEvent(type="token", text="Hello ")
            yield AgentEvent(type="token", text="world!")
            yield AgentEvent(
                type="usage",
                usage={"tokens_in": 12, "tokens_out": 5, "cost_usd": 0.0, "latency_ms": 20},
            )

    orig_cfg = wm.CONFIG
    authed_cfg = replace(
        orig_cfg,
        auth_token="test-master-token",
        session_secret="test-secret-for-nhi",
        a2a_token="test-a2a-token",
    )
    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(wm, "CONFIG", authed_cfg)
    monkeypatch.setattr(wm, "AgentLoop", FakeAgentLoop)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            # Unauthenticated GET /v1/models returns 401 OpenAI JSON (NOT 303 redirect!)
            unauth = await client.get("/v1/models", follow_redirects=False)
            assert unauth.status_code == 401
            assert unauth.json()["error"]["code"] == "unauthorized"

            # Bearer auth_token works on GET /v1/models
            models_resp = await client.get(
                "/v1/models",
                headers={"Authorization": "Bearer test-master-token"},
            )
            assert models_resp.status_code == 200
            model_ids = [m["id"] for m in models_resp.json()["data"]]
            assert "openclawn/pm" in model_ids
            assert "openclawn/dev" in model_ids

            # Non-streaming completion with image_url + security invariants
            comp = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer test-master-token"},
                json={
                    "model": "openclawn/dev",
                    "messages": [
                        {"role": "system", "content": "Be brief."},
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "Inspect this"},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:image/png;base64,{_TINY_PNG_B64}"},
                                },
                            ],
                        },
                    ],
                    "stream": False,
                },
            )
            assert comp.status_code == 200
            data = comp.json()
            assert data["object"] == "chat.completion"
            assert data["model"] == "openclawn/dev"
            assert data["choices"][0]["message"]["content"] == "Hello world!"
            assert data["usage"] == {
                "prompt_tokens": 12,
                "completion_tokens": 5,
                "total_tokens": 17,
            }
            assert captured[-1]["cfg"].autopilot is True
            assert captured[-1]["cfg"].trust_mode is False
            assert captured[-1]["images"][0]["mime_type"] == "image/png"
            assert "Be brief." in captured[-1]["message"]

            # Streaming SSE completion ending with [DONE]
            stream_resp = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer test-a2a-token"},
                json={
                    "model": "openclawn/pm",
                    "messages": [{"role": "user", "content": "Hi"}],
                    "stream": True,
                    "stream_options": {"include_usage": True},
                },
            )
            assert stream_resp.status_code == 200
            assert "text/event-stream" in stream_resp.headers["content-type"]
            assert "Hello " in stream_resp.text
            assert "world!" in stream_resp.text
            assert '"total_tokens": 17' in stream_resp.text
            assert stream_resp.text.strip().endswith("data: [DONE]")

            # Scoped NHI agent token role enforcement
            nhi_token, _claims = issue_agent_token(
                authed_cfg.session_secret,
                user_id="42",
                role="dev",
                agent_identity="agent:dev",
                allowed_tools=["read_file"],
            )
            denied = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {nhi_token}"},
                json={
                    "model": "openclawn/pm",
                    "messages": [{"role": "user", "content": "Hi"}],
                },
            )
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "role_forbidden"

            allowed = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {nhi_token}"},
                json={
                    "model": "openclawn/dev",
                    "messages": [{"role": "user", "content": "Hi"}],
                },
            )
            assert allowed.status_code == 200
            assert captured[-1]["cfg"].allowed_tools_override == frozenset({"read_file"})

            # SSRF image_url blocked with 400
            ssrf = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer test-master-token"},
                json={
                    "model": "openclawn/dev",
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image_url",
                                    "image_url": {"url": "http://169.254.169.254/latest"},
                                }
                            ],
                        }
                    ],
                },
            )
            assert ssrf.status_code == 400
    finally:
        await test_db.close()
