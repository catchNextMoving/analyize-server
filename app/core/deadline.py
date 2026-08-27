from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from math import isfinite
from time import monotonic


class SearchDeadlineExceeded(TimeoutError):
    """Raised before an I/O operation when the search time budget is exhausted."""


_search_deadline: ContextVar[float | None] = ContextVar("search_deadline", default=None)
_search_request_id: ContextVar[str | None] = ContextVar(
    "search_request_id", default=None
)


@contextmanager
def search_operation_deadline(
    timeout_seconds: float,
    *,
    request_id: str | None = None,
) -> Iterator[None]:
    if not isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a finite number greater than zero")
    deadline_token = _search_deadline.set(monotonic() + timeout_seconds)
    request_id_token = _search_request_id.set(request_id)
    try:
        yield
    finally:
        _search_request_id.reset(request_id_token)
        _search_deadline.reset(deadline_token)


def remaining_timeout_seconds(max_timeout_seconds: float) -> float:
    if not isfinite(max_timeout_seconds) or max_timeout_seconds <= 0:
        raise ValueError(
            "max_timeout_seconds must be a finite number greater than zero"
        )
    deadline = _search_deadline.get()
    if deadline is None:
        return float(max_timeout_seconds)
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise SearchDeadlineExceeded("search operation time budget is exhausted")
    return min(float(max_timeout_seconds), remaining)


def current_deadline() -> float | None:
    return _search_deadline.get()


def current_request_id() -> str | None:
    return _search_request_id.get()
