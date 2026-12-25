# `roles/` — Sistem Multi-Role dan Kontrak Handoff

Inovasi 4: handoff antar role menggunakan Pydantic contract yang tervalidasi. Output tidak valid disimpan dengan `validation_ok=0` untuk debugging — tidak pernah crash.

> **Cache & discovery cepat (`roles/registry.py`):** `available_roles()` memakai `os.scandir` satu-level (anti path traversal) dan `load_soul()` menyimpan cache in-memory tervalidasi `(st_mtime_ns, st_size)` dengan `clear_soul_cache()` (dipanggil otomatis oleh `core/bot_builder.py` saat bot kustom dibuat/diubah/dihapus).
>
> **Cakupan 40 tool pada role bawaan (`roles/*/soul.toml`):** `dev` mendapat seluruh 10 tool baru (`file_delete`, `file_move`, `file_info`, `dir_tree`, `doc_read`, `csv_query`, `memory_write`, `calc`, `diff_text`, `datetime_now`); `pm`, `qa`, dan `data` mendapat 8 tool non-destruktif (`file_info`, `dir_tree`, `doc_read`, `csv_query`, `memory_write`, `calc`, `diff_text`, `datetime_now`); `security` tetap ketat read-only (tanpa `file_delete`, `file_move`, maupun `memory_write`).

---

## `roles/contracts.py`

Mendefinisikan contract (tipe output) untuk setiap role. Semua contract adalah Pydantic `BaseModel`.

### `PMOutput`

Contract output untuk role **Product Manager**.

| Field | Tipe | Default | Keterangan |
|---|---|---|---|
| `summary` | `str` | wajib | Ringkasan permintaan/keputusan |
| `user_stories` | `list[str]` | `[]` | Daftar user story |
| `acceptance_criteria` | `list[str]` | `[]` | Kriteria penerimaan |
| `priority` | `str` | `"medium"` | Prioritas: `"low"`, `"medium"`, atau `"high"` |
| `open_questions` | `list[str]` | `[]` | Pertanyaan terbuka yang belum terjawab |

### `QAOutput`

Contract output untuk role **QA Engineer**.

| Field | Tipe | Default | Keterangan |
|---|---|---|---|
| `test_cases` | `list[str]` | `[]` | Daftar test case |
| `coverage_gaps` | `list[str]` | `[]` | Area yang belum tercover test |
| `severity_matrix` | `dict[str, str]` | `{}` | Map komponen → severity level |
| `pass_criteria` | `list[str]` | `[]` | Kriteria pass/fail test suite |

### `DevOutput`

Contract output untuk role **Software Developer**.

| Field | Tipe | Default | Keterangan |
|---|---|---|---|
| `approach` | `str` | wajib | Deskripsi pendekatan implementasi |
| `files_changed` | `list[str]` | `[]` | Daftar file yang dimodifikasi |
| `risks` | `list[str]` | `[]` | Risiko yang teridentifikasi |
| `needs_review` | `bool` | `True` | Apakah butuh code review |

### `DataOutput`

Contract output untuk role **Data** (analisis, eksplorasi, statistik, modeling dasar). Sengaja kaya: analisis tanpa metodologi & keterbatasan eksplisit mudah menyesatkan.

| Field | Tipe | Default | Keterangan |
|---|---|---|---|
| `summary` | `str` | wajib | Ringkasan temuan utama |
| `findings` | `list[str]` | `[]` | Temuan terperinci |
| `methodology` | `str` | `""` | Bagaimana angka dihitung (sumber, langkah) |
| `metrics` | `dict[str, str]` | `{}` | Map metrik → nilai |
| `caveats` | `list[str]` | `[]` | Keterbatasan, bias, asumsi |
| `recommendations` | `list[str]` | `[]` | Rekomendasi tindak lanjut |
| `confidence` | `str` | `"medium"` | `"low"`, `"medium"`, atau `"high"` |

### `SecurityOutput`

Contract output untuk role **Security & Privacy** (advisory). Lapisan saran governance — **bukan** jaminan keamanan (pertahanan utama tetap isolasi container & Vault, lihat CLAUDE.md §1 & §17).

| Field | Tipe | Default | Keterangan |
|---|---|---|---|
| `summary` | `str` | wajib | Ringkasan postur risiko |
| `pii_detected` | `bool` | `False` | Apakah data pribadi teridentifikasi dalam ruang lingkup |
| `findings` | `list[str]` | `[]` | Temuan risiko terperinci |
| `severity_matrix` | `dict[str, str]` | `{}` | Map temuan → severity |
| `mitigations` | `list[str]` | `[]` | Mitigasi yang dapat ditindak |
| `compliance_notes` | `list[str]` | `[]` | Catatan kepatuhan (mis. retensi, minimisasi) |
| `risk_level` | `str` | `"medium"` | `"low"`, `"medium"`, `"high"`, atau `"critical"` |

### `CONTRACT_REGISTRY`

Dict mapping role → contract class:
```python
CONTRACT_REGISTRY = {
    "pm": PMOutput,
    "qa": QAOutput,
    "dev": DevOutput,
    "data": DataOutput,
    "security": SecurityOutput,
}
```

---

## `roles/registry.py`

Mengatur handoff antar role dengan validasi contract.

> **`available_roles(roles_dir="roles") → set[str]`** — audit produksi
> 2026-09-18 (kritis, privilege escalation): validator SATU-SATUNYA yang
> aman untuk string `role` yang datang dari luar (form field
> `/chat/stream`/`/converse/stream`, argumen tool `task_graph_submit`)
> SEBELUM dipakai membangun path filesystem manapun. Glob satu-level
> `roles_dir/*/soul.toml`, mengembalikan `p.parent.name` (selalu SATU
> komponen path, tak pernah mengandung `/` atau `..`) — jadi `role in
> available_roles()` menutup celah path traversal sepenuhnya, beda dari
> sekadar `Path(...).exists()` yang tetap `True` untuk traversal yang
> berujung ke `soul.toml` NYATA di luar `roles/`. Dipakai independen
> (defense-in-depth) di `core/agent_loop.py::AgentLoop._load_soul_once`,
> `core/router.py::SmartRouter._load_soul` (dilewati bila `soul_path`
> eksplisit diberikan — jalur test/tooling internal, bukan role mentah dari
> luar), `core/late_execute.py::execute_orphan_approval`, dan
> `core/task_graph.py::TaskGraph.validate` (menggantikan cek `.exists()`
> lama yang lemah).

### Kelas: `RoleNegotiator`

**`__init__(db)`**

**`handoff(session_id, from_role, to_role, task_input, agent_factory) → dict`** *(async)*  
Alur handoff lengkap:

1. Lookup contract dari `CONTRACT_REGISTRY[to_role]`
2. Instansiasi sub-agent via `agent_factory(to_role)`
3. Prompt sub-agent dengan task + schema JSON contract
4. Kumpulkan teks dari event `type=="token"` (sub-agent `run()` yield `AgentEvent`, bukan str)
5. Validasi output dengan `parse_contract()`
6. Simpan ke tabel `role_handoffs` (selalu simpan, valid atau tidak — untuk debugging)

> **Helper modul-level `parse_contract(raw, contract_cls) → tuple[dict, bool]`** — parse JSON (toleran pembungkus ```json) → instance contract; gagal → `({"raw","error"}, False)`. Dipakai ulang oleh `RoleNegotiator` dan `ConversationOrchestrator` (`core/conversation.py`), yang juga menulis `role_handoffs` untuk pola Pipeline (degrade graceful: validasi gagal → teruskan teks mentah, percakapan tetap lanjut).

Return:
```python
{
    "from": "pm",
    "to": "qa",
    "output": {...},  # dict dari Pydantic model atau {"raw": ..., "error": ...}
    "valid": True     # atau False jika validasi gagal
}
```

**`_validate(raw, contract_cls) → tuple[dict, bool]`** *(private)*  
Parse JSON dari output LLM, validasi dengan Pydantic:
- Sukses → `(model.model_dump(), True)`
- Gagal (JSON error atau validation error) → `({"raw": ..., "error": ...}, False)`

Tidak pernah raise exception — selalu return tuple.

---

## `roles/{pm,qa,dev,data,security}/soul.toml`

File konfigurasi kepribadian tiap role. Dibaca oleh `SmartRouter` dan `AgentLoop`.

Semua soul kini menyertakan blok **THINK BEFORE YOU ACT** (PLAN → ACT → CRITIQUE): agent merencanakan langkah & asumsi sebelum memakai tool, lalu mengkritik jawabannya sendiri sebelum final (menyelaraskan dengan Inovasi #3 confidence-gated crystallization). Murni prompt — tanpa dependency baru.

**Instruksi eksplisit buat file baru (pm/qa/dev):** ditemukan regresi nyata di mana model
cepat (mis. `gemini-2.0-flash`) diminta membuat file baru ("buatkan file Go...") hanya
mencetak kode sebagai teks chat, tidak pernah memanggil `file_write` — WORKFLOW lama hanya
memberi contoh alur *edit file yang sudah ada*, tak ada dorongan eksplisit untuk kasus file
baru. Ketiga soul kini punya baris eksplisit: permintaan simpan/tulis/buat file → WAJIB
panggil tool tulis (`file_write`/dll.), cetak-di-chat-saja tidak dianggap selesai. Lihat juga
`docs/core.md` § `AgentEvent(type="file_created")` dan `docs/web.md` § `GET /workspace/download`
— agar file yang berhasil ditulis bisa langsung diunduh dari UI.

**Instruksi format-ke-tool (pm/qa/dev, § user report — "buat PRD dalam PDF/Word" tak
memicu tool call sama sekali):** data DB (`routing_events`/`tool_invocations`) menunjukkan
model lokal (Gemma4) *bisa* memanggil tool dengan benar (satu kali, sukses) untuk permintaan
sederhana, tapi untuk permintaan format dokumen (PDF/Word/Excel) kadang tidak memanggil tool
apa pun — instruksi lama hanya menyebut `file_write` generik, tidak eksplisit `doc_write`/
`pdf_write` untuk format office/PDF. Ketiga soul kini punya pemetaan format→tool eksplisit:
PDF → `pdf_write`; Word/PowerPoint/Excel → `doc_write` (format sesuai); kode, markdown, CSV,
YAML, atau catatan biasa → `file_write` (CSV/YAML ditulis langsung sebagai teks konten, tanpa
tool/dependency baru — keduanya plain text). QA sekaligus mendapat akses `doc_write`+
`pdf_write` yang sebelumnya tak ada di `[tools] allowed` (test-case matrix sebagai Excel,
laporan bug/review sebagai PDF untuk stakeholder non-teknis).

**`set_workdir` — pindah folder kerja lewat chat (§ user request):** sebelumnya folder kerja
HANYA bisa diubah lewat field UI (`workdir-input`) sekali per-request — tak ada cara
mengubahnya di tengah percakapan. Semua 5 role (termasuk `security`, read-only tapi tetap
boleh navigasi ke folder lain) kini punya tool `set_workdir` di `[tools] allowed` + baris
instruksi kapan memakainya. Perpindahan langsung berlaku untuk sisa turn (ContextVar) DAN
bertahan ke turn berikutnya dalam sesi yang sama (tersimpan `session_workspace`, lihat
`docs/tools.md` § `SetWorkdirTool` dan `docs/database.md` § `session_workspace`) — mirip
`cd` sungguhan, bukan cuma sekali pakai.

### Format

```toml
[meta]
role = "pm"
name = "PM Agent"

[system_prompt]
content = """
Kamu adalah agent Product Manager.
...
"""

[tools]
allowed = ["file_read", "web_fetch", ...]

[routing]
prefer_local = true
upgrade_keywords = ["arsitektur", "strategi", ...]

[contract]
output_type = "PMOutput"
```

### Perbedaan antar role

| Role | `prefer_local` | Fokus | Akses tool |
|---|---|---|---|
| **pm** | `true` | Breakdown, prioritas, acceptance criteria | baca + tulis file (`file_write`/`doc_write`/`pdf_write`), web_search/fetch (tanpa eksekusi), `mcp__connector__*` |
| **qa** | `false` | Review, test case, edge case | baca + tulis (`file_write`/`doc_write`/`pdf_write`), shell_run/code_run/**build_sandbox_image**/**sandbox_persist_enable** (sandboxed), `mcp__connector__*` |
| **dev** | `false` | Implementasi, fix, refactor | set penuh: baca/tulis/edit/patch (`file_write`/`doc_write`/`pdf_write`), shell_run/code_run/**build_sandbox_image**/**sandbox_persist_enable**, http_request, `mcp__connector__*` |
| **data** | `false` | Analisis, eksplorasi, statistik, insight, modeling dasar | baca + db_query (SELECT) + code_run/**build_sandbox_image**/**sandbox_persist_enable** (hitung statistik/modeling di sandbox) + `mcp__connector__*`; **tanpa tulis file** |
| **security** | `true` | Audit keamanan & privasi (advisory) | **read-only mutlak**: glob/grep/list_dir/file_read/pdf_read/db_query(SELECT)/json_query/memory_search; tanpa tulis/eksekusi/network/MCP |

**`prefer_local = true`** (PM, security): cenderung tetap di Ollama untuk query biasa, naik ke cloud hanya jika kata kunci upgrade cocok atau skor tinggi. Untuk **security**, ini juga pilihan privasi — data sensitif lebih baik tidak keluar box bila tidak perlu. QA/Dev/Data tidak prefer local — lebih agresif naik ke cloud untuk tugas berat.

**PM: PRD/dokumen di-reroute ke cloud (fix bug "No answer").** `roles/pm/soul.toml` menggabungkan `upgrade_keywords` (+3, mencakup "PRD"/"dokumen"/"document") DENGAN `multistep_keywords` (+2, keyword sama) — kombinasi ini menembus `Complexity.COMPLEX` (cloud), bukan berhenti di `MODERATE` (`qwen3.5:9b`, masih lokal). Akar masalah: `gemma4:e4b` (tier termurah) bisa merencanakan tool call yang BENAR di dalam `<think>` untuk permintaan dokumen terstruktur, tapi kehabisan giliran reasoning sebelum sempat keluar ke aksi nyata — stream berhenti *natural* (`done: true`), bukan dipotong `max_tokens`. Menaikkan `CONFIG.llm_max_tokens_with_tools` saja terbukti tidak cukup (§ `docs/infra.md`); fix yang bekerja adalah reroute ke model lebih kuat. Diuji di `test_pm_prd_request_routes_to_cloud_not_local_reasoning_model` (`tests/test_router.py`).

**Role `security` read-only by design** (keputusan owner, selaras CLAUDE.md §17): ia *menyarankan* mitigasi, tidak menerapkannya. Bila perlu perubahan, ia menyerahkan ke Dev. Ini ditegakkan oleh test `test_security_role_is_read_only` — menambah tool tulis/eksekusi ke soul security akan menggagalkan test.

**Akses OpenConnector (MCP, third-party — TODO.md § Prioritas 6 follow-up):** `pm`, `qa`,
`dev`, `data` punya `mcp__connector__*` di `[tools] allowed` — izin wildcard scoped ke
server MCP bernama `connector` saja (bukan `mcp__*` global), mengikuti pola opt-in
per-server dari `core/agent_loop.py::_tool_allowed` (lihat `docs/core.md`). Ini LAPIS KEDUA
dari dua lapis opt-in: server `connector` masih harus didaftarkan lebih dulu lewat `/mcp`
(discover tool-nya ke `TOOL_REGISTRY`) sebelum wildcard di soul ini punya efek — tanpa
server terdaftar, `mcp__connector__*` di `allowed` tidak mencocokkan apa pun. Setiap
pemanggilan tool MCP tetap `requires_approval=True` (§1) terlepas dari izin role.

**`security` SENGAJA DIKECUALIKAN** dari `mcp__connector__*` — bukan alpa. Tool OpenConnector
di-discover dinamis dari server pihak ketiga; sifatnya (tulis/network, mis. kirim email,
panggil API eksternal) tak diketahui di muka, dan wildcard tak bisa diperiksa satu-satu
terhadap prinsip *read-only mutlak* role ini. Ditegakkan `test_security_role_is_read_only`
(`tests/test_contracts.py`) — bagian kedua dari test itu melarang SEMUA wildcard `mcp__*`
di `allowed`, bukan hanya nama tool spesifik, justru karena tool MCP tak enumerable di muka.

---

## Cara Menambah Role Baru

1. Buat folder `roles/namaRole/` + tulis `soul.toml` (format di atas, termasuk blok PLAN → ACT → CRITIQUE).
2. Tambah contract class di `contracts.py` dan daftarkan di `CONTRACT_REGISTRY` (key = nama folder).
3. Web UI **otomatis menemukan** role via `available_roles()` di `web/main.py` (scan `roles/*/soul.toml`). Untuk mengatur urutan tampil & label, tambahkan ke `_ROLE_ORDER` dan `ROLES_META` di `web/main.py`, dan (opsional) label chip pendek di `ROLE_LABEL`/`chip_labels` pada `web/templates/index.html`. Untuk warna bubble, tambahkan aturan `.msg.assistant.role-<nama>` + `.role-chip.active[data-role="<nama>"]` di `web/static/style.css`.
4. Tulis test: validasi contract + (otomatis tercakup) `test_all_souls_loadable_and_well_formed` & `test_soul_output_type_matches_registry` akan memeriksa konsistensi soul ↔ contract.
