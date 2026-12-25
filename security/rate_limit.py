"""Rate limiter in-memory (§P0 production-readiness) — sliding window per sesi.

Single-process, single-user by design (§7) — TIDAK butuh Redis/dependency
eksternal. Membatasi endpoint LLM (`/chat/stream`, `/converse/stream`) agar
biaya tak tak-terkendali & mencegah DoS sederhana saat self-host di VPS publik.

Window sliding sederhana: simpan timestamp request per key (session_id atau IP
fallback), buang yang di luar window tiap cek. Reset otomatis saat proses restart
(state in-memory, bukan persisten — dapat diterima untuk single-user).
"""

import time
from collections import defaultdict, deque

# request per window per key — cukup longgar untuk pemakaian wajar (mis. beberapa
# turn cepat berturut-turut), ketat untuk mencegah spam/DoS otomatis.
DEFAULT_MAX_REQUESTS = 20
DEFAULT_WINDOW_SEC = 60
# Audit 2026-09-25: key yang jendelanya sudah kosong SEBELUMNYA tak pernah
# dibuang — satu entri permanen per IP/klien yang pernah datang. Sapu bila
# jumlah key melewati ambang ini.
_SWEEP_ABOVE_KEYS = 64
DEFAULT_MAX_KEYS = 4096


class RateLimiter:
    """Sliding window in-memory. `key` biasanya session_id, fallback client IP."""

    def __init__(
        self,
        max_requests: int = DEFAULT_MAX_REQUESTS,
        window_sec: int = DEFAULT_WINDOW_SEC,
        max_keys: int = DEFAULT_MAX_KEYS,
    ):
        self.max_requests = max_requests
        self.window_sec = window_sec
        self.max_keys = max(1, int(max_keys))
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        """True bila request boleh lanjut; False bila melebihi ambang window ini.

        Side-effect: mencatat hit INI ke window bila diizinkan (tidak mencatat
        hit yang ditolak, agar retry setelah window lewat tak ikut diblokir).
        """
        now = time.monotonic()
        cutoff = now - self.window_sec
        if len(self._hits) > _SWEEP_ABOVE_KEYS:
            self._sweep(cutoff)
        if key not in self._hits and len(self._hits) >= self.max_keys:
            self._sweep(cutoff)
            if len(self._hits) >= self.max_keys:
                overflow = len(self._hits) - self.max_keys + 1
                oldest = sorted(
                    self._hits.items(),
                    key=lambda kv: kv[1][-1] if kv[1] else 0.0,
                )
                for old_key, _ in oldest[:overflow]:
                    del self._hits[old_key]
        hits = self._hits[key]
        # Buang hit lama di luar window (O(1) popleft).
        while hits and hits[0] < cutoff:
            hits.popleft()
        if len(hits) >= self.max_requests:
            return False
        hits.append(now)
        return True

    def _sweep(self, cutoff: float) -> None:
        """Buang key yang semua hit-nya sudah di luar window."""
        for k in [k for k, v in self._hits.items() if not v or v[-1] < cutoff]:
            del self._hits[k]

    def remaining(self, key: str) -> int:
        """Sisa kuota di window saat ini — untuk header X-RateLimit-Remaining.

        `self._hits.get(key, [])`, BUKAN `self._hits[key]` — `_hits` adalah
        `defaultdict(list)`; mengindeks key yang belum pernah `allow()` akan
        DIAM-DIAM menambah entry `[]` permanen ke dict hanya karena dibaca
        (audit 2026-08-27, ditemukan berpasangan dengan bug key tak-stabil di
        `web/main.py`'s rate limit middleware) — method read-only tak boleh
        punya efek samping menulis state.
        """
        now = time.monotonic()
        cutoff = now - self.window_sec
        hits = [h for h in self._hits.get(key, []) if h >= cutoff]
        return max(0, self.max_requests - len(hits))
