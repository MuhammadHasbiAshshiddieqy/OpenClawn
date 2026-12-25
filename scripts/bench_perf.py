"""Reproducible local performance benchmark for OpenCLAWN.

Usage:
    uv run python scripts/bench_perf.py
"""

import asyncio
import importlib
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.router import SmartRouter  # noqa: E402
from infra.config import AppConfig  # noqa: E402
from infra.database import DatabaseManager  # noqa: E402
from roles.registry import clear_soul_cache, load_soul  # noqa: E402


def _percentile(samples_ms: list[float], pct: float) -> float:
    if not samples_ms:
        return 0.0
    ordered = sorted(samples_ms)
    idx = min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


async def _bench_sqlite(db_path: str) -> tuple[float, float]:
    db = DatabaseManager(AppConfig(db_path=db_path))
    await db.run_migration("migrations/001_initial.sql")
    t0 = time.perf_counter()
    for i in range(100):
        await db.execute(
            "INSERT INTO memory_l2 (role, user_id, fact, importance) VALUES ('dev', 'bench', ?, 1)",
            (f"fact {i}",),
        )
    insert_ms = (time.perf_counter() - t0) * 1000.0
    t1 = time.perf_counter()
    for _ in range(100):
        await db.fetchall(
            "SELECT fact FROM memory_l2 WHERE role='dev' AND user_id='bench' ORDER BY importance DESC LIMIT 30"
        )
    read_ms = (time.perf_counter() - t1) * 1000.0
    await db.close()
    return insert_ms, read_ms


def _bench_soul_and_router() -> tuple[float, float, float]:
    clear_soul_cache()
    t0 = time.perf_counter()
    for _ in range(50):
        clear_soul_cache()
        load_soul("dev")
    cold_ms = (time.perf_counter() - t0) * 1000.0 / 50.0

    load_soul("dev")
    t1 = time.perf_counter()
    for _ in range(2000):
        load_soul("dev")
    cached_us = (time.perf_counter() - t1) * 1_000_000.0 / 2000.0

    router = SmartRouter("dev")
    msgs = [{"role": "user", "content": "please refactor our database API architecture asap"}]
    t2 = time.perf_counter()
    for _ in range(500):
        router.decide(msgs, msgs[0]["content"])
    router_us = (time.perf_counter() - t2) * 1_000_000.0 / 500.0
    return cold_ms, cached_us, router_us


def _bench_http(db_path: str) -> list[tuple[str, float, float]]:
    os.environ["OPENCLAWN_DB"] = db_path
    os.environ["OPENCLAWN_WORKSPACE"] = os.path.dirname(db_path)
    os.environ["OPENCLAWN_ALLOWED_HOSTS"] = "testserver"
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    routes = ["/", "/bundle.css", "/tasks/list", "/metrics", "/studio/roles", "/bots/list"]

    results: list[tuple[str, float, float]] = []
    with TestClient(web_main.app) as client:
        for route in routes:
            # Warmup
            client.get(route)
            times: list[float] = []
            for _ in range(15):
                t0 = time.perf_counter()
                resp = client.get(route, headers={"Accept-Encoding": "gzip"})
                assert resp.status_code == 200, f"{route} -> {resp.status_code}"
                times.append((time.perf_counter() - t0) * 1000.0)
            results.append((route, statistics.median(times), _percentile(times, 95)))
    return results


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "bench.db")
        insert_ms, read_ms = asyncio.run(_bench_sqlite(db_path))
        cold_ms, cached_us, router_us = _bench_soul_and_router()
        http_rows = _bench_http(db_path)

    print("=== OpenCLAWN Local Benchmark ===")
    print(f"SQLite 100 writes:       {insert_ms:7.2f} ms ({insert_ms / 100:.2f} ms/write)")
    print(f"SQLite 100 reads:        {read_ms:7.2f} ms ({read_ms / 100:.2f} ms/read)")
    print(f"load_soul() cold:        {cold_ms:7.3f} ms/call")
    print(f"load_soul() cached:      {cached_us:7.2f} us/call")
    print(f"SmartRouter.decide():    {router_us:7.2f} us/call")
    print("HTTP (TestClient, gzip, 15 runs each):")
    for route, p50, p95 in http_rows:
        print(f"  {route:<16} p50={p50:6.2f} ms   p95={p95:6.2f} ms")


if __name__ == "__main__":
    main()
