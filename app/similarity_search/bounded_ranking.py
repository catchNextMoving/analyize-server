"""Select exact diverse V2 results from a finite pool with admissible score bounds."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from heapq import heappop, heappush
from math import inf

from app.core.deadline import remaining_timeout_seconds
from app.market_data.models import Candle
from app.similarity_search.diversity import windows_overlap
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking_models import RankedCandidate


@dataclass(frozen=True)
class WindowSeries:
    identity: tuple
    candles: list[Candle]
    size: int
    materialize: Callable[[int], CandidateSegment | None]
    starts: Sequence[int]
    bounds: Sequence[float]


@dataclass
class BoundedWindowPool:
    series: list[WindowSeries]

    def __len__(self): return sum(len(s.starts) for s in self.series)  # fmt: skip

    def select(
        self,
        score: Callable[[CandidateSegment], RankedCandidate],
        sort_key: Callable,
        limit: int,
    ) -> list[RankedCandidate]:
        # The public score is rounded to six decimals. Inspect all potential ties
        # before deciding by the canonical distance and candidate ID.
        queue = []

        def enqueue_bound(j, position):
            series = self.series[j]
            if position < len(series.starts):
                start = series.starts[position]
                heappush(
                    queue,
                    (-float(series.bounds[start]) - 1.01e-6, -inf, "", j, position),
                )

        # Each sorted series contributes just its best unresolved start. Exact
        # keys re-enter this same queue and compete against every series head.
        for j in range(len(self.series)): enqueue_bound(j, 0)  # fmt: skip # noqa: E701
        results = []
        chosen = {}
        while queue and len(results) < limit:
            remaining_timeout_seconds(1.0)
            _, distance, _, j, position = heappop(queue)
            series = self.series[j]
            i = int(series.starts[position])
            if distance == -inf: enqueue_bound(j, position + 1)  # fmt: skip # noqa: E701
            start = series.candles[i].open_time
            end = series.candles[i + series.size - 1].close_time
            existing = chosen.setdefault(series.identity, [])
            if any(windows_overlap(start, end, a, b) for a, b in existing): continue  # fmt: skip # noqa: E701
            candidate = series.materialize(i)
            if candidate is None: continue  # fmt: skip # noqa: E701
            ranked = score(candidate)
            if distance == -inf:
                # Store only the exact key. Rematerializing the winners costs at
                # most limit scores and bounds memory even if every score ties.
                heappush(queue, (*sort_key(ranked), j, position))
                continue
            results.append(replace(ranked, rank=len(results) + 1))
            existing.append((start, end))
        return results
