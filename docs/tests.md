# `tests/` — Panduan Testing

OpenCLAWN menggunakan pytest + pytest-asyncio. Semua test berjalan tanpa koneksi Ollama/Claude nyata.

---

## Aturan Testing

- **DB:** selalu `:memory:`. Jangan sentuh `data/openclawn.db`
- **LLM:** selalu mock dengan `unittest.mock.AsyncMock`. Test tidak boleh memanggil provider nyata
- `asyncio_mode = "auto"` sudah dikonfigurasi di `pyproject.toml` — semua test async berjalan otomatis
- `@pytest.mark.asyncio` tetap ditulis untuk kejelasan

```bash
pytest tests/ -v          # jalankan semua test
pytest tests/test_router.py -v   # satu file saja
```

---

## Daftar File Test

### Test Suite Fitur Baru (P0–P2)

| File | Cakupan |
|---|---|
| `tests/test_inline_evidence_ui.py` | `event_id` di SSE `usage`, `CSRF_TOKEN` & kunci evidence/rating di `index.html` |
| `tests/test_tasks_ui.py` | `GET /tasks`, `GET /tasks/list`, isolasi owner Task Graph DAG |
| `tests/test_approval_center.py` | `GET /approvals/center`, `/approvals/summary`, `POST /proposals/resolve` (RBAC/ownership/fail-closed) |
| `tests/test_policy_studio.py` | `evaluate_tool_policy`, `GET /policy`, `POST /policy/simulate`, `/policy/apply-yaml`, `GET /studio*` |
| `tests/test_memory_l2_per_user.py` | Isolasi per-user `MemoryManager` L2 & `UserModel` I5, endpoint `/memory/*` |
| `tests/test_budget_guard.py` | `CostBudgetGuard`, downgrade lokal saat hard-stop, `estimated_avg_cost`, `GET /metrics/budget` |
| `tests/test_cli_runner.py` | `openclawn policy-test`, `audit-verify`, `run --json --contract` |
| `tests/test_otel_a2a.py` | `build_otel_genai_snapshot`, `GET /metrics/otel`, `/.well-known/agent.json`, `/a2a/tasks/*` |
| `tests/test_postgres_adapter.py` | `translate_sql_to_postgres`, `pg_fts_query`, `PostgresDatabaseManager` mock pool, parity DDL 31 tabel |
| `tests/test_performance.py` | Pragma turbo SQLite, cache `load_soul()`, regex precompiled router, TTL health cache Ollama (`check_ollama_reachable`), KV cache `SettingsStore` + invalidasi SQL mentah, `/bundle.css` ETag/304/GZip, template standalone (`login`/`404`/`500`), batched `/tasks/list` |
| `tests/test_bot_builder.py` | Generator Prompt-to-Bot (ID/EN + read-only + fallback LLM), CRUD terisolasi `tmp_path`, `/bots/{slug}/export`, endpoint `/bots*`, RBAC admin-only + `X-CSRF-Token` |
| `tests/test_all_tools_matrix.py` | Matrix menyeluruh untuk seluruh **40 tool** di `TOOL_REGISTRY`: validasi schema provider (`to_ollama_tools`), paritas `TOOL_GROUPS`, roundtrip `doc_write`/`doc_read`/`pdf_write`/`pdf_read`, `csv_query`, isolasi `memory_write`/`memory_search`, `db_query` regex bypass, `calc` AST aman, `diff_text`, `datetime_now`, `file_delete`/`file_move`/`file_info`/`dir_tree`, dan verifikasi `TESTED_TOOLS == set(TOOL_REGISTRY.keys())` |
| `scripts/e2e_live_test.py` | Verifikasi E2E server `uvicorn` (`uvloop` + `httptools`) nyata: Skenario A (29 rute, gzip/ETag/304, audit raw i18n, CRUD Bot Builder + export TOML, Policy simulator, Memory L2 CRUD, konsistensi live cache `/settings`, burst 30 request paralel), Skenario B (auth, form CSRF + body replay, JSON `X-CSRF-Token`, Bearer metrics, public A2A card), dan Skenario C (mock Ollama server: SSE + thinking + evidence + feedback, `file_read` tool, HITL `code_run` approval pause/reject/resume, pipeline `pm->dev`, Bot Builder LLM sanitize, A2A JSON-RPC, OTel GenAI, Prometheus, audit chain — dengan asersi nol `event: error`) |

### `tests/conftest.py`

Fixture autouse `_restore_global_config` — memulihkan `infra.config.CONFIG` setelah tiap test. Test web me-`reload` modul config dengan auth aktif; modul yang membaca config saat dipanggil (`infra/workspace.py`, `tools/data.py`, audit 2026-09-25) akan terpengaruh di test berikutnya tanpa ini.

---

### `tests/test_credential_hardening.py`

Audit 2026-09-25 (#3, #10, #11, #12) — credential tak bisa dibaca/dikirim lewat tool agent.

| Test | Yang Diverifikasi |
|---|---|
| `test_is_sensitive_path` (parametrize) | `.env`/`.env.*`/`.ssh`/`.aws` sensitif; `.env.example`, `env.py` tidak |
| `test_app_db_file_is_sensitive` | DB internal + WAL sensitif |
| `test_resolve_in_workspace_rejects_env` | `resolve_in_workspace(".env")` → `WorkspaceViolation`; template boleh |
| `test_file_read_env_blocked` / `test_file_write_env_blocked` | Reproduksi temuan: `.env` tak bisa dibaca/ditimpa tool file |
| `test_grep_does_not_follow_symlink_out_of_workspace` | Reproduksi #10: symlink ke luar workspace tak dibaca grep |
| `test_grep_skips_env` / `test_glob_hides_escaping_symlink_and_env` | File sensitif & symlink keluar disembunyikan |
| `test_glob_parent_pattern_does_not_leak` / `test_glob_absolute_pattern_fails_gracefully` | Pattern `..`/absolut tak membocorkan & tak crash |
| `test_run_shell_masks_env_files` | argv docker memuat mask `/dev/null` untuk `.env`/`.env.local` bersarang & tmpfs untuk `.aws`, sebelum image |
| `test_run_python_non_utf8_output_does_not_crash` | Output non-UTF8 tak crash |
| `test_vault_key_allowed` (parametrize) / `test_http_request_rejects_internal_vault_key` | `vault:OPENCLAWN_*`/API key LLM ditolak, Vault tak dibaca |
| `test_trust_mode_never_bypasses_http_request_with_vault` | Trust mode tetap minta klik untuk `http_request` ber-`vault:` |
| `test_db_query_denies_identity_tables` | `users`/`"users"`/`[mcp_servers]` ditolak |
| `test_db_query_admin_only_when_auth_active` | Auth aktif: member ditolak, admin boleh |
| `test_agent_loop_overrides_model_supplied_access_role` | `_access_role: admin` dari model ditimpa nilai sistem |
| `test_oidc_allowlist_rules` | Aturan `is_login_allowed` (kosong/domain/email/unverified) |

| `test_web_fetch_after_private_read_requires_approval` | Keputusan 2026-09-26: web_fetch setelah membaca data privat → approval |
| `test_web_fetch_without_private_read_stays_frictionless` | Riset web murni tetap tanpa klik |
| `test_trust_mode_may_skip_tainted_web_fetch` | Trust mode boleh melewati (auto_approve) |
| `test_run_python_script_readable_by_nobody` | Skrip/dir sandbox terbaca `nobody` (dulu 0700 → gagal di Linux); pakai `sandbox_tmp_dir` |
| `test_approval_event_carries_full_input_preview` / `test_approval_preview_is_bounded` | Audit 2026-09-26: kartu approval memuat input utuh (awal kode terlihat), dibatasi, tanpa field internal |
---

### `tests/test_memory_isolation.py`

Audit 2026-09-25 (#2, kritis) — memori tak bocor antar sesi/user.

| Test | Yang Diverifikasi |
|---|---|
| `test_l1_checkpoint_not_visible_to_other_session` | Checkpoint sesi A tak terlihat sesi B |
| `test_legacy_global_checkpoint_ignored` | Baris `last_summary` global lama tak disuntik |
| `test_non_checkpoint_l1_keys_still_shared_per_role` | Key L1 non-checkpoint tetap per role |
| `test_l4_archive_scoped_to_owner` | Arsip L4 user lain tak muncul |
| `test_l4_default_user_excludes_owned_sessions` | Mode tanpa auth tak melihat sesi milik user login |
| `test_memory_search_l1_hides_other_sessions` | `memory_search` L1 tak membocorkan checkpoint sesi lain |

| `test_deleting_chat_removes_l4_archive_and_l1_checkpoint` | Hapus chat ikut menghapus arsip L4 & checkpoint L1 sesi |
---

### `tests/test_provider_adapters.py`

Audit 2026-09-25 (#7-#9) — payload HTTP NYATA per provider via `httpx.MockTransport`.

| Test | Yang Diverifikasi |
|---|---|
| `test_anthropic_messages_use_tool_blocks` / `test_anthropic_merges_consecutive_tool_results` | `tool_use`/`tool_result`, tanpa role `tool`, giliran digabung |
| `test_claude_stream_assembles_tool_input_and_usage` | Reproduksi #7: input dari `input_json_delta` lengkap, `tool_id`, `input_tokens` dari `message_start` |
| `test_claude_stream_error_event_raises` | Event `error` → `ProviderUnavailable` |
| `test_non_transient_4xx_not_retried` | HTTP 400 hanya 1 request (tak di-retry) |
| `test_gemini_contents_include_function_call_and_response` / `test_gemini_thought_signature_roundtrip` | Reproduksi #8: `functionCall`/`functionResponse`, `thoughtSignature` dikirim balik |
| `test_ollama_tools_use_function_format` / `test_ollama_messages_tool_name` / `test_ollama_payload_uses_converted_tools` | Reproduksi #9: schema `{"type":"function",...}`, `tool_name` |
| `test_agent_loop_executes_all_parallel_tool_calls` | Semua tool call satu hop dieksekusi, ID berpasangan, teks hop disimpan |

| `test_claude_caches_only_stable_system_part` | Audit 2026-09-26: `cache_control` hanya di blok soul |
| `test_marker_stripped_for_other_providers` | Penanda tak bocor ke Ollama/Gemini |
| `test_anthropic_history_never_starts_with_assistant` | Giliran pertama selalu `user` |
---

### `tests/test_guardrails.py`

Test `security/guardrails.py` (rail input/output) + `core/guardrails_config.py`. Baris di bawah adalah tambahan audit 2026-09-25; test lama file ini mencakup blokir injection, blokir kebocoran system prompt, redaksi PII dasar, dan toggle rail.

| Test | Yang Diverifikasi |
|---|---|
| `test_pii_rail_redacts_modern_api_keys` (parametrize) | `sk-ant-…`, `sk-proj-…`, `tvly-`, `github_pat_` diredaksi (dulu kunci Anthropic lolos) |
| `test_credit_card_requires_luhn` | Deret digit non-Luhn tak diredaksi, kartu valid diredaksi |
| `test_mentioning_system_prompt_is_not_injection` | Menyebut "system prompt" bukan injeksi; pola serangan tetap diblokir |

---

### `tests/test_logging_scrub.py`

Audit 2026-09-26 — scrubber log (`infra/logging.py`, CLAUDE.md §1.2).

| Test | Yang Diverifikasi |
|---|---|
| `test_usage_token_counts_are_not_redacted` | `tokens_in`/`max_tokens`/`input_tokens` tak ikut di-redact |
| `test_secret_named_fields_still_redacted` | `access_token`, `api_key`, `client_secret`, `Authorization` tetap di-redact |
| `test_tavily_and_fine_grained_github_tokens_redacted` | Pola `tvly-`/`github_pat_` di-redact |
| `test_scrubber_active_without_explicit_setup` | Scrubber aktif hanya dengan mengimpor modul (skrip CLI) |

---

### `tests/test_router.py`

Test untuk `core/router.py` (Inovasi 1 — routing).

| Test | Yang Diverifikasi |
|---|---|
| `test_soul_upgrade_keyword_raises_complexity` | Keyword dari `soul.toml` menaikkan complexity |
| `test_prefer_local_stays_on_ollama` | `prefer_local=True` menahan query di Ollama |
| `test_soul_hit_overrides_prefer_local` | Soul upgrade_keyword bypass `prefer_local` |
| `test_trivial_query_routes_to_e2b` | Query pendek → gemma4:e2b |
| `test_tech_keyword_raises_score` | Kata teknis menaikkan skor |
| `test_all_dimensions_in_route_decision` | Semua 8 dimensi ada di `RouteDecision.dimensions` |
| `test_english_tech_keyword_detected` | Keyword teknis Inggris terdeteksi (default config ID+EN) |
| `test_english_multistep_keyword_detected` | Keyword multi-langkah Inggris (analyze/compare) terdeteksi |
| `test_soul_can_add_locale_keywords` | soul.toml dapat menambah keyword bahasa lain (Spanyol) tanpa edit core (§1.5) |
| `test_unknown_language_falls_back_to_neutral_signal` | Bahasa tanpa keyword cocok tetap dirute oleh sinyal netral (panjang) |
| `test_code_signal_detected_without_keywords` | Sinyal struktural: kode terdeteksi tanpa keyword (lintas bahasa) |
| `test_code_fence_raises_score` | Code fence ` ``` ` menaikkan skor (universal) |
| `test_plain_text_no_code_signal` | Teks biasa → `has_code_signal=0` (tanpa false-positive) |
| `test_detect_script_cjk` / `_latin_ascii` / `_arabic` | `_detect_script` mengenali sistem tulisan via Unicode |
| `test_language_bump_off_by_default` | Language bump OFF default (opt-in, tak menambah biaya) |
| `test_language_bump_raises_tier_when_enabled` | Aktif: script di luar tier lokal → naik tier; latin tak di-bump |
| `test_pm_prd_request_routes_to_cloud_not_local_reasoning_model` | Regresi bug "No answer": PRD/dokumen di soul PM asli menembus `COMPLEX` (cloud), bukan berhenti di tier lokal reasoning-heavy |
| `test_pm_unrelated_query_still_stays_local` | Fix PRD tidak menaikkan biaya untuk query PM lain (tetap di Ollama) |

| `test_keyword_inside_word_does_not_bump_complexity` | Audit 2026-09-26: keyword di awal kata ("explanation" ≠ `plan`) |
---

### `tests/test_router_config.py`

Test `RouterConfigStore` + `SmartRouter.model_map` (pilih model tiap tier via UI).

| Test | Yang Diverifikasi |
|---|---|
| `test_default_map_when_unset` | Tanpa override → peta = `MODELS` default |
| `test_set_and_get_partial_override` | Override sebagian tier; sisanya tetap default |
| `test_unknown_provider_rejected` | Provider tak dikenal tidak disimpan |
| `test_reset_clears_override` | `reset()` → kembali default |
| `test_corrupt_value_falls_safe_to_default` | JSON korup → fail-safe ke default penuh |
| `test_partial_entry_missing_model_ignored` | Entry tanpa model diabaikan |
| `test_router_uses_overridden_model_for_tier` | `decide()` pakai model_map override untuk tier |
| `test_router_falls_back_to_models_if_tier_missing` | model_map parsial → fallback `MODELS`, tak KeyError |

---

### `tests/test_fallback.py`

Test untuk `core/llm_client.py` — fallback chain.

| Test | Yang Diverifikasi |
|---|---|
| `test_ollama_offline_falls_to_haiku` | Ollama down → turun ke claude-haiku |
| `test_fallback_chunk_emitted` | `LLMChunk(type="fallback")` di-yield saat fallback |
| `test_all_providers_fail_raises` | Semua provider gagal → `ProviderUnavailable` |
| `test_no_retry_on_logic_error` | Error logika tidak di-retry |
| `test_ollama_health_check_false_when_offline` | Health check return False jika offline |
| `test_missing_api_key_falls_back_instead_of_crashing` | Audit 2026-09-25 #6: API key hilang → fallback, bukan crash |
| `test_unknown_provider_raises_instead_of_silent_empty` | Provider tak dikenal → `ProviderUnavailable` |
| `test_resolve_previous_refine_failure_does_not_crash_turn` | Refine gagal → baris pending tetap resolved |

---

### `tests/test_skill_decay.py`

Test untuk `memory/skill_decay.py` (Inovasi 2).

| Test | Yang Diverifikasi |
|---|---|
| `test_skill_decays_over_time` | Skill yang tak terpakai menurun skornya |
| `test_skill_archived_below_threshold` | Skor < 0.3 → status berubah jadi `archived` |
| `test_mark_used_revives_archived_skill` | `mark_used()` mengembalikan skill ke `active` |
| `test_mark_used_increases_score` | `mark_used()` menaikkan `decay_score` |
| `test_decay_throttled` | `maybe_run_decay_pass()` skip jika interval belum lewat |
| `test_get_active_skills_excludes_archived` | Skill archived tidak muncul di `get_active_skills` |
| `test_stale_unproven_draft_archived` | Draft tua & tak terbukti → diarsipkan (bukan dihapus) |
| `test_recent_draft_not_archived` | Draft baru tidak diarsipkan |
| `test_proven_draft_not_archived` | Draft tua tapi terbukti (success_count>0) tidak diarsipkan |
| `test_draft_cleanup_disabled_when_zero` | `draft_stale_days=0` menonaktifkan cleanup |
| `test_get_active_skills_scoped_to_tenant` | Multi-Tenant (§ Prioritas 5): skill tenant lain tak muncul walau role & trigger sama |
| `test_mark_used_cannot_cross_tenant` | Tenant A tak bisa revive/menaikkan skor skill milik tenant B via id tertebak |
| `test_decay_pass_scoped_to_tenant` | Decay pass tenant A tak menyentuh skill tenant B walau role sama |
| `test_default_tenant_id_backward_compatible` | Tanpa `tenant_id` eksplisit → `'default'`, skill lama tetap terlihat |
| `test_private_skill_not_visible_to_other_role` | Skill Marketplace (§ Prioritas 6): `visibility='private'` (default) TAK terlihat role lain — perilaku lama tak berubah |
| `test_shared_skill_visible_to_other_role` | `visibility='shared'` dari role lain ikut disuntik saat trigger cocok |
| `test_inherited_skill_visible_to_other_role` | `visibility='inherited'` (impor skill pack) sama-sama lintas-role seperti `shared` |
| `test_own_role_skills_not_duplicated_via_shared_query` | Skill milik role sendiri (walau `visibility='shared'`) tak muncul dobel |
| `test_shared_skills_capped_at_max_shared_skills` | Skill lintas-role dibatasi `CONFIG.max_shared_skills` (token-first §1.4) |
| `test_archived_shared_skill_not_visible` | Skill `shared` tapi `status='archived'` tak muncul lintas-role |
| `test_maybe_run_decay_throttled` | Audit 2026-09-25 #4: instance BARU tetap di-throttle (throttle di DB, bukan atribut instance) |
| `test_decay_not_compounded_across_passes` | Reproduksi #4: 10 pass beruntun tetap ≈ 0.97² (dulu 0.54) |
| `test_mark_used_writes_utc_timestamp` | `last_used_at` UTC (dulu waktu lokal → eksponen negatif) |
| `test_trigger_matches_word_overlap_not_only_exact_prefix` / `test_trigger_percent_is_literal_not_wildcard` / `test_get_active_skills_matches_reworded_query` | Pencocokan trigger per-kata; `%` literal |
| `test_shared_skill_scoped_to_tenant` | Isolasi tenant (§ Prioritas 5) tetap berlaku untuk skill shared |

---

### `tests/test_crystallizer.py`

Test untuk `core/crystallizer.py` (Inovasi 3).

| Test | Yang Diverifikasi |
|---|---|
| `test_evaluator_not_weaker_than_generator` | Evaluator ≥ generator untuk semua model |
| `test_low_confidence_stored_as_draft` | Confidence < 4 → status `draft` |
| `test_high_confidence_stored_as_active` | Confidence ≥ 4, no gaps → status `active` |
| `test_critical_gaps_forces_draft` | `critical_gaps=True` → status `draft` walau confidence tinggi |
| `test_should_attempt_requires_min_tool_calls` | `should_attempt()` False jika tool call < 3 |
| `test_parse_failure_falls_safe` | JSON parse gagal → confidence 1, draft |
| `test_crystallize_duplicate_is_graceful` | Insert duplikat tidak crash, return `"duplicate"` |
| `test_crystallization_logged_with_decision` | Percobaan tercatat di `crystallization_log` (status/confidence/model) |
| `test_crystallization_log_records_draft` | Draft juga tercatat (yang menarik untuk ditinjau) |

| `test_evaluator_fallback_forces_draft` / `test_refine_skipped_when_evaluator_falls_back` | Audit 2026-09-25 #5: evaluator jatuh ke fallback → draft / refine skipped |
| `test_generator_model_of_mixed_turn_is_unverified` | Turn multi-model → generator tak dikenal `EVALUATOR_FOR` |
| `test_crystallize_writes_tenant_and_refine_is_tenant_scoped` | `tenant_id` ditulis & refine di-scope tenant |
| `test_poisoned_solution_never_becomes_active_skill` / `test_refine_with_poisoned_content_skipped` | Audit 2026-09-26 (memory poisoning): konten berdirektif exfil tak pernah jadi skill aktif / tak menimpa skill |
---

### `tests/test_contracts.py`

Test untuk `roles/contracts.py` dan `roles/registry.py` (Inovasi 4), plus loadability semua soul.

| Test | Yang Diverifikasi |
|---|---|
| `test_pm_output_valid` | PMOutput dengan data valid lolos validasi |
| `test_pm_output_invalid_priority` | Priority bukan `low/medium/high` → ValidationError |
| `test_qa_output_valid` | QAOutput valid |
| `test_dev_output_requires_approach` | DevOutput tanpa `approach` → ValidationError |
| `test_data_output_valid` | DataOutput minimal lolos; `confidence` default `medium` |
| `test_data_invalid_confidence` | `confidence` di luar set → ValidationError |
| `test_security_output_valid_and_risk_levels` | SecurityOutput lolos; `risk_level` menerima `critical` |
| `test_security_invalid_risk_level` | `risk_level` di luar set → ValidationError |
| `test_contract_registry_has_all_roles` | Registry punya pm/qa/dev/data/security |
| `test_all_souls_loadable_and_well_formed` | Tiap `soul.toml` bisa di-parse + field wajib ada |
| `test_soul_output_type_matches_registry` | `output_type` soul cocok dengan contract di registry |
| `test_security_role_is_read_only` | Soul security tak punya tool tulis/eksekusi/network |
| `test_valid_output_passes_validation` | Output JSON valid → `validation_ok=1`, tersimpan di DB |
| `test_invalid_output_does_not_crash` | Output tidak valid → `validation_ok=0`, tidak crash |
| `test_unknown_role_returns_error` | Role tidak ada di registry → error dict |

---

### `tests/test_conversation.py`

Test untuk `core/conversation.py` (multi-agent conversation). Seam = fake `agent_factory` yang `run()`-nya yield `AgentEvent` skrip.

| Test | Yang Diverifikasi |
|---|---|
| `test_pipeline_strategy_orders_roles` | Pipeline jalan urut pm→dev→qa lalu `strategy_done` |
| `test_turn_boundary_events_emitted` | Satu event `type="turn"` per giliran, role+index benar |
| `test_debate_strategy_round_robin` | Debate `rounds=2` → urutan round-robin penuh |
| `test_orchestrator_dynamic_delegation` | Lead delegasi via JSON → worker dipanggil → lead `done` |
| `test_orchestrator_fallback_when_unparseable` | Directive tak terbaca → fallback lead→workers |
| `test_max_conversation_turns_respected` | Kena cap → `conversation_end` reason `max_turns` |
| `test_stop_halts_between_turns` | STOP antar-giliran → giliran berikutnya tak jalan, reason `stopped` |
| `test_interject_consumed_in_next_turn` | Interjection muncul di prompt giliran berikutnya |
| `test_pipeline_contract_valid` | Output JSON valid → `validation_ok=1` di `role_handoffs` |
| `test_pipeline_contract_degrades_on_garbage` | Output sampah → `validation_ok=0` TAPI pipeline lanjut |
| `test_control_interjection_queue` | Antrian interjection FIFO, kosong diabaikan |
| `test_state_dataclass_defaults` | `ConversationState` default: `turn_index=0`, `last_output=None` |
| `test_make_strategy_pipeline_preserves_order` | Pipeline memakai urutan `participants` apa adanya |
| `test_make_strategy_debate_uses_rounds` | Debate meneruskan jumlah ronde dari UI |
| `test_make_strategy_orchestrator_lead_is_first_participant` | Lead = `participants[0]` (bukan harus PM), worker = sisanya |
| `test_make_strategy_orchestrator_default_pm_lead` | Tanpa `participants` → default config, PM jadi lead |
| `test_conversation_persisted_on_completion` | Run selesai → baris di `conversations` dengan transkrip & metadata benar |
| `test_conversation_persisted_once_per_run` | Tepat satu baris arsip per run (persist hanya di `conversation_end`) |
| `test_make_strategy_unknown_pattern_raises` | Pattern tak dikenal → `ValueError` |
| `test_orchestrator_non_pm_lead_runs` | End-to-end: lead `dev` bicara lebih dulu |
| `test_external_observer_can_subscribe_to_agent_events` | Event-Driven Runtime (§ Prioritas 4): observer EKSTERNAL bisa subscribe `event_bus` & menerima tiap `AgentEvent` granular per giliran |
| `test_usage_not_yielded_to_ui_but_still_published_to_bus` | Regresi kunci refactor: `usage` tetap TIDAK muncul sebagai `ConversationEvent` ke caller, TAPI tetap dipublish ke bus |
| `test_high_level_events_persisted_to_agent_events_table` | Event level tinggi (`status`) dipersist ke `agent_events` untuk replay lintas-restart |
| `test_token_and_thinking_events_not_persisted_to_agent_events` | Token-first §1.4: `token`/`thinking` granular TIDAK dipersist ke `agent_events` |
| `test_events_replayable_from_bus_queue` | `EventBus.events` (Queue) menyimpan riwayat event, bisa dibaca ulang setelah percakapan selesai |

---

### `tests/test_event_bus.py`

Test untuk `core/event_bus.py` — Event Bus in-process (§ Event-Driven Runtime, TODO.md § Prioritas 4).

| Test | Yang Diverifikasi |
|---|---|
| `test_publish_without_subscriber_does_not_error` | Publish tanpa subscriber sama sekali → tidak crash |
| `test_subscriber_receives_published_event` | Subscriber menerima payload yang dipublish |
| `test_multiple_subscribers_same_topic_all_receive` | Beberapa subscriber topic sama → semua menerima |
| `test_subscriber_on_different_topic_does_not_receive` | Subscriber topic lain tidak menerima event topic berbeda |
| `test_handler_exception_does_not_crash_publish` | Fail-safe §1.3: satu handler exception tidak menghentikan handler lain / tidak melempar dari `publish()` |
| `test_events_queue_preserves_order` | `EventBus.events` menyimpan event berurutan (FIFO) untuk replay |
| `test_unsubscribe_stops_receiving` | Setelah `unsubscribe`, handler tak lagi menerima event baru |
| `test_concurrent_publishes_all_handled` | Beberapa `publish()` paralel (`asyncio.gather`) — semua tetap diterima, tak ada yang hilang |

---

### `tests/test_activity.py`

Test untuk `core/activity.py` (Activity Timeline — agregasi lintas tabel, terinspirasi Multica).

| Test | Yang Diverifikasi |
|---|---|
| `test_timeline_aggregates_all_sources` | Gabung route/tool/handoff/crystallize/conversation jadi satu linimasa |
| `test_timeline_sorted_newest_first` | Urut global terbaru-dulu (lintas sumber) |
| `test_timeline_filter_by_role` | `role=` memfokuskan satu peran; conversation hanya saat `role=None` |
| `test_timeline_outcome_normalized` | Outcome diseragamkan (ok/valid/corrected/degraded dll) |
| `test_timeline_empty_returns_list` | Tanpa data → `[]`, tak crash |
| `test_timeline_unknown_role_filters_to_empty` | Role tak dikenal → kosong |
| `test_timeline_respects_limit` | `limit` menjepit jumlah, tetap terbaru-dulu |

| `test_owner_filter_hides_other_users_content` | Audit 2026-09-26: non-admin tak melihat prompt/detail milik user lain |
---

### `tests/test_blocker.py`

Test untuk `tools/blocker.py` (`report_blocker`) + tampil di linimasa.

| Test | Yang Diverifikasi |
|---|---|
| `test_report_blocker_persists` | Tulis `agent_blockers` (summary/severity/role/status open) |
| `test_report_blocker_no_approval` | `requires_approval=False` (tabel internal) |
| `test_report_blocker_requires_session` | Tanpa `_session_id` → error |
| `test_report_blocker_requires_summary` | Summary kosong → error |
| `test_report_blocker_rejects_bad_severity` | Severity tak valid → error, tak menulis |
| `test_report_blocker_default_severity_medium` | Default severity `medium` |
| `test_blocker_appears_in_timeline` | Muncul di `ActivityTimeline` sebagai kind `blocker` |

---

### `tests/test_autopilot.py`

Test untuk `core/autopilot.py` (store, scheduler) + **gating keamanan** mode autopilot.

| Test | Yang Diverifikasi |
|---|---|
| `test_create_and_list` | Buat autopilot → tersimpan dengan next_run_at |
| `test_interval_floored_to_minimum` | Interval < 60s dinaikkan ke minimum |
| `test_toggle_and_delete` | Enable/disable & hapus |
| `test_due_returns_only_past_and_enabled` | `due()` hanya aktif & `next_run_at` lewat |
| `test_mark_ran_reschedules_forward` | Reschedule dari sekarang (misfire-safe, tak menumpuk) |
| `test_scheduler_runs_due_via_runner` | Scheduler jalankan yang due lewat `runner`, lalu reschedule |
| `test_scheduler_records_run_and_survives_runner_error` | Runner error → `autopilot_runs` status `error`, scheduler tak mati |
| `test_autopilot_queues_proposal_not_executes` | **§17:** tool butuh-approval di autopilot → DIANTRI proposal, `ApprovalGate.request` TIDAK dipanggil |
| `test_interactive_mode_still_requests_approval` | Tanpa autopilot → approval tetap diminta (tak ada regresi) |

---

### `tests/test_skill_pack.py`

Test untuk `core/skill_pack.py` (berbagi skill) + **5 lapis keamanan impor** (lihat juga `test_skill_scanner.py` untuk lapis scanner).

| Test | Yang Diverifikasi |
|---|---|
| `test_export_renders_active_skills` | Ekspor skill active → Markdown berfrontmatter + hash |
| `test_export_excludes_non_active` | Draft/archived tak diekspor |
| `test_export_filter_by_role` | Ekspor per role |
| `test_export_empty_when_no_skills` | Tanpa skill → string kosong |
| `test_export_then_import_roundtrip` | Ekspor → impor ke DB lain → konten utuh |
| `test_import_lands_as_draft_not_active` | **Lapis 3:** impor → `draft` (tak auto-context), visibility `inherited` |
| `test_import_blocks_prompt_injection` | **Lapis 2:** konten berpola injeksi ditolak Shield, tak tersimpan |
| `test_import_rejects_tampered_hash` | **Lapis 4:** hash tak cocok → ditolak |
| `test_import_accepts_correct_hash` | Hash cocok → diterima |
| `test_import_url_blocks_internal_host` | **Lapis 1:** impor URL ke host internal ditolak SSRF |
| `test_import_url_rejects_non_http` | Scheme non-http ditolak |
| `test_import_url_fetches_and_imports` | URL publik (mock) → fetch → impor draft |
| `test_import_skips_block_without_name` | Blok tanpa `name` di-skip, lanjut yang valid |
| `test_import_oversized_pack_rejected` | Pack > batas → ditolak |
| `test_parse_pack_multiple_skills` | Parser pisah banyak skill via delimiter |

---

### `tests/test_skill_scanner.py`

Test untuk `security/skill_scanner.py` (lapis scanner impor, terinspirasi skillspector). Yang kritis: skill berbahaya DITOLAK sebelum masuk DB, tanpa false-positive pada prosa, tanpa pernah crash.

| Test | Yang Diverifikasi |
|---|---|
| `test_clean_prose_passes` | Prosa biasa → `clean`, tak ada temuan |
| `test_exec_in_code_block_blocked` | `exec()` di blok kode → `reject` (AST kritis) |
| `test_subprocess_blocked` | `subprocess.run` → `reject` (skor ≥ HIGH) |
| `test_shell_exfil_pattern_blocked` | `curl … \| bash` → `reject` (pola eksfiltrasi) |
| `test_credential_path_flagged_or_blocked` | `~/.ssh/id_rsa` → minimal `flag` |
| `test_non_python_code_block_not_crash` | Blok bukan-Python → AST skip diam, tak crash |
| `test_open_write_is_medium_not_reject_alone` | `open(...,'w')` sendiri = medium, tak auto-reject |
| `test_open_write_via_keyword_mode_also_detected` | **[Audit 2026-08-27]** `open(path, mode="w")` (keyword) skor SAMA dengan bentuk posisional — sebelumnya lolos tanpa terdeteksi sama sekali |
| `test_never_raises_on_garbage` | Input biner/sampah → tak pernah raise |
| `test_import_rejects_high_risk_skill` | Integrasi: skill `exec()` tak masuk DB sama sekali |
| `test_import_clean_skill_succeeds` | Skill bersih tetap masuk draft (jalur normal utuh) |
| `test_import_flagged_skill_imported_with_label` | Risiko sedang → impor + tercatat di `flagged` |
| `test_import_url_rejects_high_risk` | Impor URL juga lewat scanner (defense-in-depth) |

| `test_tool_exfil_directive_rejected` / `test_vault_reference_rejected` / `test_ordinary_skill_mentioning_web_fetch_stays_clean` | Audit 2026-09-26: direktif tool-exfil & `vault:` ditolak; penyebutan wajar tetap bersih |
---

### `tests/test_compaction.py`

Test untuk compaction headroom (`ContextCompactor.compact` + `SettingsStore.get/set_compaction_mode`). Yang kritis: opt-in, hemat tanpa kehilangan total, fail-safe ke truncation, idempoten.

| Test | Yang Diverifikasi |
|---|---|
| `test_no_compaction_when_history_fits` | History muat budget → tak ada LLM call, history utuh |
| `test_compaction_summarizes_old_keeps_recent` | Overflow → turn lama jadi 1 ringkasan, recent UTUH |
| `test_compaction_off_via_min_old_turns` | Turn lama < `min_old_turns` → tak diringkas |
| `test_summarizer_error_falls_back_to_original` | Summarizer error → history asli (truncation), tak crash |
| `test_empty_summary_falls_back` | Ringkasan kosong → tak ganti dengan blok kosong |
| `test_idempotent_does_not_recompact` | Blok yang sudah ringkasan tak diringkas lagi |
| `test_compaction_mode_default_off` | Default mode = `off` (aman) |
| `test_compaction_mode_roundtrip` | Set/get `local`/`cloud` |
| `test_compaction_mode_invalid_falls_back` | Nilai tak dikenal → fail-safe ke `off` |

---

### `tests/test_mcp.py`

Test integrasi MCP: client (SDK di-mock), wrapper `Tool`, SSRF, registry, izin wildcard.

| Test | Yang Diverifikasi |
|---|---|
| `test_mcp_tool_always_requires_approval` | **§1:** tool MCP selalu `requires_approval=True` |
| `test_mcp_tool_name_prefixed` | Nama `mcp__<server>__<tool>` |
| `test_mcp_tool_schema_from_server` | Schema dari server, deskripsi bertanda `[MCP:..]` |
| `test_mcp_tool_execute_strips_internal_fields` | Field `_*` tak diteruskan ke server |
| `test_http_transport_blocks_internal_host` | Remote ke host internal ditolak SSRF |
| `test_call_tool_failsafe_on_exception` | Exception → `{"error"}`, tak meledak |
| `test_list_tools_failsafe_returns_empty` | Discover gagal → `[]` |
| `test_extract_text_from_content_blocks` | Ekstraksi teks dari content blocks MCP |
| `test_add_and_list_server` | Registry CRUD: tambah & daftar server |
| `test_add_server_validates_transport` | Validasi transport/command/url |
| `test_toggle_and_delete_server` | Enable/disable & hapus server |
| `test_load_registers_discovered_tools` | `load_all` daftarkan tool ke `TOOL_REGISTRY` (prefix, approval) |
| `test_load_failsafe_on_bad_server` | Server gagal di-skip, startup tak jatuh |
| `test_load_idempotent_clears_old` | Reload tak menggandakan tool |
| `test_soul_wildcard_allows_mcp` | `mcp__*`/`mcp__server__*` mengizinkan; tanpa wildcard ditolak (opt-in) |

---

### `tests/test_skill_feedback.py`

Compounding **I2** (draft promotion) + **I3** (refine on correction) + prasyarat (revive skill terpakai). `SkillFeedback` jembatan antar-turn.

| Test | Yang Diverifikasi |
|---|---|
| `test_used_active_skill_revived_on_success` | Prasyarat: skill active dipakai+sukses → revive (use_count naik) |
| `test_draft_promoted_after_n_successes` | I2: draft dipakai-sukses N× → naik `active` |
| `test_draft_reset_on_correction` | I2: draft dikoreksi → counter reset, tetap draft |
| `test_active_skill_unaffected_by_draft_logic` | `record_draft_outcome` no-op pada skill active |
| `test_refine_applies_when_confident` | I3: koreksi + judge confident → konten ter-update, versi lama tersimpan |
| `test_refine_skipped_when_low_confidence` | I3: confidence rendah → konten TIDAK berubah (fail-safe) |
| `test_refine_disabled_by_config` | `refine_on_correction=False` → LLM tak dipanggil |
| `test_resolve_noop_when_no_pending` | Tanpa pending → no-op |
| `test_pending_marked_resolved_once` | Outcome diproses tepat sekali |

---

### `tests/test_calibration_auto.py`

Compounding **I4** — guarded auto-apply kalibrasi.

| Test | Yang Diverifikasi |
|---|---|
| `test_disabled_by_default` | `calibration_auto_apply=False` default → tak apply |
| `test_auto_apply_shifts_offset` | Aktif + under-provisioned → offset -1, `source='auto'` |
| `test_clamped_to_max_step` | Geser tak pernah > ±1 walau rekomendasi ekstrem |
| `test_insufficient_data_skips` | Sampel < min → skip (jangan menyetel dari noise) |
| `test_throttled_on_second_call` | Panggilan kedua langsung → throttled |
| `test_auto_apply_is_revertible` | Auto-apply dapat di-revert ke 0 |
| `test_timestamp_recorded` | Timestamp throttle tercatat |

---

### `tests/test_curator.py`

Compounding **I1** — Skill Curator (merge/dedup, anti data-loss, revert).

| Test | Yang Diverifikasi |
|---|---|
| `test_jaccard_identical_high` / `test_jaccard_disjoint_zero` | Similarity leksikal benar |
| `test_finds_similar_pair` | Pre-filter menemukan pasangan mirip |
| `test_no_pair_when_different` | Skill berbeda → tak ada kandidat |
| `test_merge_when_judge_confident` | Judge ≥4 → merge: winner active+konten gabungan, loser `merged` |
| `test_no_merge_when_judge_unsure` | Judge <4 → tak merge |
| `test_merge_preserves_loser_and_logs` | Loser tak dihapus; `curation_log` + `skill_versions` terisi |
| `test_revert_restores_loser` | Revert: loser → active, `merged_into` NULL |
| `test_revert_noop_when_no_merge` | Tanpa merge → no-op |
| `test_curation_throttled` | Pass kedua < interval → di-skip |

| `test_judge_model_follows_evaluator_for_generator` | Audit 2026-09-26: judge = `EVALUATOR_FOR[generator]` (dulu hardcode gemma4:e4b) |
| `test_no_merge_when_judge_falls_back` | Judge jatuh ke fallback → tak ada merge |
---

### `tests/test_user_model.py`

Compounding **I5** (opsional) — dialectic user model.

| Test | Yang Diverifikasi |
|---|---|
| `test_disabled_by_default` | Default nonaktif → profil kosong |
| `test_builds_profile_when_enabled` | Aktif → profil naratif dari L2 facts |
| `test_versioned_on_second_update` | Update kedua → versi 2, satu aktif |
| `test_throttled` | Panggilan kedua → throttled |
| `test_no_facts_skips` | Tanpa fakta → skip |
| `test_clear_removes_profile` | `clear()` hapus profil (privasi §1) |

| `test_profile_not_injected_in_multi_user_mode` | Audit 2026-09-26: profil per-role dinonaktifkan saat auth aktif |
---

### `tests/test_audit.py`

Test untuk `core/audit.py`.

| Test | Yang Diverifikasi |
|---|---|
| `test_log_and_finalize_roundtrip` | `log_decision()` → `finalize()` → event tersimpan lengkap di DB |
| `test_log_decision_defaults_actor_is_agent_true` | `actor_is_agent` default `1` tanpa perlu diberi eksplisit (§ Audit log format actor_is_agent) |
| `test_log_decision_stores_user_id_when_given` | `user_id` eksplisit tersimpan, query-able terpisah dari `session_id` |
| `test_log_decision_user_id_defaults_to_default_string` | Tanpa `user_id` eksplisit → `"default"`, bukan `NULL` (selaras `AgentConfig.user_id`) |
| `test_fallback_used_logged` | `fallback_used=True` tersimpan sebagai `1` |
| `test_fallback_not_used_defaults_zero` | Tanpa `fallback_used` → default `0` |
| `test_finalize_stores_evidence_json` | `finalize(evidence=...)` menyimpan snapshot JSON query-able (§ Evidence-Based Response) |
| `test_finalize_without_evidence_leaves_null` | `finalize()` tanpa argumen evidence → kolom tetap `NULL`, bukan `"null"`/dict kosong |
| `test_soul_upgrade_hit_logged` | `soul_upgrade_hit` tercatat di `dim_soul_upgrade_hit` |
| `test_correction_detected` | Sinyal koreksi (ID) → update `had_correction=1` |
| `test_correction_detected_english` | Sinyal koreksi (EN) juga terdeteksi (locale-neutral §1.5) |
| `test_no_correction_on_normal_query` | Query normal → `had_correction` tetap `0` |
| `test_correction_targets_most_recent_event` | Koreksi menandai event PALING TERAKHIR di sesi, bukan yang pertama |
| `test_correction_writes_to_audit_chain` | § Prioritas 9.1 follow-up (a): koreksi ditulis ke `audit_chain` entry `routing.corrected` |
| `test_correction_with_no_prior_event_does_not_write_to_chain` | Sinyal koreksi tanpa event sebelumnya (turn pertama) → TIDAK menulis entry rantai palsu |
| `test_correction_return_value_unchanged_regardless_of_prior_event` | Kontrak return value (`bool` murni dari sinyal teks) tak berubah oleh penambahan chain |
| `test_calibration_report_empty` | Tanpa data → list kosong, tidak crash |
| `test_calibration_report_with_data` | Report mengelompokkan per `complexity_label` |
| `test_role_report_empty` | Tanpa data → list kosong, tidak crash (§ Runtime Evaluation Engine) |
| `test_role_report_groups_by_role` | `role_report` mengelompokkan per role (bukan per complexity_label) |
| `test_role_report_includes_correction_rate_per_role` | Correction rate dihitung per-role |
| `test_role_report_avg_human_feedback_null_when_none_given` | Role tanpa feedback → `avg_human_feedback` `NULL`, bukan `0` |
| `test_role_report_avg_human_feedback_computed_when_given` | `avg_human_feedback` dihitung hanya dari event yang PUNYA rating |
| `test_set_human_feedback_stores_rating` | `set_human_feedback()` menyimpan rating ke kolom `human_feedback` |
| `test_set_human_feedback_rejects_out_of_range` | Rating di luar 1-5 → `False`, tidak menulis apa pun |
| `test_set_human_feedback_unknown_event_returns_false` | `event_id` tak ditemukan → `False` |
| `test_set_human_feedback_writes_to_audit_chain` | § Prioritas 9.1 follow-up (a): rating ditulis ke `audit_chain` entry `routing.human_feedback` |
| `test_set_human_feedback_out_of_range_does_not_write_to_chain` | Rating tak valid → TIDAK menulis entry rantai |
| `test_set_human_feedback_unknown_event_does_not_write_to_chain` | `event_id` tak ditemukan → TIDAK menulis entry rantai |
| `test_all_correction_signals` | Semua `CORRECTION_SIGNALS` terdeteksi satu per satu |
| `test_cost_savings_report_empty` | Tanpa data → semua angka 0, `is_estimate=True`, tidak crash |
| `test_cost_savings_report_does_not_use_stored_cost_usd_column` | **Regresi kunci:** report HARUS hitung ulang dari `model_chosen`+token, BUKAN baca kolom `cost_usd` (yang selalu `0.0`) |
| `test_cost_savings_report_shows_savings_for_cheaper_tier` | Model lokal gratis vs baseline `gemini-2.5-pro` → penghematan 100% |
| `test_cost_savings_report_excludes_unpriced_models` | Model di luar tabel harga → `turns_unpriced`, BUKAN dianggap gratis |
| `test_cost_savings_report_ignores_unfinished_turns` | Turn belum `finalize()` (token `NULL`) → tak ikut dihitung |
| `test_cost_savings_report_aggregates_across_multiple_turns` | Agregasi benar lintas turn dengan model campuran (gratis + berbayar) |
| `test_log_decision_stores_agent_identity_when_given` | `agent_identity` tersimpan ke kolom `routing_events.agent_identity` |
| `test_log_decision_agent_identity_defaults_to_none` | Caller lama tanpa `agent_identity` → `NULL`, bukan error |
| `test_log_decision_writes_agent_identity_to_audit_chain` | Identitas ikut ke payload `audit_chain` (melengkapi § Prioritas 9.1), bukan cuma kolom DB |
| `test_log_decision_stores_task_id_and_node_id_when_given` | **[§ Task Graph]** `task_id`/`node_id` opsional tersimpan di `routing_events` |
| `test_log_decision_task_id_defaults_to_none` | Turn chat biasa (bukan subtask) → `NULL`, backward-compat |
| `test_log_decision_writes_task_id_to_audit_chain` | `task_id`/`node_id` ikut ke payload `audit_chain` |
| `test_identity_report_empty` | Tanpa data → list kosong |
| `test_identity_report_excludes_null_identity` | Baris tanpa `agent_identity` TIDAK muncul sebagai grup "None" |
| `test_identity_report_groups_by_role_and_identity` | Agregasi benar per `(role, agent_identity)` |
| `test_identity_report_config_change_shows_as_two_identities` | Simulasi nyata: role sama, config berubah → dua identitas terpisah di laporan |

| `test_is_correction_precision` (parametrize) | Audit 2026-09-25: sinyal lemah hanya di awal pesan, "salah satu" bukan koreksi |
---

### `tests/test_agent_identity.py`

Test untuk `core/agent_identity.py` — Non-Human Identity (§ Prioritas 9.2).

| Test | Yang Diverifikasi |
|---|---|
| `test_same_config_produces_same_hash` | Determinisme: config identik → hash identik |
| `test_different_content_produces_different_hash` | Prompt berbeda → hash berbeda |
| `test_tool_allowlist_change_produces_different_hash` | **Inti fitur:** perubahan permission (bukan cuma prompt) mengubah identitas |
| `test_policy_section_change_produces_different_hash` | Perubahan `[policy]` mengubah identitas |
| `test_key_order_does_not_affect_hash` | Urutan key dict berbeda → hash SAMA (canonical JSON `sort_keys`) |
| `test_config_hash_is_sha256_hex` | Output valid hex 64 karakter |
| `test_agent_identity_format` | Format `"{role}@{hash12}"` benar |
| `test_agent_identity_stable_across_calls` | Panggilan berulang dengan config sama → identitas sama |
| `test_agent_identity_differs_by_role_even_with_same_config` | Role beda + config sama → identitas TETAP beda (role bagian identitas) |
| `test_agent_identity_changes_when_config_changes` | Config berubah → identitas berubah |

---

### `tests/test_eval_harness.py`

Test untuk `core/eval_harness.py` — eval harness (§ Prioritas 8.2). SEMUA murni logika (parsing YAML, evaluasi rubrik) — TIDAK memanggil LLM, konsisten CLAUDE.md §5. Menjalankan kasus lewat agent sungguhan ada di `scripts/run_evals.py`, di luar suite pytest.

| Test | Yang Diverifikasi |
|---|---|
| `test_contains_passes_when_present` / `test_contains_is_case_insensitive` / `test_contains_fails_when_missing` | Kriteria `contains` |
| `test_not_contains_fails_when_present` / `test_not_contains_passes_when_absent` | Kriteria `not_contains` |
| `test_tool_called_passes_when_present` / `test_tool_called_fails_when_absent` | Kriteria `tool_called` |
| `test_tool_not_called_fails_when_present` / `test_tool_not_called_passes_when_absent` | Kriteria `tool_not_called` |
| `test_min_length_fails_when_too_short` / `test_min_length_passes_when_long_enough` / `test_min_length_absent_by_default_never_fails` | Kriteria `min_length`, termasuk kasus kriteria tak diisi |
| `test_multiple_failures_all_reported_not_just_first` | SEMUA kegagalan dilaporkan, bukan berhenti di yang pertama |
| `test_no_expect_criteria_always_passes` | Kasus tanpa `expect` sama sekali → selalu lolos |
| `test_answer_preview_truncated_to_200_chars` | Preview jawaban dipotong 200 karakter |
| `test_load_eval_cases_from_single_file` | Parsing satu file YAML berisi list kasus |
| `test_load_eval_cases_role_derived_from_parent_folder_name` | `role` diambil dari nama folder induk, bukan field YAML |
| `test_load_eval_cases_from_directory_loads_all_yaml_files` | Direktori → semua `*.yaml` dimuat |
| `test_load_eval_cases_missing_name_falls_back_to_filename_index` | Kasus tanpa `name` → fallback `{filename}-{index}` |
| `test_load_eval_cases_setup_files_defaults_to_empty_dict` | `setup_files` opsional |
| `test_load_eval_cases_rejects_non_list_yaml` | YAML bukan list (mis. dict) → `ValueError` |
| `test_supported_expect_keys_matches_what_evaluate_rubric_actually_checks` | Cegah drift `SUPPORTED_EXPECT_KEYS` vs kunci yang benar-benar dicek |

| `test_run_evals_uses_temp_workspace` | Audit 2026-09-26: regresi allowlist — runner eval benar memakai workspace temporer |
---

### `tests/test_cost_pricing.py`

Test untuk `core/cost_pricing.py` — estimasi biaya retrospektif (§ Prioritas 9.4).

| Test | Yang Diverifikasi |
|---|---|
| `test_ollama_models_are_free` | Model self-hosted → tarif `0.0` |
| `test_gemini_flash_pricing` / `test_gemini_pro_pricing` / `test_claude_pricing` | Tarif publik sesuai sumber di modul |
| `test_zero_tokens_is_zero_cost` | 0 token → biaya `0.0` |
| `test_unknown_model_returns_none_not_zero` | Model tak dikenal → `None`, BUKAN `0.0` (biaya tak diketahui ≠ gratis) |
| `test_partial_token_ratio_scales_correctly` | Input & output dikalikan tarif MASING-MASING, bukan tarif rata-rata |
| `test_every_pricing_entry_is_non_negative_tuple_of_two` | Sanity check struktural tabel harga — cegah typo lolos tanpa ketahuan |

---

### `tests/test_cost_savings_web.py`

Test untuk `GET /metrics/cost-savings` dan kartu penghematan di `GET /metrics` (§ Prioritas 9.4).

| Test | Yang Diverifikasi |
|---|---|
| `test_cost_savings_json_empty_initially` | Endpoint JSON tanpa data → nol, tidak error |
| `test_cost_savings_json_reflects_logged_events` | Data routing_events tercermin di response |
| `test_metrics_page_renders_cost_savings_card` | `/metrics` HTML render tanpa error dengan data (regresi Jinja `Undefined`/`KeyError`) |
| `test_metrics_page_renders_with_no_data` | `/metrics` HTML render tanpa error TANPA data sama sekali |

---

### `tests/test_audit_anchor.py`

Test untuk `core/audit_anchor.py` — anchoring audit chain (§ Prioritas 9.1 follow-up). Fokus: membuktikan anchoring menangkap DUA serangan yang `AuditChain.verify()` sendirian tidak bisa (dikunci di `tests/test_audit_chain.py`).

| Test | Yang Diverifikasi |
|---|---|
| `test_write_anchor_returns_none_for_empty_chain` | Rantai kosong → tidak menulis file |
| `test_write_anchor_creates_file_and_entry` | Anchor pertama membuat file + entry benar |
| `test_write_anchor_idempotent_without_new_activity` | Panggilan berulang tanpa aktivitas baru TIDAK menumpuk baris duplikat |
| `test_write_anchor_writes_new_entry_after_new_activity` | Aktivitas baru → anchor baru ditulis |
| `test_verify_against_anchors_no_file_is_ok` | File belum ada = belum pernah di-anchor, BUKAN indikasi rusak |
| `test_verify_against_anchors_passes_when_chain_untouched` | Rantai utuh → semua anchor cocok |
| `test_verify_against_anchors_catches_truncation` | **Kunci fitur:** entry terakhir dihapus → tertangkap anchoring (padahal lolos `verify()` sendirian) |
| `test_verify_against_anchors_catches_full_chain_rewrite` | **Kunci fitur:** rantai ditulis ulang total → tertangkap anchoring (padahal lolos `verify()` sendirian) |
| `test_multiple_anchors_all_checked` | Semua anchor tersimpan dicek, bukan cuma yang terakhir |

---

### `tests/test_audit_anchor_web.py`

Test untuk `GET /audit/verify` (field `anchors` baru) dan `POST /audit/anchor` (§ Prioritas 9.1 follow-up).

| Test | Yang Diverifikasi |
|---|---|
| `test_audit_verify_includes_anchors_field` | Response `/audit/verify` menyertakan hasil verifikasi anchor |
| `test_audit_anchor_post_writes_when_activity_exists` | `POST /audit/anchor` menulis anchor baru |
| `test_audit_anchor_post_no_op_without_new_activity` | Panggilan kedua tanpa aktivitas baru → `written: false` |
| `test_audit_verify_reflects_anchor_after_posting` | Anchor yang ditulis langsung tercermin di `/audit/verify` |

---

### `tests/test_retention.py`

Test untuk trigger retensi minimum 180 hari (§ Prioritas 9.1 follow-up, `infra/retention.py`, EU AI Act Article 12) di `routing_events`/`approval_log`/`audit_chain`. Penegakan sungguhan ada di trigger SQLite, jadi test fokus membuktikan perilaku lewat DB langsung, bukan lewat fungsi Python.

| Test | Yang Diverifikasi |
|---|---|
| `test_routing_events_young_row_cannot_be_deleted` | Baris baru (`created_at` = sekarang) → DELETE ditolak `sqlite3.IntegrityError` |
| `test_routing_events_old_row_can_be_deleted` | Baris > 180 hari → DELETE berhasil normal |
| `test_routing_events_row_exactly_at_boundary_is_still_protected` | 179 hari (di bawah ambang) TETAP diblokir — fail-closed, bukan off-by-one longgar |
| `test_approval_log_young_row_cannot_be_deleted` / `test_approval_log_old_row_can_be_deleted` | Sama perilaku untuk `approval_log` |
| `test_audit_chain_young_row_cannot_be_deleted` / `test_audit_chain_old_row_can_be_deleted` | Sama perilaku untuk `audit_chain` |
| `test_batch_delete_mixing_old_and_young_rolls_back_entirely` | **Kunci fail-closed:** DELETE batch campuran tua+muda → SELURUH statement rollback, baris tua yang seharusnya boleh dihapus pun ikut bertahan |
| `test_update_is_not_blocked_by_retention_trigger` | Trigger hanya `BEFORE DELETE` — UPDATE (alur normal `finalize`/`resolve` dst) tidak terpengaruh |

---

### `tests/test_memory.py`

Test untuk `memory/layers.py` dan `memory/search.py`.

| Test | Yang Diverifikasi |
|---|---|
| `test_update_checkpoint_upsert` | UPSERT benar, tidak duplikasi |
| `test_load_context_l1_populated` | L1 tersedia setelah `update_checkpoint` |
| `test_fts5_search_returns_relevant` | FTS5 search menemukan arsip yang relevan |
| `test_fts5_skipped_for_short_query` | Query < 3 kata tidak memicu FTS5 |
| `test_session_search_graceful_on_error` | FTS5 error → return `[]`, tidak crash |

---

### `tests/test_memory_wiring.py`

Regression guard untuk bug yang ditemukan di Sprint 4: `_post_turn` tidak memanggil write memori.

| Test | Yang Diverifikasi |
|---|---|
| `test_post_turn_writes_l1_checkpoint` | L1 tertulis setelah tiap turn dengan konten |
| `test_post_turn_empty_content_no_checkpoint` | Turn tanpa konten tidak menulis L1 kosong |
| `test_post_turn_archives_l4_after_threshold` | L4 diarsipkan setelah ambang turn tercapai |
| `test_post_turn_no_archive_below_threshold` | L4 tidak diarsipkan jika history masih pendek |
| `test_repeated_archive_no_duplicates` | Arsip idempoten: tidak menumpuk duplikat |
| `test_written_memory_is_readable_next_turn` | Memori yang ditulis terbaca di `load_context` berikutnya |

---

### `tests/test_audit_chain.py`

Test untuk `core/audit_chain.py` — tamper-evident audit trail (§ Prioritas 9.1). Fokusnya BUKAN "apakah entry tersimpan" (remeh), melainkan apakah rantai benar-benar **mendeteksi manipulasi**. Setiap serangan diuji dengan menulis LANGSUNG ke DB di belakang punggung `AuditChain` — meniru penyerang dengan akses file DB, bukan lewat API.

| Test | Memastikan |
|---|---|
| `test_empty_chain_verifies_ok` | Rantai kosong utuh secara trivial, bukan error |
| `test_append_links_entries_into_a_chain` | Tiap entry merantai ke hash sebelumnya; pertama ke genesis `''` |
| `test_append_returns_record_hash` | Return value = hash entry itu (dipakai anchoring), 64 hex |
| `test_head_returns_last_entry` | `head()` menunjuk entry terakhir |
| `test_detects_modified_payload` | Isi diubah → `record_hash` tak cocok, `broken_at` tepat |
| `test_detects_deleted_entry_in_middle` | Entry di tengah dihapus → `prev_hash` menggantung |
| `test_detects_reordered_entries` | Urutan ditukar → rantai putus |
| `test_detects_forged_entry_appended_without_correct_prev` | Entry disisipkan manual → ketahuan |
| `test_detects_deleted_last_entry_only_via_anchor` | **Mengunci batas jaminan:** truncation TIDAK tertangkap `verify()`, hanya oleh anchoring |
| `test_rewriting_whole_chain_is_not_detected_by_verify_alone` | **Mengunci batas jaminan:** rewrite penuh lolos `verify()` — agar klaim tak dilebih-lebihkan jadi "mustahil" |
| `test_delimiter_injection_does_not_collide` | Nilai mengandung `\|` tak bisa membuat dua entry bertabrakan hash |
| `test_append_is_fail_soft_on_db_error` | Kegagalan rantai tak melempar ke caller (turn user tetap jalan) |
| `test_unicode_payload_roundtrips` | Payload non-ASCII konsisten antara penulisan & verifikasi |

| `test_update_on_audit_chain_is_blocked` | Audit 2026-09-26: UPDATE diblokir trigger append-only (tes tamper kini DROP trigger dulu, meniru penyerang ber-akses DB) |
| `test_verify_handles_chain_larger_than_one_batch` | `verify()` per batch tetap benar |
---

### `tests/test_security.py`

Test untuk `security/` — Shield, Vault, ApprovalGate (HITL).

| Test | Yang Diverifikasi |
|---|---|
| `test_shield_passes_clean_input` | Input normal lolos shield |
| `test_shield_blocks_injection_english` | Prompt injection (EN) diblokir |
| `test_shield_blocks_injection_indonesian` | Prompt injection (ID) diblokir (locale-neutral §1.5) |
| `test_shield_normalizes_homoglyph` | Homoglyph (unicode lookalike) terdeteksi via NFKD |
| `test_shield_case_insensitive` | Deteksi tidak peduli huruf besar/kecil |
| `test_vault_returns_env_value` | `Vault.get()` baca dari `os.environ` |
| `test_vault_caches_value` | Nilai di-cache, tidak baca env berulang |
| `test_vault_missing_credential_raises` | Credential tidak ada → `ValueError` |
| `test_approval_approved_when_user_resolves_true` | `resolve(True)` → `request()` return `True`, `decision="approved"` |
| `test_approval_rejected_when_user_resolves_false` | `resolve(False)` → `request()` return `False`, `decision="rejected"` |
| `test_approval_timeout_fails_safe_deny` | KRITIS: timeout tanpa respons → fail-safe DENY |
| `test_approval_pending_cleared_after_decision` | Setelah resolve, `_pending` kosong (tak bocor memori) |
| `test_resolve_unknown_id_returns_false` | `resolve()` ID tak dikenal → `False`, tidak crash |
| `test_approval_id_stored_in_own_column` | Human Approval Pipeline (§ Prioritas 2): `approval_id` di kolom sendiri, query-able setelah `decision` berubah jadi final — bukan lagi tersirat di substring `pending:{id}` yang hilang |
| `test_approval_id_preserved_with_explicit_pre_generated_id` | `request(approval_id=...)` eksplisit (pola pre-generate `AgentLoop`) tersimpan utuh |
| `test_pending_list_scoped_by_session` | `pending_list(session_id)` hanya approval sesi itu |
| `test_owner_user_id_persisted_to_approval_log` | `owner_user_id` tersimpan ke DB (audit produksi 2026-07-29) |
| `test_agent_identity_persisted_to_approval_log_via_request` | `agent_identity` tersimpan lewat `request()` (§ Prioritas 9.2) |
| `test_agent_identity_persisted_to_approval_log_via_auto_approve` | `agent_identity` tersimpan lewat `auto_approve()` — trust mode, paling penting karena tak ada klik manusia |
| `test_agent_identity_defaults_to_none` | Caller lama tanpa `agent_identity` → `NULL`, bukan error |
| `test_agent_identity_written_to_audit_chain_on_auto_approve` | Identitas ikut ke payload `audit_chain` entry `approval.auto` (melengkapi § Prioritas 9.1) |
| `test_queue_proposal_stores_task_id_and_node_id` | **[§ Task Graph]** Jalur NYATA proposal dari subtask DAG (subtask SELALU `autopilot=True` → `queue_proposal`, bukan `request()`/`auto_approve()`) — `task_id`/`node_id` tersimpan |
| `test_queue_proposal_task_id_defaults_to_none` | Proposal biasa (bukan dari subtask) → `NULL` |
| `test_auto_approve_stores_task_id_and_node_id` | `task_id`/`node_id` opsional tersimpan lewat `auto_approve()` |
| `test_request_stores_task_id_and_node_id` | `task_id`/`node_id` opsional tersimpan lewat `request()` |

| `test_idle_refresh_does_not_extend_absolute_expiry` | Audit 2026-09-25: refresh idle timeout tak memperpanjang batas 7 hari (dulu valid >30 hari) |
| `test_legacy_three_part_token_still_valid` / `test_tampered_issued_at_rejected` | Kompatibilitas token lama; `iat` tak bisa dipalsukan |
---

### `tests/test_tools.py`

Test untuk `tools/`.

| Test | Yang Diverifikasi |
|---|---|
| `test_registry_has_all_30_tools` | Semua 30 tool terdaftar di registry |
| `test_file_read_returns_content` | `FileReadTool` baca file yang ada |
| `test_file_read_not_found` | File tidak ada → error dict (tidak crash) |
| `test_file_write_creates_file` | `FileWriteTool` tulis konten |
| `test_web_fetch_returns_content` | `WebFetchTool` fetch URL (mocked) |
| `test_code_run_requires_approval` | `CodeRunTool.requires_approval == True` |
| `test_file_write_requires_approval` | `FileWriteTool.requires_approval == True` |
| `test_file_read_no_approval_needed` | `FileReadTool.requires_approval == False` |
| `test_approval_called_for_destructive_tool` | Tool destruktif memanggil `ApprovalGate.request()` |
| `test_run_python_argv_enforces_security_flags` | argv **nyata** `run_python` memuat `--network none`, `--read-only`, non-root, `no-new-privileges`; semua mount `:ro` |
| `test_run_shell_argv_enforces_security_flags` | argv **nyata** `run_shell` menegakkan flag keamanan yang sama + workspace mount read-only |
| `test_run_python_fails_safe_when_docker_absent` | Docker absen → `SandboxUnavailable`, bukan eksekusi di host (keamanan #1) |
| `test_run_shell_fails_safe_when_docker_absent` | Sama untuk `run_shell` |
| `test_base_docker_args_contains_every_required_flag` | `_base_docker_args` (sumber argv tunggal) memuat semua `_REQUIRED_FLAGS` |
| `test_base_docker_args_omits_runtime_flag_by_default` | **[§ Fase 5, runtime pluggable]** `sandbox_runtime="runc"` (default) → `--runtime` TIDAK ADA sama sekali di argv |
| `test_base_docker_args_passes_runtime_flag_when_non_default` | `sandbox_runtime="runsc"` (gVisor) → `--runtime runsc` diteruskan ke `docker run` |
| `test_create_persistent_argv_enforces_security_flags` | **[§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3]** `docker run -d` untuk sandbox persisten memuat SEMUA flag keamanan wajib; volume `/work` writable (BUKAN `:ro`) — satu-satunya perbedaan sengaja dari jalur ephemeral |
| `test_create_persistent_names_are_deterministic` | Nama container sama untuk `session_id` yang sama di dua panggilan (hash SHA-256, idempoten) |
| `test_exec_persistent_writes_code_via_stdin_not_shell_arg` | Kode ditulis via stdin (`docker exec -i ... cat >`), TIDAK ADA di argv — cegah shell injection dari isi kode |
| `test_pause_and_resume_persistent_use_correct_subcommand` | `pause_persistent`/`resume_persistent` memanggil `docker pause`/`docker unpause` dengan container id yang benar |
| `test_destroy_persistent_removes_container_then_volume` | `destroy_persistent` memanggil `docker rm -f` LALU `docker volume rm`, urutan benar |
| `test_run_python_unaffected_when_no_persistent_container_active` | Regresi: `CURRENT_PERSISTENT_SANDBOX` unset → `run_python` byte-identik jalur ephemeral `--rm` lama |
| `test_run_python_delegates_to_exec_persistent_when_container_active` | ContextVar terset → `run_python` exec ke container yang sama, TIDAK ada `docker run` baru |
| `test_tool_exception_returns_error_not_crash` | Tool melempar exception → error dict anggun (§1.3), turn tak mati |
| `test_tool_timeout_returns_error` | Tool menggantung > `tool_timeout_sec` → error timeout |
| `test_tool_output_truncated_uniformly` | Output panjang dipotong ke `tool_max_output` apa pun tool-nya |
| `test_tool_missing_required_field_rejected_before_execute` | Field required hilang → error jelas, tool TIDAK dieksekusi |
| `test_tool_invocation_recorded_in_telemetry` | Eksekusi tercatat di `tool_invocations` (outcome=ok, latency) |
| `test_tool_failure_recorded_as_error_outcome` | Tool gagal → telemetri `outcome='error'` |
| `test_tool_audit_summary_aggregates` | `ToolAudit.summary()` agregasi total/errors/fail_rate per tool |
| `test_tool_audit_record_defaults_actor_is_agent_true` | `actor_is_agent` default `1` di `tool_invocations` (§ Audit log format actor_is_agent) |
| `test_tool_audit_record_stores_user_id` | `user_id` opsional tersimpan, query-able terpisah dari `session_id` |
| `test_tool_audit_record_stores_task_id_and_node_id` | **[§ Task Graph]** `task_id`/`node_id` opsional tersimpan; `NULL` untuk turn biasa |
| `test_read_many_reads_multiple_files` | `read_many` baca beberapa file workspace-safe sekaligus |
| `test_read_many_per_file_error_does_not_fail_others` | Satu file gagal → error per-file, lain tetap terbaca |
| `test_read_many_requires_list` | `paths` bukan list → error |
| `test_read_many_caps_batch_size` | > `MAX_FILES_PER_BATCH` → dipotong, `skipped` dilaporkan |
| `test_doc_write_requires_approval` | `doc_write.requires_approval == True` |
| `test_doc_write_rejects_unknown_format` | Format tak dikenal → error |
| `test_doc_write_markdown_string` | md dari string → file teks tertulis |
| `test_doc_write_docx_structured` | docx dari `{title,sections}` → .docx valid dibuka kembali |
| `test_doc_write_xlsx_rows` | xlsx dari `{headers,rows}` → spreadsheet baris benar |
| `test_doc_write_pptx_slides` | pptx dari `{title,slides}` → presentasi multi-slide |
| `test_doc_write_rejects_path_outside_workspace` | Path di luar workspace ditolak (keamanan #1) |
| `test_pm_dev_qa_have_doc_and_pdf_write_access` (parametrized pm/dev/qa) | § user request: QA harus bisa menulis test-case matrix Excel/laporan PDF — ketiga role punya `doc_write`+`pdf_write` di `[tools].allowed` soul.toml |
| `test_security_soul_unchanged_read_only` | Kontrol negatif: role `security` TETAP tanpa `file_write`/`doc_write`/`pdf_write` (read-only §17) |
| `test_ssrf_guard_blocks_loopback` | `_ssrf_guard` tolak `localhost`/`127.0.0.1`/`::1` |
| `test_ssrf_guard_blocks_cloud_metadata` | Tolak endpoint metadata cloud `169.254.169.254` (link-local) |
| `test_ssrf_guard_blocks_private_rfc1918` | Tolak alamat privat RFC1918 (10.x/192.168.x) |
| `test_ssrf_guard_allows_public_ip` | IP publik literal lolos guard |
| `test_ssrf_guard_blocks_dns_rebinding` | Domain yang resolve ke IP internal tetap diblokir (bukan hanya literal IP) |
| `test_web_fetch_rejects_internal_host` | `web_fetch` ke host internal ditolak SEBELUM request keluar (tanpa approval) |
| `test_web_fetch_rejects_non_http_scheme` | Scheme selain http/https (mis. `file://`) ditolak |
| `test_http_request_rejects_internal_host` | `http_request` diblokir SSRF walau butuh approval |

| `test_outbound_client_uses_public_only_backend` | Audit 2026-09-25: backend SSRF terpasang di transport httpx (penjaga atribut privat) |
| `test_web_fetch_blocks_dns_rebinding_at_connect` | DNS saat connect → 127.0.0.1 ditolak walau guard awal lolos |
| `test_is_public_ip_handles_ipv4_mapped` | `::ffff:127.0.0.1` & `169.254.169.254` bukan publik |
| `test_truncate_tool_output_caps_nested_values` | Audit 2026-09-26: dict/list besar di hasil tool ikut dipotong |
---

### `tests/test_task_graph.py`

Test untuk `core/task_graph.py` — model DAG murni (§ Task Graph, Fase 1). Tanpa I/O/DB/LLM.

| Test | Yang Diverifikasi |
|---|---|
| `test_valid_diamond_dag_accepted` | DAG valid (dependency berlian A→B,A→C,B+C→D) lolos validasi |
| `test_empty_graph_rejected` | Graph tanpa node → error |
| `test_duplicate_node_id_rejected` | `node_id` duplikat ditolak SEBELUM tertimpa diam-diam oleh dict comprehension internal |
| `test_unknown_depends_on_target_rejected` | `depends_on` ke `node_id` tak ada di graph → error |
| `test_self_dependency_rejected` | Node `depends_on` dirinya sendiri → error |
| `test_unknown_role_rejected` | Role tanpa `roles/<role>/soul.toml` → error (cek sama `infra/manifest.py`) |
| `test_simple_two_node_cycle_detected` / `test_longer_cycle_detected` | Siklus 2-node dan siklus lebih panjang terdeteksi (DFS 3-warna) |
| `test_ready_nodes_on_diamond` | `ready_nodes()` benar pada dependency berlian — D butuh KEDUA B dan C selesai |
| `test_ready_nodes_excludes_non_pending` | Node yang sudah `completed` tak muncul lagi di `ready_nodes()` |
| `test_transitive_dependents_diamond` | `transitive_dependents()` menangkap SEMUA turunan (langsung+tak langsung), bukan cuma anak langsung |
| `test_is_terminal` | `is_terminal()` benar untuk kombinasi status campuran |

---

### `tests/test_task_executor.py`

Test untuk `core/task_executor.py` — eksekusi DAG sungguhan (§ Task Graph,
Fase 2: concurrency engine + fault containment). `AgentLoop` di-mock TOTAL
(`FakeAgentLoop`, CLAUDE.md §5) — tak ada LLM/Docker sungguhan.

| Test | Yang Diverifikasi |
|---|---|
| `test_all_nodes_succeed_graph_completed` | Semua node sukses → graph `status="completed"`, tersimpan ke `task_graphs` |
| `test_independent_nodes_run_concurrently` | Dua node TANPA `depends_on` overlap eksekusinya (bukan sekuensial) |
| `test_max_concurrency_respected` | 5 node independen, `max_concurrency=2` → tak pernah lebih dari 2 jalan bersamaan |
| `test_node_exhausts_retries_then_failed` | Node gagal terus → `status="failed"` setelah `max_node_attempts` percobaan |
| `test_node_succeeds_after_retry` | Node gagal sekali lalu sukses → `status="completed"`, `attempt_count=2` |
| `test_failed_node_blocks_dependents_not_whole_graph` | Node gagal permanen → HANYA `transitive_dependents()`-nya `blocked`; node independen lain tetap `completed`; graph `status="partial"` |
| `test_retry_backoff_is_awaited` | Backoff eksponensial (`base * 2^(attempt-1)`) benar-benar di-`await` dengan nilai yang tepat |
| `test_task_nodes_persisted_to_db` | Baris `task_graphs`/`task_nodes` benar-benar tertulis (goal, owner, prompt, result_summary), bukan cuma di memori |

| `test_cancelled_graph_cancels_children_and_closes_row` | Audit 2026-09-25: executor dibatalkan → child dibatalkan, node & graph `failed` |
| `test_subtasks_inherit_graph_owner` | Subtask mewarisi `user_id` pemilik graph |
| `test_task_graph_submit_uses_graph_budget_not_tool_timeout` | `timeout_sec` = `task_graph_timeout_sec` > timeout per node |
---

### `tests/test_task_graph_submit.py`

Test untuk `tools/task_graph_submit.py` (§ Task Graph, Fase 1) — validasi
input SEBELUM DB/executor disentuh.

| Test | Yang Diverifikasi |
|---|---|
| `test_missing_session_id_errors` / `test_missing_db_errors` | Konteks internal hilang → error, bukan crash |
| `test_empty_nodes_errors_without_touching_db` | `nodes` kosong → error, ZERO baris `task_graphs` tertulis |
| `test_too_many_nodes_rejected` | > `MAX_NODES` (20) → ditolak |
| `test_node_missing_required_field_rejected` | Subtask tanpa `prompt`/`role`/`node_id` → error |
| `test_depends_on_wrong_type_rejected` | `depends_on` bukan list string → error |
| `test_cyclic_graph_rejected_zero_db_writes` | **Fail-closed inti:** graph cyclic ditolak SEBELUM satu subtask pun mulai — ZERO baris `task_graphs`/`task_nodes` |
| `test_unknown_role_rejected` | Role tak dikenal → error, ZERO baris DB |
| `test_valid_submission_executes_and_persists` | Submission valid → `TaskGraphExecutor` sungguhan dipanggil (`AgentLoop` di-mock via monkeypatch `_build_agent`), hasil dikembalikan sebagai return value tool |
| `test_default_user_id_not_recorded_as_owner` | `user_id="default"` (auth nonaktif) → `owner_user_id` TETAP `None`, konsisten pola di seluruh codebase |
| `test_registered_and_no_approval` | Terdaftar di `TOOL_REGISTRY`, `requires_approval=False` |

---

### `tests/test_tools_batch3.py`

Test tool batch 3: git (sandbox), `todo_write` (DB), `pdf_write` (reportlab).

| Test | Yang Diverifikasi |
|---|---|
| `test_git_tools_are_read_only` | git_status/diff/log `requires_approval=False` |
| `test_git_status_runs_in_sandbox_not_host` | git_status lewat `DockerSandbox.run_shell` (`git -C /work …`), bukan host |
| `test_git_log_count_clamped` | `count` dijepit ke ≤ 50 |
| `test_git_diff_path_is_quoted` | `path` di-`shlex.quote` → cegah injeksi opsi/perintah |
| `test_git_status_fails_safe_without_docker` | Docker absen → error anggun, bukan eksekusi host |
| `test_git_status_reports_non_repo` | Workspace bukan repo git → pesan jelas |
| `test_todo_write_persists_list` | `todo_write` simpan daftar per sesi dengan status |
| `test_todo_write_replaces_previous_snapshot` | Panggilan kedua mengganti daftar (snapshot) |
| `test_todo_write_rejects_bad_status` | Status tak valid → error, tidak menulis |
| `test_todo_write_requires_session` | Tanpa `_session_id` → error |
| `test_todo_write_no_approval` | `todo_write.requires_approval=False` (tabel internal) |
| `test_pdf_write_requires_approval` | `pdf_write.requires_approval=True` |
| `test_pdf_write_produces_pdf` | Menghasilkan PDF nyata (header `%PDF`) |
| `test_pdf_write_rejects_outside_workspace` | Path di luar workspace ditolak |
| `test_pdf_write_rejects_bad_content` | content bukan objek → error |

| `test_pdf_write_escapes_reportlab_markup` | Audit 2026-09-25: markup reportlab dari LLM dirender literal |
---

### `tests/test_calibration.py`

Test untuk `core/calibration.py`.

| Test | Yang Diverifikasi |
|---|---|
| `test_under_provisioned_detected` | Correction rate tinggi → rekomendasi `under_provisioned` |
| `test_over_provisioned_detected` | Cloud label, rate rendah → rekomendasi `over_provisioned` |
| `test_small_sample_ignored` | N < min_sample → tidak ada rekomendasi |
| `test_summary_has_required_keys` | `summary()` punya `total_events`, `has_enough_data`, `recommendations` |
| `test_no_recommendations_for_healthy_routing` | Routing sehat → list rekomendasi kosong |
| `test_under_provisioned_suggests_negative_offset` | Under → `offset_delta == -1` |
| `test_over_provisioned_suggests_positive_offset` | Over → `offset_delta == +1` |
| `test_summary_net_offset_clamped_to_one_step` | Banyak saran searah → `net_offset_delta` dijepit ke satu langkah |
| `test_summary_net_offset_zero_when_conflicting` | Saran berlawanan → `net_offset_delta == 0` |
| `test_offset_defaults_to_zero` | `CalibrationStore.get_offset()` default 0 |
| `test_apply_shifts_offset_and_logs_audit` | apply geser offset + tulis `app_settings` + baris audit aktif |
| `test_apply_clamped_to_bounds` | Offset dijepit ke `[OFFSET_MIN, OFFSET_MAX]` |
| `test_revert_restores_previous_offset` | revert kembalikan offset + baris `source='revert'` |
| `test_revert_noop_when_no_history` | revert tanpa riwayat → no-op, tak crash |
| `test_only_one_active_row_after_multiple_applies` | Invarian: tepat satu baris `active=1` |
| `test_corrupt_offset_value_fails_safe_to_zero` | Nilai korup → `get_offset()` fail-safe ke 0 |
| `test_router_negative_offset_upgrades_sooner` | Offset negatif → router naik tier ≥ |
| `test_router_positive_offset_stays_cheaper` | Offset positif → router bertahan tier ≤ |

---

### `tests/test_compactor.py`

Test untuk `core/compactor.py`.

| Test | Yang Diverifikasi |
|---|---|
| `test_history_trimmed_when_over_budget` | History lama dipotong jika melebihi token budget |
| `test_system_prompt_always_included` | System prompt selalu ada di messages[0] |
| `test_memory_sections_in_system_prompt` | L1/L2/L3/L4 muncul di system prompt jika ada |
| `test_estimate_context_tokens_sums_all_messages` | `estimate_context_tokens` jumlah token semua message |
| `test_estimate_context_tokens_empty_and_missing_content` | Pesan kosong/tanpa content → 0, tak crash |
| `test_estimate_context_tokens_matches_build_output` | Estimasi konsisten dengan hasil `build()` |

| `test_active_skill_content_is_injected_not_just_name` | Audit 2026-09-26: isi skill (Steps/Outcome) masuk prompt, noise audit tidak |
| `test_draft_skill_marked_unverified` | Skill draft ditandai belum terverifikasi |
| `test_dynamic_context_separated_from_stable_soul` | Penanda memisahkan soul dari konteks dinamis |
| `test_imported_skill_marked_as_reference_not_instruction` | Skill impor ditandai "pihak ketiga" di prompt |
---

### `tests/test_web.py`

Smoke test untuk endpoints Web UI.

| Test | Yang Diverifikasi |
|---|---|
| `test_metrics_renders_empty` | `GET /metrics` render tanpa data (tidak crash) |
| `test_index_renders` | `GET /` return 200 |
| `test_health_endpoint` | `GET /health` → JSON status + cek DB (monitoring self-hosted) |
| `test_settings_renders_with_compaction_control` | `/settings` render 200 + dropdown compaction (default off) |
| `test_settings_save_compaction_mode` | `POST /settings` simpan mode compaction; round-trip di GET |
| `test_index_lists_new_roles` | Sidebar + chip memuat `data` & `security` |
| `test_index_unknown_role_falls_back` | `?role=` tak dikenal → 200 (fallback role pertama) |
| `test_approve_requires_valid_params` | `POST /approve` tanpa params → `ok=False`, tidak crash |
| `test_approvals_empty` | `GET /approvals` return list kosong |
| `test_metrics_shows_active_offset` | `/metrics` menampilkan offset threshold aktif |
| `test_calibration_apply_then_revert_roundtrip` | Apply -1 lalu revert tercermin di `/metrics` |
| `test_calibration_apply_zero_delta_is_noop` | `delta=0` → offset tetap 0 |
| `test_skills_page_renders_empty` | `GET /skills` tanpa skill → 200 + pesan kosong |
| `test_skills_page_shows_seeded_skill` | Skill di DB muncul di tabel `/skills` |
| `test_skills_page_shows_crystallization_attempt` | Percobaan kristalisasi tampil di `/skills` |
| `test_conversations_page_renders_empty` | `/conversations` tanpa arsip → 200 + pesan kosong |
| `test_conversations_page_shows_archived_run` | Percakapan tersimpan tampil dengan pattern/peserta/transkrip |
| `test_router_page_renders_tiers` | `/router` menampilkan 5 tier + dropdown + tanda default |
| `test_router_save_then_reflected` | Simpan peta → "Peta kustom aktif"; reset → "memakai peta default" |
| `test_converse_interject_unknown_session` | `/converse/interject` sesi tak aktif → `ok=False`, tak crash |
| `test_converse_stop_unknown_session` | `/converse/stop` sesi tak aktif → `ok=False`, tak crash |
| `test_converse_interject_and_stop_reach_live_control` | Interject & stop mencapai `ConversationControl` di registry sesi |
| `test_converse_stream_emits_named_frames` | `/converse/stream` (orchestrator di-mock) → frame SSE `turn`/`token`/`conversation_end`/`done` |
| `test_converse_stream_rejects_unknown_pattern` | Pattern tak dikenal → frame `error`, bukan 500 |
| `test_activity_page_renders_empty` | `/activity` tanpa peristiwa → 200 + filter peran |
| `test_activity_page_shows_seeded_events` | Peristiwa observability muncul di linimasa |
| `test_activity_page_role_filter` | `?role=` fokus peran; role tak dikenal tak crash |
| `test_activity_shows_open_blocker_and_resolve` | Blocker terbuka tampil di banner; `/blockers/resolve` menutup |
| `test_autopilots_page_renders_empty` | `/autopilots` → 200 + form + catatan keamanan |
| `test_autopilots_create_then_listed` | Buat autopilot → muncul; role tak dikenal ditolak |
| `test_autopilots_toggle_and_delete` | Toggle menjeda, delete menghapus |
| `test_mcp_page_renders_empty` | `/mcp` → 200 + form + catatan keamanan |
| `test_mcp_add_stdio_server` | Tambah server stdio → muncul (discover fail-safe) |
| `test_mcp_add_http_rejects_internal` | Server http internal: tersimpan tapi tool tak ter-discover (SSRF) |
| `test_mcp_toggle_and_delete` | Toggle & hapus server MCP |
| `test_skills_export_returns_markdown` | `/skills/export` → berkas Markdown (attachment) |
| `test_skills_import_lands_as_draft` | `/skills/import` → skill draft, muncul di `/skills` |
| `test_skills_import_blocks_injection` | Pack berpola injeksi ditolak, tak muncul |
| `test_skills_page_shows_curation` | Jejak merge (I1) tampil + tombol Batalkan |
| `test_skills_revert_merge_endpoint` | `/skills/revert-merge` kembalikan loser ke active |
| `test_skills_set_visibility_toggles_private_to_shared` | Skill Marketplace (§ Prioritas 6): `/skills/set-visibility` ubah private↔shared |
| `test_skills_set_visibility_cannot_change_inherited` | `visibility='inherited'` tak bisa diubah lewat endpoint ini |
| `test_skills_page_shows_visibility_toggle_button` | `/skills` merender tombol toggle visibility untuk skill non-inherited |
| `test_metrics_shows_auto_apply_badge` | `/metrics` tampilkan badge auto-tune (I4) |

| `test_prometheus_requires_bearer_when_token_configured` | Audit 2026-09-26: token bearer opsional untuk `/metrics/prometheus` |
---

### `tests/test_settings.py`

Test untuk fitur pilih model: `SettingsStore`, provider Gemini, override routing.

| Test | Yang Diverifikasi |
|---|---|
| `test_override_none_by_default` | Tanpa setting → mode otomatis (`None`) |
| `test_set_and_get_override` | Set override → kebaca sebagai `(provider, model)` |
| `test_clear_override_returns_to_auto` | Set lalu hapus → kembali ke otomatis |
| `test_partial_override_is_not_active` | Hanya provider tanpa model → bukan override valid |
| `test_override_upsert_overwrites` | Set dua kali → nilai terakhir menang |
| `test_gemini_provider_dispatch` | `_stream_one` mengarahkan `gemini` ke `_gemini()` |
| `test_gemini_health_check_assumes_up` | Gemini diasumsikan up (seperti anthropic) |
| `test_gemini_parses_sse_stream` | `_gemini` mem-parse SSE Google AI Studio → text + usage |
| `test_gemini_sends_tools_as_function_declarations` | Regresi bug halusinasi pdf_write: `tools` diteruskan ke `_gemini()` & dikonversi ke `functionDeclarations` |
| `test_gemini_parses_function_call_response` | Response `functionCall` Gemini → `LLMChunk(type="tool_call")` dengan `tool_input` terisi dari `args` |
| `test_override_changes_route_in_agent_loop` | Override aktif → provider/model ke LLM dipaksa sesuai pilihan |
| `test_no_override_uses_router` | Tanpa override → router tetap memilih (query pendek → lokal) |
| `test_usage_event_carries_token_budget` | Event `usage` memuat `context_tokens` & `max_context_tokens` (meter budget §1.4) |

---

### `tests/test_question.py`

Test untuk `security/question.py` (QuestionGate) + integrasi `ask_user` lewat AgentLoop.

| Test | Yang Diverifikasi |
|---|---|
| `test_ask_resolved_returns_answer` | `ask()` menunggu; `resolve_by_session()` memberi jawaban |
| `test_ask_timeout_returns_no_answer` | Tanpa jawaban dalam batas waktu → `NO_ANSWER` (fail-soft) |
| `test_resolve_by_id` | `resolve(question_id)` bekerja; `pending_list` mengekspos id |
| `test_resolve_unknown_session_returns_false` | Sesi tanpa pertanyaan → `False`, tidak crash |
| `test_resolve_unknown_id_returns_false` | id tak dikenal → `False` |
| `test_pending_list_filters_by_session` | `pending_list` menyaring per session |
| `test_agent_loop_ask_user_uses_gate` | `_execute_tool('ask_user')` lewat gate (bukan stub) → jawaban user |
| `test_agent_loop_ask_user_empty_question` | `ask_user` tanpa question → error, tidak menggantung |

---

### `tests/test_thinking.py`

Test untuk `ThinkTagSplitter` + parsing reasoning per provider (`LLMChunk(type="thinking")`).

| Test | Yang Diverifikasi |
|---|---|
| `test_plain_text_no_think` | Teks tanpa tag → semua `text` |
| `test_think_then_answer_single_chunk` | `<think>x</think>jawaban` → thinking + text terpisah |
| `test_tag_split_across_chunks` | Tag terpotong antar-chunk tidak bocor sebagai teks |
| `test_close_tag_split_across_chunks` | Tag penutup terpotong tetap dikenali |
| `test_unclosed_think_flushed` | `<think>` tak tertutup → di-flush sebagai thinking |
| `test_text_before_think` | Teks sebelum `<think>` tetap utuh |
| `test_no_think_with_angle_bracket` | `<` yang bukan tag think tidak rusak |
| `test_ollama_inline_think_split` | Ollama `<think>` inline → chunk thinking |
| `test_ollama_thinking_field` | Ollama field `message.thinking` → chunk thinking |
| `test_anthropic_thinking_delta` | Anthropic `thinking_delta` → chunk thinking |
| `test_gemini_thought_part` | Gemini `parts[].thought=true` → chunk thinking |

---

### `tests/test_logging.py`

Test untuk `infra/logging.py` (structlog JSON + secret-scrubbing).

| Test | Yang Diverifikasi |
|---|---|
| `test_setup_logging_idempotent` | `setup_logging()` aman dipanggil berkali-kali |
| `test_log_is_callable_logger` | `log` punya method level standar (debug/info/warning/error) |
| `test_setup_logging_renders_json` | Output log = JSON satu baris dengan level + event + timestamp |
| `test_scrub_redacts_sensitive_key_names` | Field `api_key`/`token`/`secret`/`password` di-redact penuh |
| `test_scrub_redacts_secret_patterns_in_values` | Nilai berpola secret (sk-/bearer/gh token) di-redact |
| `test_scrub_leaves_normal_values` | Teks biasa tak diubah (tanpa false-positive) |
| `test_scrub_fail_soft_on_bad_input` | Input aneh tak meledak (logging tak boleh gagal karena scrub) |
| `test_setup_logging_scrubs_in_pipeline` | End-to-end: secret tak muncul di output JSON |

---

### `tests/test_database.py`

Test untuk `infra/database.py` — `DatabaseManager._ensure_columns()` (auto-tambal kolom
di tabel lama). Regresi nyata: DB dibuat sebelum kolom I1 ditambahkan ke migration tak
pernah dapat kolom baru (`CREATE TABLE IF NOT EXISTS` no-op pada tabel existing) → 500 di
`/skills` (`no such column: status`).

| Test | Yang Diverifikasi |
|---|---|
| `test_ensure_columns_patches_missing_curation_log_columns` | DB skema lama → `curation_log.status`/`merged_content` muncul setelah `run_migration` |
| `test_ensure_columns_patches_missing_skills_columns` | `skills.merged_into`/`version`/`draft_success_count` ditambal dengan default benar |
| `test_ensure_columns_preserves_existing_data` | Tambal kolom TIDAK mengubah/menghapus data lama |
| `test_ensure_columns_idempotent_on_second_run` | Jalan dua kali (restart berulang) tak error kolom duplikat |
| `test_ensure_columns_noop_on_fresh_db` | DB baru (skema lengkap dari CREATE TABLE) — tak berefek |
| `test_rebuild_adds_tenant_id_to_memory_l1_preserving_data` | Multi-Tenant (§ Prioritas 5): `memory_l1` lama (`UNIQUE(role,key)`) → `tenant_id='default'` ditambahkan, data utuh |
| `test_rebuild_adds_tenant_id_to_skills_preserving_data` | `skills` lama (tanpa `trigger_pattern`/`visibility` sama sekali) → rebuild sukses, kolom hilang jatuh ke default aman, data utuh |
| `test_rebuild_enforces_new_unique_constraint` | Setelah rebuild, dua tenant berbeda boleh punya `role+key`/`role+skill_name` sama |
| `test_rebuild_idempotent_on_second_run` | `run_migration` dua kali pada DB yang sudah di-rebuild tak error/duplikat |

---

### `tests/test_i18n.py`

Test untuk `infra/i18n.py` (`t()`/`translator()`) + `SettingsStore.get/set_ui_locale`.
Locale UI murni untuk teks statis (nav/tombol) — TIDAK menyentuh bahasa respons agent (§1.5).

| Test | Yang Diverifikasi |
|---|---|
| `test_default_locale_is_english` | `DEFAULT_LOCALE="en"`, `LOCALES` berisi en+id |
| `test_t_returns_english_by_default` / `test_t_returns_indonesian_when_requested` | `t()` mengambil locale yang diminta |
| `test_t_unknown_locale_falls_back_to_english` | Locale tak dikenal → fallback English |
| `test_t_unknown_key_returns_key_itself` | Key hilang → fail-safe kembalikan key (tak exception) |
| `test_t_formats_placeholders` / `test_t_bad_format_kwargs_falls_back_to_unformatted_text` | `str.format` placeholder + fail-safe kwargs salah |
| `test_translator_closure_binds_locale` / `test_translator_unknown_locale_normalizes_to_default` | Closure `translator()` untuk Jinja2 context |
| `test_every_string_has_both_locales` | Setiap entri `STRINGS` wajib punya en+id (cegah UI kosong saat toggle) |
| `test_ui_locale_default_english` / `test_ui_locale_roundtrip` / `test_ui_locale_invalid_falls_back_to_english` / `test_ui_locale_none_resets_to_english` | `SettingsStore` persist locale, fail-safe ke English |

---

### `tests/test_auth.py`

Test untuk `security/auth.py` (unit, tanpa HTTP) — signing/verifikasi token sesi, CSRF
token, deteksi path publik. Security-critical: signature harus tolak token dipalsukan.
Format token (TODO.md § Prioritas 5, RBAC): `{ts}.{user_id}.{hmac_hex}`,
`verify_session_token` return `(valid, user_id)` bukan bool sederhana.

| Test | Yang Diverifikasi |
|---|---|
| `test_valid_token_verifies` / `test_wrong_secret_rejected` | Token sah lolos, secret salah ditolak |
| `test_valid_token_with_user_id_carries_it` | `user_id` yang di-encode saat `create_session_token` terbawa balik di `verify_session_token` |
| `test_none_token_rejected` / `test_empty_token_rejected` / `test_malformed_token_no_dot_rejected` / `test_malformed_token_wrong_part_count_rejected` / `test_non_numeric_timestamp_rejected` | Input aneh ditolak, tak exception |
| `test_tampered_timestamp_rejected` / `test_tampered_signature_rejected` / `test_tampered_user_id_rejected` | Modifikasi token (termasuk `user_id`, mencegah privilege escalation) → signature tak cocok, ditolak |
| `test_expired_token_rejected` / `test_future_timestamp_rejected` | Token di luar `SESSION_MAX_AGE_SEC` (masa lalu/masa depan) ditolak |
| `test_login_token_matches` / `test_login_token_mismatch` | Verifikasi password login constant-time |
| `test_csrf_token_is_random_and_url_safe` | Tiap token CSRF unik |
| `test_public_paths_allowed_without_session` / `test_protected_paths_not_public` | `/health`, `/login`, `/static/*` publik; sisanya tidak |

---

### `tests/test_auth_web.py`

Test end-to-end untuk `auth_and_csrf_middleware` di `web/main.py` (bukan unit
`security/auth.py`) — perilaku HTTP nyata via `TestClient`. Dua fixture: `client_no_auth`
(auth nonaktif, default) dan `client_auth` (`OPENCLAWN_AUTH_TOKEN` diset).

| Test | Yang Diverifikasi |
|---|---|
| `test_no_auth_root_accessible_without_session` | Auth nonaktif → `/` tetap 200 tanpa sesi (tak ada regresi perilaku lama) |
| `test_no_auth_health_reports_auth_disabled` | `/health.auth_enabled == False` saat token kosong |
| `test_auth_enabled_redirects_unauthenticated_get_to_login` | GET tanpa sesi valid → 303 ke `/login` |
| `test_auth_enabled_unauthenticated_post_returns_401_json` | POST tanpa sesi valid → 401 JSON (bukan redirect, agar fetch API tahu) |
| `test_health_and_login_reachable_without_session` / `test_static_reachable_without_session` | Path publik tetap 200 tanpa sesi walau auth aktif |
| `test_login_wrong_token_rejected` | Password salah → redirect `/login?error=true`, tak set cookie sesi |
| `test_login_correct_token_sets_cookies_and_grants_access` | Password benar → cookie sesi+CSRF ter-set, halaman utama lolos |
| `test_login_rejects_open_redirect_via_next` | `?next=` ke domain eksternal dinetralkan ke `/` |
| `test_csrf_missing_token_rejected_after_login` / `test_csrf_valid_token_allows_post` | POST form tanpa token CSRF ditolak (403); dengan token cocok diterima |
| `test_csrf_exempt_paths_bypass_check` | `/answer` (endpoint fetch JS) tak butuh token CSRF |
| `test_logout_clears_session` / `test_logout_without_csrf_rejected` | Logout hapus cookie via form ber-CSRF; tanpa CSRF ditolak sama seperti form lain |
| `test_rate_limit_key_stable_across_idle_cookie_refresh` | **[Audit 2026-08-27]** Kunci `RateLimiter` (`fixture client_auth_idle`) tetap `user:{id}` yang SAMA meski cookie sesi berbeda (mensimulasikan refresh idle-timeout) — sebelumnya kunci ikut berubah tiap cookie, membuat rate limit tak efektif untuk user terautentikasi |

| `test_safe_next` (parametrize) | Audit 2026-09-25: `//evil`, `/\evil`, URL absolut, CR/LF → `/` |
| `test_rate_limit_not_bypassed_by_forged_session_cookie` / `test_rate_limiter_drops_idle_keys` | Audit 2026-09-25: kunci rate limit = IP saat auth OFF; key idle disapu |
| `test_cross_site_post_blocked_without_auth` | Reproduksi (kritis): POST lintas-situs ke `/mcp/add` tanpa auth → 403, server tak dimuat |
| `test_unsafe_methods_reject_foreign_origin` (parametrize) | `Sec-Fetch-Site` cross/same-site, `Origin` asing/`null` → 403 |
| `test_same_origin_post_still_allowed` | POST same-origin tetap lolos gerbang |
| `test_dns_rebinding_host_rejected_without_auth` | Host asing ditolak saat auth OFF; localhost lolos |
---

### `tests/test_oidc.py`

Test untuk `security/oidc.py` (unit, tanpa HTTP web) — discovery document, JWKS,
verifikasi ID token (TODO.md § Prioritas 5). Security-critical: signature/iss/aud/
exp/nonce yang tak cocok HARUS ditolak. Network (discovery/JWKS/token exchange)
di-mock via `httpx.AsyncClient` palsu — test tak pernah memanggil provider sungguhan.

| Test | Yang Diverifikasi |
|---|---|
| `test_generate_state_and_nonce_are_random_and_url_safe` | Tiap panggilan menghasilkan nilai unik & URL-safe |
| `test_build_authorize_url_includes_required_params` | URL redirect memuat `client_id`/`state`/`nonce`/`response_type=code` |
| `test_build_authorize_url_missing_endpoint_raises` | Discovery document tanpa `authorization_endpoint` → `OIDCError` |
| `test_exchange_code_returns_id_token` | Tukar code sukses → `id_token` mentah dikembalikan |
| `test_exchange_code_missing_id_token_raises` | Response `token_endpoint` tanpa `id_token` → `OIDCError` |
| `test_verify_id_token_valid_returns_claims` | Token valid (signature+klaim cocok) → `OIDCClaims` terisi benar |
| `test_verify_id_token_wrong_issuer_rejected` | Klaim `iss` tak cocok issuer terkonfigurasi → ditolak |
| `test_verify_id_token_wrong_audience_rejected` | Klaim `aud` tak menyertakan `client_id` kita → ditolak |
| `test_verify_id_token_expired_rejected` | Klaim `exp` di masa lalu → ditolak |
| `test_verify_id_token_wrong_nonce_rejected` | Klaim `nonce` tak cocok expected → ditolak (anti-replay) |
| `test_verify_id_token_tampered_signature_rejected` | Signature token diubah → verifikasi gagal |
| `test_verify_id_token_missing_subject_rejected` | Klaim `sub` kosong/tak ada → ditolak |

---

### `tests/test_oidc_web.py`

Test end-to-end untuk alur login OIDC di `web/main.py` (TODO.md § Prioritas 5) —
berbeda dari `test_auth_web.py`: OIDC dikonfigurasi SENDIRIAN (tanpa
`OPENCLAWN_AUTH_TOKEN`) untuk membuktikan mode OIDC-only benar-benar menegakkan
auth (bukan celah fail-open) via `CONFIG.session_secret`. Network di-mock.

| Test | Yang Diverifikasi |
|---|---|
| `test_no_oidc_configured_login_oidc_redirects_to_login` | OIDC tak dikonfigurasi → `/login/oidc` redirect `/login` |
| `test_no_oidc_health_reports_oidc_disabled` | `/health.oidc_enabled == False` saat OIDC kosong |
| `test_oidc_only_root_redirects_unauthenticated_to_login` | **CRITICAL:** OIDC-only (tanpa `auth_token`) tetap redirect `/` ke `/login` — bukan fail-open |
| `test_oidc_only_health_reports_auth_and_oidc_enabled` | `/health` melaporkan `auth_enabled` DAN `oidc_enabled` True saat OIDC-only |
| `test_login_page_shows_oidc_button_when_configured` | Halaman login merender tombol/link `/login/oidc` |
| `test_login_oidc_start_redirects_to_provider_with_state_and_nonce` | `/login/oidc` redirect ke provider dengan `state`/`nonce`, cookie sementara ter-set |
| `test_callback_full_flow_grants_session_and_access` | Alur penuh start→callback dengan ID token valid → sesi granted, akses ke halaman terproteksi berhasil |
| `test_callback_state_mismatch_rejected` | `state` di query tak cocok cookie → login ditolak, tak ada cookie sesi |
| `test_callback_verification_failure_rejected` | ID token dengan `nonce` salah → login ditolak |

---

### `tests/test_users.py`

Test untuk `infra/users.py` (unit, tanpa HTTP) — `UserStore` + `role_at_least`
(TODO.md § Prioritas 5, RBAC — revisi eksplisit CLAUDE.md §7).

| Test | Yang Diverifikasi |
|---|---|
| `test_role_at_least_admin_satisfies_all` | Admin memenuhi hierarki `viewer`/`member`/`admin` |
| `test_role_at_least_viewer_fails_member_and_admin` | Viewer TAK memenuhi `member`/`admin` |
| `test_role_at_least_member_satisfies_member_and_viewer_not_admin` | Member antara viewer dan admin |
| `test_role_at_least_unknown_role_fails_safe` | Role tak dikenal → `False` (paling ketat) |
| `test_first_user_bootstrapped_as_admin` | User OIDC pertama per tenant → `access_role='admin'` |
| `test_second_user_defaults_to_member` | User kedua → default `'member'` |
| `test_concurrent_first_logins_bootstrap_only_one_admin` | **[Audit 2026-09-01]** Dua login pertama BERSAMAAN (`asyncio.gather`, subject beda, tenant kosong) → HANYA satu jadi admin — sebelumnya race `SELECT COUNT` lalu `INSERT` terpisah membuat KEDUANYA jadi admin |
| `test_upsert_idempotent_does_not_reset_role` | Login berulang TAK menimpa role yang sudah diubah admin, tapi profil (email/name) di-refresh |
| `test_shared_secret_subject_constant_used_consistently` | Shared-secret login selalu `SHARED_SECRET_SUBJECT`, bootstrap admin |
| `test_set_access_role_updates_role` / `test_set_access_role_rejects_unknown_role` / `test_set_access_role_unknown_user_returns_false` | Ubah role: sukses, role tak valid ditolak, user tak ada ditolak — semua fail-safe (tak crash) |
| `test_list_users_returns_all_in_tenant` | Daftar user urut `id` |
| `test_get_by_subject_unknown_returns_none` / `test_get_by_id_unknown_returns_none` | Lookup tak ditemukan → `None`, bukan exception |
| `test_users_scoped_to_tenant` | Subject sama boleh ada di tenant berbeda, masing-masing bootstrap admin independen |

| `test_cannot_demote_last_admin` / `test_can_demote_admin_when_another_admin_exists` | Audit 2026-09-26: admin terakhir tak bisa diturunkan |
---

### `tests/test_rbac_web.py`

Test end-to-end untuk RBAC di `web/main.py` — role akses menggerbangi endpoint
config sistem (`/settings`, `/skills/import`, `/mcp/*`, `/router`,
`/autopilots/delete`, `/admin/users`). Network OIDC di-mock.

| Test | Yang Diverifikasi |
|---|---|
| `test_shared_secret_login_grants_admin_access_to_settings` | Shared-secret login → bootstrap admin → `/settings` GET 200 |
| `test_shared_secret_login_can_post_settings` | Admin bisa POST `/settings` (303, bukan 403) |
| `test_shared_secret_login_can_access_admin_users_page` | Admin bisa akses `/admin/users` |
| `test_oidc_first_user_is_admin_can_post_settings` | User OIDC pertama (admin) bisa POST `/settings` |
| `test_oidc_second_user_is_member_forbidden_from_settings` | **CRITICAL:** user OIDC kedua (member) POST `/settings` → 403 |
| `test_oidc_second_user_member_can_still_use_chat` | RBAC hanya menggerbangi admin-config — member tetap bisa `/skills` (200) |
| `test_oidc_second_user_member_forbidden_from_admin_users_page` | Member GET `/admin/users` → 403 |
| `test_admin_can_promote_member_to_admin` | `set_access_role` via DB langsung → user yang di-promote langsung dapat akses admin di request BERIKUTNYA (role dimuat ulang tiap request, bukan cache) |
| `test_no_auth_settings_accessible_without_rbac` | Auth nonaktif sepenuhnya → RBAC tak berlaku, `/settings` tetap 200 (perilaku lama) |
| `test_member_forbidden_from_audit_verify` | Member GET `/audit/verify` → 403 (§ Prioritas 9.1) |
| `test_member_forbidden_from_audit_anchor` | Member POST `/audit/anchor` → 403 (§ Prioritas 9.1 follow-up) |
| `test_member_forbidden_from_answering_other_users_question` | **[Audit 2026-08-27]** `POST /answer` dengan `session_id` milik user lain → 403, pertanyaan tetap belum terjawab — SEBELUMNYA `session_id` APA PUN bisa dijawab siapa pun (injeksi jawaban ke turn agent orang lain) |
| `test_member_can_still_answer_own_question` | Isolasi kepemilikan `/answer` tak menghalangi user menjawab pertanyaan di SESI MILIKNYA SENDIRI |
| `test_member_forbidden_from_reading_other_users_task` | **[§ Task Graph Fase 4]** `GET /tasks/{id}` milik user lain → `403` |
| `test_member_forbidden_from_reading_other_users_task_timeline` | `GET /tasks/{id}/timeline` milik user lain → `403` |
| `test_member_can_still_read_own_task` | User tetap bisa baca task MILIKNYA SENDIRI (kedua endpoint) |
| `test_admin_can_read_member_task` | Admin (oversight) tetap bisa baca task milik user lain |
| `test_converse_stream_threads_requesting_user_id_into_agent_config` | **[Audit produksi 2026-09-18]** `agent_factory` di `/converse/stream` mengisi `AgentConfig.user_id` dari user yang login — SEBELUMNYA selalu default, membuat approval percakapan multi-agent tercatat `owner_user_id=None` (terlihat semua orang) |
| `test_member_forbidden_from_interjecting_other_users_conversation` | `POST /converse/interject` ke `session_id` milik user lain → `403`, pesan TIDAK masuk antrian interjection |
| `test_member_forbidden_from_stopping_other_users_conversation` | `POST /converse/stop` ke `session_id` milik user lain → `403`, `control._stopped` tetap `False` |
| `test_member_can_still_interject_and_stop_own_conversation` | Isolasi kepemilikan tak menghalangi user mengontrol percakapan MILIKNYA SENDIRI |
| `test_member_forbidden_from_reading_other_users_approval_status` | `GET /approval/{id}` milik user lain → `403` — SEBELUMNYA tak digerbangi sama sekali walau `approval_log.owner_user_id` sudah ada |
| `test_member_can_still_read_own_approval_status` | User tetap bisa baca status approval MILIKNYA SENDIRI |
| `test_member_forbidden_from_reading_other_users_evidence` | `GET /evidence/{event_id}` milik user lain → `403` — `event_id` autoincrement BERURUTAN, sebelumnya trivial dienumerasi lintas tenant |
| `test_member_can_still_read_own_evidence` | User tetap bisa baca evidence turn MILIKNYA SENDIRI |
| `test_evidence_with_unrecorded_owner_stays_visible` | Regresi negatif: `routing_events.user_id='default'` (event lama/tak terautentikasi) TETAP terlihat semua orang — fail-safe resource tanpa owner, beda dari resource yang seharusnya punya owner |
| `test_member_forbidden_from_applying_skill_merge` | `POST /skills/apply-merge` oleh member → `403` — SEBELUMNYA tak digerbangi admin sama sekali (drift dari `/skills/set-visibility`) |
| `test_member_forbidden_from_reverting_skill_merge` | `POST /skills/revert-merge` oleh member → `403`, sama bug & fix |

> **Catatan:** tabel di atas belum mencakup semua test di file ini (mis. `test_member_forbidden_from_calibration_apply/revert`, `test_member_forbidden_from_skills_set_visibility`, `test_member_forbidden_from_autopilots_*`, dan test kepemilikan chat-session/approval) — gap dokumentasi dari sesi sebelumnya, dicatat di sini agar tak disalahartikan sebagai test yang hilang, bukan cuma belum terdaftar.

| `test_member_cannot_pick_workdir` | Audit 2026-09-25 #1: member → `/workdir/check?path=/` ditolak |
| `test_admin_workdir_limited_to_configured_roots` | Admin hanya di dalam `OPENCLAWN_WORKDIR_ROOTS` |
| `test_download_ignores_saved_workdir_outside_allowlist` | `session_workspace="/"` tak jadi root download (`/etc/hosts` → 404) |
| `test_viewer_cannot_chat_or_approve` | #11: viewer 403 di `/chat/stream`, `/approve`, `/answer`; GET tetap boleh |
| `test_chat_stream_rejects_other_users_session_id` | `session_id` milik user lain → 403 |
| `test_oidc_login_outside_allowlist_denied` | #12: akun di luar `OPENCLAWN_OIDC_ALLOWED_DOMAINS` tak bisa login |
| `test_oidc_without_allowlist_closes_new_signups` / `test_oidc_existing_user_can_still_login_without_allowlist` / `test_oidc_open_signup_opt_in_restores_old_behaviour` | Keputusan 2026-09-26: tanpa allowlist pendaftaran baru ditutup, user lama tetap masuk, opt-in open signup |
| `test_conversations_archive_scoped_to_owner` | Audit 2026-09-26: `/conversations` & `/activity` tak menampilkan transkrip user lain |
---

### `tests/test_prometheus_metrics.py`

Test untuk `core/prometheus_metrics.py` (TODO.md § Prioritas 6) — format
text-exposition Prometheus murni, tanpa library `prometheus_client`.

| Test | Yang Diverifikasi |
|---|---|
| `test_empty_db_produces_valid_output_no_crash` | DB kosong (cardinality nol) tak crash, tetap render HELP/TYPE |
| `test_routing_events_counted_by_label_and_role` | Agregasi `routing_events` benar per `complexity_label`+`role` |
| `test_routing_cost_summed_per_role` | `cost_usd` di-SUM (bukan AVG) per role |
| `test_tool_invocations_counted_by_name_and_outcome` | Agregasi `tool_invocations` per `tool_name`+`outcome` |
| `test_skills_counted_by_role_and_status` | Agregasi `skills` per `role`+`status` |
| `test_approval_log_counted_by_decision` | Agregasi `approval_log` per `decision` |
| `test_approval_log_normalizes_legacy_pending_id_suffix` | Baris historis `"pending:{approval_id}"` (pra-Priority 2) dinormalisasi ke `"pending"` — cegah cardinality tak terbatas. Ditemukan saat verifikasi live terhadap `data/openclawn.db` nyata |
| `test_users_counted_by_access_role` | Agregasi `users` per `access_role` (TODO.md § Prioritas 5, RBAC) |
| `test_autopilots_counted_by_enabled_state` | Agregasi `autopilots` per `enabled` (true/false) |
| `test_output_ends_with_newline_per_exposition_format` | Baris terakhir diakhiri newline sesuai spek text-exposition |
| `test_label_values_escaped_against_injection` | Nilai label dengan `"`/`\` di-escape, tak memecah format |
| `test_help_and_type_present_for_every_metric_family` | Setiap metric family selalu punya blok HELP+TYPE walau cardinality nol |

---

### `tests/test_rate_limit.py`

Test untuk `security/rate_limit.py` (`RateLimiter`) — sliding window in-memory.

| Test | Yang Diverifikasi |
|---|---|
| `test_allows_up_to_max_requests` / `test_blocks_after_max_requests` | Kuota per window ditegakkan |
| `test_different_keys_independent` | Key berbeda (mis. sesi berbeda) tak saling memengaruhi kuota |
| `test_window_expiry_allows_again` | Hit di luar window tak lagi dihitung |
| `test_rejected_hit_not_counted` | Request yang DITOLAK tak ikut disimpan (retry setelah window lewat tak terhambat) |
| `test_remaining_reflects_usage` / `test_remaining_never_negative` | `remaining()` akurat, tak pernah negatif |
| `test_remaining_is_read_only_does_not_create_key` | **[Audit 2026-08-27]** `remaining()` untuk key yang belum pernah `allow()` TIDAK diam-diam menambah entry ke `_hits` (bug `defaultdict` side-effect) |

---

### `tests/test_file_download.py`

Test untuk fitur download file yang ditulis agent. Dua bagian: `AgentEvent(type="file_created")`
di `core/agent_loop.py` (unit, LLM di-mock via `_fake_stream_calling_tool`), dan endpoint
`GET /workspace/download` di `web/main.py` (via `TestClient`). **Penting:** tool file
(`tools/file_ops.py`) memakai `CONFIG` singleton module-level, bukan config instance yang
dipassing ke `AgentLoop` — test WAJIB patch `tools.file_ops.CONFIG` (helper `_set_workspace`,
pola sama `tests/test_tools.py`) agar tidak menulis file sungguhan ke root proyek.

| Test | Yang Diverifikasi |
|---|---|
| `test_file_created_event_emitted_on_successful_write` | `file_write` sukses (approval granted) → event `file_created` dengan path resolved di workspace sementara |
| `test_file_created_event_not_emitted_when_approval_denied` | Approval ditolak → file tak ditulis → tak ada event (anti false-positive) |
| `test_file_created_event_not_emitted_for_readonly_tools` | Tool baca (`grep`) tak pernah memicu `file_created` |
| `test_file_created_not_emitted_on_workspace_violation` | Path di luar workspace → `file_write` gagal (`error`, bukan `ok`) → tak ada event |
| `test_download_existing_file_in_workspace` / `test_download_nested_path_in_workspace` | File (termasuk di subfolder) di dalam workspace ter-download dengan isi benar |
| `test_download_missing_file_returns_404` | File tak ada → 404 |
| `test_download_path_traversal_returns_404_not_file_content` | `../` keluar workspace → 404, isi file di luar workspace TIDAK bocor ke response |
| `test_download_directory_returns_404_not_error` | Path menunjuk direktori → 404 anggun, bukan exception |
| `test_approval_status_event_emitted_before_blocking_request` | Event `status`/`approval` muncul dengan `approval_id` valid SEBELUM `ApprovalGate.request()` selesai; ID yang sama diteruskan ke `request()` |
| `test_no_approval_event_for_readonly_tools` | Tool tanpa `requires_approval` (`grep`) tak pernah memicu event `approval` |
| `test_no_approval_event_in_autopilot_mode` | Mode autopilot (proposal, bukan Future hidup) → tak ada event `approval` |

---

### `tests/test_agent_tool_loop.py`

Test perbaikan tool loop di `core/agent_loop.py` (§ user report: agent menulis file berulang untuk task simpel). LLM di-mock via `stream_with_fallback` (pola sama `test_guardrails.py`); file-write diarahkan ke `tmp_path` lewat `workspace_override` agar aman.

| Test | Yang Diverifikasi |
|---|---|
| `test_format_result_file_write_success_is_terminal` | `_format_tool_result` untuk file_write sukses → teks "SUCCESS ... do not write it again" (sinyal terminal untuk model lokal) |
| `test_format_result_error_is_clear` | Hasil error → `ERROR: <pesan>` |
| `test_format_result_generic_ok` | Hasil ok lain → `SUCCESS: k=v...` |
| `test_format_result_non_dict_falls_back` | Hasil bukan dict → `str(result)` |
| `test_assistant_tool_call_written_back_to_messages` | Setelah tool jalan, `messages` memuat giliran `assistant` dengan `tool_calls` + hasil `role="tool"`; model dipanggil tepat 2× (tool → selesai), tidak looping |
| `test_same_path_write_twice_triggers_loop_stop` | Menulis path yang SAMA dua kali berturut-turut → `AgentEvent(status, loop_stopped)`, bukan menulis tanpa batas |

---

### `tests/test_session_history.py`

Test persistensi riwayat percakapan per-sesi (§ user report: agent seolah tak baca chat sebelumnya, bahkan di sesi yang sama). `MemoryManager.load_turns`/`append_turn` + reload di `AgentLoop._run()`.

| Test | Yang Diverifikasi |
|---|---|
| `test_append_and_load_turns_roundtrip` | Simpan lalu muat → urut lama→baru, isi utuh |
| `test_load_turns_isolated_per_session` | Giliran satu sesi tak bocor ke sesi lain (filter `session_id`) |
| `test_load_turns_caps_at_limit_keeping_newest` | `limit` mempertahankan giliran TERBARU, tetap urut lama→baru |
| `test_append_turn_skips_empty` | Konten kosong tak disimpan |
| `test_second_agentloop_sees_prior_turn` | AgentLoop BARU (request berikutnya, session sama) melihat user+assistant turn sebelumnya di `messages`; pesan baru tetap giliran user terakhir |
| `test_persist_history_false_does_not_load_or_store` | Multi-agent (`persist_history=False`) tak memuat & tak menyimpan `session_turns` |

---

### `tests/test_heartbeat.py`

Test SSE heartbeat (§ user report: "Server not responding" & diam sebelum selesai). `_with_heartbeat` menyisipkan komentar `: ping` selama jeda — koneksi TIDAK putus, tak ada yang perlu reconnect.

| Test | Yang Diverifikasi |
|---|---|
| `test_heartbeat_fires_during_quiet_gap` | Jeda > interval → ≥1 `: ping`, data frame tetap utuh & urut |
| `test_no_heartbeat_when_source_is_fast` | Sumber tanpa jeda → tak ada ping (stream normal tak terkotori) |
| `test_source_exception_propagates` | Error sumber diteruskan ke caller, tak ditelan |
| `test_empty_source_completes_cleanly` | Sumber kosong → selesai tanpa ping menggantung |

---

### `tests/test_trust_mode.py`

Test trust mode per-sesi (§ user request otonomi: kurangi approval yang tak perlu). Tool yang butuh approval tetap DIEKSEKUSI, hanya melewati klik manusia — `code_run` selalu dikecualikan (CLAUDE.md §1).

| Test | Yang Diverifikasi |
|---|---|
| `test_shell_run_no_longer_requires_approval` | `ShellRunTool.requires_approval` sekarang `False` (sandbox = pertahanan, bukan approval) |
| `test_code_run_still_requires_approval` | Kontrol negatif: `CodeRunTool.requires_approval` tetap `True` |
| `test_code_run_is_trust_mode_exempt` | `"code_run"` ada di `_TRUST_MODE_EXEMPT` |
| `test_build_sandbox_image_is_trust_mode_exempt` | **[§ Prioritas 8.3]** `build_sandbox_image` sekelas `code_run`: `requires_approval=True` & ada di `_TRUST_MODE_EXEMPT` — `docker build`-nya sendiri membuka network sementara |
| `test_sandbox_persist_enable_is_trust_mode_exempt` | **[§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3]** `sandbox_persist_enable` sekelas `build_sandbox_image`: `requires_approval=True` & ada di `_TRUST_MODE_EXEMPT` — membuat state writable yang bertahan lintas panggilan |
| `test_trust_mode_bypasses_approval_and_executes_for_real` | Trust mode aktif → `file_write` benar-benar menulis file (bukan cuma diloloskan), lewat `auto_approve`; tercatat `decision="auto:trust_mode"` |
| `test_trust_mode_never_bypasses_code_run` | `code_run` + `trust_mode=True` + `bypass_approval=True` tetap lewat `approval.request()` normal, `auto_approve` tak pernah dipanggil |
| `test_bypass_approval_false_uses_normal_request` | `bypass_approval=False` → jalur `request()` biasa, `auto_approve` tak dipanggil |
| `test_autopilot_wins_over_trust_mode` | Autopilot tetap PROPOSAL walau `trust_mode=True` — `auto_approve` tak dipanggil |
| `test_auto_approve_records_trust_decision_and_returns_true` | `ApprovalGate.auto_approve` mencatat `decision="auto:trust_mode"` & return `True` |
| `test_policy_forced_approval_not_bypassable_even_if_caller_passes_bypass_true` | Defense-in-depth (§ Policy Engine, TODO.md Prioritas 3): trust mode TIDAK bisa melewati approval yang dipaksa policy, bahkan bila caller keliru meneruskan `bypass_approval=True` |
| `test_policy_deny_blocks_before_approval_entirely` | Policy `deny_if` menolak SEBELUM approval sempat dipanggil sama sekali |

| `test_autopilot_proposal_records_owner` | Audit 2026-09-25: proposal autopilot mencatat `owner_user_id` |
---

### `tests/test_policy_engine.py`

Test untuk `security/policy_engine.py` — Policy Engine sederhana (§ TODO.md § Prioritas 3). Kondisi nested dict/TOML, bukan DSL string/`eval()`.

| Test | Yang Diverifikasi |
|---|---|
| `test_no_policy_configured_allows_by_default` | Tool tanpa section `[policy.<tool>]` → `allow` (perilaku lama tak berubah) |
| `test_deny_if_prefix_match_denies` / `_no_match_allows` | Operator `prefix` pada `deny_if` |
| `test_deny_if_gt_denies_when_exceeded` / `_allows_when_under` | Operator `gt` (numerik) |
| `test_approval_required_if_condition_met` / `_not_met` | `approval_required_if` dengan operator `not_prefix` |
| `test_deny_takes_priority_over_approval_required` | `deny_if` menang atas `approval_required_if` bila keduanya match (fail-safe, CLAUDE.md §1) |
| `test_contains_operator` | Operator `contains` |
| `test_gte_lte_operators` | Operator `gte`/`lte` |
| `test_lt_operator` | Operator `lt` |
| `test_eq_operator` | Operator `eq` |
| `test_missing_field_in_tool_input_does_not_match_condition` | Field kondisi tak ada di `tool_input` → tidak match, bukan crash |
| `test_unknown_operator_is_ignored_fail_safe` | Operator tak dikenal (typo config) → diabaikan, tidak menjatuhkan tool loop |
| `test_multiple_deny_conditions_any_match_denies` | Beberapa kondisi `deny_if` — OR semantics (satu match sudah cukup) |
| `test_always_operator_matches_without_field_in_tool_input` | Operator `always` (dipakai `infra/manifest.py`) match tanpa field di `tool_input` |
| `test_policy_decision_is_dataclass_with_reason` | `PolicyDecision` dataclass dasar |

---

### `tests/test_manifest.py`

Test untuk `infra/manifest.py` — `clawn.yaml` sebagai lapisan deklaratif di atas `soul.toml` (§ TODO.md § Prioritas 3).

| Test | Yang Diverifikasi |
|---|---|
| `test_load_manifest_parses_team_roles` | `load_manifest` parse `team.<role>.policy` dengan benar |
| `test_load_manifest_missing_file_raises_manifest_error` | File manifest tak ada → `ManifestError` |
| `test_load_manifest_invalid_yaml_raises_manifest_error` | YAML tak valid → `ManifestError`, bukan exception PyYAML mentah |
| `test_load_manifest_missing_team_key_raises_manifest_error` | Manifest tanpa key root `team` → `ManifestError` |
| `test_generate_policy_toml_block_renders_deny_if` | Render `deny_if` jadi blok `[policy.<tool>]` TOML |
| `test_generate_policy_toml_block_renders_approval_required` | Render `approval_required_if` (termasuk operator `always`) |
| `test_generate_policy_toml_block_handles_numeric_value` | Nilai numerik ditulis TANPA quote (beda dari string) |
| `test_generate_policy_toml_block_empty_policy_returns_empty_string` | Dict kosong → string kosong |
| `test_apply_manifest_appends_policy_to_soul_without_existing_policy` | `soul.toml` tanpa `[policy]` sama sekali → blok baru ditambahkan, `system_prompt` multi-baris & section lain tetap byte-identik |
| `test_apply_manifest_replaces_existing_policy_section` | `soul.toml` SUDAH punya `[policy.*]` → diganti bersih (tidak menumpuk duplikat), section lain utuh |
| `test_apply_manifest_role_not_in_manifest_leaves_soul_untouched` | Role tak disebut manifest → `soul.toml`-nya tak disentuh sama sekali (opt-in per-role) |
| `test_apply_manifest_missing_soul_file_raises_manifest_error` | Role disebut manifest tapi `soul.toml`-nya tak ada → `ManifestError`, bukan membuat file baru diam-diam |
| `test_apply_manifest_role_without_policy_key_is_noop_for_that_role` | Role ada di manifest tapi tanpa key `policy` (mis. hanya `model`) → no-op untuk role itu |

| `test_newline_in_value_produces_valid_toml` / `test_injected_tool_name_rejected_and_soul_untouched` / `test_unknown_or_traversal_role_rejected` | Audit 2026-09-26: escape nilai, tolak injeksi key TOML (soul.toml tak tersentuh), role divalidasi |
---

### `tests/test_set_workdir.py`

Test pindah direktori kerja dinamis lewat chat (§ user request: "pindah direktori secara dinamis" — sebelumnya folder kerja HANYA bisa diubah lewat field UI, tak ada cara mengubahnya dari dalam percakapan).

| Test | Yang Diverifikasi |
|---|---|
| `test_session_workspace_get_set_roundtrip` | `SessionWorkspaceStore.set`/`get` roundtrip |
| `test_session_workspace_upsert_overwrites` | `set()` kedua menimpa nilai lama (UPSERT, bukan duplikat baris) |
| `test_session_workspace_isolated_per_session` | Folder sesi A tak bocor ke sesi B |
| `test_set_workdir_success_sets_contextvar_and_db` | Sukses → `CURRENT_WORKSPACE_ROOT` berubah LANGSUNG (turn ini ikut pindah) + tersimpan ke `session_workspace` (turn berikutnya) |
| `test_set_workdir_missing_path_errors` | `path` kosong → error, bukan crash |
| `test_set_workdir_nonexistent_folder_errors` | Folder tak ada → error; DB TIDAK berubah (fail-closed) |
| `test_set_workdir_missing_session_id_errors` | `_session_id` absen (dipanggil di luar AgentLoop) → error anggun |
| `test_set_workdir_registered_and_no_approval` | Terdaftar di `TOOL_REGISTRY`, `requires_approval=False` |
| `test_workdir_change_persists_to_next_agentloop` | AgentLoop TURN 1 panggil `set_workdir` → AgentLoop BARU turn 2 (sesi sama, tanpa form workdir) otomatis pakai folder baru — `file_read` di folder itu sukses |
| `test_explicit_workspace_override_wins_over_saved_workdir` | Form UI diisi eksplisit di request ini → menang atas `session_workspace` tersimpan |

| `test_workdir_outside_allowed_roots_rejected` | Audit 2026-09-25 #1: `/`, `/etc` ditolak; folder di dalam root diterima |
| `test_workdir_empty_roots_disables_override` | Tuple root kosong → tak boleh pindah folder |
| `test_workdir_credential_folder_rejected` | `.ssh` ditolak sebagai folder kerja |
| `test_default_roots_empty_when_auth_active_without_allowlist` | Auth aktif tanpa allowlist → `()`; tanpa auth → tak mencakup `/` |
| `test_set_workdir_to_filesystem_root_rejected` | Reproduksi: `set_workdir("/")` ditolak, DB tak berubah |
| `test_saved_workdir_outside_roots_ignored_next_turn` | Baris `session_workspace` lama (`/`) diabaikan turn berikutnya |
---

### `tests/test_sandbox_image.py`

Sandbox proyek besar/kompleks (§ Prioritas 8.3 — keputusan owner: opsi (a), image kustom per-proyek dengan dependency di-*bake* saat `docker build`, network hanya terbuka di situ). Docker di-mock di seluruh file (pola sama `test_tools.py`) — TIDAK ada network/build sungguhan di suite pytest; verifikasi end-to-end sungguhan (base image nyata + `termcolor` beneran ter-install + cache hit tanpa network + `code_run` otomatis memakai image proyek) dilakukan manual di luar pytest, dicatat di TODO.md § Prioritas 8.3.

| Test | Yang Diverifikasi |
|---|---|
| `test_session_sandbox_image_get_set_roundtrip` | `SessionSandboxImageStore.set`/`get` roundtrip |
| `test_session_sandbox_image_upsert_overwrites` | `set()` kedua menimpa nilai lama (UPSERT) |
| `test_session_sandbox_image_isolated_per_session` | Image sesi A tak bocor ke sesi B |
| `test_effective_sandbox_image_falls_back_to_default` | `CURRENT_SANDBOX_IMAGE` kosong → `effective_sandbox_image` kembalikan default (`SANDBOX_IMAGE`) |
| `test_effective_sandbox_image_uses_override_when_set` | ContextVar diisi → override menang atas default |
| `test_validate_requirements_rejects_empty` | `requirements.txt` kosong/whitespace → error |
| `test_validate_requirements_accepts_plain_packages` | Baris paket biasa (`pkg==1.0`) + komentar + baris kosong → lolos |
| `test_validate_requirements_rejects_pip_option_lines` | Baris diawali `-` (`-e`, `--index-url`, `-i`, `-r`, `--extra-index-url`) → ditolak, mencegah pengalihan sumber paket |
| `test_validate_requirements_rejects_too_many_lines` | >200 baris → error |
| `test_validate_requirements_rejects_too_large` | >20.000 byte → error |
| `test_build_project_image_cache_hit_skips_build_no_network` | Image hash sama sudah ada (`docker image inspect` sukses) → TIDAK ada panggilan `docker build` kedua |
| `test_build_project_image_cache_miss_builds_without_network_none` | Cache miss → `docker build` dipanggil, argv TIDAK mengandung `--network none` (satu-satunya invocation Docker yang network-nya sengaja terbuka) |
| `test_build_project_image_same_content_yields_same_tag` | Konten identik → tag sama (deterministik, cache-able); konten beda → tag beda |
| `test_build_project_image_build_failure_returns_error_dict` | `docker build` gagal (returncode≠0) → dict `{"ok": False, "log_tail": ...}`, bukan exception |
| `test_build_project_image_timeout_kills_process` | Timeout → `proc.kill()` dipanggil (build tak dibiarkan menggantung di background) |
| `test_build_project_image_fails_safe_when_docker_absent` | Docker tak terpasang → `SandboxUnavailable`, bukan fallback build di host |
| `test_build_sandbox_image_tool_missing_file_errors` | `requirements.txt` tak ada di workspace → error, `docker` tak dipanggil |
| `test_build_sandbox_image_tool_rejects_invalid_requirements_without_calling_docker` | Validasi gagal → `sandbox.build_project_image` TIDAK dipanggil sama sekali |
| `test_build_sandbox_image_tool_success_persists_image_for_session` | Sukses → `session_sandbox_image` tertulis untuk `_session_id` yang diberikan |
| `test_build_sandbox_image_tool_docker_unavailable_returns_error_not_raise` | `SandboxUnavailable` dari sandbox → dikembalikan sebagai dict error, tak menjalar ke caller |
| `test_build_sandbox_image_tool_missing_session_id_still_builds_but_does_not_persist` | `_session_id` absen (panggilan di luar `AgentLoop`) → build tetap jalan, TIDAK menulis ke DB |
| `test_sandbox_image_persists_to_next_agentloop` | AgentLoop BARU turn 2 (sesi sama, image dibangun turn 1) → `CURRENT_SANDBOX_IMAGE` otomatis terisi tanpa tool lain dipanggil lagi |
| `test_no_sandbox_image_leaves_contextvar_unset` | Sesi yang tak pernah `build_sandbox_image` → ContextVar tetap `None` sepanjang turn |
| `test_build_sandbox_image_registered_and_requires_approval` | Terdaftar di `TOOL_REGISTRY`, `requires_approval=True`, ada di `_TRUST_MODE_EXEMPT` |

| `test_requirements_rejects_non_index_sources` (parametrize) | Audit 2026-09-25: URL/VCS/path/`file://`/opsi per-baris ditolak |
| `test_requirements_allows_plain_index_packages` / `test_requirements_allows_hash_pinned_lines` | Paket index biasa, marker, extras, `--hash` tetap diterima |
---

### `tests/test_sandbox_lifecycle.py`

Test `SessionSandboxContainerStore` + `effective_persistent_container` (`infra/sandbox_lifecycle.py`, § IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3) — CRUD murni DB, TANPA Docker sama sekali.

| Test | Yang Diverifikasi |
|---|---|
| `test_create_and_get` | `create()`/`get()` roundtrip, `state` default `"running"` |
| `test_set_state` | `set_state()` mengubah kolom `state` |
| `test_touch_updates_last_used_at` | `touch()` memperbarui `last_used_at` tanpa error |
| `test_delete` | `delete()` menghapus baris permanen |
| `test_list_all` | `list_all()` mengembalikan SEMUA baris (dipakai `SandboxReaper`) |
| `test_count_active` | `count_active()` bertambah/berkurang sesuai `create`/`delete` |
| `test_effective_persistent_container_default_none` | ContextVar default `None` → mode ephemeral |
| `test_effective_persistent_container_reads_contextvar` | ContextVar terset → nilainya terbaca balik |

---

### `tests/test_sandbox_persist_tool.py`

Test `SandboxPersistEnableTool` (§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3, owner disetujui EKSPLISIT via `AskUserQuestion`). Docker di-mock seluruhnya (pola sama `test_sandbox_image.py`) — tak ada container sungguhan dibuat di suite pytest.

| Test | Yang Diverifikasi |
|---|---|
| `test_requires_approval` | `requires_approval=True` |
| `test_missing_session_id_errors` | `_session_id` absen → error, bukan crash |
| `test_missing_db_errors` | `db=None` → error, bukan crash |
| `test_success_persists_row` | Sukses → baris `session_sandbox_container` tertulis |
| `test_idempotent_second_call_is_noop` | Panggilan kedua untuk sesi yang sama → `already_enabled=True`, `create_persistent` TIDAK dipanggil lagi (tak ada container kedua) |
| `test_cap_enforcement_returns_clean_error` | `count_active() >= sandbox_persist_max_containers` → error terkontrol, `create_persistent` tak dipanggil (permukaan DoS baru) |
| `test_docker_unavailable_returns_error_not_raise` | `SandboxUnavailable` → dikembalikan sebagai dict error |
| `test_create_failure_returns_error_dict` | `create_persistent` gagal → error, baris DB TIDAK tertulis |
| `test_roles_with_code_run_allow_sandbox_persist_enable` (parametrized dev/qa/data) | Ketiga role dengan `code_run` punya `sandbox_persist_enable` di `[tools].allowed` |
| `test_roles_without_code_run_do_not_allow_sandbox_persist_enable` (parametrized pm/security) | Role tanpa `code_run` juga TIDAK punya `sandbox_persist_enable` |

---

### `tests/test_sandbox_reaper.py`

Test `SandboxReaper` (§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3) — `run_due_once()` dipanggil langsung dengan baris `last_used_at` terkontrol (pola sama `test_autopilot.py`), tanpa menunggu tick nyata. Docker di-mock via `sandbox=` yang di-inject.

| Test | Yang Diverifikasi |
|---|---|
| `test_idle_row_gets_paused` | Idle > `sandbox_persist_idle_ttl_sec` & `state="running"` → `pause_persistent` dipanggil, `state` jadi `"paused"` |
| `test_long_idle_row_gets_destroyed_and_row_removed` | Idle > `sandbox_persist_destroy_ttl_sec` → `destroy_persistent` dipanggil, baris DB DIHAPUS |
| `test_freshly_used_row_untouched` | Baris baru dipakai → tak dipause/didestroy sama sekali |
| `test_already_paused_row_not_paused_again_but_still_destroyed_when_old` | Baris `paused` tak di-`pause_persistent` ulang, TAPI tetap di-destroy begitu lewat destroy TTL (dicek terlepas dari state) |
| `test_pause_failure_is_logged_and_row_not_updated` | `pause_persistent` gagal → `state` tak berubah, tak masuk daftar `paused` |
| `test_run_due_once_callable_directly_without_real_ticks` | `run_due_once()` bisa dipanggil berulang tanpa `start()`/tick nyata — testable sama seperti `AutopilotScheduler` |

---

### `tests/test_chat_sessions.py`

Test sidebar riwayat chat (§ user report: chat selalu ke-reset, tak ada cara buka chat baru/lanjutkan/hapus riwayat). `_post_turn` diuji LANGSUNG (`await agent._post_turn(...)`), bukan lewat `agent.run()` penuh — ia dijadwalkan sebagai background task terpisah (`asyncio.create_task`), pola sama `test_memory_wiring.py`.

| Test | Yang Diverifikasi |
|---|---|
| `test_truncate_short_message_unchanged` | Pesan pendek (≤ head+tail kata) dikirim utuh ke LLM judul |
| `test_truncate_long_message_keeps_head_and_tail` | Pesan panjang dipotong jadi `head ... tail`, jauh lebih pendek dari asli |
| `test_truncate_exact_boundary_unchanged` | Persis di batas head+tail kata → tidak dipotong |
| `test_ensure_created_idempotent` | Panggilan kedua tak duplikat baris |
| `test_ensure_created_does_not_overwrite_existing_title` | `INSERT OR IGNORE` tak menimpa title yang sudah ada |
| `test_set_title_strips_quotes_and_truncates` | Tanda kutip pembungkus dibuang; judul dipotong ke `MAX_TITLE_CHARS` |
| `test_has_title_false_until_set` | Gate generate-judul akurat sebelum/sesudah `set_title` |
| `test_touch_updates_timestamp` | `touch()` memperbarui `updated_at` (urutan sidebar terbaru dulu) |
| `test_list_active_excludes_deleted` | Sesi yang di-soft-delete tak muncul di `list_active` |
| `test_soft_delete_hard_deletes_turns_and_workspace` | `soft_delete` menghapus FISIK `session_turns`+`session_workspace`, metadata `chat_sessions` tetap ada (`deleted_at` terisi) |
| `test_list_active_respects_limit` | Parameter `limit` dihormati |
| `test_title_generated_on_first_turn` | Turn pertama → judul di-generate dari LLM lokal & tersimpan |
| `test_title_not_regenerated_on_second_turn` | Turn kedua (sudah punya judul) → LLM judul TAK dipanggil lagi (hemat token) |
| `test_title_generation_failure_does_not_crash_turn` | LLM judul gagal (exception) → `_post_turn` tetap selesai normal (fail-safe §1.3) |
| `test_multi_agent_does_not_generate_title` | `persist_history=False` → `chat_sessions` tak tersentuh sama sekali |
| `test_list_chat_sessions_empty_initially` | `GET /chat-sessions` kosong sebelum ada sesi |
| `test_list_chat_sessions_fallback_title_new_chat` | Sesi tanpa judul → response fallback `"New chat"` (bukan `null` mentah) |
| `test_get_chat_session_turns_empty_for_unknown_session` | Sesi tak dikenal → `turns: []`, bukan 404 |
| `test_get_chat_session_turns_returns_transcript` | Transkrip lengkap urut lama→baru |
| `test_delete_chat_session_removes_from_list_and_turns` | `DELETE` menghilangkan sesi dari daftar DAN transkripnya |
| `test_list_active_scoped_to_tenant` | Multi-Tenant (§ Prioritas 5): sesi tenant lain tak pernah muncul di `list_active` tenant ini |
| `test_default_tenant_id_backward_compatible` | Tanpa `tenant_id` eksplisit → `'default'`, konsisten dengan skema DEFAULT |
| `test_soft_delete_cannot_cross_tenant` | Tenant A tak bisa `soft_delete` sesi milik tenant B walau tahu `session_id`-nya |

---

### `tests/test_evidence.py`

Test untuk `GET /evidence/{event_id}` (§ Evidence-Based Response, TODO.md § Prioritas 2).

| Test | Yang Diverifikasi |
|---|---|
| `test_evidence_404_for_unknown_event` | `event_id` tak dikenal → `404` |
| `test_evidence_returns_null_when_not_yet_finalized` | Event ada (`log_decision` sudah jalan) tapi `finalize` belum → `200` dengan `evidence: null`, bukan 404 |
| `test_evidence_returns_stored_payload_after_finalize` | Setelah `finalize(evidence=...)` → response mengembalikan payload persis yang tersimpan |

---

### `tests/test_task_graph_web.py`

Test untuk `GET /tasks/{task_id}` dan `GET /tasks/{task_id}/timeline` (§ Task
Graph, TODO.md § Prioritas 12 Fase 4). Kepemilikan lintas-user diuji terpisah
di `tests/test_rbac_web.py` — file ini fokus ke bentuk response & join timeline.

| Test | Yang Diverifikasi |
|---|---|
| `test_get_task_unknown_returns_404` / `test_get_task_timeline_unknown_returns_404` | `task_id` tak dikenal → `404` di kedua endpoint |
| `test_get_task_returns_graph_and_nodes` | Response memuat baris `task_graphs` + seluruh `task_nodes`-nya (`depends_on` ter-decode dari JSON) |
| `test_get_task_timeline_merges_three_sources_sorted` | `routing_events`+`tool_invocations`+`approval_log` digabung & diurut WAKTU (bukan urut tabel) |
| `test_get_task_timeline_empty_for_task_with_no_events` | Task ada tapi belum ada event → `timeline: []`, BUKAN 404 (task-nya sendiri ada) |

---

### `tests/test_approval_endpoint.py`

Test untuk `GET /approval/{approval_id}` (§ Human Approval Pipeline, TODO.md § Prioritas 2).

| Test | Yang Diverifikasi |
|---|---|
| `test_approval_404_for_unknown_id` | `approval_id` tak pernah tercatat → `404` |
| `test_approval_returns_pending_status_before_resolve` | Setelah `resolve()` → `decision` terbaca "approved" via endpoint, `tool_input` ter-decode dari JSON |
| `test_approval_status_traceable_through_full_lifecycle` | Regresi inti: `approval_id` tetap query-able setelah `decision` berubah pending→rejected (sebelumnya hilang, hanya tersirat di substring `decision` yang ditimpa) |

---

### `tests/test_durable_approval.py`

Test untuk `ApprovalGate.pending_list_with_orphans`/`finalize_orphan` dan `core/late_execute.py::execute_orphan_approval` (§ Durable execution, TODO.md § Prioritas 8.1). "Restart" disimulasikan dengan membuat `ApprovalGate` BARU (`_pending` kosong) di atas DB yang sudah punya baris `pending` — persis kondisi proses baru membaca `approval_log` peninggalan proses lama.

| Test | Yang Diverifikasi |
|---|---|
| `test_orphan_visible_in_pending_list_with_orphans` | Baris pending tanpa Future in-memory tak muncul di `pending_list()` lama, TAPI muncul (`orphan: True`) di `pending_list_with_orphans()` |
| `test_live_pending_not_duplicated_as_orphan` | Approval yang MASIH punya Future hidup tidak dobel muncul sebagai orphan |
| `test_orphan_respects_owner_filter` | `owner_user_id` tetap menggerbangi baris orphan, sama seperti baris live |
| `test_finalize_orphan_rejects_when_future_still_live` | `finalize_orphan` menolak (`False`) approval yang masih live — caller harus pakai `resolve()` biasa |
| `test_finalize_orphan_false_when_already_decided` | Panggilan kedua ke `finalize_orphan` untuk approval yang sama → `False`, TIDAK menulis entry `audit_chain` kedua (`_record_decision` cek `cursor.rowcount`) |
| `test_execute_orphan_approval_happy_path_runs_tool` | Tool (`file_write`) BENAR-BENAR dieksekusi mandiri, file tertulis ke folder kerja sesi (dipulihkan dari `session_workspace`), `decision` jadi `"approved:late"` |
| `test_execute_orphan_approval_unknown_session_fails_closed` | `chat_sessions` tak punya baris untuk `session_id` approval itu → ditolak fail-closed (`rejected`), tool TIDAK dijalankan |
| `test_execute_orphan_approval_tool_not_allowed_for_role_fails_closed` | Role (`pm`) yang soul.toml-nya tak mengizinkan tool (`code_run`) → ditolak, walau approval sebelumnya sempat lolos `requires_approval` |
| `test_execute_orphan_approval_reevaluates_policy_deny` | `PolicyEngine` dievaluasi ULANG (bukan dipercaya dari keputusan lama) — deny → tool TIDAK dijalankan (file tak tertulis) |
| `test_execute_orphan_approval_does_not_double_execute_live_future` | Approval yang masih live (Future hidup) ditolak jalur ini — mencegah double-execute lewat dua jalur berbeda |

| `test_concurrent_orphan_approve_executes_tool_once` | Audit 2026-09-25: dua approve bersamaan → tool dieksekusi SEKALI |
| `test_orphan_saved_workdir_outside_roots_not_used` | Folder sesi di luar allowlist tak dipakai late-execute |
---

### `tests/test_durable_approval_web.py`

Pelengkap endpoint-level `tests/test_durable_approval.py` — `GET /approvals` & `POST /approve` lewat `TestClient` sungguhan, baris orphan disuntik langsung ke DB (bukan lewat `web_main.approval_gate`, yang tak pernah diisi manual — persis simulasi restart).

| Test | Yang Diverifikasi |
|---|---|
| `test_get_approvals_shows_orphan_after_simulated_restart` | `GET /approvals` menampilkan baris orphan (`orphan: true`) walau `approval_gate` in-memory kosong |
| `test_approve_orphan_actually_executes_tool` | `POST /approve` (`decision=approve`) pada approval orphan benar-benar menjalankan tool & mengembalikan `result` di response; `GET /approval/{id}` lalu menunjukkan `"approved:late"` |
| `test_reject_orphan_marks_rejected_without_executing` | `POST /approve` (`decision=reject`) pada approval orphan → `rejected`, tool TIDAK dijalankan |
| `test_approve_unknown_approval_id_returns_error` | `approval_id` yang tak ada sama sekali → `ok: false`, bukan crash |

---

### `tests/test_role_metrics.py`

Test untuk `GET /metrics/roles` dan `POST /feedback/{event_id}` (§ Runtime Evaluation Engine, TODO.md § Prioritas 2).

| Test | Yang Diverifikasi |
|---|---|
| `test_metrics_roles_empty_initially` | Tanpa data → `{"roles": []}` |
| `test_metrics_roles_reflects_logged_events` | Event yang di-log untuk role berbeda muncul terpisah per role |
| `test_feedback_404_for_unknown_event` | `event_id` tak dikenal → `404` |
| `test_feedback_400_for_out_of_range_rating` | Rating di luar 1-5 → `400`, `ok: false` |
| `test_feedback_400_for_non_numeric_rating` | Rating bukan angka → `400` |
| `test_feedback_accepted_and_reflected_in_role_report` | Feedback sukses → `avg_human_feedback` role itu langsung terhitung di `/metrics/roles` |

---

## Pola Test Async

```python
import pytest
from unittest.mock import AsyncMock, patch
from infra.config import AppConfig
from infra.database import DatabaseManager

@pytest.fixture
async def db():
    cfg = AppConfig(db_path=":memory:")
    manager = DatabaseManager(cfg)
    conn = await manager.conn()
    with open("migrations/001_initial.sql") as f:
        await conn.executescript(f.read())
        await conn.commit()
    yield manager
    await manager.close()

@pytest.mark.asyncio
async def test_sesuatu(db):
    # Arrange
    ...
    # Act
    result = await some_func(db)
    # Assert
    assert result == expected
```

## Mock LLM

```python
from unittest.mock import AsyncMock, patch

async def _mock_stream(*args, **kwargs):
    yield LLMChunk(type="text", text='{"confidence":5,"critical_gaps":false,"reasoning":"ok"}')

with patch.object(llm_client, "stream_with_fallback", side_effect=_mock_stream):
    result = await crystallizer.crystallize(...)
```

## Regression & Hardening Suites (Loops 1–9)

| File Test | Fokus |
|---|---|
| `tests/test_loop1_seams_tenant_vault_pg.py` | Propagasi `CURRENT_TENANT_ID` lintas SSE/`AgentLoop`/subagent, filter tenant SQL, `Vault(db=db)`, `RETURNING id` PostgreSQL, profil sandbox dinamis. |
| `tests/test_loop2_nhi_revocation_auth_ux.py` | Auth cookie multi-tenant (`get_by_id_any_tenant`), pencabutan NHI persisten (`revoked_agent_tokens`), CSRF/redirect `/approve`, label `kill_switch`/`aborted`. |
| `tests/test_loop3_task_dag_resume.py` | `TaskGraphExecutor.resume()`, isolasi checkpoint per owner/tenant, `ORDER BY id DESC` kompatibel PostgreSQL, `POST /tasks/{task_id}/resume`. |
| `tests/test_loop4_unified_evals.py` | Unifikasi rubric YAML (`setup_files`, `contains`/`not_contains`/`min_length`), `openclawn eval --live`, `GET /evals/runs/{run_id}`. |
| `tests/test_loop5_triggers_and_settings_ux.py` | Dry-run tester webhook `POST /triggers/{id}/test` (tanpa bocor secret / tanpa menulis event), toggle hybrid retrieval runtime & reindex L2, badge sandbox. |
| `tests/test_loop6_security_concurrency.py` | Anti-IDOR & 409 duplikat A2A, kontrol runtime tenant-scoped, validasi skema MCP, `get_shared_http_client()` embedding, bounded deque `RateLimiter`. |
| `tests/test_loop7_perf_indexes_and_parallel.py` | Composite SQL indexes (`EXPLAIN QUERY PLAN`), cache kill-switch `_kv_cache`, query paralel `asyncio.gather()`, fix `hard_stopped` AgBOM. |
| `tests/test_loop8_modularization.py` | Ekstraksi `core/post_turn.py`, `core/session_env.py`, `web/routers/settings.py`, dan `web/static/chat-history.js` dengan kompatibilitas route/API penuh. |
| `tests/test_loop9_docs_env_cli_hygiene.py` | Paritas `.env.example` vs `infra/config.py`, integritas link Markdown `README.md`/`docs/*.md`, packaging `[build-system]` + `core.cli.build_parser()`, kebersihan aset demo biner. |
| `tests/test_loop10_release_readiness.py` | Single-source `APP_VERSION` (`1.0.0`) di FastAPI/`/health`/A2A/AgBOM, paritas penuh i18n EN/ID & template, invarian keamanan (`code_run` gated, `security` read-only) dan kebersihan `roles/`. |
