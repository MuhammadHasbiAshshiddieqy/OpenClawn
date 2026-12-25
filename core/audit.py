import asyncio
import json
import re
from datetime import UTC, datetime, timedelta

from infra.database import DatabaseManager
from infra.tenant import current_tenant_id
from core.audit_chain import (
    ENTRY_HUMAN_FEEDBACK,
    ENTRY_ROUTING_CORRECTED,
    ENTRY_ROUTING_DECISION,
    ENTRY_ROUTING_FINALIZED,
    AuditChain,
)
from core.cost_pricing import PRICING_VERIFIED_ON, estimate_cost_usd
from core.router import Complexity, RouteDecision, SmartRouter

CORRECTION_SIGNALS = [
    # Indonesia
    "salah",
    "bukan itu",
    "coba lagi",
    "maksudku",
    "kurang tepat",
    "tidak benar",
    "ulangi",
    "keliru",
    "bukan begitu",
    # English (core harus locale-neutral, §1.5)
    "that's wrong",
    "thats wrong",
    "not what i",
    "try again",
    "incorrect",
    "i meant",
    "redo",
    "not right",
]

# Audit 2026-09-25: sinyal LEMAH — kata yang juga lazim di permintaan biasa
# ("harusnya file ini berisi...", "the title should be...", "no, thanks").
# Sebelumnya dicocokkan di MANA SAJA dalam pesan, memicu koreksi palsu → reset
# draft/refine skill (Inovasi 3) & data kalibrasi router (Inovasi 1) tercemar.
# Kini hanya dihitung bila MEMBUKA pesan.
CORRECTION_SIGNALS_LEADING = ["harusnya", "should be", "no,", "no.", "nope"]
# Frasa umum yang mengandung sinyal kuat tapi BUKAN koreksi ("salah satu" = "one of").
_CORRECTION_FALSE_FRIENDS = re.compile(r"\bsalah\s+satu(nya)?\b")
_SIGNAL_PATTERNS = [re.compile(rf"(?<!\w){re.escape(sig)}(?!\w)") for sig in CORRECTION_SIGNALS]


def is_correction(user_message: str) -> bool:
    """True bila pesan ini tampak mengoreksi jawaban sebelumnya (heuristik)."""
    msg = user_message.lower().strip()
    if any(msg.startswith(sig) for sig in CORRECTION_SIGNALS_LEADING):
        return True
    msg = _CORRECTION_FALSE_FRIENDS.sub(" ", msg)
    # Batas kata: "salah" tak boleh cocok di dalam kata lain, "redo" tak cocok "redone".
    return any(p.search(msg) for p in _SIGNAL_PATTERNS)


class RoutingAuditor:
    """
    Inovasi 1: catat setiap keputusan routing + apakah terbukti tepat.
    log_decision dipanggil SEBELUM LLM call, finalize SESUDAH.
    """

    def __init__(self, db: DatabaseManager):
        self.db = db
        # Tamper-evident audit trail (§ Prioritas 9.1). Fail-soft di dalam
        # AuditChain.append — kegagalan rantai tak pernah menjatuhkan turn.
        self.chain = AuditChain(db)

    async def log_decision(
        self,
        session_id: str,
        role: str,
        query: str,
        route: RouteDecision,
        user_id: str = "default",
        agent_identity: str | None = None,
        task_id: str | None = None,
        node_id: str | None = None,
        tenant_id: str | None = None,
    ) -> int:
        """`user_id` (§ Audit log format actor_is_agent, TODO.md Prioritas 2):
        AgentConfig.user_id — default 'default' selaras single-user design saat
        ini (CLAUDE.md §7). `actor_is_agent` tidak diparameterkan — SELALU 1 di
        tabel ini (setiap baris routing_events adalah tindakan agent), memakai
        DEFAULT kolom (lihat migrations/001_initial.sql) alih-alih dikirim tiap
        panggilan.

        `agent_identity` (§ Prioritas 9.2, Non-Human Identity): `"{role}@{hash12}"`
        dari `core/agent_identity.py` — identitas agent yang menyertakan versi
        KONFIGURASI (`soul.toml` efektif), bukan cuma nama role. `None` (default)
        untuk caller yang belum menghitungnya (backward-compat).

        `task_id`/`node_id` (§ Task Graph, `core/task_executor.py`): diisi HANYA
        bila turn ini adalah eksekusi satu subtask DAG (`AgentConfig.task_id`/
        `.node_id`) — `None` untuk turn chat biasa, tak ada perubahan perilaku.
        `finalize()` TIDAK butuh parameter yang sama karena UPDATE-nya dikunci
        `event_id`, baris yang sama sudah membawa kolom ini dari INSERT ini."""
        d = route.dimensions
        tid = current_tenant_id(tenant_id)
        cursor = await self.db.execute(
            """
            INSERT INTO routing_events (
                session_id, role, user_id, tenant_id, agent_identity, query_text,
                dim_query_tokens, dim_has_tech_kw, dim_needs_multistep,
                dim_history_len, dim_role, dim_has_urgency,
                dim_needs_stream, dim_is_continuation, dim_soul_upgrade_hit,
                dim_has_code_signal, dim_query_script, dim_language_bumped,
                complexity_score, complexity_label,
                model_chosen, provider, routing_reason, task_id, node_id
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                session_id,
                role,
                user_id,
                tid,
                agent_identity,
                query,
                d["query_tokens"],
                d["has_tech_kw"],
                d["needs_multistep"],
                d["history_len"],
                d["role"],
                d["has_urgency"],
                d["needs_stream"],
                d["is_continuation"],
                d["soul_upgrade_hit"],
                # Audit produksi 2026-07-27: 3 dimensi multilingual routing di
                # router.py sebelumnya di-drop diam-diam di sini (lihat _ADDED_COLUMNS).
                d.get("has_code_signal"),
                d.get("query_script"),
                d.get("language_bumped"),
                route.complexity_score,
                route.complexity.value,
                route.model,
                route.provider,
                route.reason,
                task_id,
                node_id,
            ),
        )
        event_id = cursor.lastrowid
        # Rantai audit: catat KEPUTUSAN sebelum LLM dipanggil. Payload sengaja
        # ringkas (bukan salinan penuh baris) — ref_id menunjuk ke data lengkap;
        # yang dirantai adalah fakta-fakta yang membuktikan APA yang diputuskan.
        # query_text dipotong: rantai adalah bukti keputusan, bukan arsip kedua
        # dari isi percakapan (yang sudah ada di routing_events/session_turns).
        await self.chain.append(
            ENTRY_ROUTING_DECISION,
            {
                "session_id": session_id,
                "role": role,
                "user_id": user_id,
                "agent_identity": agent_identity,
                "task_id": task_id,
                "node_id": node_id,
                "model": route.model,
                "provider": route.provider,
                "complexity": route.complexity.value,
                "complexity_score": route.complexity_score,
                "query_preview": query[:200],
            },
            ref_table="routing_events",
            ref_id=event_id,
        )
        return event_id

    async def finalize(self, event_id: int, turn, evidence: dict | None = None) -> None:
        """Update tokens, cost, latency, fallback_used, dan evidence setelah turn selesai.

        `evidence` (opsional, § Evidence-Based Response TODO.md Prioritas 2): snapshot
        policy/skill/guardrail yang berlaku saat turn ini — disimpan sebagai JSON agar
        query-able via GET /evidence/{event_id}, bukan cuma tersirat lintas kolom lain.
        """
        await self.db.execute(
            """
            UPDATE routing_events
            SET tokens_in=?, tokens_out=?, cost_usd=?, latency_ms=?, fallback_used=?,
                evidence_json=?
            WHERE id=?
            """,
            (
                turn.tokens_in,
                turn.tokens_out,
                turn.cost_usd,
                turn.latency_ms,
                int(getattr(turn, "fallback_used", False)),
                json.dumps(evidence) if evidence is not None else None,
                event_id,
            ),
        )
        # Rantai audit: catat HASIL turn sebagai entry BARU (bukan mengubah entry
        # keputusan) — urutan "diputuskan → diselesaikan" jadi terlihat sebagai
        # sejarah yang bisa diaudit, bukan satu baris yang ditimpa.
        await self.chain.append(
            ENTRY_ROUTING_FINALIZED,
            {
                "tokens_in": turn.tokens_in,
                "tokens_out": turn.tokens_out,
                "cost_usd": turn.cost_usd,
                "latency_ms": turn.latency_ms,
                "fallback_used": int(getattr(turn, "fallback_used", False)),
                "has_evidence": evidence is not None,
            },
            ref_table="routing_events",
            ref_id=event_id,
        )

    async def check_correction(
        self, user_message: str, session_id: str, tenant_id: str | None = None
    ) -> bool:
        """
        Dipanggil di AWAL turn berikutnya. Deteksi apakah turn sebelumnya dikoreksi user.

        Return True bila pesan ini mengoreksi turn sebelumnya (dipakai SkillFeedback
        untuk memutuskan outcome skill turn lalu: refine/reset vs revive/promote).
        Kontrak return value TAK BERUBAH dari sebelumnya (murni berdasar sinyal
        di teks pesan) — SELECT id eksplisit di bawah ini cuma dibutuhkan untuk
        `ref_id` rantai audit, bukan mengubah kapan fungsi ini return True/False.
        """
        if not is_correction(user_message):
            return False
        tid = current_tenant_id(tenant_id)
        row = await self.db.fetchone(
            "SELECT id FROM routing_events WHERE session_id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) ORDER BY id DESC LIMIT 1",
            (session_id, tid, tid),
        )
        if row is not None:
            event_id = row["id"]
            await self.db.execute(
                "UPDATE routing_events SET had_correction=1, correction_detail=? WHERE id=?",
                (user_message[:200], event_id),
            )
            # § Prioritas 9.1 follow-up (a): dirantai karena ini BUKTI bahwa
            # tindakan agent di event_id ternyata bermasalah menurut user —
            # bukan cuma sinyal kalibrasi (lihat core/audit_chain.py).
            await self.chain.append(
                ENTRY_ROUTING_CORRECTED,
                {"session_id": session_id, "correction_detail": user_message[:200]},
                ref_table="routing_events",
                ref_id=event_id,
            )
        return True

    async def _estimate_costs_by_key(
        self, key_col: str, tenant_id: str | None = None
    ) -> dict[str, tuple[float, float]]:
        """Hitung `(total_est_usd, avg_est_usd)` per nilai `key_col` dari tarif publik."""
        tid = current_tenant_id(tenant_id)
        rows = await self.db.fetchall(
            f"SELECT {key_col} AS grp, model_chosen, tokens_in, tokens_out "
            "FROM routing_events WHERE tokens_in IS NOT NULL AND tokens_out IS NOT NULL "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (tid, tid),
        )
        totals: dict[str, float] = {}
        counts: dict[str, int] = {}
        for r in rows:
            est = estimate_cost_usd(r["model_chosen"], r["tokens_in"] or 0, r["tokens_out"] or 0)
            if est is None:
                continue
            grp = r["grp"]
            totals[grp] = totals.get(grp, 0.0) + est
            counts[grp] = counts.get(grp, 0) + 1
        out: dict[str, tuple[float, float]] = {}
        for grp, tot in totals.items():
            cnt = counts[grp]
            out[grp] = (round(tot, 6), round(tot / cnt, 6) if cnt else 0.0)
        return out

    async def calibration_report(self, tenant_id: str | None = None) -> list[dict]:
        """Complexity label mana yang sering memicu koreksi → router under-provisioned."""
        tid = current_tenant_id(tenant_id)
        rows = await self.db.fetchall(
            """
            SELECT complexity_label,
                   COUNT(*) as total,
                   SUM(had_correction) as corrections,
                   ROUND(100.0 * SUM(had_correction) / COUNT(*), 1) as correction_rate,
                   AVG(cost_usd) as avg_cost
            FROM routing_events
            WHERE tenant_id=? OR (?='default' AND tenant_id IS NULL)
            GROUP BY complexity_label
            ORDER BY correction_rate DESC
            """,
            (tid, tid),
        )
        estimates = await self._estimate_costs_by_key("complexity_label", tenant_id=tid)
        for r in rows:
            r["avg_cost"] = round(float(r["avg_cost"]), 5) if r["avg_cost"] is not None else 0.0
            tot, avg = estimates.get(r["complexity_label"], (0.0, 0.0))
            r["estimated_cost_usd"] = tot
            r["estimated_avg_cost"] = avg
        return rows

    async def role_report(self, tenant_id: str | None = None) -> list[dict]:
        """Runtime Evaluation Engine (TODO.md § Prioritas 2): KPI per-role/agent —
        buyer enterprise cari dashboard "agent mana yang paling akurat/mahal/lambat",
        bukan cuma agregat per complexity_label (`calibration_report`). Dipakai `/metrics`.

        `avg_human_feedback` dihitung hanya dari event yang PUNYA rating (AVG SQL
        otomatis mengabaikan NULL) — NULL di sini berarti "belum ada yang menilai",
        beda dari 0 yang berarti "dinilai buruk".
        """
        tid = current_tenant_id(tenant_id)
        rows = await self.db.fetchall(
            """
            SELECT role,
                   COUNT(*) as total,
                   SUM(had_correction) as corrections,
                   ROUND(100.0 * SUM(had_correction) / COUNT(*), 1) as correction_rate,
                   AVG(cost_usd) as avg_cost,
                   AVG(latency_ms) as avg_latency_ms,
                   AVG(human_feedback) as avg_human_feedback
            FROM routing_events
            WHERE tenant_id=? OR (?='default' AND tenant_id IS NULL)
            GROUP BY role
            ORDER BY correction_rate DESC
            """,
            (tid, tid),
        )
        estimates = await self._estimate_costs_by_key("role", tenant_id=tid)
        for r in rows:
            r["avg_cost"] = round(float(r["avg_cost"]), 5) if r["avg_cost"] is not None else 0.0
            r["avg_latency_ms"] = (
                round(float(r["avg_latency_ms"])) if r["avg_latency_ms"] is not None else None
            )
            r["avg_human_feedback"] = (
                round(float(r["avg_human_feedback"]), 2)
                if r["avg_human_feedback"] is not None
                else None
            )
            tot, avg = estimates.get(r["role"], (0.0, 0.0))
            r["estimated_cost_usd"] = tot
            r["estimated_avg_cost"] = avg
        return rows

    async def set_human_feedback(self, event_id: int, rating: int) -> bool:
        """Runtime Evaluation Engine: simpan rating eksplisit user (1-5) untuk satu
        turn — beda dari `had_correction` (sinyal IMPLISIT dari kata di pesan
        berikutnya). Return False (tanpa menulis apa pun) bila rating di luar
        rentang atau event_id tidak ditemukan — caller (endpoint) yang menerjemahkan
        ini jadi 400/404, bukan exception di sini.
        """
        if not 1 <= rating <= 5:
            return False
        cursor = await self.db.execute(
            "UPDATE routing_events SET human_feedback=? WHERE id=?",
            (rating, event_id),
        )
        if cursor.rowcount == 0:
            return False
        # § Prioritas 9.1 follow-up (a): dirantai — rating eksplisit user
        # adalah bukti kualitas tindakan agent, bukan cuma sinyal kalibrasi.
        await self.chain.append(
            ENTRY_HUMAN_FEEDBACK,
            {"rating": rating},
            ref_table="routing_events",
            ref_id=event_id,
        )
        return True

    async def cost_savings_report(self, tenant_id: str | None = None) -> dict:
        """Estimasi penghematan dari hybrid routing (§ Prioritas 9.4).

        TIDAK memakai kolom `routing_events.cost_usd` — kolom itu SELALU 0.0
        untuk setiap baris (lihat `core/router.py::MODELS` dan
        `core/router_config.py::get_map`, keduanya sengaja "cost nyata tak
        dipetakan; jangan tebak" untuk keputusan routing LIVE). Di sini kita
        hitung ulang dari `model_chosen` + token aktual via tarif publik
        (`core/cost_pricing.py`) — jelas dilabeli estimasi, bukan tagihan.

        Counterfactual = biaya seandainya token yang SAMA diproses model tier
        CRITICAL default (`SmartRouter.MODELS`, BUKAN peta yang mungkin
        di-override lewat `/router`) — baseline tetap, supaya angka
        penghematan tak bergeser di bawah kaki hanya karena operator mengubah
        konfigurasi model tanpa ada turn baru.

        Baris dengan `model_chosen` di luar tabel harga DIKELUARKAN dari
        agregat (`turns_unpriced`), bukan dianggap gratis — konsisten prinsip
        "jangan tebak" yang sama.
        """
        tid = current_tenant_id(tenant_id)
        rows = await self.db.fetchall(
            "SELECT model_chosen, tokens_in, tokens_out FROM routing_events "
            "WHERE tokens_in IS NOT NULL AND tokens_out IS NOT NULL "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (tid, tid),
        )
        baseline_model = SmartRouter.MODELS[Complexity.CRITICAL][0]

        actual_total = 0.0
        counterfactual_total = 0.0
        counted = 0
        unpriced = 0
        for row in rows:
            actual = estimate_cost_usd(row["model_chosen"], row["tokens_in"], row["tokens_out"])
            counterfactual = estimate_cost_usd(baseline_model, row["tokens_in"], row["tokens_out"])
            if actual is None or counterfactual is None:
                unpriced += 1
                continue
            actual_total += actual
            counterfactual_total += counterfactual
            counted += 1

        savings = counterfactual_total - actual_total
        savings_pct = (savings / counterfactual_total * 100) if counterfactual_total > 0 else 0.0

        return {
            "is_estimate": True,  # selalu True — flag eksplisit, cegah UI merender sebagai angka pasti
            "turns_counted": counted,
            "turns_unpriced": unpriced,
            "baseline_model": baseline_model,
            "actual_cost_usd": round(actual_total, 4),
            "counterfactual_cost_usd": round(counterfactual_total, 4),
            "estimated_savings_usd": round(savings, 4),
            "estimated_savings_pct": round(savings_pct, 1),
            "pricing_verified_on": PRICING_VERIFIED_ON.isoformat(),
        }

    async def identity_report(self, tenant_id: str | None = None) -> list[dict]:
        """Non-Human Identity (§ Prioritas 9.2): daftar `(role, agent_identity)`
        yang pernah aktif, dengan rentang waktu masing-masing.

        Menjawab pertanyaan audit "agent dengan konfigurasi mana yang aktif
        pada tanggal Y" langsung dari data yang sudah ada — TANPA tabel
        versioning terpisah. Baris dengan `agent_identity IS NULL` (dicatat
        sebelum kolom ini ada, atau caller lama yang belum menghitungnya)
        DIKELUARKAN — laporan ini soal identitas yang DIKETAHUI, bukan
        menyamarkan yang tak diketahui sebagai satu grup "None".

        Bila satu role muncul dengan LEBIH DARI SATU `agent_identity` yang
        `last_seen`-nya tumpang tindih dekat, itu sinyal `soul.toml` role
        tersebut baru saja diubah — persis pertanyaan yang ingin dijawab
        fitur ini.
        """
        tid = current_tenant_id(tenant_id)
        return await self.db.fetchall(
            """
            SELECT role, agent_identity,
                   COUNT(*) as total,
                   MIN(created_at) as first_seen,
                   MAX(created_at) as last_seen
            FROM routing_events
            WHERE agent_identity IS NOT NULL
              AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
            GROUP BY role, agent_identity
            ORDER BY last_seen DESC
            """,
            (tid, tid),
        )

    async def daily_trends(self, days: int = 14, tenant_id: str | None = None) -> dict:
        """Compute daily cost, turn count, and avg latency trends with inline SVG polyline coords."""
        clamped_days = max(1, min(90, int(days)))
        tid = current_tenant_id(tenant_id)
        now = datetime.now(UTC).date()
        day_keys = [(now - timedelta(days=i)).isoformat() for i in range(clamped_days - 1, -1, -1)]
        buckets: dict[str, dict] = {
            d: {"date": d, "turns": 0, "cost_usd": 0.0, "latency_sum": 0.0, "latency_count": 0}
            for d in day_keys
        }
        rows = await self.db.fetchall(
            """SELECT created_at, cost_usd, latency_ms, tokens_in, tokens_out, model_chosen
               FROM routing_events
               WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
               ORDER BY id DESC LIMIT 3000""",
            (tid, tid),
        )
        for r in rows:
            raw_ts = str(r.get("created_at") or "")
            day = raw_ts[:10]
            bucket = buckets.get(day)
            if bucket is None:
                continue
            bucket["turns"] += 1
            recorded_cost = float(r.get("cost_usd") or 0.0)
            if recorded_cost <= 0.0:
                est = estimate_cost_usd(
                    str(r.get("model_chosen") or ""),
                    int(r.get("tokens_in") or 0),
                    int(r.get("tokens_out") or 0),
                )
                recorded_cost = float(est or 0.0)
            bucket["cost_usd"] += recorded_cost
            lat = r.get("latency_ms")
            if lat is not None:
                bucket["latency_sum"] += float(lat)
                bucket["latency_count"] += 1

        series: list[dict] = []
        for d in day_keys:
            b = buckets[d]
            avg_lat = round(b["latency_sum"] / b["latency_count"], 1) if b["latency_count"] else 0.0
            series.append(
                {
                    "date": d,
                    "turns": b["turns"],
                    "cost_usd": round(b["cost_usd"], 5),
                    "avg_latency_ms": avg_lat,
                }
            )

        max_cost = max((s["cost_usd"] for s in series), default=0.0)
        max_latency = max((s["avg_latency_ms"] for s in series), default=0.0)
        max_turns = max((s["turns"] for s in series), default=0)

        def _polyline(values: list[float], max_val: float, w: int = 560, h: int = 120) -> str:
            if not values:
                return ""
            pad_x, pad_y = 14.0, 12.0
            usable_w = w - 2 * pad_x
            usable_h = h - 2 * pad_y
            n = len(values)
            pts: list[str] = []
            for i, v in enumerate(values):
                x = pad_x + (usable_w * i / max(1, n - 1)) if n > 1 else w / 2.0
                ratio = (v / max_val) if max_val > 0 else 0.0
                y = (h - pad_y) - ratio * usable_h
                pts.append(f"{x:.1f},{y:.1f}")
            return " ".join(pts)

        return {
            "days": clamped_days,
            "series": series,
            "max_cost": round(max_cost, 5),
            "max_latency": round(max_latency, 1),
            "max_turns": max_turns,
            "cost_points": _polyline([s["cost_usd"] for s in series], max_cost),
            "latency_points": _polyline([s["avg_latency_ms"] for s in series], max_latency),
        }

    async def audit_explorer(
        self,
        *,
        role: str = "",
        tool: str = "",
        decision: str = "",
        days: int = 30,
        limit: int = 200,
        tenant_id: str | None = None,
    ) -> list[dict]:
        """Combine routing, approval, and tool audit records with tenant isolation and filters."""
        tid = current_tenant_id(tenant_id)
        clamped_days = max(1, min(365, int(days)))
        clamped_limit = max(1, min(1000, int(limit)))
        cutoff = (datetime.now(UTC) - timedelta(days=clamped_days)).strftime("%Y-%m-%d")

        role_f = (role or "").strip().lower()
        tool_f = (tool or "").strip().lower()
        dec_f = (decision or "").strip().lower()

        routing_rows, approval_rows, tool_rows = await asyncio.gather(
            self.db.fetchall(
                """SELECT created_at, session_id, role, model_chosen, complexity_label,
                          had_correction, cost_usd, latency_ms, routing_reason
                   FROM routing_events
                   WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                   ORDER BY id DESC LIMIT 400""",
                (tid, tid),
            ),
            self.db.fetchall(
                """SELECT created_at, session_id, tool_name, decision, tool_input, agent_identity
                   FROM approval_log
                   WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                   ORDER BY id DESC LIMIT 400""",
                (tid, tid),
            ),
            self.db.fetchall(
                """SELECT created_at, session_id, role, tool_name, outcome, latency_ms
                   FROM tool_invocations
                   WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                   ORDER BY id DESC LIMIT 400""",
                (tid, tid),
            ),
        )

        combined: list[dict] = []
        for r in routing_rows:
            dec_lbl = "corrected" if r.get("had_correction") else "routed"
            combined.append(
                {
                    "kind": "routing",
                    "created_at": str(r.get("created_at") or ""),
                    "session_id": str(r.get("session_id") or ""),
                    "role": str(r.get("role") or ""),
                    "tool": str(r.get("model_chosen") or ""),
                    "decision": dec_lbl,
                    "detail": f"{r.get('complexity_label') or ''} · {str(r.get('routing_reason') or '')[:120]}",
                    "cost_usd": round(float(r.get("cost_usd") or 0.0), 5),
                    "latency_ms": r.get("latency_ms"),
                }
            )
        for a in approval_rows:
            ident = str(a.get("agent_identity") or "")
            role_guess = ident.split("@", 1)[0] if "@" in ident else ""
            combined.append(
                {
                    "kind": "approval",
                    "created_at": str(a.get("created_at") or ""),
                    "session_id": str(a.get("session_id") or ""),
                    "role": role_guess,
                    "tool": str(a.get("tool_name") or ""),
                    "decision": str(a.get("decision") or ""),
                    "detail": str(a.get("tool_input") or "")[:140],
                    "cost_usd": 0.0,
                    "latency_ms": None,
                }
            )
        for t in tool_rows:
            combined.append(
                {
                    "kind": "tool",
                    "created_at": str(t.get("created_at") or ""),
                    "session_id": str(t.get("session_id") or ""),
                    "role": str(t.get("role") or ""),
                    "tool": str(t.get("tool_name") or ""),
                    "decision": str(t.get("outcome") or ""),
                    "detail": "",
                    "cost_usd": 0.0,
                    "latency_ms": t.get("latency_ms"),
                }
            )

        filtered: list[dict] = []
        for item in combined:
            ts = item["created_at"]
            if ts and ts[:10] < cutoff:
                continue
            if role_f and item["role"].lower() != role_f:
                continue
            if tool_f and tool_f not in item["tool"].lower():
                continue
            if dec_f and dec_f not in item["decision"].lower():
                continue
            filtered.append(item)

        filtered.sort(key=lambda x: x["created_at"], reverse=True)
        return filtered[:clamped_limit]


def sanitize_csv_cell(val: object) -> str:
    """Neutralize CSV formula injection (Excel/Sheets) by prefixing dangerous leaders."""
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s
