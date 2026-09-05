from collections.abc import Callable
from functools import partial
from time import perf_counter
from typing import ParamSpec, TypeVar

from anyio import CapacityLimiter, to_thread

from app.core.config import SEARCH_OPERATION_SLA_SECONDS
from app.core.deadline import search_operation_deadline
from app.core.monitoring import current_monitoring

P = ParamSpec("P")
R = TypeVar("R")


class SearchTaskRunner:
    """Runs blocking search work with bounded concurrency and an I/O deadline."""

    def __init__(
        self,
        max_concurrency: int,
        timeout_seconds: float = SEARCH_OPERATION_SLA_SECONDS,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be greater than or equal to 1")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        self._limiter = CapacityLimiter(max_concurrency)
        self._timeout_seconds = float(timeout_seconds)

    @property
    def max_concurrency(self) -> int:
        return int(self._limiter.total_tokens)

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    async def run(
        self,
        function: Callable[P, R],
        *args: P.args,
        trace_id: str | None = None,
        **kwargs: P.kwargs,
    ) -> R:
        operation = partial(function, *args, **kwargs)
        monitoring = current_monitoring()
        queued_at = perf_counter()

        def call() -> R:
            if monitoring is None:
                return operation()
            monitoring.queue_duration.observe(perf_counter() - queued_at)
            monitoring.workers_active.inc()
            try:
                return operation()
            finally:
                monitoring.workers_active.dec()

        with search_operation_deadline(self._timeout_seconds, request_id=trace_id):
            return await to_thread.run_sync(
                call,
                limiter=self._limiter,
                abandon_on_cancel=False,
            )
