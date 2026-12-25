"""Skill Curator (I1) — gabungkan/dedup skill mirip agar library tak terfragmentasi.

Compounding intelligence: decay hanya mengarsip skill NGANGGUR; curator menangani
skill AKTIF yang tumpang tindih (mis. tiga varian "parse JSON aman" memboroskan slot
context). Dua tahap: pre-filter leksikal MURAH, lalu LLM judge CERMAT & gated.

Anti kehilangan data (§1): loser TIDAK dihapus — `status='merged'`, `merged_into=winner`,
konten disimpan ke `skill_versions`. Semua revertible. Tiap merge tercatat di `curation_log`.

Mirror pola SkillDecayManager: throttled, post-turn, extractable (DatabaseManager + llm).
"""

import json
import re

from core.crystallizer import EVALUATOR_FOR
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.logging import log
from infra.tenant import current_tenant_id

# Tokenizer sederhana untuk similarity leksikal (tanpa dependency baru — bukan FTS5,
# yang di repo ini hanya ada untuk memory_l4, bukan tabel skills).
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall((text or "").lower()))


def _jaccard(a: str, b: str) -> float:
    """Kemiripan Jaccard token (0..1). Deterministik & murah — pre-filter sebelum LLM."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


class SkillCuratorManager:
    """Konsolidasi skill mirip per role. Throttled (curation_interval_sec), gated (judge ≥ N)."""

    def __init__(
        self,
        role: str,
        db: DatabaseManager,
        llm,
        config: AppConfig,
        tenant_id: str | None = None,
    ):
        self.role = role
        self.db = db
        self.llm = llm
        self.config = config
        self.tenant_id = current_tenant_id(tenant_id)
        if self.tenant_id != "default":
            self._last_ts_key = f"curation_last_ts:{self.tenant_id}:{role}"
        else:
            self._last_ts_key = f"curation_last_ts:{role}"

    def _t_clause(self) -> tuple[str, tuple]:
        return "(tenant_id=? OR (?='default' AND tenant_id IS NULL))", (
            self.tenant_id,
            self.tenant_id,
        )

    async def maybe_run_curation_pass(self) -> dict:
        """Throttle via curation_interval_sec (pola sama decay). Dipanggil post-turn."""
        import time

        row = await self.db.fetchone(
            "SELECT value FROM app_settings WHERE key=?", (self._last_ts_key,)
        )
        now = time.time()
        if row and row["value"]:
            try:
                if now - float(row["value"]) < self.config.curation_interval_sec:
                    return {"skipped": True}
            except (ValueError, TypeError):
                pass
        await self.db.execute(
            """INSERT INTO app_settings (key, value) VALUES (?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (self._last_ts_key, str(now)),
        )
        return await self._run_pass()

    async def _run_pass(self) -> dict:
        """Jalankan satu pass kurasi.

        `curation_auto=False` (default, §8): merge yang disetujui judge HANYA
        diusulkan (curation_log.status='pending') — ditunggu klik apply manusia
        di /skills. `curation_auto=True`: merge langsung diterapkan (tetap revertible).
        """
        pairs = await self._find_candidate_pairs()
        merged = 0
        proposed = 0
        t_sql, t_params = self._t_clause()
        for id_a, id_b, sim in pairs[: self.config.curation_max_pairs_per_pass]:
            a = await self.db.fetchone(
                f"SELECT * FROM skills WHERE id=? AND {t_sql}", (id_a, *t_params)
            )
            b = await self.db.fetchone(
                f"SELECT * FROM skills WHERE id=? AND {t_sql}", (id_b, *t_params)
            )
            if not a or not b or a["status"] != "active" or b["status"] != "active":
                continue
            judge = await self._judge(a, b)
            if (
                judge["should_merge"]
                and judge["confidence"] >= self.config.curation_judge_min_confidence
            ):
                if self.config.curation_auto:
                    await self._merge(a, b, sim, judge)
                    merged += 1
                else:
                    await self._propose(a, b, sim, judge)
                    proposed += 1
        return {
            "skipped": False,
            "candidates": len(pairs),
            "merged": merged,
            "proposed": proposed,
        }

    async def _find_candidate_pairs(self) -> list[tuple[int, int, float]]:
        """Pre-filter leksikal: pasangan skill active dengan Jaccard ≥ threshold.

        O(n²) per role — aman karena n dibatasi (max_active_skills kecil & curation jarang).
        """
        t_sql, t_params = self._t_clause()
        skills = await self.db.fetchall(
            f"""SELECT id, skill_name, trigger_pattern, skill_content
                FROM skills WHERE role=? AND status='active' AND {t_sql} ORDER BY id""",
            (self.role, *t_params),
        )
        pairs: list[tuple[int, int, float]] = []
        for i in range(len(skills)):
            for j in range(i + 1, len(skills)):
                a, b = skills[i], skills[j]
                text_a = f"{a['skill_name']} {a['trigger_pattern'] or ''} {a['skill_content']}"
                text_b = f"{b['skill_name']} {b['trigger_pattern'] or ''} {b['skill_content']}"
                sim = _jaccard(text_a, text_b)
                if sim >= self.config.curation_similarity_threshold:
                    pairs.append((a["id"], b["id"], sim))
        pairs.sort(key=lambda p: p[2], reverse=True)
        return pairs

    @staticmethod
    def _judge_model(a: dict, b: dict) -> tuple[str, str] | None:
        """Model judge yang TERBUKTI minimal setara generator KEDUA skill.

        Audit 2026-09-26: judge SEBELUMNYA di-hardcode gemma4:e4b (tier terlemah)
        padahal ia MENULIS ULANG isi skill (`merged_content`) yang bisa berasal dari
        gemini-2.5-pro/Claude — melanggar aturan inti "evaluator ≥ generator"
        (CLAUDE.md §6, sama dengan crystallizer). Kini: EVALUATOR_FOR per
        generator; bila evaluator kedua skill BERBEDA (tak ada urutan kekuatan
        lintas provider yang terbukti) atau generator tak dikenal → None (jangan
        merge). Generator kosong (skill lama/impor) dianggap tier lokal default,
        pola sama `ConfidenceCrystallizer.refine_on_correction`."""
        evals = {EVALUATOR_FOR.get(s.get("generator_model") or "gemma4:e4b") for s in (a, b)}
        if len(evals) != 1 or None in evals:
            return None
        return next(iter(evals))

    async def _judge(self, a: dict, b: dict) -> dict:
        """LLM judge (≥ generator kedua skill) → keputusan merge terstruktur. Parse
        gagal / judge tak terbukti setara / judge jatuh ke fallback → jangan merge."""
        judge_model = self._judge_model(a, b)
        if judge_model is None:
            log.info("curation_judge_unverified", a=a.get("id"), b=b.get("id"))
            return {"should_merge": False, "confidence": 1}
        prompt = (
            "Dua skill agent mungkin duplikat. Putuskan apakah sebaiknya digabung jadi satu.\n\n"
            f"SKILL A ({a['skill_name']}):\n{(a['skill_content'] or '')[:800]}\n\n"
            f"SKILL B ({b['skill_name']}):\n{(b['skill_content'] or '')[:800]}\n\n"
            "Jawab HANYA JSON valid:\n"
            '{"should_merge": <true/false>, "confidence": <1-5>, "merged_name": "...", '
            '"merged_content": "<gabungan terbaik>", "reasoning": "<satu kalimat>"}'
        )
        response = ""
        try:
            async for chunk in self.llm.stream_with_fallback(
                judge_model[0], judge_model[1], [{"role": "user", "content": prompt}]
            ):
                if chunk.type == "fallback" and chunk.fallback_used:
                    # Judge pengganti tak terjamin setara generator — fail-safe.
                    log.warning("curation_judge_fell_back", to_model=chunk.fallback_model)
                    return {"should_merge": False, "confidence": 1}
                if chunk.type == "text":
                    response += chunk.text
        except Exception as e:  # noqa: BLE001 — judge gagal → jangan merge (fail-safe)
            log.warning("curation_judge_failed", error=str(e))
            return {"should_merge": False, "confidence": 1}
        return self._parse_judge(response)

    def _parse_judge(self, raw: str) -> dict:
        try:
            cleaned = raw.strip().replace("```json", "").replace("```", "").strip()
            data = json.loads(cleaned)
            return {
                "should_merge": bool(data.get("should_merge", False)),
                "confidence": int(data.get("confidence", 1)),
                "merged_name": str(data.get("merged_name", "")).strip(),
                "merged_content": str(data.get("merged_content", "")).strip(),
                "reasoning": str(data.get("reasoning", "")),
            }
        except (json.JSONDecodeError, ValueError):
            return {"should_merge": False, "confidence": 1, "merged_content": ""}

    def _pick_winner(self, a: dict, b: dict) -> tuple[dict, dict]:
        """Winner = skill dengan decay_score tertinggi (lebih relevan); loser yang lain."""
        return (a, b) if (a["decay_score"] or 0) >= (b["decay_score"] or 0) else (b, a)

    @staticmethod
    def _merged_content_safe(name: str, content: str) -> bool:
        """Konten gabungan sintesis LLM dipindai Shield + scanner skill sebelum dipakai."""
        from security.skill_scanner import scan_skill_content_safe

        safe, _ = scan_skill_content_safe(name, content)
        return safe

    async def _merge(self, a: dict, b: dict, similarity: float, judge: dict) -> None:
        """Terapkan merge langsung (curation_auto=True): winner menyerap, loser 'merged'."""
        winner, loser = self._pick_winner(a, b)
        merged_content = judge.get("merged_content") or winner["skill_content"]
        if not self._merged_content_safe(winner["skill_name"], merged_content):
            log.warning("curation_merge_poisoning_suspected", winner=winner["id"])
            return
        await self._apply_merge(a, b, winner, loser, merged_content, similarity, judge)

    async def _propose(self, a: dict, b: dict, similarity: float, judge: dict) -> None:
        """Usulkan merge (curation_auto=False, default): catat pending, JANGAN ubah skill.

        Skill tetap 'active' sampai manusia meng-apply lewat /skills (§8).
        """
        winner, loser = self._pick_winner(a, b)
        merged_content = judge.get("merged_content") or winner["skill_content"]
        if not self._merged_content_safe(winner["skill_name"], merged_content):
            log.warning("curation_propose_poisoning_suspected", winner=winner["id"])
            return
        await self.db.execute(
            """INSERT INTO curation_log (tenant_id, role, action, status, winner_id, loser_ids,
                   similarity, judge_confidence, merged_content, reasoning)
               VALUES (?, ?, 'merge', 'pending', ?, ?, ?, ?, ?, ?)""",
            (
                self.tenant_id,
                self.role,
                winner["id"],
                json.dumps([loser["id"]]),
                similarity,
                judge["confidence"],
                merged_content,
                judge.get("reasoning", ""),
            ),
        )
        log.info("skill_merge_proposed", role=self.role, winner=winner["id"], loser=loser["id"])

    async def _apply_merge(
        self,
        a: dict,
        b: dict,
        winner: dict,
        loser: dict,
        merged_content: str,
        similarity: float,
        judge: dict,
        *,
        log_status: str = "applied",
    ) -> None:
        """Tulis efek merge ke skills + curation_log. Dipakai oleh `_merge` & apply-pending."""
        # Simpan konten winner LAMA ke versi (revertible) sebelum diganti hasil sintesis.
        await self.db.execute(
            """INSERT INTO skill_versions (skill_id, version, skill_content, reason)
               VALUES (?,?,?, 'merge')""",
            (winner["id"], winner["version"], winner["skill_content"]),
        )
        t_sql, t_params = self._t_clause()
        # Winner mewarisi metrik terbaik dari keduanya + konten sintesis.
        await self.db.execute(
            f"""UPDATE skills SET
                   skill_content=?,
                   decay_score=MAX(?, ?),
                   use_count=?,
                   confidence=MAX(?, ?),
                   version=version+1
               WHERE id=? AND {t_sql}""",
            (
                merged_content,
                a["decay_score"] or 0,
                b["decay_score"] or 0,
                (a["use_count"] or 0) + (b["use_count"] or 0),
                a["confidence"] or 0,
                b["confidence"] or 0,
                winner["id"],
                *t_params,
            ),
        )
        # Loser TIDAK dihapus: ditandai merged + tunjuk winner (dapat dipulihkan).
        await self.db.execute(
            f"UPDATE skills SET status='merged', merged_into=? WHERE id=? AND {t_sql}",
            (winner["id"], loser["id"], *t_params),
        )
        await self.db.execute(
            """INSERT INTO curation_log (tenant_id, role, action, status, winner_id, loser_ids,
                   similarity, judge_confidence, reasoning)
               VALUES (?, ?, 'merge', ?, ?, ?, ?, ?, ?)""",
            (
                self.tenant_id,
                self.role,
                log_status,
                winner["id"],
                json.dumps([loser["id"]]),
                similarity,
                judge["confidence"],
                judge.get("reasoning", ""),
            ),
        )
        log.info("skill_merged", role=self.role, winner=winner["id"], loser=loser["id"])

    async def apply_pending_merge(self, curation_log_id: int) -> dict:
        """Terapkan satu usulan merge pending (tombol Apply di /skills, §8).

        Mengubah baris pending yang sama menjadi 'applied' agar riwayat tetap satu jejak
        per keputusan (bukan menduplikasi baris curation_log).
        """
        t_sql, t_params = self._t_clause()
        row = await self.db.fetchone(
            f"""SELECT * FROM curation_log
                WHERE id=? AND role=? AND action='merge' AND status='pending' AND {t_sql}""",
            (curation_log_id, self.role, *t_params),
        )
        if not row:
            return {"applied": False, "reason": "usulan tidak ditemukan atau sudah diproses"}
        try:
            loser_ids = json.loads(row["loser_ids"])
        except (json.JSONDecodeError, TypeError):
            loser_ids = []
        if len(loser_ids) != 1:
            return {"applied": False, "reason": "format usulan tidak valid"}

        winner = await self.db.fetchone(
            f"SELECT * FROM skills WHERE id=? AND {t_sql}", (row["winner_id"], *t_params)
        )
        loser = await self.db.fetchone(
            f"SELECT * FROM skills WHERE id=? AND {t_sql}", (loser_ids[0], *t_params)
        )
        if not winner or not loser or winner["status"] != "active" or loser["status"] != "active":
            await self.db.execute(
                f"UPDATE curation_log SET status='reverted' WHERE id=? AND {t_sql}",
                (curation_log_id, *t_params),
            )
            return {"applied": False, "reason": "skill sudah berubah sejak diusulkan"}

        merged_content = row["merged_content"] or winner["skill_content"]
        if not self._merged_content_safe(winner["skill_name"], merged_content):
            log.warning("curation_apply_poisoning_suspected", winner=winner["id"])
            return {"applied": False, "reason": "konten gabungan ditolak pemindai keamanan"}
        await self._apply_merge(
            winner,
            loser,
            winner,
            loser,
            merged_content,
            row["similarity"] or 0.0,
            {"confidence": row["judge_confidence"], "reasoning": row["reasoning"] or ""},
        )
        # Baris pending asli ditandai selesai (jejak baru sudah ditulis oleh _apply_merge).
        await self.db.execute(
            f"UPDATE curation_log SET status='applied' WHERE id=? AND {t_sql}",
            (curation_log_id, *t_params),
        )
        return {"applied": True, "winner_id": winner["id"], "loser_id": loser["id"]}

    async def revert_last_merge(self) -> dict:
        """Pulihkan merge terakhir yang SUDAH diterapkan: loser → active, winner version-1.

        Untuk tombol di /skills. Mengembalikan ringkasan; no-op bila tak ada merge diterapkan.
        Usulan `pending` tidak termasuk (belum mengubah skill apa pun, tak perlu revert).
        """
        t_sql, t_params = self._t_clause()
        last = await self.db.fetchone(
            f"""SELECT id, winner_id, loser_ids FROM curation_log
                WHERE role=? AND action='merge' AND status='applied' AND {t_sql}
                ORDER BY id DESC LIMIT 1""",
            (self.role, *t_params),
        )
        if not last:
            return {"reverted": False, "reason": "tidak ada merge untuk di-revert"}
        try:
            loser_ids = json.loads(last["loser_ids"])
        except (json.JSONDecodeError, TypeError):
            loser_ids = []

        # Pulihkan loser ke active.
        for lid in loser_ids:
            await self.db.execute(
                f"UPDATE skills SET status='active', merged_into=NULL WHERE id=? AND {t_sql}",
                (lid, *t_params),
            )
        # Kembalikan konten winner ke versi sebelum merge (bila tersimpan).
        ver = await self.db.fetchone(
            """SELECT skill_content, version FROM skill_versions
               WHERE skill_id=? AND reason='merge' ORDER BY version DESC LIMIT 1""",
            (last["winner_id"],),
        )
        if ver:
            await self.db.execute(
                f"UPDATE skills SET skill_content=?, version=? WHERE id=? AND {t_sql}",
                (ver["skill_content"], ver["version"], last["winner_id"], *t_params),
            )
        # Tandai baris merge asli selesai-di-revert agar tidak ditemukan lagi oleh query ini.
        await self.db.execute(
            f"UPDATE curation_log SET status='reverted' WHERE id=? AND {t_sql}",
            (last["id"], *t_params),
        )
        await self.db.execute(
            """INSERT INTO curation_log (tenant_id, role, action, winner_id, loser_ids, reasoning)
               VALUES (?, ?, 'revert_merge', ?, ?, 'revert merge sebelumnya')""",
            (self.tenant_id, self.role, last["winner_id"], last["loser_ids"]),
        )
        return {"reverted": True, "winner_id": last["winner_id"], "restored": loser_ids}
