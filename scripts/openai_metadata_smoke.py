import argparse
import json
from pathlib import Path

from app.chart_interpretation.adapters.openai_metadata import (
    OpenAIChartMetadataExtractor,
)
from app.contracts.search import AnalysisSearchRequest
from app.core.config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Smoke-test OpenAI chart metadata extraction."
    )
    parser.add_argument("image_path", help="Path to a chart screenshot image.")
    parser.add_argument("--prompt", default=None, help="Optional prompt text context.")
    args = parser.parse_args()

    image_path = Path(args.image_path)
    if not image_path.exists():
        raise SystemExit(f"image file does not exist: {image_path}")

    settings = get_settings()
    if not settings.openai_api_key:
        raise SystemExit("OPENAI_API_KEY is required")

    extractor = OpenAIChartMetadataExtractor(
        api_key=settings.openai_api_key,
        model=settings.openai_metadata_model,
        timeout_seconds=settings.openai_request_timeout_seconds,
        default_timezone=settings.openai_metadata_timezone,
    )
    request = AnalysisSearchRequest(
        request_id="openai-metadata-smoke",
        prompt_text=args.prompt,
    )
    metadata = extractor.extract(
        request=request,
        image_bytes=image_path.read_bytes(),
        image_filename=image_path.name,
    )

    print(
        json.dumps(
            {
                "symbol": metadata.symbol,
                "exchange": metadata.exchange,
                "interval": metadata.interval.value if metadata.interval else None,
                "date_range": (
                    {
                        "start_time": metadata.date_range.start_time.isoformat(),
                        "end_time": metadata.date_range.end_time.isoformat(),
                    }
                    if metadata.date_range
                    else None
                ),
                "chart_type": metadata.chart_type,
                "confidence": metadata.confidence,
                "uncertain_fields": list(metadata.uncertain_fields),
                "visible_time_ticks": list(metadata.visible_time_ticks),
                "date_range_is_inferred": metadata.date_range_is_inferred,
                "date_range_inference_reason": metadata.date_range_inference_reason,
                "missing_fields": metadata.missing_fields,
                "warnings": [
                    {
                        "code": warning.code.value,
                        "message": warning.message,
                    }
                    for warning in metadata.warnings
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
