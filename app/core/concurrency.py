from collections.abc import Callable
from functools import partial
from typing import ParamSpec, TypeVar

from anyio import CapacityLimiter, to_thread


P = ParamSpec("P")
R = TypeVar("R")


class SearchTaskRunner:
    """Runs blocking search pipeline work without blocking the ASGI event loop."""

    def __init__(self, max_concurrency: int) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be greater than or equal to 1")
        self._limiter = CapacityLimiter(max_concurrency)

    @property
    def max_concurrency(self) -> int:
        return int(self._limiter.total_tokens)

    async def run(
        self,
        function: Callable[P, R],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        call = partial(function, *args, **kwargs)
        return await to_thread.run_sync(call, limiter=self._limiter, abandon_on_cancel=False)
