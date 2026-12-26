"""Orca-style Bot Builder + Prompt-to-Bot Generator (tanpa dependency baru).

Mengelola pembuatan/pembaruan/penghapusan bot kustom di `roles/<slug>/soul.toml`
dengan validasi slug ketat (anti path traversal), sanitasi tool terhadap
`TOOL_REGISTRY`, validasi `tomllib.loads()` sebelum tulis atomik, dan proteksi
role bawaan (`pm`, `dev`, `qa`, `data`, `security`).
"""

import json
import os
import re
import shutil
import tempfile
import tomllib
from pathlib import Path

from infra.manifest import generate_policy_toml_block
from roles.registry import available_roles, clear_soul_cache, load_soul
from tools import TOOL_REGISTRY

BUILTIN_ROLES = frozenset({"pm", "dev", "qa", "data", "security"})
_SECURITY_FORBIDDEN_TOOLS = frozenset(
    {
        "shell_run",
        "code_run",
        "file_write",
        "file_edit",
        "file_append",
        "file_delete",
        "file_move",
        "apply_patch",
        "build_sandbox_image",
        "sandbox_persist_enable",
    }
)


def _toml_str(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")


_ALLOWED_MODEL_PROVIDERS = frozenset({"ollama", "anthropic", "gemini", "openai", "openai_compat"})
_STRICT_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
MAX_IMPORT_BYTES = 64 * 1024
_MAX_YAML_NODES = 512


def is_valid_model_pair(provider: str, model: str) -> bool:
    """Validate `(provider, model)` strictly against path/query/control injection."""
    p = (provider or "").strip().lower()
    m = (model or "").strip()
    if p not in _ALLOWED_MODEL_PROVIDERS or not m or len(m) > 100:
        return False
    if ".." in m or not _STRICT_MODEL_ID_RE.match(m):
        return False
    if p == "gemini" and "/" in m:
        return False
    return True


def _clean_avatar(raw: object) -> str:
    val = re.sub(r"[<>&\"'\x00-\x1f\x7f]", "", str(raw or "")).strip()
    return val[:8]


def _clean_starter_prompts(raw: object) -> list[str]:
    items: list[str] = []
    if isinstance(raw, str):
        lines = raw.splitlines()
    elif isinstance(raw, (list, tuple)):
        lines = [str(x) for x in raw]
    else:
        return []
    for line in lines:
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(line)).strip()
        if cleaned and cleaned not in items:
            items.append(cleaned[:160])
        if len(items) >= 4:
            break
    return items


def _clean_knowledge_notes(raw: object) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(raw or "")).strip()[:4000]


def _clean_preferred_model(raw: object) -> str:
    val = str(raw or "").strip()
    if not val or ":" not in val:
        return ""
    prov, model = val.split(":", 1)
    prov = prov.strip().lower()
    model = model.strip()
    if not is_valid_model_pair(prov, model):
        return ""
    return f"{prov}:{model}"


def _extract_contract_section(raw_toml: str) -> str:
    lines = raw_toml.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip() == "[contract]":
            start = i
            break
    if start is None:
        return ""
    end = len(lines)
    for i in range(start + 1, len(lines)):
        s = lines[i].strip()
        if s.startswith("[") and s.endswith("]") and not s.startswith("[["):
            end = i
            break
    return "\n".join(lines[start:end]).strip()


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,23}$")
ACCENT_PALETTE = (
    "#5b8af5",
    "#22c55e",
    "#f59e0b",
    "#ec4899",
    "#06b6d4",
    "#a855f7",
    "#f97316",
    "#14b8a6",
)

TOOL_GROUPS: dict[str, tuple[str, ...]] = {
    "files": (
        "list_dir",
        "dir_tree",
        "file_info",
        "file_read",
        "read_many",
        "file_write",
        "file_edit",
        "file_append",
        "apply_patch",
        "file_move",
        "file_delete",
        "set_workdir",
    ),
    "search": ("glob", "grep", "memory_search", "memory_write", "json_query", "csv_query"),
    "web": ("web_search", "web_fetch", "http_request"),
    "git": ("git_status", "git_diff", "git_log"),
    "docs": ("pdf_read", "doc_read", "doc_write", "pdf_write"),
    "utility": ("calc", "diff_text", "datetime_now"),
    "execution": (
        "shell_run",
        "code_run",
        "db_query",
        "build_sandbox_image",
        "sandbox_persist_enable",
    ),
    "agent": ("ask_user", "todo_write", "report_blocker", "task_graph_submit", "spawn_subagent"),
}

_READ_ONLY_TOOLS = frozenset(
    {
        "list_dir",
        "dir_tree",
        "file_info",
        "file_read",
        "read_many",
        "glob",
        "grep",
        "memory_search",
        "json_query",
        "csv_query",
        "web_search",
        "web_fetch",
        "git_status",
        "git_diff",
        "git_log",
        "pdf_read",
        "doc_read",
        "calc",
        "diff_text",
        "datetime_now",
        "ask_user",
        "todo_write",
        "report_blocker",
    }
)

TOOL_PRESETS: dict[str, tuple[str, ...]] = {
    "readonly": tuple(sorted(_READ_ONLY_TOOLS)),
    "researcher": (
        "web_search",
        "web_fetch",
        "pdf_read",
        "file_read",
        "list_dir",
        "grep",
        "memory_search",
        "doc_write",
        "pdf_write",
        "todo_write",
        "ask_user",
        "spawn_subagent",
    ),
    "developer": (
        "glob",
        "grep",
        "list_dir",
        "dir_tree",
        "file_info",
        "set_workdir",
        "file_read",
        "read_many",
        "file_edit",
        "apply_patch",
        "file_write",
        "file_append",
        "file_move",
        "file_delete",
        "doc_read",
        "git_status",
        "git_diff",
        "git_log",
        "shell_run",
        "code_run",
        "web_search",
        "web_fetch",
        "memory_search",
        "memory_write",
        "json_query",
        "csv_query",
        "calc",
        "diff_text",
        "datetime_now",
        "todo_write",
        "ask_user",
        "report_blocker",
        "task_graph_submit",
        "spawn_subagent",
    ),
    "writer": (
        "file_read",
        "file_write",
        "file_edit",
        "file_append",
        "list_dir",
        "glob",
        "grep",
        "pdf_read",
        "doc_write",
        "pdf_write",
        "web_search",
        "web_fetch",
        "memory_search",
        "ask_user",
    ),
    "data_analyst": (
        "file_read",
        "file_info",
        "list_dir",
        "dir_tree",
        "glob",
        "grep",
        "json_query",
        "csv_query",
        "db_query",
        "pdf_read",
        "doc_read",
        "doc_write",
        "pdf_write",
        "code_run",
        "calc",
        "datetime_now",
        "memory_search",
        "memory_write",
        "todo_write",
        "ask_user",
        "spawn_subagent",
    ),
}

POLICY_PRESETS: dict[str, dict] = {
    "standard": {},
    "readonly": {},
    "strict": {
        "http_request": {"approval_required_if": [{"op": "always"}]},
        "file_write": {"deny_if": [{"field": "path", "op": "prefix", "value": "/etc"}]},
    },
}

STARTER_TEMPLATES: list[dict] = [
    {
        "id": "code_reviewer",
        "name": "Code Reviewer",
        "slug": "reviewer",
        "description": "PR review, bug hunting, and refactor feedback",
        "color": "#5b8af5",
        "tools": [
            "list_dir",
            "glob",
            "grep",
            "file_read",
            "read_many",
            "git_status",
            "git_diff",
            "git_log",
            "memory_search",
            "report_blocker",
        ],
        "prefer_local": True,
        "upgrade_keywords": ["security", "concurrency", "architecture", "refactor"],
        "policy_preset": "readonly",
        "system_prompt": "You are a senior code reviewer focused on correctness, security, maintainability, and edge cases. Always read diffs and full context before commenting. Never modify files unless explicitly asked.",
    },
    {
        "id": "research_analyst",
        "name": "Research Analyst",
        "slug": "researcher",
        "description": "Web research, synthesis, and cited briefs",
        "color": "#06b6d4",
        "tools": list(TOOL_PRESETS["researcher"]),
        "prefer_local": False,
        "upgrade_keywords": ["compare", "benchmark", "deep research", "bandingkan"],
        "policy_preset": "standard",
        "system_prompt": "You are a sharp research analyst. Gather evidence from web search and local documents, cross-check claims, distinguish facts from assumptions, and present concise cited briefs.",
    },
    {
        "id": "technical_writer",
        "name": "Technical Writer",
        "slug": "writer",
        "description": "Docs, READMEs, changelogs, and PDF/Word reports",
        "color": "#ec4899",
        "tools": list(TOOL_PRESETS["writer"]),
        "prefer_local": True,
        "upgrade_keywords": ["whitepaper", "spec", "proposal", "dokumen"],
        "policy_preset": "standard",
        "system_prompt": "You are a clear technical writer. Produce crisp, scannable documentation, guides, release notes, and reports grounded in real repository files. Avoid fluff.",
    },
    {
        "id": "data_copilot",
        "name": "Data Copilot",
        "slug": "analyst",
        "description": "SQL checks, JSON analysis, and spreadsheet reports",
        "color": "#14b8a6",
        "tools": list(TOOL_PRESETS["data_analyst"]),
        "prefer_local": False,
        "upgrade_keywords": ["forecast", "statistics", "correlation", "statistik"],
        "policy_preset": "standard",
        "system_prompt": "You are a pragmatic data copilot. Inspect schemas carefully, validate assumptions, run reproducible queries or scripts, and state caveats clearly alongside every metric.",
    },
    {
        "id": "devops_auditor",
        "name": "DevOps Auditor",
        "slug": "devops",
        "description": "Docker, CI/CD, config reviews, and safe automation",
        "color": "#f97316",
        "tools": [
            "list_dir",
            "glob",
            "grep",
            "file_read",
            "git_status",
            "git_diff",
            "git_log",
            "shell_run",
            "report_blocker",
            "todo_write",
        ],
        "prefer_local": True,
        "upgrade_keywords": ["kubernetes", "terraform", "deploy", "incident", "outage"],
        "policy_preset": "strict",
        "system_prompt": "You are a careful DevOps auditor. Check Dockerfiles, CI workflows, environment configs, and deployment risks. Favor read-only inspection and strict approval gates before any change.",
    },
    {
        "id": "blank",
        "name": "Custom Bot",
        "slug": "custom-bot",
        "description": "Start from a clean minimal bot",
        "color": "#a855f7",
        "tools": ["file_read", "list_dir", "grep", "web_search", "memory_search", "ask_user"],
        "prefer_local": True,
        "upgrade_keywords": [],
        "policy_preset": "standard",
        "system_prompt": "You are a helpful specialized assistant. Follow the user's goal concisely and verify facts with available tools before answering.",
    },
]

_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "for",
        "with",
        "that",
        "this",
        "bot",
        "agent",
        "create",
        "make",
        "build",
        "buat",
        "buatkan",
        "bikin",
        "yang",
        "untuk",
        "dan",
        "dengan",
        "saya",
        "aku",
        "bisa",
        "assistant",
        "asisten",
        "helper",
    }
)


def _slugify(raw: str) -> str:
    text = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower())
    text = re.sub(r"-{2,}", "-", text).strip("-_")
    if not text:
        text = "custom-bot"
    if not text[0].isalnum():
        text = "b" + text
    text = text[:24].rstrip("-_")
    if len(text) < 2:
        text = (text + "-bot")[:24]
    return text


def ensure_unique_slug(base_slug: str, roles_dir: str = "roles") -> str:
    slug = _slugify(base_slug)
    existing = available_roles(roles_dir)
    if slug not in existing:
        return slug
    for idx in range(2, 100):
        suffix = f"-{idx}"
        cand = slug[: 24 - len(suffix)].rstrip("-_") + suffix
        if cand not in existing:
            return cand
    return f"bot-{os.urandom(3).hex()}"


def _visible_tool_names(tenant_id: str | None = None) -> list[str]:
    """Return built-in tools plus bare names owned by `tenant_id` (never cross-tenant)."""
    out: set[str] = set()
    for key, tool_obj in TOOL_REGISTRY.items():
        tool_tid = getattr(tool_obj, "tenant_id", None)
        if tool_tid is None and "@" not in key:
            out.add(key)
        elif tenant_id and tool_tid == tenant_id:
            bare = str(getattr(tool_obj, "name", "") or "").strip()
            if bare and "@" not in bare:
                out.add(bare)
    return sorted(out)


def _sanitize_tools(
    tools: list[str] | tuple[str, ...] | None, *, tenant_id: str | None = None
) -> list[str]:
    if tools is None:
        return []
    if not isinstance(tools, (list, tuple)):
        raise ValueError("tools must be a list")
    known = set(_visible_tool_names(tenant_id))
    clean: list[str] = []
    seen: set[str] = set()
    for t in tools:
        name = str(t).strip()
        if not name or name in seen or "@" in name:
            continue
        if name in known or (
            name.startswith("mcp__") and bool(re.fullmatch(r"mcp__[A-Za-z0-9_.-]+", name))
        ):
            seen.add(name)
            clean.append(name)
    return clean


def _clean_upgrade_keywords(raw: object) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError("upgrade_keywords must be a list")
    return [str(k).strip().lower() for k in raw if str(k).strip()]


def _safe_color(color: str) -> str:
    c = (color or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", c):
        return c.lower()
    return ACCENT_PALETTE[0]


def _detect_read_only(prompt_low: str) -> bool:
    markers = (
        "read-only",
        "read only",
        "readonly",
        "hanya baca",
        "jangan edit",
        "jangan ubah",
        "tanpa mengubah",
        "do not modify",
        "don't edit",
        "no write",
        "audit only",
    )
    return any(m in prompt_low for m in markers)


def synthesize_bot_from_prompt(prompt: str) -> dict:
    """Generator deterministik Prompt → Blueprint Bot (EN + ID, offline & instan)."""
    raw = (prompt or "").strip()
    low = raw.lower()
    read_only = _detect_read_only(low)

    if any(
        k in low
        for k in (
            "security",
            "keamanan",
            "vuln",
            "owasp",
            "privacy",
            "privasi",
            "compliance",
            "audit",
        )
    ):
        name, slug, desc, color = (
            "Security Auditor",
            "sec-auditor",
            "Audit keamanan, privasi & risiko konfigurasi",
            "#f59e0b",
        )
        tools = list(TOOL_PRESETS["readonly"])
        upgrade_kw = ["security", "vulnerability", "owasp", "compliance", "keamanan"]
        prefer_local = True
        policy_preset = "strict"
    elif any(
        k in low
        for k in ("sql", "data", "analytics", "analisis", "excel", "csv", "statistik", "metric")
    ):
        name, slug, desc, color = (
            "Data Copilot",
            "data-copilot",
            "Analisis data, SQL & laporan statistik",
            "#14b8a6",
        )
        tools = list(TOOL_PRESETS["data_analyst"])
        upgrade_kw = ["forecast", "statistics", "statistik", "correlation"]
        prefer_local = False
        policy_preset = "standard"
    elif any(
        k in low
        for k in ("research", "riset", "search", "cari", "news", "berita", "paper", "kompetitor")
    ):
        name, slug, desc, color = (
            "Research Bot",
            "research-bot",
            "Riset web, sintesis & ringkasan bersumber",
            "#06b6d4",
        )
        tools = list(TOOL_PRESETS["researcher"])
        upgrade_kw = ["compare", "bandingkan", "deep", "riset"]
        prefer_local = False
        policy_preset = "standard"
    elif any(
        k in low
        for k in (
            "write",
            "writer",
            "docs",
            "readme",
            "blog",
            "copy",
            "tulis",
            "artikel",
            "surat",
            "dokumen",
            "pdf",
        )
    ):
        name, slug, desc, color = (
            "Doc Writer",
            "doc-writer",
            "Dokumentasi, artikel & laporan PDF/Word",
            "#ec4899",
        )
        tools = list(TOOL_PRESETS["writer"])
        upgrade_kw = ["proposal", "whitepaper", "spec", "dokumen"]
        prefer_local = True
        policy_preset = "standard"
    elif any(k in low for k in ("review", "pr", "reviewer", "lint", "qa", "test", "bug")):
        name, slug, desc, color = (
            "Review Bot",
            "review-bot",
            "Review kode, cari bug & validasi kualitas",
            "#5b8af5",
        )
        tools = list(TOOL_PRESETS["readonly"]) + ["git_diff", "git_log", "git_status"]
        upgrade_kw = ["review", "refactor", "race", "security", "bug"]
        prefer_local = True
        policy_preset = "readonly"
    elif any(
        k in low
        for k in (
            "code",
            "dev",
            "backend",
            "frontend",
            "python",
            "rust",
            "go",
            "devops",
            "docker",
            "api",
            "coding",
        )
    ):
        name, slug, desc, color = (
            "Builder Bot",
            "builder-bot",
            "Implementasi kode, refactor & otomasi teknis",
            "#22c55e",
        )
        tools = list(TOOL_PRESETS["developer"])
        upgrade_kw = ["architecture", "arsitektur", "refactor", "deploy", "database"]
        prefer_local = False
        policy_preset = "standard"
    else:
        words = [
            w
            for w in re.findall(r"[a-zA-Z0-9]+", raw)
            if len(w) > 2 and w.lower() not in _STOP_WORDS
        ]
        short = " ".join(words[:2]).title() if words else "Custom Bot"
        name = short[:32]
        slug = _slugify("-".join(words[:2]) if words else "custom-bot")
        desc = (raw[:72] + "…") if len(raw) > 72 else (raw or "Asisten spesialis kustom")
        color = "#a855f7"
        tools = ["file_read", "list_dir", "grep", "web_search", "memory_search", "ask_user"]
        upgrade_kw = [w.lower() for w in words[:4]]
        prefer_local = True
        policy_preset = "standard"

    if read_only:
        tools = [t for t in tools if t in _READ_ONLY_TOOLS]
        policy_preset = "readonly"

    tools = _sanitize_tools(tools)
    goal_line = raw or desc
    system_prompt = (
        f"You are {name}, a specialized AI assistant created for this mission:\n"
        f"{goal_line}\n\n"
        "Operating principles:\n"
        "1. PLAN — break down the user's request clearly before acting.\n"
        "2. ACT — use available tools grounded in real facts instead of guessing.\n"
        "3. VERIFY — review your output for accuracy, safety, and edge cases.\n"
        + (
            "4. READ-ONLY — never mutate files, run code, or execute side-effecting actions.\n"
            if read_only
            else ""
        )
        + "Always reply in the user's language and keep answers crisp and actionable."
    )
    return {
        "name": name,
        "slug": slug,
        "description": desc,
        "color": color,
        "avatar": "",
        "starter_prompts": [
            f"Help me with: {desc[:60]}" if desc else f"What can {name} help with?",
            "Break this task into clear steps and verify risks",
        ],
        "knowledge_notes": "",
        "preferred_model": "",
        "system_prompt": system_prompt,
        "tools": tools,
        "prefer_local": prefer_local,
        "upgrade_keywords": upgrade_kw,
        "policy_preset": policy_preset,
        "source": "heuristic",
    }


def _extract_json_object(text: str) -> dict | None:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            cleaned = "\n".join(lines[1:-1]).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def generate_bot_from_prompt(
    prompt: str,
    llm=None,
    use_llm: bool = True,
    *,
    tenant_id: str | None = None,
) -> dict:
    """Bangun blueprint bot dari deskripsi bahasa alami (LLM → fallback heuristic)."""
    fallback = synthesize_bot_from_prompt(prompt)
    if not use_llm or llm is None or not (prompt or "").strip():
        return fallback

    tool_list = ", ".join(_visible_tool_names(tenant_id))
    sys_msg = (
        "Generate a JSON object describing a specialized AI bot configuration. "
        "Return ONLY valid JSON with keys: name (string), slug (lowercase alphanumeric/hyphen, max 24 chars), "
        "description (short tagline, max 80 chars), color (hex like #5b8af5), "
        "system_prompt (concise actionable instructions), tools (array chosen strictly from: "
        f"{tool_list}), prefer_local (boolean), upgrade_keywords (array of up to 6 lowercase strings), "
        'policy_preset ("standard" | "readonly" | "strict").'
    )
    chunks: list[str] = []
    try:
        async for ch in llm.stream_with_fallback(
            "ollama",
            "gemma4:e4b",
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": prompt}],
            None,
            1024,
        ):
            if getattr(ch, "type", None) == "text":
                chunks.append(ch.text)
    except Exception:  # noqa: BLE001 — fallback ke generator deterministik tanpa crash
        return fallback

    parsed = _extract_json_object("".join(chunks))
    if not parsed:
        return fallback

    raw_tools = parsed.get("tools")
    tools = (
        _sanitize_tools(raw_tools, tenant_id=tenant_id)
        if isinstance(raw_tools, (list, tuple))
        else fallback["tools"]
    ) or fallback["tools"]
    if _detect_read_only(prompt.lower()):
        tools = [t for t in tools if t in _READ_ONLY_TOOLS] or list(TOOL_PRESETS["readonly"])
    preset = str(parsed.get("policy_preset") or fallback["policy_preset"]).strip()
    if preset not in POLICY_PRESETS:
        preset = "standard"

    raw_kw = parsed.get("upgrade_keywords")
    upgrade_kw_src = raw_kw if isinstance(raw_kw, list) else fallback["upgrade_keywords"]

    return {
        "name": str(parsed.get("name") or fallback["name"]).strip()[:40],
        "slug": _slugify(str(parsed.get("slug") or fallback["slug"])),
        "description": str(parsed.get("description") or fallback["description"]).strip()[:96],
        "color": _safe_color(str(parsed.get("color") or fallback["color"])),
        "avatar": _clean_avatar(parsed.get("avatar")),
        "starter_prompts": _clean_starter_prompts(
            parsed.get("starter_prompts") or fallback.get("starter_prompts")
        ),
        "knowledge_notes": _clean_knowledge_notes(parsed.get("knowledge_notes")),
        "preferred_model": _clean_preferred_model(parsed.get("preferred_model")),
        "system_prompt": str(parsed.get("system_prompt") or fallback["system_prompt"]).strip(),
        "tools": tools,
        "prefer_local": bool(parsed.get("prefer_local", fallback["prefer_local"])),
        "upgrade_keywords": [str(k).strip().lower() for k in upgrade_kw_src[:8] if str(k).strip()],
        "policy_preset": preset,
        "source": "llm",
    }


def render_soul_toml(spec: dict) -> str:
    """Render spec bot menjadi `soul.toml` valid (escape aman via JSON basic strings)."""
    slug = str(spec["slug"]).strip().lower()
    if not SLUG_RE.match(slug):
        raise ValueError(
            "Slug tidak valid: gunakan 2–24 karakter huruf kecil, angka, '-', atau '_'"
        )
    name = str(spec.get("name") or slug.upper()).strip()[:64]
    desc = str(spec.get("description") or "").strip()[:120]
    color = _safe_color(str(spec.get("color") or ACCENT_PALETTE[0]))
    avatar = _clean_avatar(spec.get("avatar"))
    starter_prompts = _clean_starter_prompts(spec.get("starter_prompts"))
    knowledge_notes = _clean_knowledge_notes(spec.get("knowledge_notes"))
    preferred_model = _clean_preferred_model(spec.get("preferred_model"))
    system_prompt = str(spec.get("system_prompt") or "").strip()
    if not system_prompt:
        raise ValueError("System prompt wajib diisi")
    tools = _sanitize_tools(spec.get("tools"))
    prefer_local = bool(spec.get("prefer_local", True))
    upgrade_kw = _clean_upgrade_keywords(spec.get("upgrade_keywords"))
    policy_preset = str(spec.get("policy_preset") or "standard").strip()
    if policy_preset not in POLICY_PRESETS:
        raise ValueError(f"policy_preset tidak dikenal: '{policy_preset}'")
    if policy_preset == "readonly":
        tools = [t for t in tools if t in _READ_ONLY_TOOLS]
    if slug == "security":
        forbidden = sorted(set(tools) & _SECURITY_FORBIDDEN_TOOLS)
        if forbidden:
            raise ValueError(
                f"Role security tidak boleh diberi tool mutasi/eksekusi: {', '.join(forbidden)}"
            )
    policy = POLICY_PRESETS[policy_preset]
    is_custom = slug not in BUILTIN_ROLES

    lines = [
        "[meta]",
        f"role = {_toml_str(slug)}",
        f"name = {_toml_str(name)}",
        f"description = {_toml_str(desc)}",
        f"color = {_toml_str(color)}",
        f"custom = {'true' if is_custom else 'false'}",
        f"policy_preset = {_toml_str(policy_preset)}",
    ]
    if avatar:
        lines.append(f"avatar = {_toml_str(avatar)}")
    if starter_prompts:
        lines.append("starter_prompts = [" + ", ".join(_toml_str(p) for p in starter_prompts) + "]")
    if knowledge_notes:
        lines.append(f"knowledge_notes = {_toml_str(knowledge_notes)}")
    lines += [
        "",
        "[system_prompt]",
        f"content = {_toml_str(system_prompt)}",
        "",
        "[tools]",
        "allowed = [" + ", ".join(_toml_str(t) for t in tools) + "]",
        "",
        "[routing]",
        f"prefer_local = {'true' if prefer_local else 'false'}",
        "upgrade_keywords = [" + ", ".join(_toml_str(k) for k in upgrade_kw) + "]",
    ]
    if preferred_model:
        lines.append(f"preferred_model = {_toml_str(preferred_model)}")
    rendered = "\n".join(lines) + "\n"
    if policy:
        rendered += "\n" + generate_policy_toml_block(policy)
    tomllib.loads(rendered)  # validasi keras sebelum ditulis ke disk
    return rendered


def build_soul_dict_from_spec(spec: dict) -> dict:
    """Compile a draft bot spec into an in-memory soul dict without touching disk."""
    safe_slug = _slugify(str(spec.get("slug") or "draft-bot")) or "draft-bot"
    if not SLUG_RE.match(safe_slug):
        safe_slug = "draft-bot"
    toml_text = render_soul_toml({**spec, "slug": safe_slug})
    return tomllib.loads(toml_text)


async def refine_bot_spec(
    current_spec: dict,
    instruction: str,
    *,
    llm=None,
    use_llm: bool = False,
    tenant_id: str | None = None,
) -> dict:
    """Iteratively refine a draft bot spec from natural-language feedback."""
    instr = (instruction or "").strip()
    visible_tools = _visible_tool_names(tenant_id)
    base = {
        "name": str(current_spec.get("name") or "Custom Bot").strip()[:64],
        "slug": _slugify(str(current_spec.get("slug") or "custom-bot")) or "custom-bot",
        "description": str(current_spec.get("description") or "").strip()[:120],
        "color": _safe_color(str(current_spec.get("color") or ACCENT_PALETTE[0])),
        "avatar": _clean_avatar(current_spec.get("avatar")),
        "starter_prompts": _clean_starter_prompts(current_spec.get("starter_prompts")),
        "knowledge_notes": _clean_knowledge_notes(current_spec.get("knowledge_notes")),
        "preferred_model": _clean_preferred_model(current_spec.get("preferred_model")),
        "system_prompt": str(current_spec.get("system_prompt") or "").strip()
        or "You are a helpful specialized assistant.",
        "tools": _sanitize_tools(current_spec.get("tools"), tenant_id=tenant_id),
        "prefer_local": bool(current_spec.get("prefer_local", True)),
        "upgrade_keywords": _clean_upgrade_keywords(current_spec.get("upgrade_keywords")),
        "policy_preset": (
            str(current_spec.get("policy_preset") or "standard").strip()
            if str(current_spec.get("policy_preset") or "standard").strip() in POLICY_PRESETS
            else "standard"
        ),
        "source": "heuristic",
    }
    if not instr:
        return base

    low = instr.lower()
    if any(k in low for k in ("read-only", "read only", "readonly", "jangan edit", "tanpa edit")):
        base["policy_preset"] = "readonly"
        base["tools"] = [t for t in base["tools"] if t in _READ_ONLY_TOOLS]
    if any(k in low for k in ("strict", "ketat")):
        base["policy_preset"] = "strict"
    if any(k in low for k in ("ringkas", "concise", "singkat", "brief", "short")):
        if "Keep answers concise" not in base["system_prompt"]:
            base["system_prompt"] += (
                "\n- Keep answers concise, bulleted, and straight to the point."
            )
    if any(k in low for k in ("indonesia", "bahasa indonesia")):
        if "Respond in Indonesian" not in base["system_prompt"]:
            base["system_prompt"] += (
                "\n- Respond in Indonesian unless the user writes in another language."
            )
    if any(k in low for k in ("lokal", "local only", "local-first")):
        base["prefer_local"] = True
    # Allow explicit tool toggles by caller-visible tool name only
    for tool_name in visible_tools:
        if tool_name.lower() in low:
            if any(w in low for w in ("hapus", "remove", "drop", "disable", "tanpa")):
                base["tools"] = [t for t in base["tools"] if t != tool_name]
            elif any(w in low for w in ("tambah", "add", "enable", "pakai", "use")):
                if tool_name not in base["tools"]:
                    base["tools"].append(tool_name)
    base["tools"] = _sanitize_tools(base["tools"], tenant_id=tenant_id)
    if base["policy_preset"] == "readonly":
        base["tools"] = [t for t in base["tools"] if t in _READ_ONLY_TOOLS]

    if not use_llm or llm is None:
        return base

    sys_msg = (
        "Refine the provided AI bot JSON specification based on the user's instruction. "
        "Return ONLY valid JSON with keys: name, slug, description, color, avatar, "
        "starter_prompts (array<=4), knowledge_notes, preferred_model, system_prompt, "
        f"tools (subset of: {', '.join(visible_tools)}), "
        'prefer_local (boolean), upgrade_keywords (array<=8), policy_preset ("standard"|"readonly"|"strict").'
    )
    user_msg = f"Current spec:\n{json.dumps(base, ensure_ascii=False)}\n\nInstruction:\n{instr}"
    chunks: list[str] = []
    try:
        async for ch in llm.stream_with_fallback(
            "ollama",
            "gemma4:e4b",
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}],
            None,
            1024,
        ):
            if getattr(ch, "type", None) == "text":
                chunks.append(ch.text)
    except Exception:  # noqa: BLE001 — fall back to deterministic refinement
        return base

    parsed = _extract_json_object("".join(chunks))
    if not parsed:
        return base
    preset = str(parsed.get("policy_preset") or base["policy_preset"]).strip()
    if preset not in POLICY_PRESETS:
        preset = base["policy_preset"]
    raw_tools = parsed.get("tools")
    tools = (
        _sanitize_tools(raw_tools, tenant_id=tenant_id)
        if isinstance(raw_tools, (list, tuple))
        else base["tools"]
    )
    if preset == "readonly":
        tools = [t for t in tools if t in _READ_ONLY_TOOLS]
    return {
        **base,
        "name": str(parsed.get("name") or base["name"]).strip()[:64],
        "slug": _slugify(str(parsed.get("slug") or base["slug"])) or base["slug"],
        "description": str(parsed.get("description") or base["description"]).strip()[:120],
        "color": _safe_color(str(parsed.get("color") or base["color"])),
        "avatar": _clean_avatar(parsed.get("avatar") if "avatar" in parsed else base["avatar"]),
        "starter_prompts": _clean_starter_prompts(
            parsed.get("starter_prompts")
            if "starter_prompts" in parsed
            else base["starter_prompts"]
        ),
        "knowledge_notes": _clean_knowledge_notes(
            parsed.get("knowledge_notes")
            if "knowledge_notes" in parsed
            else base["knowledge_notes"]
        ),
        "preferred_model": _clean_preferred_model(
            parsed.get("preferred_model")
            if "preferred_model" in parsed
            else base["preferred_model"]
        ),
        "system_prompt": str(parsed.get("system_prompt") or base["system_prompt"]).strip(),
        "tools": tools,
        "prefer_local": bool(parsed.get("prefer_local", base["prefer_local"])),
        "policy_preset": preset,
        "source": "llm",
    }


def parse_imported_bot_bundle(raw_text: str) -> dict:
    """Parse an exported TOML, JSON, or YAML bot bundle into a sanitized bot spec."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Bundle is empty")
    if len(text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise ValueError(f"Bundle exceeds {MAX_IMPORT_BYTES} bytes")

    data: dict | None = None
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                data = parsed
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON bundle: {exc}") from exc
    if data is None and ("[meta]" in text or "[system_prompt]" in text):
        try:
            parsed = tomllib.loads(text)
            if isinstance(parsed, dict):
                meta = parsed.get("meta")
                routing = parsed.get("routing")
                sys_tbl = parsed.get("system_prompt")
                tools_tbl = parsed.get("tools")
                for sec_name, sec_val in (
                    ("meta", meta),
                    ("routing", routing),
                    ("system_prompt", sys_tbl),
                    ("tools", tools_tbl),
                ):
                    if sec_val is not None and not isinstance(sec_val, dict):
                        raise ValueError(f"Invalid TOML bot bundle: [{sec_name}] must be a table")
                meta = meta or {}
                routing = routing or {}
                sys_tbl = sys_tbl or {}
                tools_tbl = tools_tbl or {}
                raw_policy = parsed.get("policy")
                default_preset = (
                    "strict" if isinstance(raw_policy, dict) and raw_policy else "standard"
                )
                data = {
                    "slug": meta.get("role") or parsed.get("slug") or "",
                    "name": meta.get("name") or "",
                    "description": meta.get("description") or "",
                    "color": meta.get("color") or ACCENT_PALETTE[0],
                    "avatar": meta.get("avatar") or "",
                    "starter_prompts": meta.get("starter_prompts") or [],
                    "knowledge_notes": meta.get("knowledge_notes") or "",
                    "policy_preset": meta.get("policy_preset") or default_preset,
                    "system_prompt": sys_tbl.get("content", ""),
                    "tools": tools_tbl.get("allowed", []),
                    "prefer_local": routing.get("prefer_local", True),
                    "upgrade_keywords": routing.get("upgrade_keywords") or [],
                    "preferred_model": routing.get("preferred_model") or "",
                }
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"Invalid TOML bundle: {exc}") from exc
    if data is None:
        try:
            import yaml

            class _NoAliasSafeLoader(yaml.SafeLoader):
                def __init__(self, stream):
                    super().__init__(stream)
                    self._node_count = 0

                def compose_node(self, parent, index):
                    if self.check_event(yaml.AliasEvent):
                        raise ValueError("YAML aliases are not allowed in bot bundles")
                    self._node_count += 1
                    if self._node_count > _MAX_YAML_NODES:
                        raise ValueError("YAML bundle exceeds maximum node limit")
                    return super().compose_node(parent, index)

            parsed = yaml.load(text, Loader=_NoAliasSafeLoader)
            if isinstance(parsed, dict):
                data = parsed
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"Unsupported or invalid bot bundle: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Bot bundle must be a mapping/object")

    slug = _slugify(str(data.get("slug") or data.get("role") or data.get("name") or ""))
    if not SLUG_RE.match(slug):
        raise ValueError("Invalid or missing bot slug in bundle")
    spec = {
        "slug": slug,
        "name": str(data.get("name") or slug.upper()).strip()[:64],
        "description": str(data.get("description") or "").strip()[:120],
        "color": _safe_color(str(data.get("color") or ACCENT_PALETTE[0])),
        "avatar": _clean_avatar(data.get("avatar")),
        "starter_prompts": _clean_starter_prompts(data.get("starter_prompts")),
        "knowledge_notes": _clean_knowledge_notes(data.get("knowledge_notes")),
        "preferred_model": _clean_preferred_model(data.get("preferred_model")),
        "system_prompt": str(data.get("system_prompt") or "").strip(),
        "tools": _sanitize_tools(data.get("tools")),
        "prefer_local": bool(data.get("prefer_local", True)),
        "upgrade_keywords": _clean_upgrade_keywords(data.get("upgrade_keywords")),
        "policy_preset": str(data.get("policy_preset") or "standard").strip(),
    }
    # Validate strictly via render_soul_toml (catches readonly/security violations & empty prompt)
    render_soul_toml(spec)
    return spec


def get_bot(slug: str, roles_dir: str = "roles") -> dict:
    soul = load_soul(slug, roles_dir=roles_dir)
    meta = soul.get("meta") or {}
    routing = soul.get("routing") or {}
    return {
        "slug": slug,
        "name": meta.get("name") or slug.upper(),
        "description": meta.get("description") or "",
        "color": meta.get("color") or "",
        "avatar": _clean_avatar(meta.get("avatar")),
        "starter_prompts": _clean_starter_prompts(meta.get("starter_prompts")),
        "knowledge_notes": _clean_knowledge_notes(meta.get("knowledge_notes")),
        "preferred_model": _clean_preferred_model(routing.get("preferred_model")),
        "is_builtin": slug in BUILTIN_ROLES,
        "policy_preset": meta.get("policy_preset")
        or ("strict" if soul.get("policy") else "standard"),
        "system_prompt": (soul.get("system_prompt") or {}).get("content", ""),
        "tools": sorted(soul.get("tools", {}).get("allowed", [])),
        "prefer_local": bool(routing.get("prefer_local", False)),
        "upgrade_keywords": list(routing.get("upgrade_keywords") or []),
    }


def list_bots(roles_dir: str = "roles") -> list[dict]:
    order = ["pm", "dev", "qa", "data", "security"]
    found = available_roles(roles_dir)
    ordered = [r for r in order if r in found] + sorted(found - set(order))
    return [get_bot(slug, roles_dir=roles_dir) for slug in ordered]


def save_bot(spec: dict, roles_dir: str = "roles", overwrite: bool = False) -> dict:
    """Validasi & tulis `roles/<slug>/soul.toml` secara atomik."""
    slug = str(spec.get("slug") or "").strip().lower()
    if not SLUG_RE.match(slug):
        raise ValueError(
            "Slug tidak valid: gunakan 2–24 karakter huruf kecil, angka, '-', atau '_'"
        )
    base = Path(roles_dir).resolve()
    target_dir = base / slug
    if target_dir.is_symlink() or target_dir.resolve().parent != base:
        raise ValueError("Slug path traversal ditolak")
    soul_path = target_dir / "soul.toml"
    if soul_path.is_symlink():
        raise ValueError("soul.toml symlink ditolak")
    if soul_path.exists() and not overwrite:
        raise ValueError(f"Bot '{slug}' sudah ada")

    toml_text = render_soul_toml({**spec, "slug": slug})
    if overwrite and slug in BUILTIN_ROLES and soul_path.exists():
        contract = _extract_contract_section(soul_path.read_text(encoding="utf-8"))
        if contract and "[contract]" not in toml_text:
            toml_text = toml_text.rstrip() + "\n\n" + contract + "\n"
            tomllib.loads(toml_text)
    target_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".soul.", suffix=".tmp", dir=target_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(toml_text)
        os.replace(tmp_name, soul_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    clear_soul_cache()
    return get_bot(slug, roles_dir=roles_dir)


def delete_bot(slug: str, roles_dir: str = "roles") -> bool:
    """Hapus bot kustom (role bawaan selalu dilindungi)."""
    clean = (slug or "").strip().lower()
    if clean in BUILTIN_ROLES:
        raise ValueError(f"Role bawaan '{clean}' tidak boleh dihapus")
    if not SLUG_RE.match(clean):
        raise ValueError(f"Slug bot tidak valid: '{clean}'")
    if clean not in available_roles(roles_dir):
        return False
    base = Path(roles_dir).resolve()
    target = (base / clean).resolve()
    if target.parent != base:
        raise ValueError("Path traversal ditolak")
    shutil.rmtree(target)
    clear_soul_cache()
    return True
