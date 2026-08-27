import asyncio
import threading
import time

from app.core.concurrency import SearchTaskRunner
from app.core.deadline import current_request_id, remaining_timeout_seconds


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


def test_search_task_runner_finishes_worker_after_caller_cancellation() -> None:
    runner = SearchTaskRunner(max_concurrency=1)
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def blocking_search() -> None:
        started.set()
        assert release.wait(timeout=2)
        finished.set()

    async def cancel_caller() -> None:
        task = asyncio.create_task(runner.run(blocking_search))
        while not started.is_set():
            await asyncio.sleep(0.001)
        task.cancel()
        release.set()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(cancel_caller())

    assert finished.wait(timeout=2)


def test_search_task_runner_propagates_deadline_and_trace_id() -> None:
    runner = SearchTaskRunner(max_concurrency=1, timeout_seconds=3)

    def inspect_context():
        return remaining_timeout_seconds(10), current_request_id()

    timeout, request_id = asyncio.run(runner.run(inspect_context, trace_id="req-trace"))

    assert 0 < timeout <= 3
    assert request_id == "req-trace"
    assert runner.timeout_seconds == 3
