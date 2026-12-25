"""UI locale (bahasa tampilan web) — default English, opsional Indonesian.

Terpisah dari locale AGENT (§1.5, respons agent selalu mengikuti bahasa user
apa adanya — TIDAK diubah oleh modul ini). Ini murni untuk teks STATIS di
web/templates/*.html: label nav, tombol, judul halaman, pesan status.

Pola sama seperti `compaction_mode` (infra/settings.py): key-value tunggal di
app_settings, dibaca via SettingsStore, tanpa tabel/dependency baru.

STRINGS adalah dict datar {key: {"en": ..., "id": ...}}. Key dikelompokkan per
namespace (nav.*, common.*, index.*, dst) sesuai halaman pemakainya, supaya
mudah ditelusuri saat menambah string baru.
"""

DEFAULT_LOCALE = "en"
LOCALES = ("en", "id")

STRINGS: dict[str, dict[str, str]] = {
    # ── Sidebar nav (dipakai di semua halaman) ──────────────────────────────
    "nav.chat": {"en": "Chat", "id": "Obrolan"},
    "nav.activity": {"en": "Activity", "id": "Aktivitas"},
    "nav.autopilots": {"en": "Autopilots", "id": "Autopilot"},
    "nav.mcp": {"en": "MCP", "id": "MCP"},
    "nav.metrics": {"en": "Metrics", "id": "Metrik"},
    "nav.skills": {"en": "Skills", "id": "Skill"},
    "nav.conversations": {"en": "Conversations", "id": "Percakapan"},
    "nav.router": {"en": "Router", "id": "Router"},
    "nav.settings": {"en": "Settings", "id": "Pengaturan"},
    "nav.admin_users": {"en": "Users", "id": "Pengguna"},
    "nav.connector": {"en": "Connectors", "id": "Konektor"},
    "nav.connector_hint": {
        "en": "Open OpenConnector dashboard (opens in a new tab)",
        "id": "Buka dashboard OpenConnector (tab baru)",
    },
    "nav.workspace": {"en": "Workspace", "id": "Ruang Kerja"},
    "nav.roles": {"en": "Roles", "id": "Peran"},
    "nav.single_agent": {"en": "single-agent", "id": "agen-tunggal"},
    # ── Umum (dipakai di banyak halaman) ─────────────────────────────────────
    "common.saved": {"en": "Saved.", "id": "Tersimpan."},
    "common.save": {"en": "Save", "id": "Simpan"},
    "common.cancel": {"en": "Cancel", "id": "Batalkan"},
    "common.apply": {"en": "Apply", "id": "Terapkan"},
    "common.revert": {"en": "Revert", "id": "Batalkan"},
    "common.reset_default": {"en": "Reset to default", "id": "Reset ke default"},
    "common.no_data_yet": {"en": "No data yet.", "id": "Belum ada data."},
    "common.active": {"en": "active", "id": "aktif"},
    "common.model": {"en": "Model", "id": "Model"},
    "common.auto_router": {"en": "Auto (router)", "id": "Otomatis (router)"},
    # ── Chat (index.html) ────────────────────────────────────────────────────
    "index.hello": {"en": "Hi, I'm", "id": "Halo, saya"},
    "index.intro": {
        "en": "A nimble yet sharp AI agent — with 41 tools to explore code, "
        "inspect git, search the web, write documents (docx/pdf), spawn subagents, "
        "and execute tasks safely.",
        "id": "Agent AI yang lincah sekaligus tajam — punya 41 tool untuk "
        "menjelajah kode, inspeksi git, mencari di web, menulis dokumen "
        "(docx/pdf), menjalankan subagent, dan mengeksekusi tugas dengan aman.",
    },
    "index.suggest_explore": {"en": "Explore folder", "id": "Jelajahi folder"},
    "index.suggest_search": {"en": "Search code", "id": "Cari di kode"},
    "index.suggest_intro": {"en": "Introduce yourself", "id": "Perkenalan"},
    "index.mode_label": {"en": "Mode", "id": "Mode"},
    "index.mode_single": {"en": "Single — 1 agent", "id": "Single — 1 agent"},
    "index.mode_pipeline": {
        "en": "Pipeline — sequential handoff",
        "id": "Pipeline — handoff berurutan",
    },
    "index.mode_debate": {"en": "Debate — N-round discussion", "id": "Debate — diskusi N ronde"},
    "index.mode_orchestrator": {
        "en": "Orchestrator — lead delegates",
        "id": "Orchestrator — lead delegasi",
    },
    "index.convo_hint": {
        "en": "Agents will chat with each other automatically",
        "id": "Agent akan saling mengobrol otomatis",
    },
    "index.workdir_title": {
        "en": "Working directory for this session (empty = server default)",
        "id": "Folder kerja untuk sesi ini (kosong = default server)",
    },
    "index.workdir_placeholder": {
        "en": "Working directory (optional)",
        "id": "Folder kerja (opsional)",
    },
    "index.trust_title": {
        "en": "Trust mode: skip manual approval for this session (code_run always still requires it)",
        "id": "Trust mode: lewati approval manual untuk sesi ini (code_run tetap selalu perlu)",
    },
    "index.trust_label": {"en": "Trust", "id": "Percaya"},
    "index.new_chat": {"en": "New chat", "id": "Chat baru"},
    "index.history": {"en": "History", "id": "Riwayat"},
    "index.history_empty": {"en": "No chats yet", "id": "Belum ada chat"},
    "index.history_delete": {"en": "Delete", "id": "Hapus"},
    "index.history_delete_confirm": {
        "en": "Delete this chat? This cannot be undone.",
        "id": "Hapus chat ini? Tindakan ini tidak bisa dibatalkan.",
    },
    "index.bucket_today": {"en": "Today", "id": "Hari ini"},
    "index.bucket_yesterday": {"en": "Yesterday", "id": "Kemarin"},
    "index.bucket_7d": {"en": "Previous 7 days", "id": "7 hari terakhir"},
    "index.bucket_30d": {"en": "Previous 30 days", "id": "30 hari terakhir"},
    "index.bucket_older": {"en": "Older", "id": "Lebih lama"},
    "index.participants": {"en": "Participants", "id": "Peserta"},
    "index.order": {"en": "Order", "id": "Urutan"},
    "index.lead_workers": {"en": "Lead + Workers", "id": "Lead + Workers"},
    "index.rounds": {"en": "Rounds", "id": "Ronde"},
    "index.lead_hint": {
        "en": "Click a chip to make it the",
        "id": "Klik chip untuk menetapkannya sebagai",
    },
    "index.composer_placeholder": {"en": "Ask CLAWN anything…", "id": "Tanya apa saja ke CLAWN…"},
    "index.composer_hint": {
        "en": "Enter to send · Shift+Enter for new line",
        "id": "Enter untuk kirim · Shift+Enter baris baru",
    },
    "index.agent_suffix": {"en": "Agent", "id": "Agent"},
    "index.suggest_explore_q": {
        "en": "What's in this folder? Use list_dir then explain its structure.",
        "id": "Apa isi folder ini? Gunakan list_dir lalu jelaskan strukturnya.",
    },
    "index.suggest_search_q": {
        "en": "Find all async functions in the codebase with grep.",
        "id": "Cari semua fungsi async di codebase dengan grep.",
    },
    "index.suggest_intro_q": {
        "en": "Summarize what OpenCLAWN is in 3 points.",
        "id": "Ringkas apa itu OpenCLAWN dalam 3 poin.",
    },
    "index.answer_placeholder": {
        "en": "Answer the agent's question…",
        "id": "Jawab pertanyaan agent…",
    },
    "index.pipeline_desc": {
        "en": "sequential handoff between roles",
        "id": "handoff berurutan antar role",
    },
    "index.debate_desc": {
        "en": "multi-role discussion, several rounds",
        "id": "diskusi multi-peran beberapa ronde",
    },
    "index.orchestrator_desc": {
        "en": "lead delegates to workers",
        "id": "lead mendelegasikan ke worker",
    },
    "index.status_route": {"en": "Route", "id": "Route"},
    "index.status_routing": {"en": "Choosing model… ({detail})", "id": "Memilih model… ({detail})"},
    "index.status_think": {"en": "Think", "id": "Think"},
    "index.status_thinking": {"en": "Thinking…", "id": "Berpikir…"},
    "index.status_tool": {"en": "Tool", "id": "Tool"},
    "index.status_trusted": {"en": "Trusted", "id": "Dipercaya"},
    "index.status_ask": {"en": "Ask", "id": "Ask"},
    "index.status_approval": {"en": "Approval needed", "id": "Butuh persetujuan"},
    "index.approve": {"en": "Approve", "id": "Setujui"},
    "index.reject": {"en": "Reject", "id": "Tolak"},
    "index.approved": {"en": "Approved", "id": "Disetujui"},
    "index.rejected": {"en": "Rejected", "id": "Ditolak"},
    "index.approval_failed": {
        "en": "Failed to send decision, try again",
        "id": "Gagal mengirim keputusan, coba lagi",
    },
    "index.status_fall": {"en": "Fallback", "id": "Fallback"},
    "index.status_fallback_to": {"en": "to {detail}", "id": "ke {detail}"},
    "index.status_budget": {"en": "Budget", "id": "Anggaran"},
    "index.status_budget_warn": {
        "en": "Budget alert: {detail}",
        "id": "Peringatan anggaran: {detail}",
    },
    "index.status_budget_downgrade": {
        "en": "Model downgraded for budget: {detail}",
        "id": "Model diturunkan demi anggaran: {detail}",
    },
    "index.status_stop": {"en": "Halt", "id": "Halt"},
    "index.status_kill_switch": {"en": "Kill switch", "id": "Kill switch"},
    "index.status_kill_switch_msg": {
        "en": "Execution halted: {detail}",
        "id": "Eksekusi dihentikan: {detail}",
    },
    "index.status_aborted": {"en": "Aborted", "id": "Dibatalkan"},
    "index.status_aborted_msg": {
        "en": "Run aborted ({detail})",
        "id": "Run dibatalkan ({detail})",
    },
    "index.status_loop_stopped": {
        "en": "Loop stopped: {detail} called repeatedly",
        "id": "Loop dihentikan: {detail} dipanggil berulang",
    },
    "index.status_info": {"en": "Info", "id": "Info"},
    "index.status_wait": {"en": "Wait", "id": "Wait"},
    "index.status_sending": {"en": "Sending…", "id": "Mengirim…"},
    "index.status_reasoning": {"en": "Reasoning…", "id": "Menalar…"},
    "index.status_gen": {"en": "Gen", "id": "Gen"},
    "index.status_writing": {"en": "Writing answer…", "id": "Menulis jawaban…"},
    "index.status_no_response": {
        "en": "Still working (model is taking a while)…",
        "id": "Masih bekerja (model butuh waktu)…",
    },
    "index.status_err": {"en": "Err", "id": "Err"},
    "index.status_file": {"en": "File", "id": "File"},
    "index.download_file": {"en": "Download", "id": "Unduh"},
    "index.error_no_answer": {
        "en": "No answer (all models failed/empty)",
        "id": "Tidak ada jawaban (semua model gagal/kosong)",
    },
    "index.error_disconnected": {"en": "Connection lost", "id": "Koneksi terputus"},
    "index.status_start": {"en": "Start", "id": "Start"},
    "index.status_starting_convo": {"en": "Starting conversation…", "id": "Memulai percakapan…"},
    "index.status_answering": {"en": "{role} is answering…", "id": "{role} sedang menjawab…"},
    "index.status_sela": {"en": "Interject", "id": "Sela"},
    "index.status_interjecting": {
        "en": "Interjecting — will be considered next turn…",
        "id": "Menyela — akan diperhitungkan giliran berikutnya…",
    },
    "index.status_continuing": {"en": "Continuing…", "id": "Melanjutkan…"},
    "index.status_halt": {"en": "Halt", "id": "Halt"},
    "index.convo_stopped": {"en": "Conversation stopped", "id": "Percakapan dihentikan"},
    "index.convo_max_turns": {"en": "Turn limit reached", "id": "Batas giliran tercapai"},
    "index.convo_strategy_done": {"en": "Conversation finished", "id": "Percakapan selesai"},
    "index.convo_done_generic": {"en": "Done: {reason}", "id": "Selesai: {reason}"},
    "index.thinking_label": {"en": "Thinking…", "id": "Thinking…"},
    "index.thinking_done": {"en": "Thinking · done", "id": "Thinking · selesai"},
    "index.err_debate_min": {
        "en": "Debate needs at least 2 participants",
        "id": "Debate butuh minimal 2 peserta",
    },
    "index.err_orchestrator_min": {
        "en": "Orchestrator needs a lead + at least 1 worker",
        "id": "Orchestrator butuh lead + minimal 1 worker",
    },
    "index.err_pipeline_min": {
        "en": "Pipeline needs at least 1 participant",
        "id": "Pipeline butuh minimal 1 peserta",
    },
    "index.toggle_sidebar": {"en": "Toggle sidebar", "id": "Toggle sidebar"},
    "index.send_title": {"en": "Send (Enter)", "id": "Kirim (Enter)"},
    "index.stop_title": {"en": "Stop", "id": "Hentikan"},
    "index.budget_title": {
        "en": "Context window used in the last turn",
        "id": "Context window terpakai turn terakhir",
    },
    "index.reduce": {"en": "Decrease", "id": "Kurangi"},
    "index.add": {"en": "Add", "id": "Tambah"},
    "index.lead_title": {"en": "Lead", "id": "Lead"},
    "index.copy": {"en": "Copy", "id": "Copy"},
    "index.copied": {"en": "Copied!", "id": "Copied!"},
    "index.copy_failed": {"en": "Failed", "id": "Gagal"},
    "index.drop_hint": {
        "en": "Drop a text file or image to attach it",
        "id": "Lepas file teks atau gambar untuk dilampirkan",
    },
    "index.file_too_large": {
        "en": "File too large (max {kib} KiB)",
        "id": "File terlalu besar (maks {kib} KiB)",
    },
    "index.file_inserted": {
        "en": 'File "{name}" inserted — review then send',
        "id": 'File "{name}" disisipkan — tinjau lalu kirim',
    },
    "index.file_read_failed": {"en": "Failed to read file", "id": "Gagal membaca file"},
    "index.file_content_label": {"en": "Contents of file", "id": "Isi file"},
    "index.error_http": {"en": "HTTP Error", "id": "Error HTTP"},
    "index.token_turns": {"en": "turns", "id": "giliran"},
    "index.token_label": {"en": "tokens", "id": "token"},
    "index.status_warn": {"en": "Warn", "id": "Warn"},
    # ── Activity ──────────────────────────────────────────────────────────────
    "activity.title": {"en": "Activity", "id": "Aktivitas"},
    "activity.subtitle": {
        "en": "the evidence trail behind every agent decision — routing · tool · handoff · conversation · crystallize",
        "id": "berkas bukti tiap keputusan agent — routing · tool · handoff · conversation · crystallize",
    },
    "activity.case_note": {
        "en": "Every row is a traceable piece of evidence: what was used, what happened, and the outcome — not just a log.",
        "id": "Setiap baris adalah satu bukti yang bisa ditelusuri: apa yang dipakai, apa yang terjadi, dan hasilnya — bukan sekadar log.",
    },
    "activity.all_roles": {"en": "All roles", "id": "Semua peran"},
    "activity.no_events": {"en": "No activity yet", "id": "Belum ada aktivitas"},
    "activity.no_events_for_role": {"en": "for role", "id": "untuk peran"},
    "activity.no_events_hint": {
        "en": "Start a conversation in Chat to populate the timeline.",
        "id": "Mulai percakapan di Chat agar linimasa terisi.",
    },
    "activity.open_blockers": {"en": "Open blockers", "id": "Hambatan terbuka"},
    "activity.resolve": {"en": "Resolve", "id": "Selesai"},
    # ── Metrics ───────────────────────────────────────────────────────────────
    "metrics.title": {"en": "Routing Calibration", "id": "Routing Calibration"},
    "metrics.subtitle": {
        "en": "router decision audit — Innovation #1",
        "id": "audit keputusan router — Inovasi #1",
    },
    "metrics.no_data": {
        "en": "No data yet. Start chatting first!",
        "id": "Belum ada data. Mulai mengobrol dulu!",
    },
    "metrics.tuning_recs": {"en": "Tuning Recommendations", "id": "Tuning Recommendations"},
    "metrics.active_offset": {"en": "Active threshold offset:", "id": "Offset threshold aktif:"},
    "metrics.offset_upgrade": {
        "en": "router upgrades tier sooner",
        "id": "router naik tier lebih cepat",
    },
    "metrics.offset_downgrade": {
        "en": "router stays on cheaper tier longer",
        "id": "router bertahan tier murah lebih lama",
    },
    "metrics.offset_neutral": {
        "en": "original router behavior (not yet calibrated)",
        "id": "perilaku router asli (belum dikalibrasi)",
    },
    "metrics.not_enough_data": {
        "en": "Not enough audit data yet ({n} events). Recommendations appear once enough routing decisions accumulate.",
        "id": "Data audit belum cukup ({n} events). Rekomendasi muncul setelah cukup banyak keputusan routing terkumpul.",
    },
    "metrics.well_calibrated": {
        "en": "Routing looks well calibrated — no suggested changes.",
        "id": "Routing tampak terkalibrasi baik — tidak ada saran perubahan.",
    },
    "metrics.apply_suggestion": {
        "en": "Apply suggestion ({delta} to offset)",
        "id": "Terapkan saran ({delta} ke offset)",
    },
    "metrics.apply_note": {
        "en": "Changes router behavior — logged in history & revertible.",
        "id": "Mengubah perilaku router — tercatat di riwayat & bisa di-revert.",
    },
    "metrics.no_clear_direction": {
        "en": "Suggestions cancel out; no single clear direction.",
        "id": "Saran saling meniadakan; tidak ada arah geser tunggal yang jelas.",
    },
    "metrics.history": {"en": "Calibration History", "id": "Riwayat Kalibrasi"},
    "metrics.tool_usage": {"en": "Tool Usage", "id": "Penggunaan Tool"},
    "metrics.no_tools": {
        "en": "No tools called yet. Stats appear once the agent uses a tool.",
        "id": "Belum ada tool dipanggil. Statistik muncul setelah agent memakai tool.",
    },
    "metrics.of": {"en": "of", "id": "dari"},
    "metrics.events": {"en": "events", "id": "events"},
    "metrics.time": {"en": "Time", "id": "Waktu"},
    "metrics.from": {"en": "From", "id": "Dari"},
    "metrics.to": {"en": "To", "id": "Ke"},
    "metrics.source": {"en": "Source", "id": "Sumber"},
    "metrics.reason": {"en": "Reason", "id": "Alasan"},
    "metrics.complexity": {"en": "Complexity", "id": "Complexity"},
    "metrics.total": {"en": "Total", "id": "Total"},
    "metrics.corrections": {"en": "Corrections", "id": "Corrections"},
    "metrics.correction_rate": {"en": "Correction Rate", "id": "Correction Rate"},
    "metrics.avg_cost": {"en": "Avg Cost (USD)", "id": "Avg Cost (USD)"},
    "metrics.auto_tune": {"en": "auto-tune", "id": "auto-tune"},
    "metrics.auto_tune_title": {
        "en": "Auto-apply opt-in (config). Still clamped to ±1 & revertible.",
        "id": "Auto-apply opt-in (config). Tetap clamp ±1 & revertible.",
    },
    "metrics.tool": {"en": "Tool", "id": "Tool"},
    "metrics.used": {"en": "Used", "id": "Dipakai"},
    "metrics.error": {"en": "Error", "id": "Error"},
    "metrics.timeout": {"en": "Timeout", "id": "Timeout"},
    "metrics.fail_rate": {"en": "Fail Rate", "id": "Fail Rate"},
    "metrics.avg_latency": {"en": "Avg Latency", "id": "Avg Latency"},
    # ── Cost savings (§ Prioritas 9.4) ──────────────────────────────────────────
    "metrics.cost_savings": {
        "en": "Hybrid Routing Cost Savings (Estimate)",
        "id": "Estimasi Penghematan Hybrid Routing",
    },
    "metrics.est_savings": {"en": "Estimated Savings", "id": "Estimasi Penghematan"},
    "metrics.actual_cost": {"en": "Actual Cost (est.)", "id": "Biaya Aktual (est.)"},
    "metrics.baseline_cost": {
        "en": "If all sent to {model}",
        "id": "Jika semua dikirim ke {model}",
    },
    "metrics.cost_estimate_disclaimer": {
        "en": "Estimate based on public list pricing verified {date} — not an actual invoice. "
        "Does not account for prompt caching, batch discounts, or custom contract rates.",
        "id": "Estimasi berdasarkan tarif publik yang diverifikasi {date} — bukan tagihan "
        "nyata. Tidak memperhitungkan prompt caching, diskon batch, atau tarif kontrak "
        "khusus.",
    },
    "metrics.turns_unpriced": {
        "en": "{n} turn(s) excluded — model pricing unknown.",
        "id": "{n} turn dikeluarkan — harga model tidak diketahui.",
    },
    # ── Router ────────────────────────────────────────────────────────────────
    "router.title": {"en": "Router Model Map", "id": "Router Model Map"},
    "router.subtitle": {
        "en": "choose a model per tier — the router still decides the tier automatically",
        "id": "pilih model tiap tier — router tetap memutuskan tier otomatis",
    },
    "router.explain": {
        "en": "SmartRouter scores each request's complexity and picks a {tier} "
        "(TRIVIAL→CRITICAL). Here you choose the {model} for each tier. If the "
        "local model is offline, the fallback chain is used automatically.",
        "id": "SmartRouter menilai kompleksitas tiap permintaan lalu memilih "
        "{tier} (TRIVIAL→CRITICAL). Di sini kamu menentukan {model} untuk "
        "tiap tier. Bila model lokal sedang offline, fallback chain otomatis "
        "dipakai.",
    },
    "router.custom_map_active": {"en": "Custom map active.", "id": "Peta kustom aktif."},
    "router.default_map": {
        "en": "Currently using the default map.",
        "id": "Saat ini memakai peta default.",
    },
    "router.tier": {"en": "Tier", "id": "Tier"},
    "router.save_map": {"en": "Save map", "id": "Simpan peta"},
    # ── Settings ──────────────────────────────────────────────────────────────
    "settings.title": {"en": "Settings", "id": "Settings"},
    "settings.subtitle": {
        "en": "model override · context compaction",
        "id": "override model · context compaction",
    },
    "settings.explain": {
        "en": "By default, OpenCLAWN automatically picks a model per query "
        "complexity (smart router — Innovation #1). The override below "
        "forces ALL queries to one model — useful for experiments, e.g. "
        "using Gemini only.",
        "id": "Secara default, OpenCLAWN memilih model otomatis per kompleksitas "
        "query (router cerdas — Inovasi #1). Override di bawah memaksa "
        "semua query ke satu model — berguna untuk eksperimen, mis. "
        "memakai Gemini saja.",
    },
    "settings.active_model": {"en": "Active model", "id": "Model aktif"},
    "settings.auto_recommended": {
        "en": "Automatic (router picks per complexity) — recommended",
        "id": "Otomatis (router memilih per kompleksitas) — disarankan",
    },
    "settings.compaction": {
        "en": "Context compaction (headroom)",
        "id": "Context compaction (headroom)",
    },
    "settings.compaction_off": {
        "en": "Off — drop old turns (default, safe)",
        "id": "Off — potong turn lama (default, aman)",
    },
    "settings.compaction_local": {
        "en": "Local — summarize old turns via local model (free, private)",
        "id": "Local — ringkas turn lama via model lokal (gratis, privat)",
    },
    "settings.compaction_cloud": {
        "en": "Cloud — summarize via cloud model (quality, for complex history)",
        "id": "Cloud — ringkas via model cloud (kualitas, untuk history kompleks)",
    },
    "settings.status_override": {
        "en": "Status: override active →",
        "id": "Status: override aktif →",
    },
    "settings.status_override_note": {
        "en": "All queries use this model.",
        "id": "Semua query memakai model ini.",
    },
    "settings.status_auto": {"en": "Status:", "id": "Status:"},
    "settings.status_auto_mode": {"en": "automatic mode", "id": "mode otomatis"},
    "settings.status_auto_note": {
        "en": "Router picks a model per query.",
        "id": "Router memilih model per query.",
    },
    "settings.ui_language": {"en": "UI language", "id": "Bahasa tampilan"},
    "settings.ui_language_note": {
        "en": "Only changes labels/buttons on this dashboard. The agent always replies in the language YOU write in — this does not change that.",
        "id": "Hanya mengubah label/tombol di dashboard ini. Agent tetap membalas sesuai bahasa yang KAMU pakai — ini tidak mengubah itu.",
    },
    "settings.save": {"en": "Save", "id": "Simpan"},
    "settings.compaction_note": {
        "en": "<strong>Compaction</strong> (inspired by <em>headroom</em>): when the context "
        "window fills up, the default drops the oldest turns (what's dropped is truly gone). "
        "<code>local</code>/<code>cloud</code> mode summarizes old turns into one block instead "
        "of discarding — saves tokens without losing all context. Default is <code>off</code> "
        "because LLM summarization adds latency & can lose nuance; enable it if your "
        "conversations run long.",
        "id": "<strong>Compaction</strong> (terinspirasi <em>headroom</em>): saat context window "
        "penuh, default memotong turn terlama (yang hilang benar-benar hilang). Mode "
        "<code>local</code>/<code>cloud</code> meringkas turn lama jadi satu blok alih-alih "
        "membuang — hemat token tanpa kehilangan konteks total. Default <code>off</code> "
        "karena peringkasan via LLM menambah latensi & bisa membuang nuansa; nyalakan "
        "jika percakapanmu panjang.",
    },
    "settings.footer_note": {
        "en": "Note: cloud models (Claude/Gemini) need an API key in <code>.env</code> "
        "(<code>ANTHROPIC_API_KEY</code> / <code>GOOGLE_API_KEY</code>). Local models "
        "(gemma4) need Ollama running with the model already <code>pull</code>ed. "
        "If the selected model is unavailable, OpenCLAWN falls back to the fallback chain.",
        "id": "Catatan: model cloud (Claude/Gemini) butuh API key di <code>.env</code> "
        "(<code>ANTHROPIC_API_KEY</code> / <code>GOOGLE_API_KEY</code>). Model lokal "
        "(gemma4) butuh Ollama berjalan dan model sudah di-<code>pull</code>. "
        "Jika model terpilih tidak tersedia, OpenCLAWN turun ke fallback chain.",
    },
    "settings.compaction_label": {"en": "Compaction:", "id": "Compaction:"},
    "settings.hybrid_label": {
        "en": "Hybrid local memory retrieval (RRF + embeddings)",
        "id": "Pencarian memori lokal hibrida (RRF + embeddings)",
    },
    "settings.hybrid_hint": {
        "en": "Combines keyword ranking with local Ollama or zero-dependency hashed vectors.",
        "id": "Menggabungkan peringkat kata kunci dengan Ollama lokal atau vektor hash tanpa dependency.",
    },
    "settings.runtime_title": {
        "en": "Runtime Capabilities (Memory & Sandbox)",
        "id": "Kapabilitas Runtime (Memori & Sandbox)",
    },
    "settings.sandbox_profile_label": {"en": "Sandbox Profile", "id": "Profil Sandbox"},
    "settings.sandbox_runtime_label": {"en": "Effective Runtime", "id": "Runtime Aktif"},
    "settings.embeddings_label": {"en": "Indexed L2 Embeddings", "id": "Embedding L2 Terindeks"},
    "settings.reindex_btn": {"en": "Re-index L2 embeddings", "id": "Indeks ulang embedding L2"},
    "settings.msg_reindexed": {
        "en": "L2 memory embeddings re-indexed.",
        "id": "Embedding memori L2 berhasil diindeks ulang.",
    },
    # ── Skills ────────────────────────────────────────────────────────────────
    "skills.title": {"en": "Skill Decay", "id": "Skill Decay"},
    "skills.subtitle": {
        "en": "skills fade exponentially (base {base}) — Innovation #2",
        "id": "skill memudar eksponensial (base {base}) — Inovasi #2",
    },
    "skills.active": {"en": "active", "id": "aktif"},
    "skills.draft": {"en": "draft", "id": "draft"},
    "skills.archived": {"en": "archived", "id": "arsip"},
    "skills.threshold_note": {
        "en": "Score below {threshold} ({pct}%) → archived; used again → revives.",
        "id": "Skor di bawah {threshold} ({pct}%) → diarsipkan; dipakai lagi → revive.",
    },
    "skills.packs_summary": {
        "en": "Skill packs — export & import (share across installs)",
        "id": "Skill packs — ekspor & impor (berbagi antar-instalasi)",
    },
    "skills.export": {"en": "Export", "id": "Ekspor"},
    "skills.export_hint": {
        "en": "Download active skills as a Markdown file to share.",
        "id": "Unduh skill aktif sebagai berkas Markdown untuk dibagikan.",
    },
    "skills.export_all": {"en": "All", "id": "Semua"},
    "skills.import": {"en": "Import", "id": "Impor"},
    "skills.import_hint": {
        "en": "Comes in as <b>draft</b> (security-scanned, not auto-used — activate manually).",
        "id": "Masuk sebagai <b>draft</b> (discan keamanan, tidak otomatis dipakai — Anda aktifkan manual).",
    },
    "skills.import_paste_placeholder": {
        "en": "Paste skill pack contents (Markdown)…",
        "id": "Tempel isi skill pack (Markdown)…",
    },
    "skills.import_url_placeholder": {
        "en": "or pack URL (https://…)",
        "id": "atau URL pack (https://…)",
    },
    "skills.original_role": {"en": "original role", "id": "role asli"},
    "skills.import_btn": {"en": "Import", "id": "Impor"},
    "skills.no_skills": {
        "en": "No skills crystallized yet. Skills are born when the agent judges its solution worth saving (Innovation #3).",
        "id": "Belum ada skill terkristalisasi. Skill lahir saat agent menilai solusinya layak disimpan (Inovasi #3).",
    },
    "skills.col_skill": {"en": "Skill", "id": "Skill"},
    "skills.col_role": {"en": "Role", "id": "Role"},
    "skills.col_status": {"en": "Status", "id": "Status"},
    "skills.col_visibility": {"en": "Visibility", "id": "Visibilitas"},
    "skills.visibility_private": {"en": "Private", "id": "Privat"},
    "skills.visibility_shared": {"en": "Shared", "id": "Dibagikan"},
    "skills.visibility_inherited": {"en": "Imported", "id": "Impor"},
    "skills.visibility_inherited_hint": {
        "en": "Imported from a skill pack — already cross-role by design, not toggleable here.",
        "id": "Hasil impor skill pack — sudah lintas-role secara desain, tak bisa diubah di sini.",
    },
    "skills.visibility_toggle_hint": {
        "en": "Click to toggle between private (owner role only) and shared (visible to all roles).",
        "id": "Klik untuk beralih antara privat (hanya role pemilik) dan dibagikan (terlihat semua role).",
    },
    "skills.col_decay": {"en": "Decay (projected)", "id": "Decay (terproyeksi)"},
    "skills.col_idle": {"en": "Idle", "id": "Idle"},
    "skills.col_used": {"en": "Used", "id": "Dipakai"},
    "skills.col_confidence": {"en": "Confidence", "id": "Confidence"},
    "skills.score_title": {
        "en": "score {score} (archive threshold {threshold})",
        "id": "skor {score} (ambang arsip {threshold})",
    },
    "skills.crystallization_title": {
        "en": "Crystallization (Innovation #3)",
        "id": "Kristalisasi (Inovasi #3)",
    },
    "skills.crystallization_note": {
        "en": "The agent judges the quality of its own solution before saving it as a skill. "
        "Confidence ≥ {threshold}/5 <b>and</b> no critical gaps → <b>active</b>; otherwise → "
        "<b>draft</b> (excluded from auto-context). Evaluator is at least as strong as the generator.",
        "id": "Agent menilai kualitas solusinya sebelum menyimpan sebagai skill. Confidence ≥ "
        "{threshold}/5 <b>dan</b> tanpa gap kritis → <b>active</b>; selain itu → "
        "<b>draft</b> (tak masuk auto-context). Evaluator minimal setara generator.",
    },
    "skills.no_crystallization": {
        "en": "No crystallization attempts yet. Appears once the agent finishes a multi-tool task.",
        "id": "Belum ada percobaan kristalisasi. Muncul setelah agent menyelesaikan tugas multi-tool.",
    },
    "skills.col_critical_gaps": {"en": "Critical gaps", "id": "Gap kritis"},
    "skills.yes": {"en": "yes", "id": "ya"},
    "skills.col_gen_eval": {"en": "Generator → Evaluator", "id": "Generator → Evaluator"},
    "skills.col_reason": {"en": "Reason", "id": "Alasan"},
    "skills.curation_title": {
        "en": "Curation — skill consolidation (I1)",
        "id": "Curation — konsolidasi skill (I1)",
    },
    "skills.curation_note": {
        "en": "Similar skills are proposed for merging (gated judge ≥ {threshold}/5) so the "
        "library doesn't fragment. Default (<code>curation_auto=False</code>): proposals wait "
        "for a human to click <b>Apply</b>. The loser is <b>not deleted</b> (status "
        "<code>merged</code>) — every applied merge <b>can be reverted</b>.",
        "id": "Skill mirip diusulkan untuk digabung (gated judge ≥ {threshold}/5) "
        "agar library tak terfragmentasi. Default (<code>curation_auto=False</code>): usulan "
        "menunggu tombol <b>Terapkan</b> manusia. Loser <b>tidak dihapus</b> (status "
        "<code>merged</code>) — setiap merge yang diterapkan <b>dapat dibatalkan</b>.",
    },
    "skills.no_curation": {
        "en": "No consolidation yet. Runs automatically (throttled ~1×/day) when skills overlap.",
        "id": "Belum ada konsolidasi. Berjalan otomatis (throttled ~1×/hari) saat ada skill tumpang tindih.",
    },
    "skills.col_action": {"en": "Action", "id": "Aksi"},
    "skills.col_winner": {"en": "Winner", "id": "Winner"},
    "skills.col_absorbed": {"en": "Absorbed", "id": "Diserap"},
    "skills.col_similarity": {"en": "Similarity", "id": "Similarity"},
    "skills.col_judge": {"en": "Judge", "id": "Judge"},
    "skills.apply": {"en": "Apply", "id": "Terapkan"},
    "skills.revert": {"en": "Revert", "id": "Batalkan"},
    # ── Conversations ─────────────────────────────────────────────────────────
    "conversations.title": {"en": "Conversations", "id": "Percakapan"},
    "conversations.subtitle": {
        "en": "multi-agent conversation archive — pipeline · debate · orchestrator",
        "id": "arsip percakapan multi-agent — pipeline · debate · orchestrator",
    },
    "conversations.no_archive": {
        "en": "No archived conversations yet.",
        "id": "Belum ada percakapan yang diarsipkan.",
    },
    "conversations.no_archive_hint": {
        "en": "Start Pipeline/Debate/Orchestrator mode in Chat.",
        "id": "Mulai mode Pipeline/Debate/Orchestrator di Chat.",
    },
    "conversations.turns": {"en": "turns", "id": "giliran"},
    # ── Autopilots ────────────────────────────────────────────────────────────
    "autopilots.title": {"en": "Autopilots", "id": "Autopilots"},
    "autopilots.subtitle": {
        "en": "scheduled agent tasks — runs read-only; destructive actions become proposals",
        "id": "tugas agent terjadwal — berjalan read-only; aksi destruktif jadi proposal",
    },
    "autopilots.safety_note": {
        "en": "<b>Safe by design:</b> autopilot runs without you present. Read-only tools "
        "(research, audit, summaries) run directly; actions that need approval "
        "<b>are not executed</b> — they're queued as a <b>proposal</b> below for you to review.",
        "id": "<b>Aman by design:</b> autopilot berjalan tanpa Anda di depan. Tool read-only "
        "(riset, audit, ringkasan) dijalankan langsung; aksi yang butuh persetujuan "
        "<b>tidak dieksekusi</b> — diantri sebagai <b>proposal</b> di bawah untuk Anda tinjau.",
    },
    "autopilots.new_schedule": {"en": "New schedule", "id": "Jadwal baru"},
    "autopilots.name_placeholder": {
        "en": "Name (e.g. Daily security audit)",
        "id": "Nama (mis. Audit keamanan harian)",
    },
    "autopilots.prompt_placeholder": {
        "en": "Task instructions (e.g. 'Audit project dependencies & summarize security risk')",
        "id": "Instruksi tugas (mis. 'Audit dependency proyek & ringkas risiko keamanan')",
    },
    "autopilots.every": {"en": "Every", "id": "Tiap"},
    "autopilots.unit_minute": {"en": "minute", "id": "menit"},
    "autopilots.unit_hour": {"en": "hour", "id": "jam"},
    "autopilots.unit_day": {"en": "day", "id": "hari"},
    "autopilots.create": {"en": "Create", "id": "Buat"},
    "autopilots.active_schedules": {"en": "Active schedules", "id": "Jadwal aktif"},
    "autopilots.no_autopilots": {
        "en": "No autopilots yet. Create one above.",
        "id": "Belum ada autopilot. Buat satu di atas.",
    },
    "autopilots.status_active": {"en": "active", "id": "aktif"},
    "autopilots.status_paused": {"en": "paused", "id": "jeda"},
    "autopilots.meta": {
        "en": "every {interval}s · last: {last} · next: {next}",
        "id": "tiap {interval}s · terakhir: {last} · berikutnya: {next}",
    },
    "autopilots.never": {"en": "never", "id": "belum"},
    "autopilots.pause": {"en": "Pause", "id": "Jeda"},
    "autopilots.activate": {"en": "Activate", "id": "Aktifkan"},
    "autopilots.confirm_delete": {
        "en": "Delete this autopilot?",
        "id": "Hapus autopilot ini?",
    },
    "autopilots.delete": {"en": "Delete", "id": "Hapus"},
    "autopilots.proposals_pending": {
        "en": "Proposals awaiting review ({n})",
        "id": "Proposal menunggu tinjauan ({n})",
    },
    "autopilots.proposals_hint": {
        "en": "Actions generated by autopilot that need approval. Review then approve on the Chat page (HITL).",
        "id": "Aksi yang dihasilkan autopilot tapi butuh persetujuan. Tinjau lalu setujui di halaman Chat (HITL).",
    },
    "autopilots.run_history": {"en": "Run history", "id": "Riwayat run"},
    "autopilots.no_runs": {"en": "No runs yet.", "id": "Belum ada run."},
    "autopilots.proposal_count": {"en": "proposal", "id": "proposal"},
    # ── MCP ───────────────────────────────────────────────────────────────────
    "mcp.title": {"en": "MCP Servers", "id": "MCP Servers"},
    "mcp.subtitle": {
        "en": "external tools via Model Context Protocol — always requires approval",
        "id": "tool eksternal via Model Context Protocol — selalu butuh approval",
    },
    "mcp.safety_note": {
        "en": "<b>Safe by design:</b> MCP servers are uncontrolled third-party code. "
        "Discovered tools <b>always require approval</b> (HITL); remote servers "
        "are SSRF-guarded. A role must allow it via <code>soul.toml</code> "
        "(<code>mcp__*</code> or <code>mcp__&lt;server&gt;__*</code>) — explicit opt-in.",
        "id": "<b>Aman by design:</b> server MCP adalah kode pihak ketiga tak terkendali. "
        "Tool yang ditemukan <b>selalu butuh persetujuan</b> (HITL); server remote "
        "di-guard anti-SSRF. Role harus mengizinkan via <code>soul.toml</code> "
        "(<code>mcp__*</code> atau <code>mcp__&lt;server&gt;__*</code>) — opt-in eksplisit.",
    },
    "mcp.add_server": {"en": "Add server", "id": "Tambah server"},
    "mcp.name_placeholder": {
        "en": "Unique name (e.g. github, filesystem)",
        "id": "Nama unik (mis. github, filesystem)",
    },
    "mcp.transport_stdio": {"en": "stdio (local subprocess)", "id": "stdio (subprocess lokal)"},
    "mcp.transport_http": {"en": "http (remote server)", "id": "http (server remote)"},
    "mcp.command_placeholder": {
        "en": "stdio: command + args (e.g. npx -y @modelcontextprotocol/server-filesystem /path)",
        "id": "stdio: command + args (mis. npx -y @modelcontextprotocol/server-filesystem /path)",
    },
    "mcp.url_placeholder": {
        "en": "http: MCP server URL (https://…)",
        "id": "http: URL server MCP (https://…)",
    },
    "mcp.add_and_load": {"en": "Add & load", "id": "Tambah & muat"},
    "mcp.registered_servers": {"en": "Registered servers", "id": "Server terdaftar"},
    "mcp.no_servers": {
        "en": "No MCP servers yet. Add one above (e.g. the official filesystem/GitHub server).",
        "id": "Belum ada server MCP. Tambah di atas (mis. server filesystem/GitHub resmi).",
    },
    "mcp.status_active": {"en": "active", "id": "aktif"},
    "mcp.status_paused": {"en": "paused", "id": "jeda"},
    "mcp.pause": {"en": "Pause", "id": "Jeda"},
    "mcp.activate": {"en": "Activate", "id": "Aktifkan"},
    "mcp.confirm_delete": {"en": "Delete this MCP server?", "id": "Hapus server MCP ini?"},
    "mcp.delete": {"en": "Delete", "id": "Hapus"},
    "mcp.tools_found": {"en": "Tools found ({n})", "id": "Tool ditemukan ({n})"},
    "mcp.no_tools": {
        "en": "No MCP tools loaded yet. Add a reachable, active server.",
        "id": "Belum ada tool MCP yang dimuat. Tambah server aktif yang dapat dijangkau.",
    },
    "mcp.approval": {"en": "approval", "id": "approval"},
    # ── Login (self-host auth) ───────────────────────────────────────────────
    "login.token_label": {"en": "Access token", "id": "Token akses"},
    "login.submit": {"en": "Sign in", "id": "Masuk"},
    "login.error": {"en": "Incorrect token. Try again.", "id": "Token salah. Coba lagi."},
    "login.hint": {
        "en": "Single-user instance — the token is set via OPENCLAWN_AUTH_TOKEN.",
        "id": "Instansi single-user — token diatur lewat OPENCLAWN_AUTH_TOKEN.",
    },
    "login.or": {"en": "or", "id": "atau"},
    "login.oidc_submit": {
        "en": "Sign in with SSO",
        "id": "Masuk dengan SSO",
    },
    "nav.logout": {"en": "Sign out", "id": "Keluar"},
    # ── Admin: user role management (TODO.md § Prioritas 5, RBAC) ────────────
    "admin_users.title": {"en": "Users", "id": "Pengguna"},
    "admin_users.subtitle": {
        "en": "Manage access roles (admin / member / viewer) per user.",
        "id": "Kelola role akses (admin / member / viewer) per pengguna.",
    },
    "admin_users.empty": {
        "en": "No users yet — they appear here after their first login.",
        "id": "Belum ada pengguna — akan muncul di sini setelah login pertama.",
    },
    "admin_users.saved": {"en": "Role updated.", "id": "Role diperbarui."},
    # ── Error pages ───────────────────────────────────────────────────────────
    "error.404_title": {"en": "Page not found", "id": "Halaman tidak ditemukan"},
    "error.404_body": {
        "en": "This page doesn't exist. Check the URL, or go back to Chat.",
        "id": "Halaman ini tidak ada. Periksa URL, atau kembali ke Chat.",
    },
    "error.500_title": {"en": "Something went wrong", "id": "Terjadi kesalahan"},
    "error.500_body": {
        "en": "An unexpected error occurred. It has been logged — try again shortly.",
        "id": "Terjadi kesalahan tak terduga. Sudah tercatat di log — coba lagi sesaat lagi.",
    },
    "error.back_home": {"en": "Back to Chat", "id": "Kembali ke Chat"},
    "error.rate_limited": {
        "en": "Too many requests. Please wait a moment before trying again.",
        "id": "Terlalu banyak permintaan. Tunggu sebentar sebelum coba lagi.",
    },
    # ── UI Overhaul additions ────────────────────────────────────────────────
    "nav.section_interact": {"en": "Interact", "id": "Interaksi"},
    "nav.section_observe": {"en": "Observe", "id": "Observasi"},
    "nav.section_manage": {"en": "Manage", "id": "Kelola"},
    "skills.days_suffix": {"en": "d", "id": "h"},
    "metrics.kpi_audit_turns": {"en": "Audit Turns", "id": "Total Turn Audit"},
    "metrics.kpi_active_offset": {"en": "Active Offset", "id": "Offset Aktif"},
    "metrics.kpi_auto_tune": {"en": "Auto-Tune", "id": "Auto-Tune"},
    "metrics.kpi_est_savings": {"en": "Est. Savings", "id": "Est. Hemat"},
    "metrics.role_performance": {"en": "Role Performance", "id": "Performa per Role"},
    "metrics.role_col_role": {"en": "Role", "id": "Role"},
    "metrics.role_col_turns": {"en": "Turns", "id": "Turn"},
    "metrics.role_col_correction": {"en": "Correction Rate", "id": "Rasio Koreksi"},
    "metrics.role_col_latency": {"en": "Avg Latency", "id": "Latensi Rata-rata"},
    "metrics.role_col_cost": {"en": "Avg Cost", "id": "Biaya Rata-rata"},
    "metrics.role_col_feedback": {"en": "Avg Rating", "id": "Rating Rata-rata"},
    "metrics.audit_chain_title": {"en": "Audit Chain Integrity", "id": "Integritas Rantai Audit"},
    "metrics.audit_chain_subtitle": {
        "en": "Verify SHA-256 hash chaining and external anchor snapshots (EU AI Act Art. 12).",
        "id": "Verifikasi rantai hash SHA-256 dan snapshot anchor eksternal (EU AI Act Art. 12).",
    },
    "metrics.audit_verify_btn": {"en": "Verify chain", "id": "Verifikasi rantai"},
    "metrics.audit_anchor_btn": {"en": "Write anchor", "id": "Tulis anchor"},
    "metrics.audit_status_valid": {"en": "Chain valid", "id": "Rantai valid"},
    "metrics.audit_status_invalid": {"en": "Chain broken", "id": "Rantai rusak"},
    "metrics.audit_entries": {"en": "Entries checked", "id": "Entri diperiksa"},
    "metrics.audit_anchors": {"en": "Anchors checked", "id": "Anchor diperiksa"},
    "metrics.audit_head": {"en": "Head hash", "id": "Hash ujung"},
    "metrics.audit_anchor_written": {"en": "New anchor written", "id": "Anchor baru ditulis"},
    "metrics.audit_anchor_noop": {
        "en": "No new entries since last anchor",
        "id": "Belum ada entri baru sejak anchor terakhir",
    },
    "metrics.audit_error": {"en": "Request failed", "id": "Permintaan gagal"},
    "index.copy_response": {"en": "Copy response", "id": "Salin jawaban"},
    "index.pending_approvals": {"en": "Pending approvals", "id": "Persetujuan tertunda"},
    "index.pending_orphan": {"en": "After restart", "id": "Pasca restart"},
    "index.sidebar_open": {"en": "Open menu", "id": "Buka menu"},
    "index.sidebar_close": {"en": "Close menu", "id": "Tutup menu"},
    "mcp.label_name": {"en": "Server name", "id": "Nama server"},
    "mcp.label_transport": {"en": "Transport", "id": "Transpor"},
    "mcp.label_command": {"en": "Command (stdio)", "id": "Perintah (stdio)"},
    "mcp.label_url": {"en": "Server URL (http)", "id": "URL server (http)"},
    "autopilots.label_name": {"en": "Name", "id": "Nama"},
    "autopilots.label_role": {"en": "Role", "id": "Role"},
    "autopilots.label_prompt": {"en": "Instructions", "id": "Instruksi"},
    "admin_users.role_label": {"en": "Access role", "id": "Role akses"},
    # ── Navigation (new pages) ───────────────────────────────────────────────
    "nav.approvals": {"en": "Approvals", "id": "Persetujuan"},
    "nav.tasks": {"en": "Task Graphs", "id": "Task Graph"},
    "nav.policy": {"en": "Policy Engine", "id": "Kebijakan"},
    "nav.studio": {"en": "Role Studio", "id": "Studio Role"},
    # ── Inline evidence drawer & rating (index.html) ─────────────────────────
    "index.evidence_label": {"en": "Evidence", "id": "Bukti"},
    "index.evidence_loading": {"en": "Loading evidence…", "id": "Memuat bukti…"},
    "index.evidence_error": {"en": "Failed to load evidence", "id": "Gagal memuat bukti"},
    "index.evidence_empty": {
        "en": "No evidence recorded for this turn.",
        "id": "Tidak ada bukti tercatat untuk giliran ini.",
    },
    "index.evidence_model": {"en": "Model", "id": "Model"},
    "index.evidence_complexity": {"en": "Complexity", "id": "Kompleksitas"},
    "index.evidence_reason": {"en": "Reason", "id": "Alasan"},
    "index.evidence_skills": {"en": "Skills", "id": "Skill"},
    "index.evidence_guardrail": {"en": "Guardrail", "id": "Guardrail"},
    "index.rate_label": {"en": "Rate response", "id": "Nilai jawaban"},
    "index.rate_saved": {"en": "Rating saved", "id": "Penilaian disimpan"},
    "index.rate_failed": {"en": "Failed to save rating", "id": "Gagal menyimpan penilaian"},
    # ── Task Graph Visualizer (tasks.html) ───────────────────────────────────
    "tasks.title": {"en": "Task Graphs", "id": "Task Graph"},
    "tasks.subtitle": {
        "en": "DAG subtask execution graph and chronological replay timeline.",
        "id": "Visualisasi DAG subtask dan linimasa replay kronologis.",
    },
    "tasks.empty": {
        "en": "No task graphs have been submitted yet.",
        "id": "Belum ada task graph yang dijalankan.",
    },
    "tasks.list_title": {"en": "Recent graphs", "id": "Graph terbaru"},
    "tasks.dag_title": {"en": "Execution graph", "id": "Graph eksekusi"},
    "tasks.inspector_title": {"en": "Node inspector", "id": "Inspektor node"},
    "tasks.timeline_title": {"en": "Replay timeline", "id": "Linimasa replay"},
    "tasks.select_node": {
        "en": "Click a node in the DAG to inspect its prompt, output, or error.",
        "id": "Klik salah satu node di DAG untuk melihat prompt, hasil, atau error.",
    },
    "tasks.depends_on": {"en": "Depends on", "id": "Bergantung pada"},
    "tasks.prompt": {"en": "Prompt", "id": "Prompt"},
    "tasks.result": {"en": "Result", "id": "Hasil"},
    "tasks.error": {"en": "Error", "id": "Error"},
    "tasks.attempts": {"en": "Attempts", "id": "Percobaan"},
    "tasks.session": {"en": "Session", "id": "Sesi"},
    "tasks.no_events": {
        "en": "No timeline events recorded for this graph.",
        "id": "Belum ada event linimasa tercatat untuk graph ini.",
    },
    "tasks.done": {"en": "done", "id": "selesai"},
    "tasks.failed": {"en": "failed", "id": "gagal"},
    # ── Unified Approval & Proposal Center (approvals.html) ──────────────────
    "approvals.title": {"en": "Approval & Proposal Center", "id": "Pusat Persetujuan & Proposal"},
    "approvals.subtitle": {
        "en": "Review live approvals, post-restart orphans, and queued autopilot proposals.",
        "id": "Tinjau approval aktif, orphan pasca-restart, dan proposal autopilot tertunda.",
    },
    "approvals.kpi_live": {"en": "Live pending", "id": "Aktif tertunda"},
    "approvals.kpi_orphan": {"en": "Orphan pending", "id": "Orphan tertunda"},
    "approvals.kpi_proposals": {"en": "Queued proposals", "id": "Proposal antre"},
    "approvals.live_title": {"en": "Live pending approvals", "id": "Approval aktif menunggu"},
    "approvals.orphan_title": {
        "en": "Orphan approvals (post-restart)",
        "id": "Approval orphan (pasca-restart)",
    },
    "approvals.proposals_title": {"en": "Queued proposals", "id": "Proposal tertunda"},
    "approvals.history_title": {"en": "Recent decisions", "id": "Keputusan terbaru"},
    "approvals.none_live": {"en": "No live approvals waiting.", "id": "Tidak ada approval aktif."},
    "approvals.none_orphan": {
        "en": "No orphan approvals waiting.",
        "id": "Tidak ada approval orphan.",
    },
    "approvals.none_proposals": {"en": "No queued proposals.", "id": "Tidak ada proposal antre."},
    "approvals.none_history": {"en": "No resolved decisions yet.", "id": "Belum ada keputusan."},
    "approvals.execute_btn": {"en": "Approve & execute", "id": "Setujui & jalankan"},
    "approvals.approve_run_btn": {"en": "Approve & run", "id": "Setujui & eksekusi"},
    "approvals.dismiss_btn": {"en": "Dismiss", "id": "Tolak"},
    "approvals.col_tool": {"en": "Tool", "id": "Tool"},
    "approvals.col_session": {"en": "Session", "id": "Sesi"},
    "approvals.col_decision": {"en": "Decision", "id": "Keputusan"},
    "approvals.col_time": {"en": "Time", "id": "Waktu"},
    "approvals.notice_invalid": {
        "en": "Invalid proposal request.",
        "id": "Permintaan proposal tidak valid.",
    },
    "approvals.notice_not_found": {
        "en": "Proposal not found or already resolved.",
        "id": "Proposal tidak ditemukan atau sudah diputuskan.",
    },
    "approvals.notice_dismissed": {"en": "Proposal dismissed.", "id": "Proposal ditolak."},
    "approvals.notice_executed": {
        "en": "Proposal approved and executed.",
        "id": "Proposal disetujui dan dijalankan.",
    },
    "approvals.notice_failed": {
        "en": "Proposal execution failed or source session missing.",
        "id": "Eksekusi proposal gagal atau sesi sumber tidak ada.",
    },
    # ── Policy Engine UI & Simulator (policy.html) ───────────────────────────
    "policy.title": {"en": "Policy Engine", "id": "Mesin Kebijakan"},
    "policy.subtitle": {
        "en": "Inspect role policies, dry-run tool permissions, and apply clawn.yaml manifests.",
        "id": "Inspeksi kebijakan role, simulasi izin tool, dan terapkan manifest clawn.yaml.",
    },
    "policy.saved": {"en": "Policy manifest saved.", "id": "Manifest kebijakan tersimpan."},
    "policy.simulator_title": {"en": "Dry-run simulator", "id": "Simulator dry-run"},
    "policy.col_role": {"en": "Role", "id": "Role"},
    "policy.col_tool": {"en": "Tool", "id": "Tool"},
    "policy.input_json": {"en": "Tool input (JSON object)", "id": "Input tool (objek JSON)"},
    "policy.run_sim_btn": {"en": "Simulate decision", "id": "Simulasikan keputusan"},
    "policy.rules_title": {"en": "Active policy rules", "id": "Aturan kebijakan aktif"},
    "policy.no_rules": {
        "en": "No conditional policy rules configured.",
        "id": "Belum ada aturan kebijakan bersyarat.",
    },
    "policy.yaml_title": {"en": "clawn.yaml manifest", "id": "Manifest clawn.yaml"},
    "policy.export_yaml": {"en": "Export clawn.yaml", "id": "Ekspor clawn.yaml"},
    "policy.apply_yaml_btn": {"en": "Validate & apply manifest", "id": "Validasi & terapkan"},
    # ── Soul & Role Studio (studio.html) ─────────────────────────────────────
    "studio.title": {"en": "Role Studio", "id": "Studio Role"},
    "studio.subtitle": {
        "en": "Non-human identity fingerprints, tool permission matrix, contracts, and soul prompts.",
        "id": "Fingerprint identitas non-manusia, matriks izin tool, kontrak output, dan prompt soul.",
    },
    "studio.roles_title": {"en": "Configured roles", "id": "Role terkonfigurasi"},
    "studio.tools_count": {"en": "Allowed tools", "id": "Tool diizinkan"},
    "studio.prefer_local": {"en": "Prefer local", "id": "Utamakan lokal"},
    "studio.upgrade_kw": {"en": "Upgrade keywords", "id": "Kata kunci upgrade"},
    "studio.contract": {"en": "Contract", "id": "Kontrak"},
    "studio.view_prompt": {"en": "View system prompt", "id": "Lihat system prompt"},
    "studio.matrix_title": {"en": "Permission matrix", "id": "Matriks izin"},
    "studio.identity_history_title": {
        "en": "Identity drift audit history",
        "id": "Riwayat perubahan identitas",
    },
    "studio.no_identities": {
        "en": "No agent identities recorded yet.",
        "id": "Belum ada identitas agent tercatat.",
    },
    "studio.col_identity": {"en": "Identity", "id": "Identitas"},
    "studio.col_turns": {"en": "Turns", "id": "Turn"},
    "studio.col_first_seen": {"en": "First seen", "id": "Pertama terlihat"},
    "studio.col_last_seen": {"en": "Last seen", "id": "Terakhir terlihat"},
    "studio.tokens_title": {
        "en": "Scoped NHI Agent Tokens (A2A / MCP)",
        "id": "Token Agent NHI Terbatas (A2A / MCP)",
    },
    "studio.tokens_subtitle": {
        "en": "Mint short-lived HMAC-SHA256 agent tokens and persist revocations across restarts.",
        "id": "Buat token agent HMAC-SHA256 berumur pendek dan simpan pencabutan lintas restart.",
    },
    "studio.mint_btn": {"en": "Mint token", "id": "Buat token"},
    "studio.revoke_btn": {"en": "Revoke", "id": "Cabut"},
    "studio.ttl_label": {"en": "TTL", "id": "Masa berlaku"},
    "studio.tools_scope_label": {
        "en": "Allowed tools (optional)",
        "id": "Tool diizinkan (opsional)",
    },
    "studio.tools_scope_placeholder": {"en": "file_read, grep", "id": "file_read, grep"},
    "studio.revoke_input_label": {
        "en": "Revoke by token or JTI",
        "id": "Cabut dengan token atau JTI",
    },
    "studio.revoke_placeholder": {"en": "agt_... or jti hex", "id": "agt_... atau jti hex"},
    "studio.revoked_list_title": {"en": "Revoked tokens", "id": "Token dicabut"},
    "studio.no_revoked": {"en": "No revoked agent tokens.", "id": "Belum ada token yang dicabut."},
    "studio.token_minted_once": {
        "en": "Copy this token now — it will not be shown again.",
        "id": "Salin token ini sekarang — tidak akan ditampilkan lagi.",
    },
    "studio.notice_revoked": {"en": "Agent token revoked.", "id": "Token agent berhasil dicabut."},
    "studio.err_invalid_jti": {
        "en": "Invalid token or JTI format.",
        "id": "Format token atau JTI tidak valid.",
    },
    "studio.col_jti": {"en": "JTI", "id": "JTI"},
    "studio.col_revoked_by": {"en": "Revoked by", "id": "Dicabut oleh"},
    "studio.col_revoked_at": {"en": "Revoked at", "id": "Waktu pencabutan"},
    # ── Per-user Memory L2 & Profile (skills.html) ───────────────────────────
    "memory.title": {
        "en": "My Memory (L2 Facts & Profile)",
        "id": "Memori Saya (Fakta L2 & Profil)",
    },
    "memory.subtitle": {
        "en": "Facts and narrative profile scoped strictly to your account.",
        "id": "Fakta dan profil naratif yang terisolasi khusus untuk akun Anda.",
    },
    "memory.importance": {"en": "Importance", "id": "Prioritas"},
    "memory.fact_label": {"en": "Fact", "id": "Fakta"},
    "memory.fact_placeholder": {
        "en": "e.g., Prefer concise TypeScript examples",
        "id": "mis., Utamakan contoh Python yang ringkas",
    },
    "memory.add_btn": {"en": "Add fact", "id": "Tambah fakta"},
    "memory.delete_btn": {"en": "Delete", "id": "Hapus"},
    "memory.no_facts": {
        "en": "No personal L2 facts stored yet.",
        "id": "Belum ada fakta L2 pribadi.",
    },
    "memory.profiles_title": {"en": "Active dialectic profiles", "id": "Profil dialektik aktif"},
    "memory.clear_profile_btn": {"en": "Clear profile", "id": "Hapus profil"},
    # ── Daily Cost Budget card (metrics.html) ────────────────────────────────
    "metrics.budget_title": {"en": "Daily Cost Budget", "id": "Anggaran Biaya Harian"},
    "metrics.budget_today": {
        "en": "Estimated spend today (UTC)",
        "id": "Estimasi biaya hari ini (UTC)",
    },
    "metrics.budget_unlimited": {"en": "Unlimited", "id": "Tanpa batas"},
    "metrics.budget_ok": {"en": "Within budget", "id": "Dalam anggaran"},
    "metrics.budget_soft_warn": {"en": "Soft warning", "id": "Peringatan dini"},
    "metrics.budget_hard_stopped": {"en": "Hard stop → local", "id": "Batas tercapai → lokal"},
    "metrics.budget_hint": {
        "en": "Estimated from public pricing. Configure OPENCLAWN_DAILY_BUDGET_USD and OPENCLAWN_BUDGET_HARD_STOP.",
        "id": "Dihitung dari tarif publik. Atur lewat OPENCLAWN_DAILY_BUDGET_USD dan OPENCLAWN_BUDGET_HARD_STOP.",
    },
    # ── Orca-style Bot Builder & T3 Code UI tokens ───────────────────────────
    "nav.bots": {"en": "Bots", "id": "Bot"},
    "nav.new_bot": {"en": "New bot", "id": "Bot baru"},
    "nav.theme_toggle": {"en": "Toggle dark/light theme", "id": "Ganti tema gelap/terang"},
    "index.suggest_new_bot": {"en": "Create custom bot", "id": "Buat bot kustom"},
    "bots.title": {"en": "Bot Builder", "id": "Pembuat Bot"},
    "bots.subtitle": {
        "en": "Create specialized bots in seconds from a prompt or starter template.",
        "id": "Buat bot spesialis dalam hitungan detik dari prompt atau template siap pakai.",
    },
    "bots.prompt_title": {"en": "Create a bot with a prompt", "id": "Buat bot dengan prompt"},
    "bots.prompt_hint": {
        "en": "Describe the role, goals, and safety rules in plain English or Indonesian.",
        "id": "Jelaskan peran, tujuan, dan batasan keamanan dalam bahasa Indonesia atau Inggris.",
    },
    "bots.prompt_placeholder": {
        "en": "e.g., Read-only security auditor for Go and Docker repos — never edit files",
        "id": "mis., Auditor keamanan read-only untuk repo Go dan Docker — jangan ubah file",
    },
    "bots.use_llm_label": {"en": "Enhance with local LLM", "id": "Perkaya dengan LLM lokal"},
    "bots.generate_btn": {"en": "Generate preview", "id": "Buat pratinjau"},
    "bots.quick_create_btn": {"en": "Create & chat now", "id": "Buat & chat sekarang"},
    "bots.generating": {"en": "Generating blueprint…", "id": "Membuat rancangan bot…"},
    "bots.generated_ok": {
        "en": "Blueprint ready — review and save below",
        "id": "Rancangan siap — tinjau lalu simpan di bawah",
    },
    "bots.templates_title": {"en": "Starter templates", "id": "Template siap pakai"},
    "bots.builder_title": {"en": "Visual bot builder", "id": "Builder bot visual"},
    "bots.cancel_edit_btn": {"en": "Cancel edit", "id": "Batal ubah"},
    "bots.field_name": {"en": "Display name", "id": "Nama bot"},
    "bots.field_slug": {"en": "Slug (URL id)", "id": "Slug (ID URL)"},
    "bots.field_desc": {"en": "Short tagline", "id": "Deskripsi singkat"},
    "bots.field_desc_ph": {"en": "What this bot excels at", "id": "Keahlian utama bot ini"},
    "bots.field_policy": {"en": "Safety policy preset", "id": "Preset kebijakan keamanan"},
    "bots.field_color": {"en": "Accent color", "id": "Warna aksen"},
    "bots.field_system": {"en": "System prompt", "id": "System prompt"},
    "bots.field_system_ph": {
        "en": "Instructions, workflow, and guardrails for this bot",
        "id": "Instruksi, alur kerja, dan batasan bot ini",
    },
    "bots.field_tools": {"en": "Allowed tools", "id": "Tool yang diizinkan"},
    "bots.field_upgrade_kw": {
        "en": "Upgrade keywords (comma-separated)",
        "id": "Kata kunci upgrade (pisah koma)",
    },
    "bots.field_prefer_local": {
        "en": "Prefer local Ollama model first",
        "id": "Utamakan model lokal Ollama",
    },
    "bots.create_btn": {"en": "Create bot", "id": "Buat bot"},
    "bots.save_btn": {"en": "Save changes", "id": "Simpan perubahan"},
    "bots.installed_title": {"en": "Installed bots", "id": "Bot terpasang"},
    "bots.badge_builtin": {"en": "Core", "id": "Bawaan"},
    "bots.badge_custom": {"en": "Custom", "id": "Kustom"},
    "bots.chat_btn": {"en": "Chat", "id": "Chat"},
    "bots.edit_btn": {"en": "Edit", "id": "Ubah"},
    "bots.delete_btn": {"en": "Delete", "id": "Hapus"},
    "bots.delete_confirm": {"en": "Delete this custom bot?", "id": "Hapus bot kustom ini?"},
    "bots.notice_updated": {"en": "Bot updated successfully.", "id": "Bot berhasil diperbarui."},
    "bots.notice_deleted": {"en": "Custom bot deleted.", "id": "Bot kustom dihapus."},
    "bots.clone_btn": {"en": "Clone", "id": "Duplikat"},
    "bots.export_btn": {"en": "Export TOML", "id": "Ekspor TOML"},
    "bots.search_placeholder": {
        "en": "Filter bots by name, slug, or description…",
        "id": "Cari bot berdasarkan nama, slug, atau deskripsi…",
    },
    # ── Navigation & Command Palette (⌘K) ────────────────────────────────────
    "nav.tools": {"en": "Tools", "id": "Tools"},
    "cmd.trigger": {"en": "Search…", "id": "Cari…"},
    "cmd.placeholder": {
        "en": "Type a command, page, role, or action…",
        "id": "Ketik perintah, halaman, peran, atau aksi…",
    },
    "cmd.empty": {"en": "No matching commands.", "id": "Tidak ada perintah yang cocok."},
    "cmd.group_pages": {"en": "Pages", "id": "Halaman"},
    "cmd.group_roles": {"en": "Agents & Bots", "id": "Agent & Bot"},
    "cmd.group_actions": {"en": "Quick Actions", "id": "Aksi Cepat"},
    "cmd.act_theme": {"en": "Toggle Dark / Light theme", "id": "Ganti tema Gelap / Terang"},
    "cmd.act_new_bot": {"en": "Create a new Bot", "id": "Buat Bot baru"},
    "cmd.act_new_tool": {"en": "Create a Custom HTTP Tool", "id": "Buat Custom HTTP Tool"},
    "cmd.act_new_skill": {"en": "Create a new Skill", "id": "Buat Skill baru"},
    "cmd.act_vault": {"en": "Open Vault & Secrets", "id": "Buka Vault & Secrets"},
    "cmd.act_policy": {"en": "Simulate Tool Policy", "id": "Simulasi Kebijakan Tool"},
    "cmd.confirm_cancel": {"en": "Cancel", "id": "Batal"},
    "cmd.confirm_ok": {"en": "Confirm", "id": "Konfirmasi"},
    # ── Subagent trace card in chat ──────────────────────────────────────────
    "index.subagent_running": {"en": "Running subagent…", "id": "Menjalankan subagent…"},
    "index.subagent_done": {"en": "Completed", "id": "Selesai"},
    "index.subagent_error": {"en": "Failed", "id": "Gagal"},
    "index.subagent_tools": {"en": "tools", "id": "tool"},
    # ── Tools Hub (/tools) ───────────────────────────────────────────────────
    "tools.title": {"en": "Tools Hub", "id": "Pusat Tools"},
    "tools.subtitle": {
        "en": "Create SSRF-guarded custom HTTP tools and inspect the 41 built-in tools.",
        "id": "Buat custom HTTP tool aman (anti-SSRF) dan tinjau 41 tool bawaan.",
    },
    "tools.tab_custom": {"en": "Custom HTTP Tools", "id": "Custom HTTP Tools"},
    "tools.tab_builtin": {"en": "Built-in Catalog", "id": "Katalog Bawaan"},
    "tools.mcp_link_note": {
        "en": "Need external stdio or remote MCP tool servers?",
        "id": "Butuh server MCP stdio atau remote eksternal?",
    },
    "tools.open_mcp": {"en": "Open MCP Registry", "id": "Buka MCP Registry"},
    "tools.create_title": {"en": "Create Custom HTTP Tool", "id": "Buat Custom HTTP Tool"},
    "tools.edit_title": {"en": "Edit Custom HTTP Tool", "id": "Edit Custom HTTP Tool"},
    "tools.field_name": {"en": "Slug name", "id": "Nama slug"},
    "tools.field_method": {"en": "HTTP method", "id": "Method HTTP"},
    "tools.field_timeout": {"en": "Timeout (sec)", "id": "Timeout (detik)"},
    "tools.field_url": {"en": "URL template", "id": "Template URL"},
    "tools.field_desc": {"en": "Description (shown to LLM)", "id": "Deskripsi (tampil ke LLM)"},
    "tools.field_headers": {
        "en": "Headers JSON (use vault:KEY for secrets)",
        "id": "Headers JSON (pakai vault:KEY untuk rahasia)",
    },
    "tools.field_params": {"en": "Input JSON Schema", "id": "JSON Schema Input"},
    "tools.field_body": {
        "en": "Body template (POST/PUT/PATCH, supports {param})",
        "id": "Template body (POST/PUT/PATCH, dukung {param})",
    },
    "tools.field_roles": {"en": "Allowed roles", "id": "Role diizinkan"},
    "tools.field_approval": {
        "en": "Require human approval (HITL)",
        "id": "Wajib persetujuan manusia (HITL)",
    },
    "tools.save_btn": {"en": "Save tool", "id": "Simpan tool"},
    "tools.update_btn": {"en": "Update tool", "id": "Perbarui tool"},
    "tools.installed_title": {"en": "Registered Custom Tools", "id": "Custom Tool Terdaftar"},
    "tools.no_custom": {
        "en": "No custom HTTP tools yet. Create one above to extend all agents without code.",
        "id": "Belum ada custom HTTP tool. Buat di atas untuk menambah kemampuan agent tanpa kode.",
    },
    "tools.test_btn": {"en": "Dry-run test", "id": "Uji dry-run"},
    "tools.edit_btn": {"en": "Edit", "id": "Edit"},
    "tools.pause_btn": {"en": "Pause", "id": "Jeda"},
    "tools.enable_btn": {"en": "Enable", "id": "Aktifkan"},
    "tools.delete_btn": {"en": "Delete", "id": "Hapus"},
    "tools.delete_confirm": {
        "en": "Delete this custom HTTP tool?",
        "id": "Hapus custom HTTP tool ini?",
    },
    "tools.approval_badge": {"en": "HITL", "id": "HITL"},
    "tools.auto_badge": {"en": "Auto", "id": "Otomatis"},
    "tools.vault_badge": {"en": "Vault", "id": "Vault"},
    "tools.filter_placeholder": {
        "en": "Search built-in tools by name or description…",
        "id": "Cari tool bawaan berdasarkan nama atau deskripsi…",
    },
    "tools.msg_created": {
        "en": "Custom tool created and registered.",
        "id": "Custom tool dibuat dan terdaftar.",
    },
    "tools.msg_updated": {"en": "Custom tool updated.", "id": "Custom tool diperbarui."},
    "tools.msg_toggled": {
        "en": "Custom tool status updated.",
        "id": "Status custom tool diperbarui.",
    },
    "tools.msg_deleted": {"en": "Custom tool deleted.", "id": "Custom tool dihapus."},
    # ── Skill CRUD (/skills) ─────────────────────────────────────────────────
    "skills.crud_title": {"en": "Create or Edit Skill", "id": "Buat atau Edit Skill"},
    "skills.crud_edit_title": {"en": "Edit Skill", "id": "Edit Skill"},
    "skills.crud_name": {"en": "Skill name", "id": "Nama skill"},
    "skills.crud_trigger": {
        "en": "Trigger keywords (optional)",
        "id": "Kata kunci pemicu (opsional)",
    },
    "skills.crud_status": {"en": "Status", "id": "Status"},
    "skills.crud_visibility": {"en": "Visibility", "id": "Visibilitas"},
    "skills.crud_content": {
        "en": "Skill instructions (Markdown)",
        "id": "Instruksi skill (Markdown)",
    },
    "skills.crud_create_btn": {"en": "Save skill", "id": "Simpan skill"},
    "skills.crud_update_btn": {"en": "Update skill", "id": "Perbarui skill"},
    "skills.crud_cancel_btn": {"en": "Cancel edit", "id": "Batal edit"},
    "skills.crud_promote_btn": {"en": "Activate", "id": "Aktifkan"},
    "skills.crud_archive_btn": {"en": "Archive", "id": "Arsipkan"},
    "skills.crud_delete_btn": {"en": "Delete", "id": "Hapus"},
    "skills.crud_delete_confirm": {
        "en": "Delete this skill permanently?",
        "id": "Hapus skill ini permanen?",
    },
    "skills.msg_created": {
        "en": "Skill created (security scan passed).",
        "id": "Skill berhasil dibuat (lolos scan keamanan).",
    },
    "skills.msg_updated": {
        "en": "Skill updated (version bumped).",
        "id": "Skill diperbarui (versi naik).",
    },
    "skills.msg_status": {"en": "Skill status updated.", "id": "Status skill diperbarui."},
    "skills.msg_deleted": {"en": "Skill deleted.", "id": "Skill dihapus."},
    "skills.seed_starters_btn": {"en": "Restore starter skills", "id": "Pulihkan skill bawaan"},
    "skills.msg_seeded": {
        "en": "Starter skills restored.",
        "id": "Skill bawaan berhasil dipulihkan.",
    },
    "skills.col_actions": {"en": "Actions", "id": "Aksi"},
    # ── Settings tabs, Guardrails, Budget & Vault (/settings) ────────────────
    "settings.tab_general": {"en": "General", "id": "Umum"},
    "settings.tab_guardrails": {"en": "Guardrails & Budget", "id": "Guardrails & Budget"},
    "settings.tab_vault": {"en": "Vault & Secrets", "id": "Vault & Secrets"},
    "guardrails.title": {"en": "NeMo-style Guardrails", "id": "Guardrails (NeMo-style)"},
    "guardrails.subtitle": {
        "en": "Toggle input/output safety rails live without restarting the server.",
        "id": "Atur rail keamanan input/output secara langsung tanpa restart server.",
    },
    "guardrails.save_btn": {"en": "Save guardrails", "id": "Simpan guardrails"},
    "guardrails.reset_btn": {"en": "Enable all (default)", "id": "Aktifkan semua (default)"},
    "guardrails.msg_saved": {
        "en": "Guardrails settings saved.",
        "id": "Pengaturan guardrails tersimpan.",
    },
    "guardrails.msg_reset": {
        "en": "All guardrails re-enabled.",
        "id": "Semua guardrails diaktifkan ulang.",
    },
    "budget.title": {"en": "Daily Cost Budget Guard", "id": "Penjaga Budget Biaya Harian"},
    "budget.subtitle": {
        "en": "Warn early or auto-downgrade to local Ollama when estimated daily spend hits limit.",
        "id": "Beri peringatan dini atau turun otomatis ke Ollama lokal saat estimasi biaya harian tercapai.",
    },
    "budget.spend_today": {"en": "Estimated spend today", "id": "Estimasi biaya hari ini"},
    "budget.limit_label": {
        "en": "Daily limit (USD, blank = unlimited)",
        "id": "Batas harian (USD, kosong = tak terbatas)",
    },
    "budget.warn_label": {"en": "Soft warning threshold (%)", "id": "Ambang peringatan dini (%)"},
    "budget.hard_stop_label": {
        "en": "Auto-downgrade cloud calls to local Ollama at 100%",
        "id": "Turun otomatis ke Ollama lokal saat mencapai 100%",
    },
    "budget.save_btn": {"en": "Save budget", "id": "Simpan budget"},
    "budget.msg_saved": {"en": "Budget guardrail saved.", "id": "Budget guardrail tersimpan."},
    "budget.msg_reset": {
        "en": "Budget reset to env defaults.",
        "id": "Budget dikembalikan ke default env.",
    },
    "vault.title": {"en": "Encrypted Vault & API Keys", "id": "Vault Terenkripsi & API Key"},
    "vault.subtitle": {
        "en": "Secrets are Fernet-encrypted at rest and never returned to the UI or LLM prompts.",
        "id": "Rahasia dienkripsi Fernet saat disimpan dan tidak pernah dikembalikan ke UI atau prompt LLM.",
    },
    "vault.enc_missing": {
        "en": "OPENCLAWN_ENCRYPTION_KEY is not set in .env. Set it before saving secrets to the database vault.",
        "id": "OPENCLAWN_ENCRYPTION_KEY belum diset di .env. Atur terlebih dahulu sebelum menyimpan secret ke vault DB.",
    },
    "vault.enc_ready": {
        "en": "Encryption-at-rest active (Fernet / SHA-256 derived key).",
        "id": "Enkripsi at-rest aktif (Fernet / key turunan SHA-256).",
    },
    "vault.key_label": {"en": "Secret key name", "id": "Nama key secret"},
    "vault.value_label": {"en": "Secret value", "id": "Nilai secret"},
    "vault.desc_label": {"en": "Description (optional)", "id": "Deskripsi (opsional)"},
    "vault.save_btn": {"en": "Encrypt & save secret", "id": "Enkripsi & simpan secret"},
    "vault.delete_confirm": {
        "en": "Remove this secret from the vault?",
        "id": "Hapus secret ini dari vault?",
    },
    "vault.provider_title": {"en": "Provider API Key Status", "id": "Status API Key Provider"},
    "vault.stored_title": {"en": "Stored Vault Secrets", "id": "Daftar Secret Tersimpan"},
    "vault.no_secrets": {
        "en": "No secrets stored in database vault yet.",
        "id": "Belum ada secret di vault database.",
    },
    "vault.msg_saved": {
        "en": "Secret encrypted and stored.",
        "id": "Secret dienkripsi dan disimpan.",
    },
    "vault.msg_deleted": {"en": "Secret removed from vault.", "id": "Secret dihapus dari vault."},
    "vault.configured": {"en": "Configured", "id": "Tersedia"},
    "vault.missing": {"en": "Missing", "id": "Belum ada"},
    # ── Model Registry (/router) ─────────────────────────────────────────────
    "models.title": {"en": "Model & Provider Registry", "id": "Registri Model & Provider"},
    "models.subtitle": {
        "en": "Sync pulled Ollama models or register OpenAI-compatible endpoints (LM Studio, vLLM, Groq, OpenRouter).",
        "id": "Sinkronkan model Ollama lokal atau daftarkan endpoint OpenAI-compatible (LM Studio, vLLM, Groq, OpenRouter).",
    },
    "models.sync_ollama_btn": {"en": "Sync Ollama models", "id": "Sinkronkan model Ollama"},
    "models.field_provider": {"en": "Provider", "id": "Provider"},
    "models.field_model": {"en": "Model ID", "id": "ID Model"},
    "models.field_label": {"en": "Display label", "id": "Label tampilan"},
    "models.field_base_url": {
        "en": "Base URL (required for openai_compat)",
        "id": "Base URL (wajib untuk openai_compat)",
    },
    "models.field_api_key_vault": {
        "en": "Vault key name (optional, e.g. OPENAI_API_KEY)",
        "id": "Nama key Vault (opsional, mis. OPENAI_API_KEY)",
    },
    "models.add_btn": {"en": "Register model", "id": "Daftarkan model"},
    "models.no_custom": {
        "en": "No custom models registered yet.",
        "id": "Belum ada model kustom terdaftar.",
    },
    "models.delete_confirm": {"en": "Remove this custom model?", "id": "Hapus model kustom ini?"},
    "models.msg_added": {"en": "Custom model registered.", "id": "Model kustom terdaftar."},
    "models.msg_deleted": {"en": "Custom model removed.", "id": "Model kustom dihapus."},
    "models.msg_synced": {
        "en": "Ollama models synced.",
        "id": "Model Ollama berhasil disinkronkan.",
    },
    # ── 2027 Roadmap (v0.14 → v1.0) ─────────────────────────────────────────
    "nav.evals": {"en": "Evals", "id": "Evaluasi"},
    "nav.triggers": {"en": "Triggers", "id": "Pemicu Webhook"},
    "cmd.act_killswitch": {
        "en": "Toggle Global Kill-Switch",
        "id": "Ubah Status Kill-Switch Global",
    },
    "skills.export_skillmd": {"en": "Export SKILL.md", "id": "Ekspor SKILL.md"},
    "approvals.diff_preview": {"en": "Unified Diff Preview", "id": "Pratinjau Diff Terpadu"},
    "tasks.checkpoints_title": {"en": "Durable Checkpoints", "id": "Checkpoint Eksekusi"},
    "tasks.checkpoints_empty": {
        "en": "No durable checkpoints recorded yet.",
        "id": "Belum ada checkpoint eksekusi tercatat.",
    },
    "tasks.checkpoints_hops": {"en": "Hops", "id": "Hop"},
    "tasks.checkpoints_replayed": {"en": "Cached Calls", "id": "Panggilan Tersimpan"},
    "tasks.resume_btn": {"en": "Resume", "id": "Lanjutkan"},
    "tasks.resume_failed_btn": {"en": "Resume failed nodes", "id": "Lanjutkan node gagal"},
    "tasks.resuming": {"en": "Resuming…", "id": "Melanjutkan…"},
    "tasks.resume_failed_err": {
        "en": "Failed to resume task graph",
        "id": "Gagal melanjutkan task graph",
    },
    "evals.title": {"en": "Trajectory Evaluations", "id": "Evaluasi Trajektori"},
    "evals.subtitle": {
        "en": "Verify tool selection, forbidden-tool locks, cost ceilings, and output contracts.",
        "id": "Verifikasi pemilihan tool, blokir tool terlarang, batas biaya, dan kontrak output.",
    },
    "evals.notice_passed": {
        "en": "Evaluation suite passed all cases.",
        "id": "Semua kasus evaluasi berhasil lolos.",
    },
    "evals.notice_failed": {
        "en": "One or more evaluation cases failed.",
        "id": "Satu atau lebih kasus evaluasi gagal.",
    },
    "evals.kpi_pass_rate": {"en": "Latest Pass Rate", "id": "Tingkat Lolos Terbaru"},
    "evals.kpi_cases": {"en": "Golden Cases", "id": "Kasus Golden"},
    "evals.kpi_runs": {"en": "Saved Runs", "id": "Riwayat Run"},
    "evals.kpi_latency": {"en": "Avg Latency", "id": "Latensi Rata-rata"},
    "evals.run_title": {"en": "Run Evaluation Suite", "id": "Jalankan Suite Evaluasi"},
    "evals.filter_role": {"en": "Role filter", "id": "Filter role"},
    "evals.all_roles": {"en": "All roles", "id": "Semua role"},
    "evals.custom_suite_label": {
        "en": "Custom YAML/JSON suite (optional — leave empty for built-in golden suite)",
        "id": "Suite YAML/JSON kustom (opsional — kosongkan untuk golden suite bawaan)",
    },
    "evals.custom_suite_placeholder": {
        "en": "name: custom\ncases:\n  - id: my-case\n    role: dev\n    prompt: ...",
        "id": "name: custom\ncases:\n  - id: kasus-ku\n    role: dev\n    prompt: ...",
    },
    "evals.run_btn": {"en": "Run evals", "id": "Jalankan evaluasi"},
    "evals.golden_title": {"en": "Built-in Golden Suite", "id": "Golden Suite Bawaan"},
    "evals.col_case": {"en": "Case", "id": "Kasus"},
    "evals.col_role": {"en": "Role", "id": "Role"},
    "evals.col_expected": {"en": "Expectations", "id": "Ekspektasi"},
    "evals.col_max_hops": {"en": "Max Hops", "id": "Maks Hop"},
    "evals.history_title": {"en": "Evaluation History", "id": "Riwayat Evaluasi"},
    "evals.no_runs": {"en": "No evaluation runs yet.", "id": "Belum ada riwayat evaluasi."},
    "evals.col_suite": {"en": "Suite", "id": "Suite"},
    "evals.col_pass_rate": {"en": "Result", "id": "Hasil"},
    "evals.col_latency": {"en": "Latency", "id": "Latensi"},
    "evals.col_cost": {"en": "Cost", "id": "Biaya"},
    "evals.col_time": {"en": "Time", "id": "Waktu"},
    "evals.latest_breakdown_title": {
        "en": "Latest Run Breakdown",
        "id": "Rincian Run Terbaru",
    },
    "evals.view_cases": {"en": "Inspect cases", "id": "Lihat kasus"},
    "evals.col_status": {"en": "Status", "id": "Status"},
    "evals.col_checks": {"en": "Checks", "id": "Pemeriksaan"},
    "evals.col_tools": {"en": "Tools", "id": "Tool"},
    "evals.col_hops": {"en": "Hops", "id": "Hop"},
    "evals.pass": {"en": "PASS", "id": "LULUS"},
    "evals.fail": {"en": "FAIL", "id": "GAGAL"},
    "triggers.title": {"en": "Webhook Trigger Hub", "id": "Pusat Pemicu Webhook"},
    "triggers.subtitle": {
        "en": "HMAC-SHA256 verified inbound webhooks routed into proposal-gated autopilot runs.",
        "id": "Webhook masuk terverifikasi HMAC-SHA256 menuju eksekusi autopilot berbasis proposal.",
    },
    "triggers.msg_created": {"en": "Webhook trigger created.", "id": "Pemicu webhook dibuat."},
    "triggers.msg_updated": {"en": "Webhook trigger updated.", "id": "Pemicu webhook diperbarui."},
    "triggers.msg_deleted": {"en": "Webhook trigger deleted.", "id": "Pemicu webhook dihapus."},
    "triggers.create_title": {"en": "Create Webhook Trigger", "id": "Buat Pemicu Webhook"},
    "triggers.name_label": {"en": "Name", "id": "Nama"},
    "triggers.slug_label": {"en": "Slug", "id": "Slug"},
    "triggers.source_label": {"en": "Source", "id": "Sumber"},
    "triggers.role_label": {"en": "Target Role", "id": "Role Tujuan"},
    "triggers.secret_key_label": {
        "en": "Vault Secret Key Name",
        "id": "Nama Key Secret di Vault",
    },
    "triggers.prompt_label": {"en": "Prompt Template", "id": "Template Prompt"},
    "triggers.create_btn": {"en": "Create trigger", "id": "Buat pemicu"},
    "triggers.list_title": {"en": "Configured Triggers", "id": "Daftar Pemicu"},
    "triggers.empty": {
        "en": "No webhook triggers configured yet.",
        "id": "Belum ada pemicu webhook terkonfigurasi.",
    },
    "triggers.endpoint_col": {"en": "Endpoint", "id": "Endpoint"},
    "triggers.status_col": {"en": "Status", "id": "Status"},
    "triggers.last_col": {"en": "Last Triggered", "id": "Terakhir Dipicu"},
    "triggers.delete_confirm": {
        "en": "Delete this webhook trigger and its delivery log?",
        "id": "Hapus pemicu webhook ini beserta log pengirimannya?",
    },
    "triggers.events_title": {"en": "Recent Deliveries", "id": "Pengiriman Terbaru"},
    "triggers.no_events": {
        "en": "No webhook deliveries recorded yet.",
        "id": "Belum ada pengiriman webhook tercatat.",
    },
    "triggers.test_btn": {"en": "Dry-run test", "id": "Tes dry-run"},
    "triggers.test_result_title": {"en": "Dry-run result", "id": "Hasil tes dry-run"},
    "triggers.test_running": {"en": "Running signed dry-run…", "id": "Menjalankan tes dry-run…"},
    "triggers.test_secret_ok": {"en": "Vault secret OK", "id": "Secret Vault OK"},
    "triggers.test_secret_missing": {"en": "Vault secret missing", "id": "Secret Vault kosong"},
    "triggers.test_sig_ok": {"en": "HMAC-SHA256 valid", "id": "HMAC-SHA256 valid"},
    "triggers.test_sig_fail": {"en": "Signature invalid", "id": "Tanda tangan gagal"},
    "triggers.test_shield_ok": {"en": "Shield clean", "id": "Shield aman"},
    "triggers.test_shield_blocked": {"en": "Shield blocked", "id": "Shield memblokir"},
    "control.title": {"en": "Live Runtime Control", "id": "Kontrol Runtime Langsung"},
    "control.active_runs": {"en": "Active runs", "id": "Run aktif"},
    "control.live_tokens": {"en": "Live tokens", "id": "Token aktif"},
    "control.kill_active": {"en": "KILL-SWITCH ON", "id": "KILL-SWITCH AKTIF"},
    "control.kill_ready": {"en": "RUNNING", "id": "BERJALAN"},
    "control.engage_btn": {"en": "Engage Kill-Switch", "id": "Aktifkan Kill-Switch"},
    "control.release_btn": {"en": "Release Kill-Switch", "id": "Matikan Kill-Switch"},
    "control.banner_active": {
        "en": "Global Kill-Switch is active — all new and active agent runs are halted.",
        "id": "Kill-Switch Global aktif — semua eksekusi agent baru dan berjalan dihentikan.",
    },
    "compliance.export_agbom_btn": {
        "en": "Export AgBOM (JSON)",
        "id": "Ekspor AgBOM (JSON)",
    },
    "compliance.export_report_btn": {
        "en": "Export EU AI Act Report (MD)",
        "id": "Ekspor Laporan EU AI Act (MD)",
    },
    # ── UI/UX Wave 1 (Command Palette, Read-Only RBAC, Autopilots) ──────────
    "cmd.confirm_killswitch_on": {
        "en": "Engage Global Kill-Switch? All active and new agent turns will be halted immediately.",
        "id": "Aktifkan Global Kill-Switch? Semua giliran agent yang berjalan maupun baru akan langsung dihentikan.",
    },
    "cmd.confirm_killswitch_off": {
        "en": "Release Global Kill-Switch and resume normal agent execution?",
        "id": "Nonaktifkan Global Kill-Switch dan lanjutkan eksekusi agent normal?",
    },
    "common.admin_only_readonly": {
        "en": "Read-only view — administrator role is required to modify these settings.",
        "id": "Mode baca-saja — peran administrator diperlukan untuk mengubah pengaturan ini.",
    },
    "bots.admin_only_create": {
        "en": "Administrator role is required to create or edit bots. You can chat with or export any installed bot below.",
        "id": "Peran administrator diperlukan untuk membuat atau mengedit bot. Anda tetap bisa chat atau ekspor bot yang terpasang di bawah.",
    },
    "autopilots.review_proposals_btn": {
        "en": "Review in Approvals Center",
        "id": "Tinjau di Pusat Persetujuan",
    },
    # ── UI/UX Wave 2 (Sidebar, Chat Composer, Live Ops) ─────────────────────
    "nav.sidebar_collapse": {
        "en": "Toggle sidebar (⌘B)",
        "id": "Tutup/buka sidebar (⌘B)",
    },
    "nav.brand_sub": {
        "en": "Control Plane",
        "id": "Control Plane",
    },
    "index.attach_title": {
        "en": "Attach text/code file (256 KB) or image (4 MB)",
        "id": "Lampirkan file teks/kode (256 KB) atau gambar (4 MB)",
    },
    "index.scroll_bottom": {
        "en": "Jump to bottom",
        "id": "Ke bawah",
    },
    "index.provider_missing": {
        "en": "No LLM provider is active (Ollama is offline and no cloud API key is configured).",
        "id": "Belum ada provider LLM aktif (Ollama offline dan belum ada API key cloud).",
    },
    "index.provider_setup_vault": {
        "en": "Add API Key",
        "id": "Tambah API Key",
    },
    "index.provider_setup_router": {
        "en": "Sync Ollama",
        "id": "Sinkron Ollama",
    },
    "index.slash_new": {
        "en": "Start a fresh chat session",
        "id": "Mulai sesi obrolan baru",
    },
    "index.slash_role": {
        "en": "Switch active agent role",
        "id": "Ganti peran agent aktif",
    },
    "index.slash_mode": {
        "en": "Switch single / multi-agent mode",
        "id": "Ganti mode tunggal / multi-agent",
    },
    "index.slash_trust": {
        "en": "Toggle session Trust Mode",
        "id": "Aktif/nonaktifkan Trust Mode sesi",
    },
    "approvals.live_poll_on": {
        "en": "Live refresh: ON",
        "id": "Refresh otomatis: AKTIF",
    },
    "approvals.live_poll_off": {
        "en": "Live refresh: PAUSED",
        "id": "Refresh otomatis: JEDA",
    },
    # ── UI/UX Wave 3 (Polish, i18n 100%, A11y, Copy & Search Empty States) ───
    "nav.skip_to_content": {
        "en": "Skip to main content",
        "id": "Loncat ke konten utama",
    },
    "common.no_results": {
        "en": "No matching results.",
        "id": "Tidak ada hasil yang cocok.",
    },
    "common.col_run": {"en": "Run", "id": "Run"},
    "common.col_role": {"en": "Role", "id": "Peran"},
    "common.col_status": {"en": "Status", "id": "Status"},
    "common.col_tokens": {"en": "Tokens", "id": "Token"},
    "common.col_key": {"en": "Key", "id": "Kunci"},
    "common.col_provider": {"en": "Provider", "id": "Provider"},
    "common.col_source": {"en": "Source", "id": "Sumber"},
    "common.col_description": {"en": "Description", "id": "Deskripsi"},
    "common.col_updated": {"en": "Updated", "id": "Diperbarui"},
    "common.col_model": {"en": "Model", "id": "Model"},
    "common.col_label": {"en": "Label", "id": "Label"},
    "common.col_endpoint": {"en": "Endpoint / Key", "id": "Endpoint / Kunci"},
    "common.col_tool": {"en": "Tool", "id": "Tool"},
    "common.col_group": {"en": "Group", "id": "Grup"},
    "common.col_gate": {"en": "Gate", "id": "Gerbang"},
    "common.col_event": {"en": "Event", "id": "Event"},
    "common.col_proposals": {"en": "Proposals", "id": "Proposal"},
    "common.copy": {"en": "Copy", "id": "Salin"},
    "common.copied": {"en": "Copied", "id": "Tersalin"},
    "common.enable": {"en": "Enable", "id": "Aktifkan"},
    "common.disable": {"en": "Disable", "id": "Nonaktifkan"},
    "common.delete": {"en": "Delete", "id": "Hapus"},
    "control.btn_pause": {"en": "Pause", "id": "Jeda"},
    "control.btn_resume": {"en": "Resume", "id": "Lanjutkan"},
    "control.btn_abort": {"en": "Abort", "id": "Hentikan"},
    "bots.edit_prefix": {"en": "Edit", "id": "Edit"},
    "bots.selected_tools": {"en": "selected", "id": "dipilih"},
    "bots.filter_tools_ph": {"en": "Filter tools…", "id": "Filter tools…"},
    "tools.dry_run_running": {"en": "Running dry-run…", "id": "Menjalankan dry-run…"},
    "tools.dry_run_ok": {"en": "Dry-run OK:", "id": "Dry-run OK:"},
    "tools.dry_run_err": {"en": "Blocked/Error:", "id": "Diblokir/Error:"},
    "vault.keygen_hint": {"en": "Generate key:", "id": "Buat kunci:"},
    # ── Package 1 (Chat search/pin/rename/export/regen + Prompt Library) ────
    "nav.prompts": {"en": "Prompts", "id": "Prompt"},
    "index.history_search_ph": {"en": "Search chats…", "id": "Cari obrolan…"},
    "index.bucket_pinned": {"en": "Pinned", "id": "Disematkan"},
    "index.history_pin": {"en": "Pin chat", "id": "Sematkan obrolan"},
    "index.history_unpin": {"en": "Unpin chat", "id": "Lepas sematan"},
    "index.history_rename": {"en": "Rename chat", "id": "Ubah judul obrolan"},
    "index.history_rename_save": {"en": "Save", "id": "Simpan"},
    "index.export_chat": {"en": "Export MD", "id": "Ekspor MD"},
    "index.export_chat_title": {
        "en": "Export current chat transcript as Markdown",
        "id": "Ekspor transkrip obrolan ini ke Markdown",
    },
    "index.edit_prompt": {"en": "Edit", "id": "Edit"},
    "index.regenerate_btn": {"en": "Regenerate", "id": "Ulangi"},
    "index.slash_prompt": {"en": "Saved prompt", "id": "Prompt tersimpan"},
    "prompts.title": {"en": "Prompt Library", "id": "Pustaka Prompt"},
    "prompts.subtitle": {
        "en": "Reusable, Shield-checked prompts callable from chat via /prompt <slug>.",
        "id": "Template prompt terverifikasi Shield yang bisa dipanggil lewat /prompt <slug>.",
    },
    "prompts.create_title": {"en": "Save a Prompt Template", "id": "Simpan Template Prompt"},
    "prompts.list_title": {"en": "Saved Templates", "id": "Template Tersimpan"},
    "prompts.field_title": {"en": "Title", "id": "Judul"},
    "prompts.field_slug": {"en": "Slug", "id": "Slug"},
    "prompts.field_role": {"en": "Default Role", "id": "Peran Default"},
    "prompts.field_content": {"en": "Prompt Content", "id": "Isi Prompt"},
    "prompts.any_role": {"en": "Any role", "id": "Semua peran"},
    "prompts.save_btn": {"en": "Save Prompt", "id": "Simpan Prompt"},
    "prompts.use_btn": {"en": "Use in Chat", "id": "Pakai di Chat"},
    "prompts.delete_confirm": {
        "en": "Delete this saved prompt template?",
        "id": "Hapus template prompt tersimpan ini?",
    },
    "prompts.empty": {
        "en": "No saved prompts yet. Create one above to reuse it in chat.",
        "id": "Belum ada prompt tersimpan. Buat di atas untuk dipakai ulang di chat.",
    },
    "prompts.msg_created": {"en": "Prompt template saved.", "id": "Template prompt tersimpan."},
    "prompts.msg_deleted": {"en": "Prompt template deleted.", "id": "Template prompt dihapus."},
    "index.image_too_large": {
        "en": "Image too large (max {mb} MB)",
        "id": "Gambar terlalu besar (maks {mb} MB)",
    },
    "index.image_limit": {
        "en": "Maximum {max} images per turn",
        "id": "Maksimal {max} gambar per pesan",
    },
    "index.image_unsupported": {
        "en": "Unsupported image type (use PNG, JPEG, WebP, or GIF)",
        "id": "Tipe gambar tidak didukung (gunakan PNG, JPEG, WebP, atau GIF)",
    },
    "index.image_attached": {
        "en": 'Image "{name}" attached',
        "id": 'Gambar "{name}" dilampirkan',
    },
    "index.image_remove": {"en": "Remove image", "id": "Hapus gambar"},
    "triggers.notif_title": {
        "en": "Outbound Alert Webhooks",
        "id": "Webhook Peringatan Keluar",
    },
    "triggers.notif_subtitle": {
        "en": "SSRF-guarded alerts to Slack, Discord, or generic JSON endpoints for approvals, kill-switch, budget, and proposals.",
        "id": "Peringatan berpelindung SSRF ke Slack, Discord, atau endpoint JSON untuk approval, kill-switch, budget, dan proposal.",
    },
    "triggers.notif_name_label": {"en": "Name", "id": "Nama"},
    "triggers.notif_channel_label": {"en": "Channel", "id": "Kanal"},
    "triggers.notif_url_label": {"en": "Target URL", "id": "URL Tujuan"},
    "triggers.notif_secret_label": {
        "en": "Vault Signing Key (optional)",
        "id": "Kunci HMAC Vault (opsional)",
    },
    "triggers.notif_events_label": {"en": "Events", "id": "Event"},
    "triggers.notif_create_btn": {"en": "Add Alert Webhook", "id": "Tambah Webhook Alert"},
    "triggers.notif_empty": {
        "en": "No outbound alert webhooks configured yet.",
        "id": "Belum ada webhook peringatan keluar yang dikonfigurasi.",
    },
    "triggers.notif_last_col": {"en": "Last Delivery", "id": "Pengiriman Terakhir"},
    "triggers.notif_test_btn": {"en": "Dry-Run", "id": "Uji Dry-Run"},
    "triggers.notif_delete_confirm": {
        "en": "Delete this outbound notification webhook?",
        "id": "Hapus webhook notifikasi keluar ini?",
    },
    "triggers.notif_ssrf_ok": {"en": "SSRF check OK", "id": "Cek SSRF aman"},
    "triggers.notif_ssrf_fail": {"en": "SSRF blocked", "id": "Diblokir SSRF"},
    "triggers.notif_sig_none": {"en": "Unsigned (no Vault key)", "id": "Tanpa tanda tangan"},
    "triggers.notif_test_result_title": {
        "en": "Alert Webhook Dry-Run",
        "id": "Hasil Dry-Run Webhook Alert",
    },
    "metrics.trends_title": {
        "en": "14-Day Cost & Latency Trends",
        "id": "Tren Biaya & Latensi 14 Hari",
    },
    "metrics.trends_cost": {"en": "Daily Cost (USD)", "id": "Biaya Harian (USD)"},
    "metrics.trends_latency": {"en": "Daily Avg Latency", "id": "Rata-rata Latensi Harian"},
    "metrics.trends_turns": {"en": "turns max", "id": "maks giliran"},
    "metrics.audit_exp_title": {"en": "Audit Trail Explorer", "id": "Penjelajah Jejak Audit"},
    "metrics.audit_exp_csv": {"en": "Export CSV", "id": "Ekspor CSV"},
    "metrics.audit_exp_jsonl": {"en": "Export JSONL", "id": "Ekspor JSONL"},
    "metrics.audit_exp_tool": {"en": "Tool / Model", "id": "Tool / Model"},
    "metrics.audit_exp_decision": {"en": "Decision / Outcome", "id": "Keputusan / Hasil"},
    "metrics.audit_exp_days": {"en": "Days", "id": "Hari"},
    "metrics.audit_exp_filter": {"en": "Filter", "id": "Filter"},
    "metrics.audit_exp_empty": {
        "en": "No audit records match the current filter.",
        "id": "Tidak ada catatan audit yang cocok dengan filter.",
    },
    "metrics.audit_exp_kind": {"en": "Kind", "id": "Jenis"},
    "metrics.audit_exp_detail": {"en": "Detail", "id": "Detail"},
}


def t(key: str, locale: str, **kwargs: str) -> str:
    """Terjemahkan `key` ke `locale`. Key hilang / locale tak dikenal → fallback English.

    `kwargs` di-format ke string via `str.format` (mis. `t('metrics.of', locale, n=5)`).
    Fail-safe: key tak ada di STRINGS → kembalikan key itu sendiri (kelihatan di UI,
    gampang dilacak) alih-alih melempar exception dan mematikan seluruh halaman.
    """
    entry = STRINGS.get(key)
    if not entry:
        return key
    text = entry.get(locale) or entry.get(DEFAULT_LOCALE) or key
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError):
            return text
    return text


def translator(locale: str):
    """Buat closure `t(key, **kwargs)` dengan locale sudah terikat — dipakai di Jinja2 context."""
    normalized = locale if locale in LOCALES else DEFAULT_LOCALE

    def _t(key: str, **kwargs: str) -> str:
        return t(key, normalized, **kwargs)

    return _t
