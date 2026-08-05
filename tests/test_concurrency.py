import asyncio
import threading
import time

from app.core.concurrency import SearchTaskRunner


def test_search_task_runner_limits_concurrent_work() -> None:
    runner = SearchTaskRunner(max_concurrency=2)
    state_lock = threading.Lock()
    active_count = 0
    max_active_count = 0

    def blocking_search() -> None:
        nonlocal active_count, max_active_count
        with state_lock:
            active_count += 1
            max_active_count = max(max_active_count, active_count)
        time.sleep(0.05)
        with state_lock:
            active_count -= 1

    async def run_searches() -> None:
        await asyncio.gather(*(runner.run(blocking_search) for _ in range(6)))

    asyncio.run(run_searches())

    assert max_active_count == 2


def test_search_task_runner_reports_configured_limit() -> None:
    runner = SearchTaskRunner(max_concurrency=4)

    assert runner.max_concurrency == 4
