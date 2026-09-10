import argparse
import json
from datetime import datetime

from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import AnalysisSearchRequest, DateRange, SearchOptionRequest
from app.core.config import get_settings
from app.search_intent.adapters.openai_search_intent import OpenAISearchIntentResolver
from app.search_intent.resolution import (
    HeuristicSearchIntentResolver,
    SearchIntentResolver,
    resolution_from_payload,
)
from app.shared.enums import CandleInterval, SearchProfile


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Smoke-test natural-language search intent resolution."
    )
    parser.add_argument("prompt", help="Natural-language search prompt.")
    parser.add_argument("--backend", choices=("heuristic", "openai"), default=None)
    parser.add_argument("--symbol", default=None, help="Known request/metadata symbol.")
    parser.add_argument(
        "--interval", choices=[item.value for item in CandleInterval], default=None
    )
    parser.add_argument(
        "--date-start", default=None, help="Known date range start, ISO-8601."
    )
    parser.add_argument(
        "--date-end", default=None, help="Known date range end, ISO-8601."
    )
    parser.add_argument(
        "--search-profile",
        choices=[SearchProfile.FIXED_WINDOW.value],
        default="fixed_window",
    )

    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Show raw OpenAI errors/payloads for smoke testing.",
    )
    args = parser.parse_args()

    settings = get_settings()
    backend = args.backend or settings.search_intent_resolver_backend
    resolver = _resolver(backend, settings)
    date_range = _date_range(args.date_start, args.date_end)
    interval = CandleInterval(args.interval) if args.interval else None

    request = AnalysisSearchRequest(
        request_id="openai-search-intent-smoke",
        prompt_text=args.prompt,
        symbol=args.symbol,
        interval=interval,
        date_range=date_range,
        search_options=SearchOptionRequest(
            search_profile=SearchProfile(args.search_profile),
            top_k=args.top_k,
        ),
    )
    metadata = ExtractedChartMetadata(
        symbol=args.symbol,
        interval=interval,
        date_range=date_range,
        warnings=[],
    )
    if args.debug and isinstance(resolver, OpenAISearchIntentResolver):
        fallback = HeuristicSearchIntentResolver().resolve(
            request=request, metadata=metadata
        )
        payload = resolver._request_intent(fallback.request, fallback.metadata)
        resolution = resolution_from_payload(
            request=fallback.request,
            metadata=fallback.metadata,
            payload=payload,
        )
        raw_payload = payload
    else:
        resolution = resolver.resolve(request=request, metadata=metadata)
        raw_payload = None

    print(
        json.dumps(
            {
                "backend": backend,
                "raw_payload": raw_payload,
                "input": {
                    "prompt_text": request.prompt_text,
                    "symbol": request.symbol,
                    "interval": request.interval.value if request.interval else None,
                    "date_range": _dump_date_range(request.date_range),
                    "search_options": request.search_options.model_dump(mode="json"),
                },
                "resolved": {
                    "metadata": {
                        "symbol": resolution.metadata.symbol,
                        "interval": resolution.metadata.interval.value
                        if resolution.metadata.interval
                        else None,
                        "date_range": _dump_date_range(resolution.metadata.date_range),
                        "missing_fields": resolution.metadata.missing_fields,
                    },
                    "search_options": resolution.request.search_options.model_dump(
                        mode="json"
                    ),
                    "warnings": [
                        {
                            "code": warning.code.value,
                            "message": warning.message,
                        }
                        for warning in resolution.warnings
                    ],
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def _resolver(backend: str, settings) -> SearchIntentResolver:
    backend = backend.lower()
    if backend == "heuristic":
        return HeuristicSearchIntentResolver()
    if backend == "openai":
        if not settings.openai_api_key:
            raise SystemExit("OPENAI_API_KEY is required when --backend=openai")
        return OpenAISearchIntentResolver(
            api_key=settings.openai_api_key,
            model=settings.openai_intent_model,
            timeout_seconds=settings.openai_request_timeout_seconds,
            default_timezone=settings.openai_metadata_timezone,
        )
    raise SystemExit(f"unsupported backend: {backend}")


def _date_range(start: str | None, end: str | None) -> DateRange | None:
    if not start and not end:
        return None
    if not start or not end:
        raise SystemExit("--date-start and --date-end must be provided together")
    start_time = _parse_datetime(start)
    end_time = _parse_datetime(end)
    if end_time <= start_time:
        raise SystemExit("--date-end must be later than --date-start")
    return DateRange(start_time=start_time, end_time=end_time)


def _parse_datetime(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SystemExit(f"invalid ISO-8601 datetime: {value}") from exc


def _dump_date_range(date_range: DateRange | None) -> dict[str, str] | None:
    if date_range is None:
        return None
    return {
        "start_time": date_range.start_time.isoformat(),
        "end_time": date_range.end_time.isoformat(),
    }


if __name__ == "__main__":
    main()
