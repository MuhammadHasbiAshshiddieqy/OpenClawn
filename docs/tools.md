# `tools/` — Tool yang Bisa Dipanggil Agent

Tool adalah aksi konkret yang bisa dilakukan agent di dunia nyata: baca file, tulis file, fetch URL, jalankan kode. Setiap tool punya schema JSON yang dikirim ke LLM.

---

## `tools/base.py`

### Abstract class: `Tool`

Base class untuk semua tool.

| Atribut/Method | Keterangan |
|---|---|
| `name: str` | Nama tool (dipakai sebagai key di `TOOL_REGISTRY`) |
| `requires_approval: bool` | Default `False`. Set `True` untuk tool destruktif |
| `execute(input_data, vault) → dict` | Eksekusi tool, return dict hasil |
| `schema() → dict` | Return JSON schema tool untuk dikirim ke LLM |

---

## `tools/__init__.py`

### `TOOL_REGISTRY`

Registry global **41 built-in tool** (termasuk `spawn_subagent`) + **Custom HTTP Tools (`custom__*`)** + **MCP Tools (`mcp__*` melalui Inline MCP Policy Gateway `core/mcp_gateway.py`)** yang tersedia. Sandbox mendukung profile `docker` (default), `gvisor` (`--runtime=runsc`), dan `wasm` (`WasmSandbox`, fail-safe tanpa fallback Python host).

```python
TOOL_REGISTRY = {
    # filesystem (workspace-bounded)
    "file_read":    FileReadTool(),      # dukung start_line/end_line (1-indexed)
    "read_many":    ReadManyTool(),
    "file_write":   FileWriteTool(),
    "file_edit":    FileEditTool(),
    "file_append":  FileAppendTool(),
    "apply_patch":  ApplyPatchTool(),
    "file_delete":  FileDeleteTool(),    # approval; tolak root & direktori tidak kosong
    "file_move":    FileMoveTool(),      # approval; move/rename di dalam workspace
    "file_info":    FileInfoTool(),      # metadata + line_count + sha256
    "list_dir":     ListDirTool(),       # thread-safe, sembunyikan file sensitif, truncated
    "dir_tree":     DirTreeTool(),       # pohon direktori rekursif ringkas
    "set_workdir":  SetWorkdirTool(),
    "glob":         GlobTool(),
    "grep":         GrepTool(),          # os.walk pruning SKIP_DIRS + case_insensitive
    "pdf_read":     PdfReadTool(),
    "doc_read":     DocReadTool(),       # .docx/.pptx/.xlsx/.csv/.tsv
    "doc_write":    DocWriteTool(),      # auto-mkdir parent + validasi sections/slides
    "pdf_write":    PdfWriteTool(),      # auto-mkdir parent + validasi sections
    # git (read-only, via sandbox)
    "git_status":   GitStatusTool(),
    "git_diff":     GitDiffTool(),
    "git_log":      GitLogTool(),
    # eksekusi (sandboxed)
    "shell_run":    ShellRunTool(),
    "code_run":     CodeRunTool(),       # tangkap SandboxUnavailable dengan pesan ramah
    "build_sandbox_image": BuildSandboxImageTool(),
    "sandbox_persist_enable": SandboxPersistEnableTool(),
    # akses luar
    "web_fetch":    WebFetchTool(),
    "web_search":   WebSearchTool(),     # safe max_results clamping (1..20)
    "http_request": HttpRequestTool(),
    # data & memori
    "db_query":     DbQueryTool(),       # regex word-boundary anti bypass \n/\t/(
    "csv_query":    CsvQueryTool(),      # filter, sort, projection, aggregasi stdlib
    "memory_search": MemorySearchTool(), # isolasi per-user pada memory_l2
    "memory_write": MemoryWriteTool(),   # simpan fakta memory_l2 per role & user_id
    "json_query":   JsonQueryTool(),
    # utilitas (pure stdlib)
    "calc":         CalcTool(),          # evaluator AST aman tanpa eval()
    "diff_text":    DiffTextTool(),      # unified diff dua file atau dua teks
    "datetime_now": DatetimeNowTool(),   # timezone IANA, offset, selisih ISO-8601
    # interaksi & manajemen
    "ask_user":     AskUserTool(),
    "todo_write":   TodoWriteTool(),
    "task_graph_submit": TaskGraphSubmitTool(),
    "report_blocker": ReportBlockerTool(),
}
```

`AgentLoop` mengakses registry ini untuk lookup dan schema generation. Tool menerima `execute(input_data, vault, db=None)` — `db` (DatabaseManager) hanya dipakai `db_query`/`memory_search`, tool lain mengabaikannya.

> **Jaring pengaman eksekusi (§1.3).** `AgentLoop._execute_tool` membungkus setiap `tool.execute()` dengan: (1) validasi input vs `input_schema` (required fields) — error jelas balik ke model bila salah bentuk, tool tidak dijalankan; (2) `asyncio.wait_for` timeout `tool.timeout_sec` bila tool mendefinisikannya (audit 2026-09-25 — saat ini hanya `task_graph_submit`, = `CONFIG.task_graph_timeout_sec`), selain itu `CONFIG.tool_timeout_sec` (default 40s); (3) try/except yang mengubah exception apa pun menjadi `{"error": ...}` anggun + di-log; (4) pemotongan output seragam ke `CONFIG.tool_max_output`. Satu tool yang menggantung/melempar TIDAK menjatuhkan turn. Setiap eksekusi dicatat ke telemetri (`tool_invocations`) lewat `ToolAudit` — lihat [core.md](core.md) & [database.md](database.md).

> **Workspace sandbox (keamanan #1).** Semua tool filesystem (`file_read`, `file_write`,
> `file_edit`, `file_append`, `apply_patch`, `list_dir`, `glob`, `grep`, `pdf_read`) dibatasi ke `CONFIG.workspace_root` lewat
> `infra/workspace.py::resolve_in_workspace()`. Path yang keluar (lewat `..`, path absolut,
> atau symlink) ditolak dengan `{"error": "...di luar workspace..."}`. Set root via
> env `OPENCLAWN_WORKSPACE` (default `.`).
>
> **File credential dilindungi (audit 2026-09-25 #3).** `.env`/`.env.*` (kecuali
> `.env.example`), `.ssh`, `.aws`, `.gnupg`, `.docker`, `.kube`, `.netrc`, `.npmrc`, dst.,
> serta DB internal (`db_path` + WAL/SHM) ditolak SEMUA tool file walau berada di dalam
> workspace (`infra/workspace.py::is_sensitive_path`), dan di-mask di mount sandbox
> `shell_run`/`git_*`. Sebelumnya workspace default `.` membuat `file_read(".env")` (tanpa
> approval) + `web_fetch` (tanpa approval) cukup untuk mencuri semua API key lewat satu
> prompt injection. **Residual risk jujur:** konten file workspace lain tetap bisa dibaca
> lalu dikirim lewat `web_fetch` — jangan taruh rahasia di luar nama-nama di atas di workspace.

---

## `tools/file_ops.py`

### `FileReadTool`

Baca isi file dari filesystem.

- `requires_approval = False`
- Input: `{"path": "..."}` — path file yang dibaca
- Output sukses: `{"content": "..."}` — isi file (maks 10.000 karakter)
- Output error: `{"error": "..."}` — pesan error jika file tidak ditemukan atau permission denied

### `ReadManyTool`

Baca beberapa file teks dalam **satu** panggilan — hemat tool hop & token vs `file_read` berulang. Read-only.

- `requires_approval = False`
- Input: `{"paths": ["a.py", "b.py", ...]}` (maks `MAX_FILES_PER_BATCH`=10 per panggilan)
- Output: `{"files": [{"path","content","truncated"} | {"path","error"}], "count": N, "skipped": M}`
- Tiap path divalidasi workspace-safe terpisah; satu file gagal **tidak** menggagalkan yang lain (error per-file). Tiap file dipotong ke `PER_FILE_BUDGET` (4.000 char) agar context ringkas.

### `FileWriteTool`

Tulis (atau timpa) seluruh isi file. **Destruktif** → butuh approval. Membuat folder induk bila perlu (masih dalam workspace).

- `requires_approval = True`
- Input: `{"path": "...", "content": "..."}`
- Output sukses: `{"ok": true, "path": "...", "bytes": N}`
- Output error: `{"error": "..."}` jika permission denied atau path di luar workspace

### `FileEditTool`

Edit parsial: ganti `old_string` → `new_string` di file yang sudah ada. Lebih hemat token & aman dari `file_write` untuk perubahan kecil. **Destruktif** → butuh approval.

- `requires_approval = True`
- Input: `{"path": "...", "old_string": "...", "new_string": "...", "replace_all": false}`
- `old_string` harus cocok **persis** & **unik** (muncul >1× tanpa `replace_all` → error)
- Output sukses: `{"ok": true, "path": "...", "replacements": N}`
- Output error: `{"error": "..."}` jika string tidak ditemukan / tidak unik / di luar workspace

### `FileAppendTool`

Tambah konten ke **akhir** file tanpa menimpa (buat bila belum ada). **Destruktif** → butuh approval.

- `requires_approval = True`
- Input: `{"path": "...", "content": "..."}`
- Output sukses: `{"ok": true, "path": "...", "appended": N}`

### `ApplyPatchTool`

Multi-edit **atomik** pada satu file: list `{old_string, new_string}`. Bila satu edit gagal cocok/tidak unik, **tidak ada** perubahan ditulis (file tidak setengah ter-edit). **Destruktif** → butuh approval.

- `requires_approval = True`
- Input: `{"path": "...", "edits": [{"old_string": "...", "new_string": "..."}, ...]}`
- Output sukses: `{"ok": true, "path": "...", "edits_applied": N}`
- Output error: `{"error": "edit #k: ..."}` — seluruh patch dibatalkan

---

## `tools/document.py`

### `PdfReadTool`

Ekstrak teks dari PDF dalam workspace (pakai `pypdf`). Read-only, tanpa approval.

- `requires_approval = False`
- Input: `{"path": "...", "page": <opsional, 1-indexed>}`
- Output: `{"pages": N, "text": "...", "truncated": bool}`
- Output error: `{"error": "..."}` jika file tidak ada / di luar workspace / gagal parse

### `DocWriteTool`

Tulis dokumen terstruktur ke workspace dalam format `docx`/`pptx`/`xlsx`/`md` (pakai `python-docx`, `python-pptx`, `openpyxl` — semua murni-Python). **Destruktif** (menulis file) → butuh approval. Library di-import lazy di dalam `execute` agar dependency hilang gagal anggun.

- `requires_approval = True`
- Input: `{"path": "...", "format": "docx|pptx|xlsx|md", "content": <sesuai format>}`
- Bentuk `content` per format:
  - `md` → string langsung, atau `{title, sections:[{heading, body}]}`
  - `docx` → `{title?, sections:[{heading?, body?, bullets?:[]}]}`
  - `pptx` → `{title?, slides:[{title, bullets:[]}]}`
  - `xlsx` → `{sheet?, headers?:[], rows:[[..],[..]]}`
- Output sukses: `{"path": "...", "format": "...", "ok": true}`
- Output error: `{"error": "..."}` jika format tak dikenal, struktur content salah, path di luar workspace, atau library hilang

**Mitigasi formula-injection XLSX (audit produksi 2026-07-30).** Cell `xlsx` (header
maupun row) sebelumnya tidak meng-escape karakter pemicu formula (`=`, `+`, `-`, `@`,
tab, CR) — risiko CSV/XLSX formula injection standar OWASP kalau konten berasal dari
LLM/web (bukan cuma risiko teoretis). `_escape_formula_cell()` menambahkan prefix `'`
untuk string yang diawali salah satu `_FORMULA_TRIGGER_CHARS`; nilai non-string
(angka, bool) tidak disentuh.

### `PdfWriteTool`

Tulis dokumen **PDF** ke workspace via `reportlab` (murni-Python). **Destruktif** → butuh approval. `reportlab` di-import lazy.

**Audit 2026-09-25:** semua teks di-escape (`_plain`) sebelum masuk `reportlab.Paragraph` — mini-markup Paragraph (`<img src>`, `<a href>`, `<font>`) dari konten LLM sebelumnya ditafsirkan (bisa menyematkan file gambar lokal di luar workspace; markup rusak menggagalkan render). Render PDF, penulisan `doc_write`, dan parsing `pdf_read` dijalankan di thread (`asyncio.to_thread`), tak memblokir event loop.

- `requires_approval = True`
- Input: `{"path": "....pdf", "content": {"title"?, "sections":[{"heading"?, "body"?, "bullets"?:[]}]}}` (bentuk sama `doc_write` docx)
- Output sukses: `{"path": "...", "format": "pdf", "ok": true}`
- Output error: `{"error": "..."}` jika content bukan objek, path di luar workspace, atau `reportlab` hilang

---

## `tools/git.py`

Tiga tool git **read-only** (`requires_approval = False`). Keamanan #1: dijalankan DI DALAM `DockerSandbox` (workspace read-only, `--network none`, non-root) lewat `run_shell` — **tidak ada eksekusi di host**. Command konstan (`git -C /work …`); argumen user (`path`/`count`) dibatasi/di-`shlex.quote` untuk cegah injeksi opsi git arbitrer. Docker absen → error anggun.

### `GitStatusTool` — `git_status`
- Input: `{}` — Output: status porcelain + branch (`git status --porcelain=v1 --branch`)

### `GitDiffTool` — `git_diff`
- Input: `{"path"?: "...", "staged"?: bool, "full"?: bool}` — default `--stat`; `full=true` diff penuh; `staged=true` perubahan ter-stage; `path` membatasi ke satu file
- Output: stdout diff

### `GitLogTool` — `git_log`
- Input: `{"count"?: <1..50, default 15>}` — Output: `hash subjek (author, waktu-relatif)` per baris
- Output error (ketiganya): `{"error": "..."}` jika Docker absen atau workspace bukan repo git

---

## `tools/data.py`

### `DbQueryTool`

Query SQL **SELECT-only** ke DB internal (memori/skill/audit). Menolak INSERT/UPDATE/DELETE/DROP/dll & multi-statement. **Butuh approval** (akses state internal).

**Audit 2026-09-25 (#11):** saat auth aktif (multi-user) hanya **admin** — `_access_role` disuntik `AgentLoop` dari sesi login (nilai dari model ditimpa); sebelumnya member bisa membaca `session_turns`/`approval_log` semua user dengan approval yang ia putuskan sendiri. Tabel `users` dan `mcp_servers` SELALU ditolak (nama tabel dicocokkan setelah kutip/bracket identifier dibuang).

- `requires_approval = True`
- Input: `{"sql": "SELECT ..."}`
- Output: `{"rows": [...], "count": N, "truncated": bool}` (maks 100 baris)
- Output error: `{"error": "..."}` jika bukan SELECT, ada `;`, keyword tulis, atau query gagal
- `db` di-inject dari `AgentLoop`; tanpa `db` → error

### `MemorySearchTool`

Cari di memori agent (`skills`, `memory_l1`, `memory_l2`) via LIKE. Read-only, tanpa approval.

- `requires_approval = False`
- Input: `{"query": "...", "table": "skills|memory_l1|memory_l2"}`
- Output: `{"table": "...", "results": [...], "count": N}`
- Tabel di luar allowlist → error (tidak bisa baca `approval_log`/`routing_events` dari sini)

**Isolasi per-role (audit produksi 2026-07-30).** SEBELUMNYA query di sini tidak
difilter role sama sekali (`requires_approval=False` pula) — satu role bisa baca
memori/skill privat role lain tanpa approval, melanggar isolasi yang sama dijaga
skill visibility (`private`/`shared`/`inherited`). Sekarang query WAJIB `_role`
(diinjeksi SISTEM oleh `agent_loop.py`, BUKAN dari argumen LLM — model tak boleh
mengarang role sendiri; pola sama `todo_write`/`report_blocker`/`set_workdir`).
Tanpa konteks role → **fail-closed**, `{"error": "konteks role tidak tersedia — pencarian ditolak"}`,
bukan diam-diam mengembalikan lintas-role. Untuk tabel `skills`: hasil dibatasi ke
skill role SENDIRI (visibility apa pun) + skill role LAIN hanya bila `shared`/`inherited`
(pola sama `SkillDecayManager.get_active_skills`, `docs/memory.md`). Untuk
`memory_l1`/`memory_l2`: dibatasi `role=?` saja (kedua tabel ini belum punya konsep visibility lintas-role).

### `JsonQueryTool`

Ekstrak nilai dari JSON via dot-path (stdlib). Read-only, tanpa approval.

- `requires_approval = False`
- Input: `{"json": <string|object>, "path": "a.b.0.c"}` (path kosong = seluruh data)
- Output: `{"value": ...}`
- Output error: `{"error": "..."}` jika JSON tidak valid / path tidak ditemukan

---

## `tools/search.py`

### `GlobTool`

Cari file berdasarkan pola glob dalam workspace. Melewati `.git`, `node_modules`, `.venv`, `__pycache__`, dll. **Audit 2026-09-25 (#10):** hasil yang target nyatanya (setelah ikut symlink) di luar workspace, file sensitif, atau pattern berisi `..` disembunyikan; pattern absolut → error anggun. Scan berjalan di thread (`asyncio.to_thread`) — sebelumnya memblokir event loop untuk semua user.

- `requires_approval = False`
- Input: `{"pattern": "**/*.py", "path": "<subfolder opsional>"}`
- Output: `{"matches": ["rel/path.py", ...], "count": N}` (maks 200)

### `GrepTool`

Cari teks/regex di dalam isi file pada workspace. **Audit 2026-09-25 (#10):** tidak lagi mengikuti symlink ke luar workspace (sebelumnya `notes.txt -> ~/.aws/credentials` terbaca tanpa approval padahal `file_read` sudah menolaknya — dibuktikan dengan reproduksi) dan melewati file sensitif. Scan di thread, tak memblokir event loop.

- `requires_approval = False`
- Input: `{"pattern": "<regex>", "path": "<subfolder opsional>"}`
- Output: `{"matches": [{"file","line","text"}], "count": N, "truncated": bool}` (maks 100)
- Output error: `{"error": "..."}` jika regex tidak valid

**Mitigasi ReDoS (audit produksi 2026-08-02).** Pattern dari LLM dijalankan tanpa
approval ke semua file workspace — pattern catastrophic-backtracking (mis. `(a|a)+$`)
sebelumnya bisa macetkan proses tanpa batas (stdlib `re` tak punya timeout native,
dan `asyncio.wait_for` tak bisa membatalkan regex CPU-bound yang sedang jalan).
Dependency `regex` ditambahkan (CLAUDE.md §7 Pengecualian sadar #5, drop-in
replacement `re` dengan parameter `timeout=` native — diverifikasi langsung sebelum
dipilih, bukan diasumsikan dari dokumentasi library). Tiap baris dicocokkan dengan
`compiled.search(line, timeout=GREP_LINE_TIMEOUT_SEC)`; pada `TimeoutError` PERTAMA,
**seluruh pencarian dihentikan** (bukan cuma baris itu dilewati) — pattern yang
lambat di satu baris akan lambat lagi di baris berikutnya, jadi melanjutkan scan
tetap DoS agregat walau tiap panggilan individual dibatasi. Output pada kasus ini:
`{"error": "Regex terlalu lambat pada satu baris (kemungkinan catastrophic backtracking) — pencarian dihentikan."}`.

---

## `tools/web.py`

> **Anti-SSRF (`_ssrf_guard`, §1 keamanan dulu).** `web_fetch` & `http_request` memanggil `_ssrf_guard(url)` SEBELUM request keluar. Guard me-resolve DNS host lalu menolak bila salah satu alamat **bukan publik** (`ip.is_global == False`): loopback (`localhost`/`127.0.0.1`/`::1`), privat RFC1918 (`10.x`/`192.168.x`/`172.16.x`), dan link-local — termasuk endpoint metadata cloud `169.254.169.254`. Resolusi DNS di guard menangkap domain yang mengarah ke IP internal, bukan hanya literal IP; guard dijalankan di thread (`asyncio.to_thread`) agar `getaddrinfo` tak memblokir event loop.
>
> **Validasi ulang di titik connect (audit 2026-09-25).** Guard saja tak menutup DNS rebinding — httpx me-resolve LAGI saat connect (domain TTL 0 bisa menjawab IP publik ke guard lalu `169.254.169.254` ke koneksi). Ketiga tool web kini memakai `_outbound_client()`: transport httpx dengan `_PublicOnlyBackend` (network backend httpcore) yang me-resolve, menolak bila ADA alamat non-publik (IPv4-mapped IPv6 dinilai sebagai IPv4-nya), lalu connect ke IP yang sudah divalidasi itu — TLS tetap memakai hostname asli. Dipasang lewat atribut privat `transport._pool._network_backend` (httpx 0.28 tak punya parameter publik; versi dikunci `uv.lock`, dijaga `tests/test_tools.py::test_outbound_client_uses_public_only_backend`). Bila env `*_PROXY` diset, pinning dilewati (koneksi ke proxy) dan guard awal tetap berlaku.

### `WebFetchTool`

Fetch konten dari URL publik via HTTP GET. **Keputusan 2026-09-26:** `requires_approval=False` tetap, tapi `AgentLoop` mewajibkan approval bila turn itu sudah membaca data privat (lihat `docs/core.md` § Approval berbasis taint).

- `requires_approval = False`
- Input: `{"url": "..."}` — scheme wajib `http://`/`https://`
- Output sukses: `{"status": 200, "content": "...", "truncated": bool}` — konten dipotong ke `CONFIG.tool_max_output` (seragam dengan tool lain)
- Output error: `{"error": "..."}` jika HTTP error, scheme tak valid, atau **diblokir SSRF guard**

Timeout 30 detik, ikut redirect otomatis.

### `WebSearchTool`

Cari di web via Tavily API. API key (`TAVILY_API_KEY`) diambil lewat **Vault** saat outbound — tidak pernah masuk prompt/context (§1.2).

- `requires_approval = False`
- Input: `{"query": "...", "max_results": 5}`
- Output: `{"query": "...", "results": [{"title","url","snippet"}], "answer": "..."}`
- Output error: `{"error": "...TAVILY_API_KEY..."}` jika key tidak ada (gagal anggun)

### `HttpRequestTool`

HTTP request generik (GET/POST/PUT/PATCH/DELETE) ke API eksternal. **Destruktif** → butuh approval.

- `requires_approval = True`
- Input: `{"url": "https://...", "method": "GET", "headers": {...}, "body": ...}`
- Kredensial: nilai header berformat `"vault:NAMA_KEY"` di-resolve dari Vault (jangan tulis API key langsung). **Audit 2026-09-25 (#3):** `vault_key_allowed()` SELALU menolak credential aplikasi (`OPENCLAWN_*`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `TAVILY_API_KEY`); bila `OPENCLAWN_HTTP_VAULT_KEYS` diisi, hanya nama di sana yang boleh. Request dengan `vault:` juga TAK BISA dilewati trust mode (`uses_vault_credential` → `core/agent_loop.py::_trust_mode_exempt`) — selalu menunggu klik manusia.
- Output sukses: `{"status": N, "body": "...", "truncated": bool}`
- Output error: `{"error": "..."}` jika URL/method tidak valid, kredensial vault hilang, atau **diblokir SSRF guard** (host internal ditolak walau sudah di-approve — approval bukan satu-satunya penghalang)

---

## `tools/interaction.py`

### `AskUserTool`

Tool untuk bertanya klarifikasi ke user. **Interaktif** — eksekusi nyata ditangani `AgentLoop._execute_tool` lewat `QuestionGate` (lihat [security.md](security.md)): agent mengirim pertanyaan, UI menampilkan kotak jawaban, jawaban user dikembalikan ke agent.

- `requires_approval = False`
- Input: `{"question": "..."}`
- Output: `{"answer": "<jawaban user>"}` (atau penanda timeout bila user tak menjawab dalam batas waktu — fail-soft, agent lanjut dengan asumsi)
- `execute()` di tool ini hanya fallback non-interaktif (mis. test langsung di luar agent loop); jalur utama lewat `QuestionGate`.

---

## `tools/todo.py`

### `TodoWriteTool` — `todo_write`

Agent mengelola daftar langkah multi-step yang terlihat user. Tiap panggilan **mengganti** seluruh daftar sesi (snapshot, pola sama harness). Menulis ke tabel internal `agent_todos` (bukan filesystem) → **tanpa approval**.

- `requires_approval = False`
- Input: `{"todos": [{"content": "...", "status": "pending|in_progress|completed"}, ...]}` (maks 30 item)
- `session_id` disuntik `AgentLoop` sebagai `_session_id` (model tak mengarang sesi)
- Output sukses: `{"ok": true, "total": N, "counts": {pending, in_progress, completed}}`
- Output error: `{"error": "..."}` jika `todos` bukan list/kosong, status tak valid, atau konteks sesi/DB hilang

---

## `tools/task_graph_submit.py`

### `TaskGraphSubmitTool` — `task_graph_submit`

**[§ Task Graph, dari `IMPROVEMENT-Sandbox-Isolation-Parallelization.md` Fase
1+2]** Agent memecah SATU goal jadi beberapa subtask EKSPLISIT dengan
dependency — bukan auto-decompose LLM terpisah (owner memilih submission
eksplisit untuk versi ini, lihat `docs/core.md` § Task Graph). Subtask
independen (tak saling `depends_on`) berjalan **PARALEL**, masing-masing
sebagai `AgentLoop` terpisah dengan sesi sendiri (context hygiene — tak ada
transkrip mentah dibagi antar-subtask). Tool ini **BLOCKS** sampai seluruh
graph selesai (belum ada endpoint polling/observability terpisah di versi
ini — itu fase lanjutan yang ditunda) lalu mengembalikan ringkasan hasil
tiap subtask sebagai return value.

- `requires_approval = False` — tool ini SENDIRI hanya mengorkestrasi turn
  agent lain, tak melakukan aksi destruktif langsung. Aksi destruktif yang
  subtask-nya coba lakukan tetap digerbangi individual: tiap subtask SELALU
  `autopilot=True` (lihat `core/task_executor.py`), jadi tool butuh-approval
  di dalamnya diantri sebagai proposal (`queue_proposal`), TIDAK menggantung.
- Input: `{"goal": "..." (opsional), "nodes": [{"node_id", "role", "prompt",
  "depends_on": [...] (opsional)}]}` (maks 20 subtask)
- Validasi SEBELUM DB/eksekusi disentuh (fail-closed, semua-atau-tidak):
  field wajib per node, `depends_on` harus list string, lalu
  `TaskGraph.validate()` (node_id duplikat, `depends_on` ke node tak dikenal,
  role tak dikenal, siklus) — pelanggaran apa pun → `{"error": "..."}` TANPA
  satu baris DB pun tertulis, TANPA satu subtask pun dimulai.
- `session_id`/`role` disuntik `AgentLoop` sebagai `_session_id`/`_role`
  (pola sama `todo_write` dkk); `_user_id` JUGA disuntik khusus tool ini
  (dipakai `task_graphs.owner_user_id`, `None` bila `user_id == "default"`)
  — tool lain di atas tak memakainya, jadi tak ikut disuntik.
- Output sukses: `{"status": "completed"|"partial"|"failed", "nodes":
  {node_id: {"status", "result_summary", "error"}}}`.
- Output error: `{"error": "..."}` bila validasi gagal atau konteks sesi/DB hilang.
- Izin role: `pm`/`dev`/`qa`/`data` (role yang sudah punya `todo_write`) —
  BUKAN `security` (read-only, konsisten tool set terbatasnya).

---

## `tools/blocker.py`

### `ReportBlockerTool` — `report_blocker`

Agent menandai hambatan secara **terstruktur** (terinspirasi *proactive blocker reporting* Multica). Beda dari `ask_user` (yang MEMBLOKIR menunggu jawaban): `report_blocker` **asinkron** — agent melaporkan lalu boleh lanjut/berhenti, user meninjau di `/activity`. Menulis ke `agent_blockers` → **tanpa approval**.

- `requires_approval = False`
- Input: `{"summary": "...", "detail": "...", "severity": "low|medium|high"}` (default `medium`)
- `session_id` & `role` disuntik `AgentLoop` (`_session_id`, `_role`) — model tak mengarang
- Output sukses: `{"ok": true, "reported": "...", "severity": "...", "note": "..."}`
- Output error: `{"error": "..."}` jika `summary` kosong, severity tak valid, atau konteks sesi/DB hilang

---

## `tools/mcp_tool.py`

### `MCPTool` — `mcp__<server>__<tool>`

Adapter: satu tool dari server MCP eksternal → antarmuka `Tool` OpenCLAWN. Kunci integrasi aman: tool MCP **tidak mendapat jalur istimewa** — ia jadi `Tool` biasa di `TOOL_REGISTRY` yang sama, melewati SEMUA pagar (izin per-role, validasi schema, telemetri, timeout, approval).

- `requires_approval = True` **SELALU** (§1: server eksternal tak terkendali; tak bisa di-override). Di autopilot otomatis jadi proposal.
- Nama: `mcp__<server>__<tool>` (prefix `mcp__`) agar tak bentrok & jelas asalnya.
- `execute()`: buang field internal (`_*`), teruskan argumen ke `MCPClient.call_tool`.
- `schema()`: dari server MCP (`input_schema`), deskripsi diberi tanda `[MCP:<server>]`.
- **Izin:** role harus opt-in via `soul.toml [tools] allowed` dengan wildcard `mcp__*` (semua) atau `mcp__<server>__*` (satu server). Tanpa wildcard → ditolak (opt-in eksplisit).

---

## Integrasi OpenConnector (third-party, opsional)

[OpenConnector](https://github.com/oomol-lab/open-connector) (oomol-lab,
**Apache License 2.0**) adalah auth gateway open-source yang menyambungkan
1000+ provider SaaS (GitHub, Gmail, Notion, Slack, dst) ke agent AI lewat MCP,
HTTP/OpenAPI, dan SDK. OpenCLAWN **tidak memvendor/fork kode mereka** —
diintegrasikan murni sebagai server MCP eksternal lewat `MCPRegistry`/`MCPTool`
di atas, konsisten §1.6 CLAUDE.md (tool MCP tak dapat jalur istimewa, selalu
`requires_approval=True`).

Kredit sepenuhnya untuk tim OOMOL/oomol-lab — lisensi Apache-2.0 mengizinkan
pemakaian bebas (termasuk komersial) selama notice lisensi asli dipertahankan
(lihat `NOTICE.md`/`LICENSE.txt` di repo mereka; tak ada dependency kode baru
masuk ke OpenCLAWN, jadi tak ada kewajiban penyertaan notice tambahan di repo
ini di luar kredit README).

### Menjalankan OpenConnector

```bash
# Sebagai service Docker terpisah, opt-in via profile (docker-compose.yml § connector)
docker compose --profile connector up -d connector
```

Dashboard tersedia di `http://localhost:3000` untuk kelola kredensial/koneksi
provider (lihat [Caddyfile.example](../Caddyfile.example) untuk expose lewat
subdomain terpisah, mis. `connector.example.com`, di deployment publik).

### Mendaftarkan sebagai server MCP di OpenCLAWN

Buka halaman `/mcp` (admin-only, TODO.md § Prioritas 5 RBAC) → **Tambah Server**:

| Field | Nilai |
|---|---|
| `name` | `connector` (bebas, jadi prefix tool: `mcp__connector__*`) |
| `transport` | `http` |
| `url` | `http://connector:3000/mcp` (dalam Docker network yang sama) atau `http://localhost:3000/mcp` (akses langsung ke host) |

Setelah tersambung, aktifkan aksesnya per role via `soul.toml`:

```toml
[tools]
allowed = ["mcp__connector__*"]  # semua tool OpenConnector untuk role ini
# atau lebih spesifik bila OpenConnector expose banyak sub-tool per provider
```

OpenConnector expose 4 tool MCP tetap (`list_apps`, `search_actions`,
`get_action_guide`, `execute_action`) — bukan satu tool per provider action,
jadi katalog 1000+ provider mereka tetap ringkas di sisi OpenCLAWN. Approval
tetap wajib untuk tiap eksekusi (§1) walau OpenConnector sendiri sudah
menerapkan kebijakan allow/block-nya sendiri di sisi mereka — dua lapis,
bukan saling menggantikan.

---

## `tools/code.py`

### `CodeRunTool`

Jalankan kode Python dalam Docker sandbox yang terisolasi. **Selalu butuh approval.**

- `requires_approval = True` (selalu)
- Input: `{"code": "..."}`
- Output: lihat `DockerSandbox.run_python()`

Delegasi seluruh eksekusi ke `DockerSandbox` — tidak ada `exec()`, `eval()`, atau `subprocess` langsung ke host.

---

## `tools/sandbox.py`

### Konstanta

| Konstanta | Nilai | Keterangan |
|---|---|---|
| `SANDBOX_IMAGE` | `openclawn-sandbox:latest` | Docker image yang dipakai |
| `SANDBOX_TIMEOUT_SEC` | `30` | Timeout keras eksekusi kode (detik) |
| `SANDBOX_MEM_LIMIT` | `"256m"` | Batas memori container |
| `SANDBOX_CPU_LIMIT` | `"0.5"` | Batas CPU container (50% satu core) |

### Kelas: `DockerSandbox`

**Audit 2026-09-25:** `run_shell` menambahkan mask credential dari `_sensitive_masks(root)` (`-v /dev/null:/work/<file>:ro` untuk file, `--tmpfs /work/<dir>:ro,size=1k` untuk folder; scan `os.walk` di thread, dibatasi 5000 folder/100 entri — workspace raksasa bisa menyisakan file bersarang dalam yang tak ter-mask, di-log `sandbox_mask_scan_truncated`). Saat timeout `asyncio.wait_for`, proses docker client kini di-kill (`_kill_quietly`) alih-alih dibiarkan hidup. Output di-decode `errors="replace"` (sebelumnya `run_python` crash pada byte non-UTF8). `_base_docker_args(mount, tmpfs_size, extra=None)` — `extra` disisipkan SEBELUM image.

**Keputusan/audit 2026-09-26:** `run_python` menaruh skrip di `CONFIG.sandbox_tmp_dir` (volume bersama saat DinD) dan membuat direktori 0755 + skrip 0644 — sebelumnya `TemporaryDirectory` 0700 sehingga container (`nobody`) gagal membaca `/work/script.py` di host Linux (setiap `code_run` gagal; tak terlihat di macOS karena Docker Desktop melonggarkan izin — dibuktikan dengan simulasi Linux).

**Deployment compose dengan sandbox:** `docker compose -f docker-compose.yml -f docker-compose.sandbox.yml up -d --build` — sidecar `docker:27-dind` (privileged, daemon TERPISAH dari host; BUKAN mount `docker.sock` yang = root host), service one-shot `sandbox-image` membangun `openclawn-sandbox:latest` di dalam DinD, app memakai `DOCKER_HOST=tcp://dind:2376` + TLS, workspace `/sandbox/workspace` & temp `/sandbox/tmp` di volume bersama (path sama di kedua sisi). `Dockerfile.role` menyalin Docker CLI + buildx dari `docker:27-cli` (tanpa daemon). Residual risk: kabur dari container sandbox = kontrol atas container dind privileged — lebih terisolasi dari `docker.sock`, bukan setara VM (pertimbangkan gVisor/VM terpisah).

**`run_python(code: str) → dict`** *(async)*  
Jalankan kode Python dalam container Docker yang terisolasi penuh.

Implementasi:
1. Buat temporary directory
2. Tulis kode ke `script.py` dalam temp dir
3. Jalankan `docker run` dengan flag keamanan ketat
4. Tunggu selesai dengan timeout ganda (container timeout + asyncio timeout)
5. Return stdout, stderr, dan exit code

**Flag Docker yang dipakai:**

| Flag | Nilai | Tujuan |
|---|---|---|
| `--network none` | — | Tidak ada akses internet |
| `--memory` | `256m` | Batas memori |
| `--cpus` | `0.5` | Batas CPU |
| `--read-only` | — | Filesystem read-only |
| `--tmpfs /tmp` | `rw,size=64m` | Satu-satunya area writable (ephemeral) |
| `-v {workdir}:/work:ro` | — | Mount script sebagai read-only |
| `--user nobody` | — | Non-root user |
| `--security-opt` | `no-new-privileges` | Cegah privilege escalation |

Kode dijalankan via `timeout {SANDBOX_TIMEOUT_SEC} python /work/script.py` — timeout ganda (Docker + OS timeout) untuk mencegah runaway.

> **Sumber argv tunggal.** Baik `run_python` maupun `run_shell` membangun perintah `docker run` lewat satu helper `_base_docker_args(mount, tmpfs_size)`, sehingga flag keamanan wajib (`_REQUIRED_FLAGS`: `--network none`, `--read-only`, `--user nobody`, `--security-opt no-new-privileges`) tidak bisa terhapus diam-diam di salah satu call site. Test (`test_run_python_argv_enforces_security_flags`, `test_run_shell_argv_enforces_security_flags`) memverifikasi **argv nyata** yang dikirim ke Docker — bukan rekonstruksi manual — sehingga regresi penghapusan flag pasti tertangkap.

> **Runtime isolasi pluggable (§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md
> Fase 5, owner memilih ini — BUKAN Fase 3 sandbox lifecycle, TANPA
> Firecracker/microVM yang direkomendasikan dilewati eksplisit).**
> `_base_docker_args` membaca `CONFIG.sandbox_runtime` (default `"runc"`,
> env `OPENCLAWN_SANDBOX_RUNTIME`) — bila diisi nilai NON-default (mis.
> `"runsc"` untuk [gVisor](https://gvisor.dev/), isolasi kernel-level lebih
> kuat dari `--network none`/non-root/`no-new-privileges` biasa), diteruskan
> sebagai `--runtime <value>` ke `docker run`. Default `"runc"` TIDAK PERNAH
> menyentuh argv sama sekali (flag ini absen total) — perilaku lama utuh
> tak berubah untuk deployment yang tak mengisi env var ini. **Satu flag
> Docker, bukan perubahan arsitektur** — kode ini TIDAK memverifikasi runtime
> itu benar-benar terpasang/terdaftar di Docker daemon (`docker info
> --format '{{.Runtimes}}'`), tanggung jawab operator. Berlaku HANYA untuk
> `run_python`/`run_shell` (eksekusi kode) — `build_project_image` (§
> Prioritas 8.3) sengaja tidak disentuh, beda skop (network sengaja terbuka
> SAAT build, alasan isolasinya sudah lain). Firecracker/Kata Containers
> DITUNDA sengaja: bukan `docker run --runtime` biasa, butuh stack
> orkestrasi terpisah (`firecracker-containerd`/Kata/Ignite) yang sering tak
> tersedia di VPS self-host tanpa nested virtualization — dicatat sebagai
> backlog untuk deployment enterprise/multi-tenant masa depan, bukan lupa.

**Output:**
```python
{
    "stdout": "...",   # Output standar (maks 4000 karakter)
    "stderr": "...",   # Error output (maks 2000 karakter)
    "exit_code": 0,    # Exit code proses
}
```

Jika asyncio timeout → `{"error": "Eksekusi melebihi timeout", "exit_code": -1}`.

### Sandbox PERSISTEN (§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3)

**Konstanta:** `PERSISTENT_CONTAINER_PREFIX = "openclawn-persist"`, `PERSISTENT_TMPFS_SIZE = "64m"`.

`run_python` mengecek `effective_persistent_container()` (`infra/sandbox_lifecycle.py`) lebih dulu — bila sesi ini punya sandbox persisten aktif, delegasi ke `exec_persistent` alih-alih `docker run --rm` biasa. `None` (default, mayoritas sesi) → jalur ephemeral di atas, tak berubah sama sekali.

**`create_persistent(session_id: str) → dict`** *(async)*  
`docker run -d` (BUKAN `--rm`) + named Docker volume untuk `/work` (writable, menggantikan mount temp-dir `:ro`) + `sleep infinity` (idiom keep-alive). Mewarisi SEMUA flag keamanan wajib (`--network none`, `--read-only`, non-root, `no-new-privileges`, `--runtime` bila non-default) dari sumber yang sama `_base_docker_args`. Nama container/volume **deterministik** dari `hashlib.sha256(session_id)[:12]` — idempoten, memudahkan debug via `docker ps`. Return `{"ok": True, "container_id", "volume_name"}` atau `{"ok": False, "error"}`.

**`exec_persistent(container_id: str, code: str) → dict`** *(async)*  
Jalankan kode di container yang SUDAH hidup (`docker exec`, bukan `docker run` baru) — state bertahan lintas panggilan sampai container di-recycle. Kode ditulis via **stdin** (`docker exec -i ... sh -c 'cat > /work/script.py'`), bukan diinterpolasi ke argumen shell — tak ada risiko shell injection dari isi `code`. Timeout & output shape sama persis jalur ephemeral.

**`pause_persistent(container_id)` / `resume_persistent(container_id)`** *(async)*  
`docker pause`/`docker unpause` — bekukan semua proses (hemat CPU host) tanpa menghapus state; dipanggil `core/sandbox_reaper.py` (idle) dan `AgentLoop.run()` (auto-resume saat sesi memakai `code_run` lagi). Return `{"ok": bool, "error": str | None}`.

**`destroy_persistent(container_id, volume_name) → None`** *(async)*  
`docker rm -f` lalu `docker volume rm` PERMANEN. **Fail-soft sepenuhnya** (tak pernah raise, hanya log) — penghancuran tak boleh diblokir container setengah rusak; caller (`SandboxReaper`) tetap menghapus baris DB terlepas dari hasil ini.

---

## `tools/sandbox_persist.py`

### `SandboxPersistEnableTool`

**[§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3, owner disetujui EKSPLISIT via `AskUserQuestion`]** Hidupkan sandbox PERSISTEN untuk sesi ini — sekali sukses, `code_run` (HANYA `code_run`, TIDAK `shell_run`) di SISA sesi otomatis exec ke container yang sama, tanpa model perlu memanggil tool lain lagi.

- `requires_approval = True` **selalu**, non-negotiable — sekelas sensitivitas `build_sandbox_image` (`_TRUST_MODE_EXEMPT`), bahkan lebih: membuat state WRITABLE yang bertahan lintas panggilan, bukan cuma network sesaat saat build.
- Input: `{}` (tanpa argumen — `_session_id` disuntik `AgentLoop._execute_tool`, model tak boleh mengarang ini).
- **Idempoten:** sesi yang sudah punya sandbox persisten aktif → no-op sukses (`{"ok": True, "already_enabled": True, "container_id": ...}`), tak membuat container kedua.
- **Batas DoS baru:** dicek `count_active() < CONFIG.sandbox_persist_max_containers` (default 5) sebelum membuat container baru — di atas batas → `{"error": "..."}` jelas, bukan crash.
- Output sukses: `{"ok": True, "already_enabled": False, "container_id": "..."}`. Output gagal: `{"error": "..."}` (Docker tak terpasang, `create_persistent` gagal, `_session_id`/`db` absen).
- Setelah sukses: menulis baris `session_sandbox_container` via `SessionSandboxContainerStore` (`infra/sandbox_lifecycle.py`) — `AgentLoop.run()` memulihkannya ke ContextVar `CURRENT_PERSISTENT_SANDBOX` tiap turn (pola sama `build_sandbox_image`/`CURRENT_SANDBOX_IMAGE`), bertahan lintas turn DAN restart server.

---

## `tools/sandbox_image.py`

### `BuildSandboxImageTool`

**[§ Prioritas 8.3, sandbox proyek besar/kompleks]** Bangun image sandbox **khusus proyek ini** dengan dependency Python di-*bake* saat `docker build` — jawaban atas gap `code_run` hanya punya `numpy`/`pandas` bawaan (`Dockerfile.sandbox`), sehingga proyek nyata yang butuh paket lain tak bisa jalan sama sekali. Dari 3 arah kandidat di TODO.md, **owner memilih opsi (a)**: image kustom per-proyek, network HANYA terbuka saat `docker build`, TIDAK PERNAH saat `docker run` eksekusi kode sungguhan — invarian inti §1 (network isolation = pertahanan utama) tetap utuh untuk `code_run`/`shell_run`.

- `requires_approval = True` **selalu**, non-negotiable (sekelas `code_run` — `_TRUST_MODE_EXEMPT`, `docs/core.md`) — `docker build`-nya sendiri membuka network sementara.
- Input: `{"path": "requirements.txt"}` — `path` opsional (default `"requirements.txt"`), relatif ke workspace, divalidasi `resolve_in_current_workspace` (sama guard file tool lain). `_session_id` disuntik `AgentLoop._execute_tool` (model tak boleh mengarang ini — dipakai menulis `session_sandbox_image` setelah build sukses).
- Validasi `_validate_requirements` SEBELUM build (§ residual risk pip, lihat di bawah): tolak kosong, >20.000 byte, >200 baris, atau baris manapun (non-komentar) yang diawali `-` — memblokir opsi pip (`-e`, `--index-url`, `-r`, `-c`, dst) yang bisa mengalihkan sumber paket ke index tak tepercaya atau instalasi VCS/lokal arbitrer. **Audit 2026-09-25:** setiap baris kini juga harus lolos allowlist PEP 508 by-nama (`_requirement_line_ok`: nama, extras, penentu versi, marker, pin `--hash=sha256:…`) — URL langsung (`pkg @ https://…`, `https://…/x.whl`), VCS (`git+…`), path lokal dan `file://` sebelumnya LOLOS (tak diawali `-`) dan diinstal saat build ber-network, bertentangan dengan klaim kalimat ini.
- Output sukses: `{"ok": True, "image": "openclawn-sandbox-proj:<hash12>", "cached": bool, "error": None, "log_tail": ""}`. `cached=True` bila image dengan hash konten `requirements.txt` yang SAMA sudah pernah dibangun (`docker image inspect` dulu — **tanpa network** bila cache hit).
- Output gagal: `{"ok": False, "image": None, ..., "error": "...", "log_tail": "..."}` (`docker build` gagal atau timeout `SANDBOX_BUILD_TIMEOUT_SEC=300`) atau `{"error": "..."}` (validasi/path gagal, Docker tak terpasang).

**Bagaimana `code_run`/`shell_run` otomatis memakainya:** setelah sukses, tool menulis `(session_id, image_tag)` ke `session_sandbox_image` via `SessionSandboxImageStore` (`infra/sandbox_image.py`). `AgentLoop.run()` memulihkan ini ke `CURRENT_SANDBOX_IMAGE` (ContextVar) di awal SETIAP turn untuk sesi itu — persis pola `CURRENT_WORKSPACE_ROOT`/`set_workdir` (§ working directory adaptif, `docs/core.md`) — jadi bertahan lintas turn DAN lintas restart server, tanpa model perlu memanggil tool lain untuk "memilih" image. `DockerSandbox._base_docker_args` membaca `effective_sandbox_image(SANDBOX_IMAGE)`: image proyek bila sesi punya satu aktif, kalau tidak `SANDBOX_IMAGE` dasar (perilaku lama, tak berubah untuk sesi yang tak pernah membangun).

**Mekanisme build (`DockerSandbox.build_project_image`):** image baru dibangun `FROM {SANDBOX_IMAGE}` dasar (mewarisi semua properti keamanan lain) di build context TERISOLASI (temp dir berisi HANYA `requirements.txt` + `Dockerfile` yang di-generate — bukan seluruh workspace, agar tak ada file/secret proyek lain ikut terkirim), lalu `USER root` → `pip install --no-cache-dir -r requirements.txt` → `USER nobody`. **Satu-satunya** invocation `docker` di seluruh `tools/sandbox.py` yang sengaja TANPA `--network none`.

**Residual risk yang jujur (§1/§17, jangan beri rasa aman palsu):** `pip install` bisa menjalankan kode arbitrer dari `setup.py`/build backend paket pihak ketiga SELAMA build — risiko inheren memakai pip apa pun sumbernya, TIDAK bisa dihilangkan validasi di atas, hanya dipersempit permukaannya (index resmi PyPI saja, tanpa VCS/lokal/index custom). Operator perlu menyadari ini sebelum meng-approve — sama seperti risiko `pip install` apa pun di mesin developer.

**Belum ditangani (di luar skop MVP ini, dicatat sebagai follow-up, bukan diabaikan diam-diam):** hanya Python/`requirements.txt` (Node/`package.json` dkk belum didukung); tidak ada garbage collection image `openclawn-sandbox-proj:*` — operator perlu `docker image prune` manual bila banyak proyek dibangun.

---

## `tools/shell.py`

### `ShellRunTool`

Jalankan perintah shell read-only (grep, find, ls, cat, git log) **di dalam Docker sandbox**, bukan di host.

- `requires_approval = False` (§ user request otonomi: sandbox — bukan approval — adalah pertahanan; command apa pun secara fisik tak bisa menulis ke host / menjangkau network, lihat batasan di bawah. Beda dari `code_run` yang TETAP selalu approval, CLAUDE.md §1.)
- Input: `{"command": "..."}`
- Output sukses: `{"stdout": "...", "stderr": "...", "exit_code": 0}`
- Output error: `{"error": "..."}` jika timeout, command kosong/terlalu panjang, atau **Docker tidak tersedia**

Batasan keamanan (via `DockerSandbox.run_shell`):
- `--network none` (tidak ada internet), `--read-only` filesystem
- Workspace di-mount **read-only** ke `/work` — tidak bisa memodifikasi file host
- Non-root (`--user nobody`), timeout 30 detik, memory/CPU limit
- **Tidak ada fallback ke host.** Jika Docker tidak ada → `SandboxUnavailable` → error (keamanan #1: tidak pernah eksekusi di host)

### `ListDirTool`

List isi direktori dalam workspace. Read-only — **tidak butuh approval**.

- `requires_approval = False`
- Input: `{"path": "..."}` — path direktori relatif ke workspace, opsional (default root workspace)
- Output sukses: `{"path": "...", "entries": [{"name": "...", "type": "dir|file"}, ...]}` — maks 200 entri
- Output error: `{"error": "..."}` jika di luar workspace, tidak ditemukan, bukan direktori, atau permission denied

---

## `tools/workspace_tool.py`

### `SetWorkdirTool`

Pindahkan folder kerja aktif untuk SISA sesi ini (§ user request: "pindah direktori secara dinamis" lewat chat — sebelumnya folder kerja HANYA bisa diubah lewat field UI sekali per-request, tak ada cara mengubahnya di tengah percakapan). **Tidak butuh approval** — efek sampingnya navigasi (ganti root yang tool lain baca/tulis), bukan modifikasi file/eksekusi kode; validasi path (`validate_workdir_candidate`) adalah pertahanannya, sama alasan `shell_run`.

**Audit 2026-09-25 (#1, kritis):** tujuan WAJIB di dalam allowlist root turn ini (`effective_workdir_roots()` — lihat `docs/infra.md` § `infra/workspace.py`). Sebelumnya `set_workdir("/")` sukses tanpa approval → `file_read` bisa membaca file host mana pun (dibuktikan dengan reproduksi); di mode multi-user member/viewer tak boleh pindah folder sama sekali.

- `requires_approval = False`
- Input: `{"path": "..."}` — path direktori tujuan (absolut atau `~/...`); `_session_id` disuntik `AgentLoop._execute_tool` (model tak boleh mengarang ini)
- Output sukses: `{"ok": True, "workdir": "/abs/path"}`
- Output error: `{"error": "..."}` jika `path` kosong, folder tidak ada/bukan direktori, di luar allowlist root, folder credential, atau `_session_id` absen (dipanggil di luar konteks AgentLoop)

**Efek ganda saat sukses:**
1. `CURRENT_WORKSPACE_ROOT` (ContextVar, `infra/workspace.py`) di-set LANGSUNG — tool file/shell/git berikutnya di **turn yang sama** langsung ikut pindah, tanpa menunggu turn baru.
2. Ditulis ke tabel `session_workspace` via `SessionWorkspaceStore` — **turn berikutnya** (`AgentLoop` baru, dibuat per request web) memuatnya balik sebagai folder aktif di awal `run()` (lihat `docs/core.md` § `AgentLoop.run()`), jadi perpindahan bertahan sepanjang sesi chat, bukan cuma satu turn.

Prioritas resolusi folder di `AgentLoop.run()`: (1) `workspace_override` dari form UI **bila diisi eksplisit** di request ini → menang; (2) kalau kosong, folder tersimpan di `session_workspace` dari panggilan `set_workdir` sebelumnya; (3) default global `CONFIG.workspace_root`. Hanya berlaku bila `AgentConfig.persist_history=True` (single-agent; multi-agent tak memuat/menyimpan agar tak diam-diam memindah folder shared session untuk role lain).

---

## Tool Permission Matrix

| Tool | PM | QA | Dev | Data | Sec | Butuh Approval |
|---|---|---|---|---|---|---|
| `file_read` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `read_many` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `file_write` | ✅ | ✅ | ✅ | ❌ | ❌ | **Ya** |
| `file_edit` | ❌ | ❌ | ✅ | ❌ | ❌ | **Ya** |
| `file_append` | ❌ | ❌ | ✅ | ❌ | ❌ | **Ya** |
| `apply_patch` | ❌ | ❌ | ✅ | ❌ | ❌ | **Ya** |
| `list_dir` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `set_workdir` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `glob` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `grep` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `pdf_read` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `doc_write` | ✅ | ✅ | ✅ | ✅ | ❌ | **Ya** |
| `pdf_write` | ✅ | ✅ | ✅ | ✅ | ❌ | **Ya** |
| `git_status` | ❌ | ✅ | ✅ | ❌ | ✅ | Tidak |
| `git_diff` | ❌ | ✅ | ✅ | ❌ | ✅ | Tidak |
| `git_log` | ❌ | ✅ | ✅ | ❌ | ✅ | Tidak |
| `shell_run` | ❌ | ✅ | ✅ | ❌ | ❌ | Tidak (sandboxed) |
| `code_run` | ❌ | ✅ | ✅ | ✅ | ❌ | **Ya (selalu)** |
| `build_sandbox_image` | ❌ | ✅ | ✅ | ✅ | ❌ | **Ya (selalu)** |
| `sandbox_persist_enable` | ❌ | ✅ | ✅ | ✅ | ❌ | **Ya (selalu)** |
| `web_fetch` | ✅ | ❌ | ✅ | ✅ | ❌ | Tidak |
| `web_search` | ✅ | ❌ | ✅ | ✅ | ❌ | Tidak |
| `http_request` | ❌ | ❌ | ✅ | ❌ | ❌ | **Ya** |
| `db_query` | ❌ | ✅ | ✅ | ✅ | ✅ | **Ya** |
| `memory_search` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `json_query` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `ask_user` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `todo_write` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |
| `task_graph_submit` | ✅ | ✅ | ✅ | ✅ | ❌ | Tidak |
| `report_blocker` | ✅ | ✅ | ✅ | ✅ | ✅ | Tidak |

Permission dikontrol via `soul.toml[tools][allowed]` tiap role — bukan hardcoded di kode tool. Semua tool filesystem dibatasi ke `workspace_root` (lihat catatan di `TOOL_REGISTRY`). `security` read-only murni (tanpa write/exec/network); `data` boleh tulis dokumen & jalankan kode tapi tidak `shell_run`/`http_request`.

---

## Cara Menambah Tool Baru

1. Buat class di file baru (atau di file yang relevan) yang extends `Tool`
2. Set `name`, `requires_approval`
3. Implementasi `execute()` dan `schema()`
4. Tambahkan instansi ke `TOOL_REGISTRY` di `tools/__init__.py`
5. Tambahkan nama tool ke `soul.toml[tools][allowed]` role yang butuh
6. Tulis test di `tests/test_tools.py`

> Tool yang mengubah state eksternal (filesystem, network write, system call) harus `requires_approval = True`.

---

## `tools/subagent.py` — `spawn_subagent`

Delegasi subtask terisolasi ke satu subagent atau batch paralel (maks `MAX_PARALLEL_SUBAGENTS = 4`).
- **Depth limit:** `MAX_SUBAGENT_DEPTH = 2` (ditegakkan di tool & `AgentLoop._tool_allowed()`).
- **Isolasi & keamanan:** child selalu `autopilot=True`, `trust_mode=False`, `persist_history=False` (`{parent}:sub:{id}`), timeout `90s`. Default `read_only=True` (atau bila parent role = `security`) membatasi tool ke `READ_ONLY_SUBAGENT_TOOLS`.
- **UI trace:** memancarkan SSE `event: subagent` (`start` / `done`) yang dirender sebagai collapsible trace card di chat.

## `tools/custom_tool.py` & `core/custom_tool_registry.py` — Custom HTTP Tools (`/tools`)

Tool HTTP/webhook buatan user melalui UI `/tools` (disimpan di tabel `custom_tools`, didaftarkan dinamis sebagai `custom__<slug>`).
- **SSRF guard wajib** (`tools.web._ssrf_guard` + `_outbound_client` DNS pinning) saat eksekusi maupun dry-run test.
- **Vault headers:** mendukung `vault:KEY` (divalidasi `custom_vault_key_allowed`, menolak `OPENCLAWN_*` dan API key LLM termasuk `OPENAI_API_KEY`; dimask saat dry-run).
- **Approval & taint guard:** default `requires_approval=True`, exempt dari trust mode bila memakai `vault:`, dan memicu taint approval setelah pembacaan data privat.
