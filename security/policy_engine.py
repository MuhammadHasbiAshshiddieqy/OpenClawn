"""Policy Engine sederhana (TODO.md § Prioritas 3) — lapisan kondisi TAMBAHAN
di atas mekanisme allow-list (`soul.toml [tools] allowed`) dan approval statis
(`Tool.requires_approval`) yang sudah ada. TIDAK menggantikan keduanya.

Kondisi berbasis nested dict/TOML (BUKAN DSL string/eval Python) — keputusan
desain sadar: parser ekspresi kustom menambah permukaan bug/kerentanan yang
lebih mahal diverifikasi benar dibanding operator tetap per tipe field.
Konsisten prinsip minimalis CLAUDE.md §8.

Skema di soul.toml:
    [policy.file_write]
    deny_if = [{ field = "path", op = "prefix", value = "/etc" }]

    [policy.http_request]
    approval_required_if = [{ field = "url", op = "not_prefix", value = "https://api.internal" }]

`deny_if` SELALU menang atas `approval_required_if` bila keduanya match
(fail-safe: penolakan > permintaan approval, CLAUDE.md §1). Field yang
dicek kondisi tapi tidak ada di tool_input, atau operator tak dikenal
(typo config) → kondisi itu dianggap TIDAK match, bukan crash — config
yang salah tidak boleh menjatuhkan tool loop.
"""

import posixpath
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse


@dataclass
class PolicyDecision:
    action: str  # "allow" | "deny" | "require_approval"
    reason: str = ""


_PATH_FIELDS = frozenset({"path", "file_path", "source", "destination"})


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _norm_path_prefix_match(actual: str, expected: str) -> bool:
    """Normalized POSIX path prefix match with segment-boundary safety."""
    a = _norm_path(actual)
    e = _norm_path(expected)
    if e == "/":
        return a.startswith("/")
    e_clean = e.rstrip("/")
    return a == e_clean or a.startswith(e_clean + "/")


def _norm_url_prefix_match(actual: str, expected: str) -> bool:
    """Case-insensitive scheme+host prefix check with host-boundary safety."""
    try:
        pa = urlparse(actual)
        pe = urlparse(expected)
    except ValueError:
        return actual.startswith(expected)
    if not pe.scheme or not pe.hostname:
        return actual.startswith(expected)
    if pa.scheme.lower() != pe.scheme.lower():
        return False
    if (pa.hostname or "").lower() != pe.hostname.lower():
        return False
    if pe.port is not None and pa.port != pe.port:
        return False
    exp_path = pe.path or ""
    act_path = pa.path or ""
    if not exp_path or exp_path == "/":
        return True
    return act_path == exp_path or act_path.startswith(
        exp_path if exp_path.endswith("/") else exp_path + "/"
    )


def _norm_path(raw: str) -> str:
    norm = posixpath.normpath(raw.replace("\\", "/"))
    if norm.startswith("//"):
        return "/" + norm.lstrip("/")
    return norm


def _match(condition: dict, tool_input: dict) -> bool:
    """Evaluasi SATU kondisi terhadap tool_input. Fail-safe terhadap input/config cacat."""
    if not isinstance(condition, dict) or not isinstance(tool_input, dict):
        return False
    field = condition.get("field")
    op = condition.get("op")
    expected = condition.get("value")

    if op == "always":
        return True

    if field not in tool_input:
        return False
    actual: Any = tool_input[field]

    try:
        if op in ("prefix", "not_prefix"):
            act_s = str(actual)
            exp_s = str(expected)
            if exp_s.lower().startswith(("http://", "https://")):
                matched = _norm_url_prefix_match(act_s, exp_s)
            elif field in _PATH_FIELDS or exp_s.startswith("/"):
                matched = _norm_path_prefix_match(act_s, exp_s)
            else:
                matched = act_s.startswith(exp_s)
            return matched if op == "prefix" else not matched
        if op == "contains":
            return str(expected) in str(actual)
        if op == "eq":
            if field == "method" and isinstance(actual, str) and isinstance(expected, str):
                return actual.upper() == expected.upper()
            return actual == expected
        if op in ("gt", "gte", "lt", "lte"):
            if _is_number(expected) and isinstance(actual, str) and actual.strip():
                try:
                    actual_num = float(actual.strip())
                except ValueError:
                    return True  # fail-closed on unparseable numeric string
                exp_num = float(expected)
            elif _is_number(actual) and _is_number(expected):
                actual_num, exp_num = float(actual), float(expected)
            else:
                actual_num, exp_num = actual, expected
            if op == "gt":
                return actual_num > exp_num
            if op == "gte":
                return actual_num >= exp_num
            if op == "lt":
                return actual_num < exp_num
            return actual_num <= exp_num
    except TypeError:
        return False
    return False  # operator tak dikenal


def _any_match(conditions: list[dict], tool_input: dict) -> tuple[bool, str]:
    """OR semantics: kondisi PERTAMA yang match menentukan hasil."""
    if not isinstance(conditions, list):
        return False, ""
    for cond in conditions:
        if not isinstance(cond, dict):
            continue
        if _match(cond, tool_input):
            field = cond.get("field", "?")
            op = cond.get("op", "?")
            value = cond.get("value", "?")
            return True, f"{field} {op} {value}"
    return False, ""


class PolicyEngine:
    """Evaluasi kondisi policy per-role, dibaca dari `soul.toml [policy.<tool>]`.

    Dipanggil di `AgentLoop._execute_tool` SEBELUM approval check & eksekusi
    (§ prasyarat "runtime, bukan library" TREND.md) — policy yang deny
    menghentikan tool sebelum sempat memicu approval sama sekali.
    """

    def __init__(self, policy_cfg: dict):
        """`policy_cfg` = dict `soul["policy"]` (bisa kosong `{}` bila role
        tidak punya section [policy] sama sekali — semua tool ALLOW default,
        perilaku lama tak berubah)."""
        self.policy_cfg = policy_cfg or {}

    def evaluate(self, tool_name: str, tool_input: dict) -> PolicyDecision:
        if not isinstance(self.policy_cfg, dict) or not isinstance(tool_input, dict):
            return PolicyDecision(action="allow")
        rules = self.policy_cfg.get(tool_name)
        if not isinstance(rules, dict) or not rules:
            matched_rules = None
            best_len = -1
            for pattern, cand in self.policy_cfg.items():
                if (
                    isinstance(pattern, str)
                    and pattern.endswith("*")
                    and tool_name.startswith(pattern[:-1])
                    and isinstance(cand, dict)
                    and cand
                    and len(pattern) > best_len
                ):
                    matched_rules = cand
                    best_len = len(pattern)
            rules = matched_rules
        if not isinstance(rules, dict) or not rules:
            return PolicyDecision(action="allow")

        deny_conditions = rules.get("deny_if", [])
        matched, reason = _any_match(deny_conditions, tool_input)
        if matched:
            return PolicyDecision(action="deny", reason=f"policy deny_if: {reason}")

        approval_conditions = rules.get("approval_required_if", [])
        matched, reason = _any_match(approval_conditions, tool_input)
        if matched:
            return PolicyDecision(
                action="require_approval", reason=f"policy approval_required_if: {reason}"
            )

        return PolicyDecision(action="allow")


def evaluate_tool_policy(
    role: str,
    tool_name: str,
    tool_input: dict | None = None,
    roles_dir: str = "roles",
) -> dict:
    """Evaluasi dry-run kebijakan efektif satu tool untuk satu role (tanpa eksekusi).

    Dipakai bersama oleh Web UI (`/policy/simulate`) dan CLI (`openclawn policy-test`).
    Selalu fail-closed terhadap role tak dikenal (cegah path traversal) atau tool tak ada.
    """
    import tomllib
    from pathlib import Path

    from core.tool_dispatch import _soul_allows_tool
    from roles.registry import available_roles
    from tools import TOOL_REGISTRY

    payload = tool_input if isinstance(tool_input, dict) else {}
    known_roles = available_roles(roles_dir)
    if role not in known_roles:
        return {
            "ok": False,
            "role": role,
            "tool_name": tool_name,
            "effective_decision": "deny",
            "soul_allowed": False,
            "static_requires_approval": False,
            "policy_action": "deny",
            "reason": f"unknown role: '{role}'",
        }

    soul_path = Path(roles_dir) / role / "soul.toml"
    try:
        with soul_path.open("rb") as f:
            soul = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return {
            "ok": False,
            "role": role,
            "tool_name": tool_name,
            "effective_decision": "deny",
            "soul_allowed": False,
            "static_requires_approval": False,
            "policy_action": "deny",
            "reason": f"failed to load soul.toml: {exc}",
        }

    tool_obj = TOOL_REGISTRY.get(tool_name)
    if tool_obj is None:
        return {
            "ok": True,
            "role": role,
            "tool_name": tool_name,
            "effective_decision": "deny",
            "soul_allowed": False,
            "static_requires_approval": False,
            "policy_action": "deny",
            "reason": f"tool '{tool_name}' is not registered",
        }

    soul_allowed = _soul_allows_tool(soul, tool_name)
    static_req = bool(tool_obj.requires_approval)
    policy_dec = PolicyEngine(soul.get("policy") or {}).evaluate(tool_name, payload)

    if not soul_allowed:
        effective = "deny"
        reason = f"role '{role}' does not allow '{tool_name}' in [tools].allowed"
    elif policy_dec.action == "deny":
        effective = "deny"
        reason = policy_dec.reason
    elif policy_dec.action == "require_approval":
        effective = "require_approval"
        reason = policy_dec.reason
    elif static_req:
        effective = "require_approval"
        reason = f"tool '{tool_name}' has static requires_approval=True"
    else:
        effective = "allow"
        reason = "allowed by soul.toml and policy rules"

    return {
        "ok": True,
        "role": role,
        "tool_name": tool_name,
        "effective_decision": effective,
        "soul_allowed": soul_allowed,
        "static_requires_approval": static_req,
        "policy_action": policy_dec.action,
        "policy_reason": policy_dec.reason,
        "reason": reason,
    }
