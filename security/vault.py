import base64
import hashlib
import json
import os
import re

from cryptography.fernet import Fernet, InvalidToken

from infra.tenant import current_tenant_id

_FERNET_KEY_ENV = "OPENCLAWN_ENCRYPTION_KEY"
SECRET_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
PROVIDER_ENV_KEYS: tuple[tuple[str, str], ...] = (
    ("GOOGLE_API_KEY", "Gemini"),
    ("ANTHROPIC_API_KEY", "Claude / Anthropic"),
    ("OPENAI_API_KEY", "OpenAI"),
    ("TAVILY_API_KEY", "Tavily Web Search"),
)
_PROVIDER_KEY_NAMES = frozenset(k for k, _ in PROVIDER_ENV_KEYS)
_BLOCKED_ENV_PREFIXES = ("OPENCLAWN_", "AWS_", "PG", "POSTGRES_")
_BLOCKED_ENV_KEYS = frozenset({"DATABASE_URL", "GOOGLE_APPLICATION_CREDENTIALS"})


def is_encryption_configured() -> bool:
    """True bila OPENCLAWN_ENCRYPTION_KEY diset sehingga secret DB bisa dienkripsi."""
    return bool(os.environ.get(_FERNET_KEY_ENV))


class Vault:
    """
    Credential tidak pernah masuk context/prompt — hanya diinjeksi saat outbound request.
    Jangan pernah log nilai dari vault.

    Mendukung fallback terenkripsi dari tabel `vault_secrets` bila `db` diberikan dan
    `OPENCLAWN_ENCRYPTION_KEY` aktif, lalu fallback ke environment variable.
    """

    def __init__(self, db=None, tenant_id: str | None = None):
        self._db = db
        self._tenant_id = tenant_id
        self._cache: dict[tuple[str, str], str] = {}

    def clear_cache(self) -> None:
        self._cache.clear()

    async def get(self, key: str, tenant_id: str | None = None, *, role: str | None = None) -> str:
        tid = current_tenant_id(tenant_id if tenant_id is not None else self._tenant_id)
        norm_key = (key or "").strip().upper()
        if not norm_key:
            raise ValueError("Nama credential kosong")
        cache_key = (tid, norm_key)
        allowed_roles: list[str] = []
        row = None
        if self._db is not None and is_encryption_configured():
            try:
                row = await self._db.fetchone(
                    "SELECT ciphertext, allowed_roles_json FROM vault_secrets "
                    "WHERE tenant_id=? AND key_name=?",
                    (tid, norm_key),
                )
            except Exception:  # noqa: BLE001 — fallback schema lama tanpa allowed_roles_json
                try:
                    row = await self._db.fetchone(
                        "SELECT ciphertext FROM vault_secrets WHERE tenant_id=? AND key_name=?",
                        (tid, norm_key),
                    )
                except Exception:  # noqa: BLE001
                    row = None
            if row and row.get("allowed_roles_json"):
                try:
                    parsed = json.loads(row["allowed_roles_json"])
                    if isinstance(parsed, list):
                        allowed_roles = [str(r).strip() for r in parsed if str(r).strip()]
                except (json.JSONDecodeError, TypeError):
                    allowed_roles = []
        if role:
            if role == "security" and role not in allowed_roles:
                raise ValueError(f"Role 'security' tidak diizinkan mengakses secret '{norm_key}'")
            if allowed_roles and role not in allowed_roles:
                raise ValueError(f"Role '{role}' tidak diizinkan mengakses secret '{norm_key}'")
        if cache_key in self._cache:
            return self._cache[cache_key]
        if row and row.get("ciphertext"):
            try:
                value = decrypt_secret(row["ciphertext"])
                if value:
                    self._cache[cache_key] = value
                    return value
            except (InvalidToken, ValueError):
                pass
        if norm_key in _BLOCKED_ENV_KEYS or any(
            norm_key.startswith(p) for p in _BLOCKED_ENV_PREFIXES
        ):
            raise ValueError(f"Credential '{norm_key}' tidak diizinkan diakses dari environment")
        if tid != "default" and norm_key not in _PROVIDER_KEY_NAMES:
            raise ValueError(
                f"Credential '{norm_key}' tidak ditemukan di vault tenant '{tid}' "
                "(fallback environment host dinonaktifkan untuk tenant non-default)"
            )
        value = os.environ.get(norm_key)
        if not value:
            raise ValueError(f"Credential '{norm_key}' tidak ditemukan di vault maupun environment")
        self._cache[cache_key] = value
        return value


class VaultStore:
    """CRUD metadata & secret terenkripsi-at-rest di tabel `vault_secrets`.

    Tidak pernah mengembalikan plaintext maupun ciphertext lewat `list_keys()`.
    Gagal keras (ValueError) saat `set_secret()` dipanggil tanpa
    `OPENCLAWN_ENCRYPTION_KEY` (CLAUDE.md §1.2).
    """

    def __init__(self, db, tenant_id: str | None = None):
        self.db = db
        self._tenant_id = tenant_id

    async def set_secret(
        self,
        key_name: str,
        plaintext: str,
        description: str = "",
        tenant_id: str | None = None,
        *,
        allowed_roles: list[str] | None = None,
    ) -> dict:
        tid = current_tenant_id(tenant_id if tenant_id is not None else self._tenant_id)
        key = (key_name or "").strip().upper()
        if not SECRET_KEY_RE.match(key):
            raise ValueError(
                "Nama key harus huruf besar/angka/underscore, diawali huruf (mis. MY_API_KEY)"
            )
        if not plaintext or not plaintext.strip():
            raise ValueError("Nilai secret tidak boleh kosong")
        roles_clean = [str(r).strip() for r in (allowed_roles or []) if str(r).strip()]
        ciphertext = encrypt_secret(plaintext.strip())
        await self.db.execute(
            """INSERT INTO vault_secrets
               (tenant_id, key_name, ciphertext, description, allowed_roles_json, updated_at)
               VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(tenant_id, key_name) DO UPDATE SET
                   ciphertext=excluded.ciphertext,
                   description=excluded.description,
                   allowed_roles_json=excluded.allowed_roles_json,
                   updated_at=CURRENT_TIMESTAMP""",
            (
                tid,
                key,
                ciphertext,
                (description or "").strip()[:160],
                json.dumps(roles_clean),
            ),
        )
        return {"ok": True, "key_name": key, "tenant_id": tid, "allowed_roles": roles_clean}

    async def delete_secret(self, key_name: str, tenant_id: str | None = None) -> dict:
        tid = current_tenant_id(tenant_id if tenant_id is not None else self._tenant_id)
        key = (key_name or "").strip().upper()
        if not SECRET_KEY_RE.match(key):
            return {"ok": False, "error": "invalid key name"}
        await self.db.execute(
            "DELETE FROM vault_secrets WHERE tenant_id=? AND key_name=?", (tid, key)
        )
        return {"ok": True, "key_name": key, "tenant_id": tid}

    async def list_keys(self, tenant_id: str | None = None) -> list[dict]:
        """Kembalikan metadata key saja — TIDAK PERNAH nilai secret/ciphertext."""
        tid = current_tenant_id(tenant_id if tenant_id is not None else self._tenant_id)
        rows = await self.db.fetchall(
            "SELECT key_name, description, allowed_roles_json, updated_at FROM vault_secrets "
            "WHERE tenant_id=? ORDER BY key_name",
            (tid,),
        )
        db_map: dict[str, dict] = {}
        for r in rows:
            try:
                roles = json.loads(r.get("allowed_roles_json") or "[]")
                if not isinstance(roles, list):
                    roles = []
            except (json.JSONDecodeError, TypeError):
                roles = []
            db_map[r["key_name"]] = {
                "key_name": r["key_name"],
                "description": r.get("description") or "",
                "allowed_roles": [str(x) for x in roles],
                "updated_at": str(r.get("updated_at") or ""),
                "source": "vault",
                "configured": True,
            }
        return list(db_map.values())

    async def provider_key_status(self) -> list[dict]:
        """Status ketersediaan API key provider (tanpa membocorkan nilai)."""
        vault_rows = {r["key_name"] for r in await self.list_keys()}
        out: list[dict] = []
        for key_name, label in PROVIDER_ENV_KEYS:
            in_vault = key_name in vault_rows
            in_env = bool(os.environ.get(key_name))
            source = "vault" if in_vault else ("env" if in_env else "missing")
            out.append(
                {
                    "key_name": key_name,
                    "label": label,
                    "configured": in_vault or in_env,
                    "source": source,
                }
            )
        return out


# ── Enkripsi-at-rest untuk credential yang HARUS disimpan di DB ────────────────


def _derive_fernet_key(raw: str) -> bytes:
    """Fernet butuh key 32-byte url-safe base64 — turunkan dari string apa pun
    di OPENCLAWN_ENCRYPTION_KEY (operator cukup generate string acak panjang,
    tak perlu tahu format Fernet)."""
    return base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())


def _get_fernet() -> Fernet:
    key = os.environ.get(_FERNET_KEY_ENV)
    if not key:
        raise ValueError(
            f"{_FERNET_KEY_ENV} tidak diset — wajib untuk menyimpan credential at-rest "
            "(mis. env var server MCP atau secret Vault). Generate: "
            'python3 -c "import secrets; print(secrets.token_urlsafe(32))" lalu isi di .env.'
        )
    return Fernet(_derive_fernet_key(key))


def encrypt_secret(plaintext: str) -> str:
    """Enkripsi string untuk disimpan at-rest. Raises ValueError bila
    OPENCLAWN_ENCRYPTION_KEY belum diset — fail loud, jangan diam-diam
    simpan plaintext (CLAUDE.md §1.2)."""
    return _get_fernet().encrypt(plaintext.encode()).decode()


def decrypt_secret(ciphertext: str) -> str:
    """Dekripsi nilai dari encrypt_secret(). Raises ValueError (key tak diset)
    atau cryptography.fernet.InvalidToken (key salah / bukan ciphertext valid —
    mis. baris LAMA pra-enkripsi yang masih plaintext JSON). Caller yang perlu
    kompatibel dengan data lama harus tangkap keduanya dan fallback sendiri
    (lihat core/mcp_registry.py)."""
    return _get_fernet().decrypt(ciphertext.encode()).decode()
