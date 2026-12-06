"""Small closed-loop load generator for a running ledgerline API.

    python scripts/loadtest.py --url http://localhost:8000 --concurrency 32 --requests 5000

Scenarios:
  disjoint  each worker moves money between its own pair of accounts (low contention)
  hot       every worker debits the same source account (worst-case row-lock contention)
  replay    every request reuses an already-completed idempotency key (replay path)

Uses aiohttp because httpx's client topped out at ~370 req/s on the test machine, which
measured the client rather than the server. Prints a Markdown table, then checks that
the ledger still reconciles.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

Request = Callable[[int], Awaitable[int]]


@dataclass(frozen=True)
class Result:
    scenario: str
    requests: int
    ok: int
    seconds: float
    latencies_ms: list[float]

    def row(self, concurrency: int) -> str:
        q = statistics.quantiles(self.latencies_ms, n=100)
        return (
            f"| {self.scenario} | {concurrency} | {self.requests} | {self.ok / self.seconds:,.0f} "
            f"| {q[49]:.1f} | {q[94]:.1f} | {q[98]:.1f} | {self.requests - self.ok} |"
        )


class Api:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    async def post(
        self, path: str, body: dict[str, Any], key: str | None = None
    ) -> tuple[int, Any]:
        headers = {"Idempotency-Key": key or str(uuid.uuid4())}
        async with self._session.post(path, json=body, headers=headers) as response:
            return response.status, await response.json()

    async def get(self, path: str) -> Any:
        async with self._session.get(path) as response:
            return await response.json()

    async def open_account(self, *, system: bool = False) -> str:
        status, body = await self.post(
            "/v1/accounts", {"name": "load", "currency": "USD", "allow_negative": system}
        )
        assert status == 201, body
        return str(body["id"])

    async def transfer(self, src: str, dst: str, amount: int, key: str | None = None) -> int:
        body = {
            "source_account_id": src,
            "destination_account_id": dst,
            "amount": amount,
            "currency": "USD",
        }
        status, _ = await self.post("/v1/transfers", body, key)
        return status


async def run(name: str, request: Request, total: int, concurrency: int) -> Result:
    latencies: list[float] = []
    ok = 0
    counter = iter(range(total))

    async def worker(worker_id: int) -> None:
        nonlocal ok
        for _ in counter:
            started = time.perf_counter()
            status = await request(worker_id)
            latencies.append((time.perf_counter() - started) * 1000)
            ok += status < 300

    started = time.perf_counter()
    await asyncio.gather(*(worker(i) for i in range(concurrency)))
    return Result(name, total, ok, time.perf_counter() - started, latencies)


async def main(url: str, concurrency: int, total: int) -> None:
    connector = aiohttp.TCPConnector(limit=concurrency)
    async with aiohttp.ClientSession(url, connector=connector) as session:
        api = Api(session)
        world = await api.open_account(system=True)
        pairs = [(await api.open_account(), await api.open_account()) for _ in range(concurrency)]
        hot = await api.open_account()
        for src, _ in pairs:
            await api.transfer(world, src, 10**9)
        await api.transfer(world, hot, 10**12)
        replay_key = str(uuid.uuid4())
        await api.transfer(world, hot, 1, replay_key)

        async def disjoint(worker_id: int) -> int:
            src, dst = pairs[worker_id]
            return await api.transfer(src, dst, 1)

        async def contended(worker_id: int) -> int:
            return await api.transfer(hot, pairs[worker_id][1], 1)

        async def replay(_: int) -> int:
            return await api.transfer(world, hot, 1, replay_key)

        await run("warmup", disjoint, min(total, 500), concurrency)
        results = [
            await run("disjoint transfers", disjoint, total, concurrency),
            await run("hot-account transfers", contended, total, concurrency),
            await run("idempotent replays", replay, total, concurrency),
        ]
        print(
            "| scenario | concurrency | requests | ok req/s | p50 ms | p95 ms | p99 ms | errors |"
        )
        print("|---|---|---|---|---|---|---|---|")
        for result in results:
            print(result.row(concurrency))
        report = await api.get("/v1/reconciliation")
        print(f"\nreconciliation ok={report['ok']} currency_totals={report['currency_totals']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--concurrency", type=int, default=32)
    parser.add_argument("--requests", type=int, default=5000)
    args = parser.parse_args()
    asyncio.run(main(args.url, args.concurrency, args.requests))
