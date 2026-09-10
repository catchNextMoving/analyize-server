import argparse
import json
from pathlib import Path

from app.chart_interpretation.metadata.chart_metadata_ocr import (
    extract_local_chart_metadata,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Smoke-test local OpenCV/OCR chart metadata extraction."
    )
    parser.add_argument("image_path")
    parser.add_argument("--timezone", default="Asia/Seoul")
    parser.add_argument("--debug-dir", default=".tmp/local_metadata_debug")
    args = parser.parse_args()

    image_path = Path(args.image_path)
    metadata = extract_local_chart_metadata(
        image_bytes=image_path.read_bytes(),
        default_timezone=args.timezone,
        debug_dir=args.debug_dir,
    )
    payload = {
        "symbol": metadata.symbol,
        "interval": metadata.interval.value if metadata.interval else None,
        "date_range": (
            {
                "start_time": metadata.date_range.start_time.isoformat(),
                "end_time": metadata.date_range.end_time.isoformat(),
            }
            if metadata.date_range
            else None
        ),
        "confidence": metadata.confidence,
        "symbol_candidates": [
            {
                "text": candidate.text,
                "confidence": candidate.confidence,
                "center": [candidate.center_x, candidate.center_y],
            }
            for candidate in metadata.symbol_candidates
        ],
        "interval_candidates": [
            {
                "text": candidate.text,
                "confidence": candidate.confidence,
                "center": [candidate.center_x, candidate.center_y],
            }
            for candidate in metadata.interval_candidates
        ],
        "visible_time_tick_candidates": [
            {
                "text": tick.raw_text,
                "timestamp": tick.timestamp.isoformat(),
                "confidence": tick.confidence,
                "center_x": tick.center_x,
            }
            for tick in metadata.visible_time_ticks
        ],
        "warnings": [
            {
                "code": warning.code.value,
                "message": warning.message,
            }
            for warning in metadata.warnings
        ],
        "debug_images": list(metadata.debug_images),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
