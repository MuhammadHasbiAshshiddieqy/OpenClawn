import json
import os
import tomllib

from pydantic import BaseModel, ValidationError

from infra.database import DatabaseManager
from roles.contracts import CONTRACT_REGISTRY

_DEFAULT_ROLES_DIR = "roles"
_SOUL_CACHE: dict[str, tuple[int, int, dict]] = {}


def clear_soul_cache() -> None:
    """Bersihkan cache in-memory `soul.toml` (dipanggil saat bot dibuat/diubah/dihapus)."""
    _SOUL_CACHE.clear()


def available_roles(roles_dir: str = _DEFAULT_ROLES_DIR) -> set[str]:
    """Nama role yang BENAR-BENAR ada (subdirektori `roles_dir` berisi `soul.toml`).

    Memakai `os.scandir` (jauh lebih cepat dari `Path.glob`) dan tetap satu-level
    tanpa `/` atau `..` agar aman sebagai allow-list tertutup (audit 2026-09-18).
    """
    found: set[str] = set()
    try:
        with os.scandir(roles_dir) as it:
            for entry in it:
                if entry.is_dir(follow_symlinks=False) and os.path.isfile(
                    os.path.join(entry.path, "soul.toml")
                ):
                    found.add(entry.name)
    except OSError:
        return set()
    return found


def load_soul(role: str, roles_dir: str = _DEFAULT_ROLES_DIR) -> dict:
    """Muat `soul.toml` dengan validasi allow-list & cache mtime/size.

    Selalu memeriksa `role in available_roles(roles_dir)` terlebih dahulu
    (cegah path traversal, audit 2026-09-18). Cache otomatis invalidate bila
    `st_mtime_ns` atau `st_size` berubah.
    """
    if role not in available_roles(roles_dir):
        raise ValueError(f"role tidak dikenal: '{role}'")
    soul_path = os.path.abspath(os.path.join(roles_dir, role, "soul.toml"))
    st = os.stat(soul_path)
    cached = _SOUL_CACHE.get(soul_path)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    with open(soul_path, "rb") as f:
        data = tomllib.load(f)
    _SOUL_CACHE[soul_path] = (st.st_mtime_ns, st.st_size, data)
    return data


def parse_contract(raw: str, contract_cls: type[BaseModel]) -> tuple[dict, bool]:
    """Parse teks mentah → instance contract Pydantic.

    Toleran terhadap pembungkus markdown ```json. Gagal → (dict berisi raw+error, False),
    tidak pernah crash. Dipakai ulang oleh RoleNegotiator dan ConversationOrchestrator.
    """
    try:
        cleaned = raw.strip().replace("```json", "").replace("```", "").strip()
        instance = contract_cls(**json.loads(cleaned))
        return instance.model_dump(), True
    except (json.JSONDecodeError, ValidationError, TypeError) as e:
        return {"raw": raw[:500], "error": str(e)}, False


class RoleNegotiator:
    """
    Inovasi 4: handoff antar role tervalidasi dengan Pydantic contract.
    Output tidak valid → validation_ok=0, simpan raw untuk debugging. Jangan crash.
    """

    def __init__(self, db: DatabaseManager):
        self.db = db

    async def handoff(
        self,
        session_id: str,
        from_role: str,
        to_role: str,
        task_input: str,
        agent_factory,
    ) -> dict:
        contract_cls = CONTRACT_REGISTRY.get(to_role)
        if not contract_cls:
            return {"error": f"Tidak ada contract untuk role '{to_role}'"}

        sub_agent = agent_factory(to_role)
        schema = json.dumps(contract_cls.model_json_schema(), indent=2)
        prompt = (
            f"{task_input}\n\nPENTING: Jawab dalam JSON sesuai schema, tanpa teks lain:\n{schema}"
        )

        # Fix: run() yield AgentEvent, bukan str — kumpulkan teks dari event type "token".
        raw = ""
        async for ev in sub_agent.run(prompt):
            if getattr(ev, "type", None) == "token":
                raw += ev.text

        validated, ok = parse_contract(raw, contract_cls)
        await self.db.execute(
            """INSERT INTO role_handoffs (session_id, from_role, to_role, task_input,
                                          contract_name, output_json, validation_ok)
               VALUES (?,?,?,?,?,?,?)""",
            (session_id, from_role, to_role, task_input, to_role, json.dumps(validated), int(ok)),
        )

        return {"from": from_role, "to": to_role, "output": validated, "valid": ok}

    def _validate(self, raw: str, contract_cls) -> tuple[dict, bool]:
        # Dipertahankan untuk kompatibilitas; delegasi ke helper modul-level.
        return parse_contract(raw, contract_cls)
