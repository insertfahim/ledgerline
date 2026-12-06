import asyncio

from ledgerline.worker import every


async def test_every_survives_failing_runs_and_stops_promptly() -> None:
    stop = asyncio.Event()
    runs = 0

    async def flaky() -> None:
        nonlocal runs
        runs += 1
        if runs == 3:
            stop.set()
        raise RuntimeError("boom")

    await asyncio.wait_for(every("flaky", 0.001, flaky, stop), timeout=2)
    assert runs == 3
