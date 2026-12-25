"""Plain-text tool-call parsers, <think> streaming splitter, and provider payload translators.

Extracted from `core/llm_client.py` with 100% re-export compatibility on `core.llm_client`.
"""

from __future__ import annotations

import json
import re

from core.compactor import DYNAMIC_CONTEXT_MARKER
from infra.logging import log

# Gemma 4: <|tool_call>call:NAME{args}<tool_call|>
_RE_GEMMA_TC = re.compile(r"<\|tool_call>\s*call:\s*(\w+)\s*(\{.*?\})\s*<tool_call\|>", re.DOTALL)

# Qwen 2.5 / 3: <tool_call>\n{"name": "NAME", "arguments": {...}}\n</tool_call>
_RE_QWEN_TC = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)

# Llama 3.1 / 3.2: <|python_tag|>{"name": "NAME", "parameters": {...}}
_RE_LLAMA3_TC = re.compile(r"<\|python_tag\|>\s*(\{.*\})\s*$", re.DOTALL)

# Mistral / Mixtral: [TOOL_CALLS] [{"name": "NAME", "arguments": {...}}, ...]
_RE_MISTRAL_TC = re.compile(r"\[TOOL_CALLS\]\s*(\[.*?\])", re.DOTALL)

# DeepSeek: <｜tool▁calls▁begin｜>...<｜tool▁call▁begin｜>{...}<｜tool▁call▁end｜>
_RE_DEEPSEEK_TC = re.compile(
    r"<｜tool▁call▁begin｜>\s*(\{.*?\}|.+?)\s*<｜tool▁call▁end｜>", re.DOTALL
)

# Functionary v3: <|from|>assistant\n<|recipient|>NAME\n<|content|>{args}\n<|stop|>
_RE_FUNCTIONARY_TC = re.compile(
    r"<\|from\|>assistant\n<\|recipient\|>(\w+)\n<\|content\|>(.*?)<\|stop\|>", re.DOTALL
)

# Generic <tool_code>NAME</tool_code> or <tool_code>NAME\n{args}</tool_code>
_RE_TOOL_CODE_TC = re.compile(r"<tool_code>\s*(\w+)\s*(\{.*?\})?\s*</tool_code>", re.DOTALL)

# Pattern detecting all tool-call prefixes for stripping from output text.
_RE_TOOL_STRIP = re.compile(
    r"(<\|tool_call>.*?(?:<tool_call\|>|$))"
    r"|(<tool_call>.*?(?:</tool_call>|$))"
    r"|(<\|python_tag\|>.*?(?:\n|$))"
    r"|(\[TOOL_CALLS\].*?(?:\]|$))"
    r"|(<｜tool▁call▁begin｜>.*?(?:<｜tool▁call▁end｜>|$))"
    r"|(<\|from\|>assistant.*?(?:<\|stop\|>|$))"
    r"|(<tool_code>.*?(?:</tool_code>|$))",
    re.DOTALL,
)

_PLAINTEXT_PARSERS: list[tuple[re.Pattern, str]] = [
    (_RE_GEMMA_TC, "gemma"),
    (_RE_QWEN_TC, "qwen"),
    (_RE_LLAMA3_TC, "llama3"),
    (_RE_MISTRAL_TC, "mistral"),
    (_RE_DEEPSEEK_TC, "deepseek"),
    (_RE_FUNCTIONARY_TC, "functionary"),
    (_RE_TOOL_CODE_TC, "tool_code"),
]

_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"


class ThinkTagSplitter:
    """Split `<think>...</think>` blocks from streamed answer text without leaking partial tags."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        self._buf += chunk
        out: list[tuple[str, str]] = []
        while True:
            marker = _THINK_CLOSE if self._in_think else _THINK_OPEN
            idx = self._buf.find(marker)
            if idx == -1:
                safe = self._emit_safe_prefix(marker)
                if safe:
                    out.append((self._kind(), safe))
                break
            before = self._buf[:idx]
            if before:
                out.append((self._kind(), before))
            self._buf = self._buf[idx + len(marker) :]
            self._in_think = not self._in_think
        return [(k, t) for k, t in out if t]

    def flush(self) -> list[tuple[str, str]]:
        rest = self._buf
        self._buf = ""
        return [(self._kind(), rest)] if rest else []

    def _kind(self) -> str:
        return "thinking" if self._in_think else "text"

    def _emit_safe_prefix(self, marker: str) -> str:
        keep = 0
        for n in range(1, min(len(marker), len(self._buf)) + 1):
            if self._buf[-n:] == marker[:n]:
                keep = n
        if keep:
            safe, self._buf = self._buf[:-keep], self._buf[-keep:]
            return safe
        safe, self._buf = self._buf, ""
        return safe


def split_system(system: str) -> tuple[str, str]:
    """Return `(stable_part, dynamic_context)` separated by `DYNAMIC_CONTEXT_MARKER`."""
    stable, _, dynamic = system.partition(DYNAMIC_CONTEXT_MARKER)
    return stable, dynamic


def _plain_system(system: str) -> str:
    stable, dynamic = split_system(system)
    return f"{stable}\n\n{dynamic}" if dynamic else stable


def _as_blocks(content) -> list:
    if isinstance(content, list):
        return list(content)
    return [{"type": "text", "text": content}] if content else []


def to_anthropic_messages(messages: list) -> list:
    """Translate internal messages to Anthropic Messages API format."""
    out: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        if role == "assistant" and m.get("tool_calls"):
            blocks = _as_blocks(m.get("content") or "")
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.get("id") or "",
                        "name": fn.get("name", ""),
                        "input": fn.get("arguments") or {},
                    }
                )
            entry = {"role": "assistant", "content": blocks}
        elif role == "tool":
            entry = {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": m.get("tool_call_id") or "",
                        "content": m.get("content") or "",
                    }
                ],
            }
        else:
            content = m.get("content")
            images = m.get("images") or []
            if not content and not images:
                continue
            if images:
                blocks: list[dict] = [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": img["mime_type"],
                            "data": img["data"],
                        },
                    }
                    for img in images
                ]
                if content:
                    blocks.extend(_as_blocks(content))
                entry = {
                    "role": "assistant" if role == "assistant" else "user",
                    "content": blocks,
                }
            else:
                entry = {"role": "assistant" if role == "assistant" else "user", "content": content}
        if out and out[-1]["role"] == entry["role"]:
            out[-1]["content"] = _as_blocks(out[-1]["content"]) + _as_blocks(entry["content"])
        else:
            out.append(entry)
    if out and out[0]["role"] == "assistant":
        out.insert(0, {"role": "user", "content": "[earlier conversation]"})
    return out


def to_gemini_contents(messages: list) -> list:
    """Translate internal messages to Gemini `contents` format."""
    out: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        if role == "assistant" and m.get("tool_calls"):
            parts: list[dict] = [{"text": m["content"]}] if m.get("content") else []
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                part: dict = {
                    "functionCall": {"name": fn.get("name", ""), "args": fn.get("arguments") or {}}
                }
                if tc.get("thought_signature"):
                    part["thoughtSignature"] = tc["thought_signature"]
                parts.append(part)
            entry = {"role": "model", "parts": parts}
        elif role == "tool":
            entry = {
                "role": "user",
                "parts": [
                    {
                        "functionResponse": {
                            "name": m.get("name", ""),
                            "response": {"content": m.get("content") or ""},
                        }
                    }
                ],
            }
        else:
            content = m.get("content")
            images = m.get("images") or []
            if not content and not images:
                continue
            if images:
                parts = []
                for img in images:
                    if str(img.get("mime_type") or "").lower() == "image/gif":
                        parts.append({"text": "[image/gif omitted: unsupported by Gemini]"})
                    else:
                        parts.append(
                            {
                                "inlineData": {
                                    "mimeType": img["mime_type"],
                                    "data": img["data"],
                                }
                            }
                        )
                if content:
                    parts.append({"text": content})
            else:
                parts = [{"text": content}]
            entry = {
                "role": "model" if role == "assistant" else "user",
                "parts": parts,
            }
        if out and out[-1]["role"] == entry["role"]:
            out[-1]["parts"] = out[-1]["parts"] + entry["parts"]
        else:
            out.append(entry)
    if out and out[0]["role"] == "model":
        out.insert(0, {"role": "user", "parts": [{"text": "[earlier conversation]"}]})
    return out


def to_ollama_tools(tools: list) -> list:
    """Translate internal Anthropic-style tool schemas to Ollama `/api/chat` format."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
            },
        }
        for t in tools
    ]


def to_ollama_messages(messages: list) -> list:
    """Translate internal messages to Ollama `/api/chat` message format."""
    out: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            out.append(
                {
                    "role": "assistant",
                    "content": m.get("content") or "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": tc.get("function", {}).get("name", ""),
                                "arguments": tc.get("function", {}).get("arguments") or {},
                            }
                        }
                        for tc in m["tool_calls"]
                    ],
                }
            )
        elif role == "tool":
            out.append(
                {"role": "tool", "content": m.get("content") or "", "tool_name": m.get("name", "")}
            )
        elif role == "system":
            out.append({"role": "system", "content": _plain_system(m.get("content") or "")})
        else:
            entry = {"role": role, "content": m.get("content") or ""}
            images = m.get("images") or []
            if images:
                entry["images"] = [img["data"] for img in images]
            out.append(entry)
    return out


def to_openai_tools(tools: list) -> list:
    """Translate internal tool schemas to OpenAI Chat Completions format."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
            },
        }
        for t in tools
    ]


def to_openai_messages(messages: list) -> list:
    """Translate internal messages to OpenAI-compatible message format."""
    out: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            out.append(
                {
                    "role": "assistant",
                    "content": m.get("content") or None,
                    "tool_calls": [
                        {
                            "id": tc.get("id") or f"call_{i}",
                            "type": "function",
                            "function": {
                                "name": tc.get("function", {}).get("name", ""),
                                "arguments": json.dumps(
                                    tc.get("function", {}).get("arguments") or {}
                                ),
                            },
                        }
                        for i, tc in enumerate(m["tool_calls"])
                    ],
                }
            )
        elif role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": m.get("tool_call_id") or m.get("name", ""),
                    "content": m.get("content") or "",
                }
            )
        elif role == "system":
            out.append({"role": "system", "content": _plain_system(m.get("content") or "")})
        else:
            images = m.get("images") or []
            if images:
                parts: list[dict] = []
                if m.get("content"):
                    parts.append({"type": "text", "text": m["content"]})
                for img in images:
                    parts.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{img['mime_type']};base64,{img['data']}"},
                        }
                    )
                out.append({"role": role, "content": parts})
            else:
                out.append({"role": role, "content": m.get("content") or ""})
    return out


def extract_tool_call(match: re.Match, family: str) -> tuple[str | None, dict]:
    """Extract tool name + arguments dict from a plaintext regex match."""
    args: dict = {}

    if family == "gemma":
        name = match.group(1)
        args = json.loads(match.group(2))
    elif family == "qwen":
        data = json.loads(match.group(1))
        name = data.get("name", "")
        args = data.get("arguments", {})
    elif family == "llama3":
        data = json.loads(match.group(1))
        name = data.get("name", "")
        args = data.get("parameters", data.get("arguments", {}))
    elif family == "mistral":
        tools = json.loads(match.group(1))
        if tools and isinstance(tools, list):
            first = tools[0]
            name = first.get("name", "")
            args = first.get("arguments", {})
        else:
            name = None
    elif family == "deepseek":
        raw = match.group(1).strip()
        try:
            data = json.loads(raw)
            name = data.get("name", "")
            args = data.get("arguments", {})
        except json.JSONDecodeError:
            name = raw
    elif family == "functionary":
        name = match.group(1)
        raw_args = match.group(2).strip()
        try:
            args = json.loads(raw_args)
        except json.JSONDecodeError:
            args = {"raw": raw_args}
    elif family == "tool_code":
        name = match.group(1)
        raw_args = match.group(2)
        if raw_args:
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {"raw": raw_args.strip()}
    else:
        name = None

    return name, args


def parse_plaintext_tool_calls(text: str) -> tuple[str, list[dict]]:
    """Parse tool calls emitted as plaintext tokens by local GGUF models."""
    tool_calls: list[dict] = []
    strip_spans: list[tuple[int, int]] = []
    decoder = json.JSONDecoder()

    for pattern, family in _PLAINTEXT_PARSERS:
        if family == "mistral":
            for match in re.finditer(r"\[TOOL_CALLS\]\s*", text):
                try:
                    parsed, end_idx = decoder.raw_decode(text, match.end())
                except json.JSONDecodeError:
                    log.debug("plaintext_tool_parse_failed", family=family)
                    continue
                items = parsed if isinstance(parsed, list) else [parsed]
                found_any = False
                for item in items:
                    if isinstance(item, dict) and item.get("name"):
                        raw_args = item.get("arguments", {})
                        args = raw_args if isinstance(raw_args, dict) else {}
                        tool_calls.append({"name": str(item["name"]), "input": args})
                        found_any = True
                if found_any:
                    strip_spans.append((match.start(), end_idx))
            continue

        if family == "llama3":
            for match in re.finditer(r"<\|python_tag\|>\s*", text):
                try:
                    data, end_idx = decoder.raw_decode(text, match.end())
                except json.JSONDecodeError:
                    log.debug("plaintext_tool_parse_failed", family=family)
                    continue
                if isinstance(data, dict) and data.get("name"):
                    raw_args = data.get("parameters", data.get("arguments", {}))
                    args = raw_args if isinstance(raw_args, dict) else {}
                    tool_calls.append({"name": str(data["name"]), "input": args})
                    strip_spans.append((match.start(), end_idx))
            continue

        for match in pattern.finditer(text):
            try:
                name, args = extract_tool_call(match, family)
                if name:
                    tool_calls.append(
                        {"name": name, "input": args if isinstance(args, dict) else {}}
                    )
                    strip_spans.append(match.span())
            except (json.JSONDecodeError, TypeError, AttributeError):
                log.debug("plaintext_tool_parse_failed", family=family)
                continue

    cleaned = text
    if tool_calls:
        if strip_spans:
            merged: list[list[int]] = []
            for start, end in sorted(strip_spans):
                if merged and start <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], end)
                else:
                    merged.append([start, end])
            parts: list[str] = []
            cursor = 0
            for start, end in merged:
                parts.append(text[cursor:start])
                cursor = end
            parts.append(text[cursor:])
            cleaned = "".join(parts)
        cleaned = _RE_TOOL_STRIP.sub("", cleaned).strip()

    return cleaned, tool_calls
