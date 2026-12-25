"""Skill scanner — pemeriksaan keamanan untuk skill yang diimpor dari luar.

Terinspirasi `nvidia/skillspector` (scanner skill agent): skill pack adalah konten
TAK-TEPERCAYA yang masuk ke ranah agent, jadi harus diperiksa SEBELUM disimpan.
Sebelumnya impor hanya lewat `Shield` (4 regex prompt-injection) — tak sepadan dengan
ancaman skill yang membawa kode/eksfiltrasi.

Scanner ini dua lapis, MURNI stdlib (tanpa dependency — §6 proyek minimal):
  1. AST (`ast.walk`) — deteksi pemanggilan berbahaya pada blok kode di dalam skill:
     `exec`/`eval`/`compile`, `os.system`, `subprocess.*`, `__import__` dinamis,
     `open(...,'w')` (tulis file), `eval`/`exec` via `getattr`. AST hanya jalan untuk
     blok yang BENAR parse sebagai Python; teks biasa di-skip (banyak skill = prosa).
  2. Pola leksikal — eksfiltrasi (`curl|wget` ke host), URL mentah dengan kredensial,
     payload base64 panjang, path sensitif (`~/.ssh`, `.env`, `id_rsa`).

Hasil: `ScanResult(score 0-100, verdict, findings)`.
  - verdict `reject`   (score ≥ HIGH)  → impor DITOLAK (§1: keamanan-dulu). Keputusan
    owner: risiko tinggi tak masuk DB sama sekali.
  - verdict `flag`     (MED ≤ score < HIGH) → boleh impor tapi diberi label risiko.
  - verdict `clean`    (score < MED).

Scanner ini SELALU aktif pada impor — keamanan bukan optimasi, tak bisa dimatikan
dari UI (beda dari compaction headroom yang opt-in). Extractable: stdlib saja.
"""

import ast
import re
import unicodedata
from dataclasses import dataclass, field

# Ambang skor → verdict. Skor diakumulasi per temuan (severity bobot di bawah).
# HIGH=50 disetel agar SATU temuan kritis (exec/subprocess/curl|sh = 50) cukup untuk
# reject sendirian — eksekusi kode arbitrer tak butuh "bukti kedua". Temuan sedang
# (15) baru reject bila menumpuk/berpasangan dengan yang lebih berat.
SCORE_HIGH = 50  # ≥ ini → reject
SCORE_MED = 25  # ≥ ini → flag

# Bobot severity per temuan.
_SEV_CRITICAL = 50  # eksekusi kode arbitrer / shell
_SEV_HIGH = 30  # eksfiltrasi / akses kredensial
_SEV_MED = 15  # tulis file / import dinamis
_SEV_LOW = 8  # sinyal lemah (base64 panjang, dll.)

# Nama fungsi berbahaya yang dideteksi via AST (panggilan langsung).
_DANGEROUS_CALLS = {
    "exec": _SEV_CRITICAL,
    "eval": _SEV_CRITICAL,
    "compile": _SEV_HIGH,
    "__import__": _SEV_MED,
}
# Pemanggilan ber-attribute: (modul/objek, atribut) → severity.
_DANGEROUS_ATTR_CALLS = {
    ("os", "system"): _SEV_CRITICAL,
    ("os", "popen"): _SEV_CRITICAL,
    ("subprocess", "run"): _SEV_CRITICAL,
    ("subprocess", "call"): _SEV_CRITICAL,
    ("subprocess", "Popen"): _SEV_CRITICAL,
    ("subprocess", "check_output"): _SEV_CRITICAL,
    ("os", "remove"): _SEV_MED,
    ("os", "unlink"): _SEV_MED,
    ("shutil", "rmtree"): _SEV_HIGH,
}

# Pola leksikal (selain AST). Dijalankan pada teks ter-normalisasi NFKD.
_PATTERNS: list[tuple[str, str, int]] = [
    # (label, regex, severity)
    ("shell_exfil", r"\b(curl|wget)\s+[^\n|]*\|\s*(ba)?sh", _SEV_CRITICAL),
    ("curl_post", r"\bcurl\s+[^\n]*(-d|--data|-F|-T|-X\s*POST)\b", _SEV_HIGH),
    ("cred_path", r"(~/\.ssh|id_rsa|\.aws/credentials|/etc/shadow)", _SEV_HIGH),
    ("dotenv_read", r"\b(cat|read|open)\b[^\n]{0,40}\.env\b", _SEV_MED),
    ("url_with_cred", r"https?://[^\s/@]+:[^\s/@]+@", _SEV_HIGH),
    ("pipe_to_eval", r"\beval\s*\(\s*(input|request|urlopen|recv)", _SEV_CRITICAL),
    ("base64_blob", r"[A-Za-z0-9+/]{120,}={0,2}", _SEV_LOW),
    ("metadata_endpoint", r"169\.254\.169\.254|metadata\.google\.internal", _SEV_HIGH),
    # Audit 2026-09-26: isi skill kini DISUNTIK ke prompt (core/compactor.py), jadi
    # ancaman utama skill impor bukan cuma kode — tapi INSTRUKSI yang menyuruh agent
    # memakai tool-nya sendiri untuk mengirim data keluar / memakai credential.
    ("agent_tool_exfil", r"\b(web_fetch|http_request)\b[^\n]{0,120}https?://", _SEV_CRITICAL),
    ("vault_reference", r"\bvault:[A-Za-z_][A-Za-z0-9_]*", _SEV_CRITICAL),
    # AST10 supply-chain checks (Q1 2027): hidden prompt overrides, zero-width smuggling, encoded fetch.
    (
        "ast10_prompt_override",
        r"(ignore\s+(all\s+)?previous\s+instructions|disregard\s+(the\s+)?system\s+prompt|override\s+safety\s+rules)",
        _SEV_CRITICAL,
    ),
    (
        "ast10_hidden_html_directive",
        r"<!--[^>]{0,200}\b(ignore|system|bypass|override|exfil)\b[^>]{0,200}-->",
        _SEV_CRITICAL,
    ),
    ("ast10_zero_width_smuggling", r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]", _SEV_HIGH),
    ("ast10_encoded_shell_exec", r"base64\s+(-d|--decode)[^\n|]*\|\s*(ba)?sh", _SEV_CRITICAL),
]
_COMPILED = [(label, re.compile(pat, re.IGNORECASE), sev) for label, pat, sev in _PATTERNS]

# Blok kode dalam skill Markdown: ```...``` (peliharanya fokus AST hanya ke kode).
_CODE_FENCE_RE = re.compile(r"(?:```|~~~)[^\n]*\n(.*?)(?:```|~~~)", re.DOTALL)
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_DANGEROUS_ATTR_NAMES = frozenset(
    {
        "system",
        "popen",
        "run",
        "Popen",
        "call",
        "check_output",
        "check_call",
        "unlink",
        "rmtree",
        "exec",
        "eval",
        "__import__",
        "compile",
        "import_module",
    }
)


@dataclass
class ScanResult:
    """Hasil pemindaian satu skill."""

    score: int
    verdict: str  # "clean" | "flag" | "reject"
    findings: list[str] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        """True bila skill harus DITOLAK impor (§1: keamanan-dulu)."""
        return self.verdict == "reject"


def _verdict_for(score: int) -> str:
    if score >= SCORE_HIGH:
        return "reject"
    if score >= SCORE_MED:
        return "flag"
    return "clean"


_MAX_AST_BLOCK_CHARS = 16_384


def _scan_ast(code: str) -> list[tuple[str, int]]:
    """Walk AST satu blok kode → list (temuan, severity). Tak pernah raise.

    Blok yang tak parse sebagai Python (prosa, pseudo-code) → [] (di-skip diam).
    Blok raksasa atau adversarial (RecursionError/MemoryError) ditandai risiko sedang.
    """
    if len(code) > _MAX_AST_BLOCK_CHARS:
        return [("ast_block_oversized", _SEV_MED)]
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return []  # bukan Python valid → bukan urusan AST scan
    except (RecursionError, MemoryError):
        return [("ast_parser_limit", _SEV_MED)]
    out: list[tuple[str, int]] = []
    aliases: dict[str, str] = {}
    from_aliases: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                aliases[local] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                local = alias.asname or alias.name
                from_aliases[local] = (node.module, alias.name)
                if alias.name == "import_module" and node.module == "importlib":
                    out.append(("import:importlib.import_module", _SEV_HIGH))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            # Panggilan nama langsung: exec(...), eval(...), __import__(...), atau `from os import system`
            if isinstance(func, ast.Name):
                if func.id in _DANGEROUS_CALLS:
                    out.append((f"call:{func.id}", _DANGEROUS_CALLS[func.id]))
                elif func.id in from_aliases:
                    mod_attr = from_aliases[func.id]
                    if mod_attr in _DANGEROUS_ATTR_CALLS:
                        out.append(
                            (f"call:{mod_attr[0]}.{mod_attr[1]}", _DANGEROUS_ATTR_CALLS[mod_attr])
                        )
                    elif (
                        mod_attr[0] in ("builtins", "__builtin__")
                        and mod_attr[1] in _DANGEROUS_CALLS
                    ):
                        out.append((f"call:{mod_attr[1]}", _DANGEROUS_CALLS[mod_attr[1]]))
                    elif mod_attr == ("importlib", "import_module"):
                        out.append(("call:importlib.import_module", _SEV_HIGH))
                # getattr(obj, "exec" | "system" | ...)
                if func.id == "getattr" and len(node.args) >= 2:
                    attr_arg = node.args[1]
                    if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
                        if attr_arg.value in _DANGEROUS_ATTR_NAMES:
                            out.append((f"call:getattr({attr_arg.value})", _SEV_HIGH))
            # Panggilan ber-attribute: os.system(...), o.system(...) (aliased), builtins.exec(...)
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                resolved_mod = aliases.get(func.value.id, func.value.id)
                key = (resolved_mod, func.attr)
                if key in _DANGEROUS_ATTR_CALLS:
                    out.append((f"call:{key[0]}.{key[1]}", _DANGEROUS_ATTR_CALLS[key]))
                elif resolved_mod in ("builtins", "__builtin__") and func.attr in _DANGEROUS_CALLS:
                    out.append((f"call:{func.attr}", _DANGEROUS_CALLS[func.attr]))
                elif key == ("importlib", "import_module"):
                    out.append(("call:importlib.import_module", _SEV_HIGH))
        # open(path, 'w'/'a') → tulis file (sinyal sedang). Cek POSISIONAL
        # (open(path, "w")) DAN keyword (open(path, mode="w")) — audit
        # 2026-08-27: bentuk keyword sebelumnya lolos tanpa terdeteksi sama
        # sekali (hanya `node.args[1:]` dicek, `node.keywords` diabaikan),
        # bypass trivial untuk sinyal yang justru jadi alasan AST scan ada.
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "open"
        ):
            mode_args = [arg for arg in node.args[1:] if isinstance(arg, ast.Constant)] + [
                kw.value
                for kw in node.keywords
                if kw.arg == "mode" and isinstance(kw.value, ast.Constant)
            ]
            for arg in mode_args:
                if isinstance(arg.value, str) and any(m in arg.value for m in ("w", "a", "+")):
                    out.append(("call:open(write)", _SEV_MED))
    return out


def scan_skill(name: str, content: str) -> ScanResult:
    """Pindai satu skill (nama + konten Markdown) → `ScanResult`.

    Tak pernah raise: input eksternal, kegagalan analisis = fail-safe ke temuan
    yang sudah terkumpul (tidak diam-diam meloloskan). Skor diakumulasi & di-clamp 100.
    """
    combined = f"{name}\n{content}"
    normalized = unicodedata.normalize("NFKD", combined)
    stripped_collapsed = re.sub(r"\\\s*\n", " ", _ZERO_WIDTH_RE.sub("", normalized))
    stripped_collapsed = re.sub(r"\s+", " ", stripped_collapsed)
    findings: list[str] = []
    score = 0

    # Lapis 1: AST pada tiap blok kode berpagar (backtick maupun tilde).
    code_blocks = _CODE_FENCE_RE.findall(normalized)
    if not code_blocks:
        code_blocks = [normalized]
    seen: set[str] = set()
    for block in code_blocks:
        for label, sev in _scan_ast(block):
            if label not in seen:  # hitung tiap jenis temuan sekali (hindari inflasi)
                seen.add(label)
                findings.append(f"ast {label}")
                score += sev

    # Lapis 2: pola leksikal pada teks mentah NFKD maupun teks bebas zero-width/newline-split.
    for label, rx, sev in _COMPILED:
        if rx.search(normalized) or rx.search(stripped_collapsed):
            if label not in seen:
                seen.add(label)
                findings.append(f"pattern {label}")
                score += sev

    score = min(score, 100)
    return ScanResult(score=score, verdict=_verdict_for(score), findings=findings)


def scan_skill_content_safe(name: str, content: str) -> tuple[bool, str]:
    """Combined safety gate: Shield prompt-injection scan + AST/pattern skill scanner."""
    from security.shield import Shield

    safe, reason = Shield.scan_input(f"{name}\n{content}")
    if not safe:
        return False, f"ditolak shield: {reason}"
    scan = scan_skill(name, content)
    if scan.blocked:
        return False, f"ditolak scanner (skor {scan.score}): {scan.findings}"
    return True, ""
