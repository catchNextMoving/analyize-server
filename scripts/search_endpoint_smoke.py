import argparse
import json
import os
from pathlib import Path

from app.core.config import get_settings
from app.domain.enums import CandleInterval, SearchProfile


def main() -> None:
    parser = argparse.ArgumentParser(description="Smoke-test the /api/v1/searches multipart endpoint.")
    parser.add_argument("image_path", help="Path to a chart screenshot image.")
    parser.add_argument("--prompt", default=None)
    parser.add_argument("--symbol", default=None)
    parser.add_argument("--interval", choices=[item.value for item in CandleInterval], default=None)
    parser.add_argument("--date-start", default=None, help="Date range start, ISO-8601.")
    parser.add_argument("--date-end", default=None, help="Date range end, ISO-8601.")
    parser.add_argument("--search-profile", choices=[SearchProfile.FIXED_WINDOW.value], default="fixed_window")
    parser.add_argument("--window-size", type=int, default=48)
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument("--repository-backend", default=None)
    parser.add_argument("--metadata-backend", default=None)
    parser.add_argument("--intent-backend", default=None)
    args = parser.parse_args()

    image_path = Path(args.image_path)
    if not image_path.exists():
        raise SystemExit(f"image file does not exist: {image_path}")

    _set_env("SEARCH_REPOSITORY_BACKEND", args.repository_backend)
    _set_env("METADATA_EXTRACTOR_BACKEND", args.metadata_backend)
    _set_env("SEARCH_INTENT_RESOLVER_BACKEND", args.intent_backend)
    get_settings.cache_clear()

    from fastapi.testclient import TestClient

    from app.main import create_app

    request = {
        "request_id": "search-endpoint-smoke",
        "prompt_text": args.prompt,
        "symbol": args.symbol,
        "interval": args.interval,
        "date_range": _date_range(args.date_start, args.date_end),
        "search_options": {
            "search_profile": args.search_profile,
            "window_size": args.window_size,
            "top_k": args.top_k,
        },
    }
    request = {key: value for key, value in request.items() if value is not None}

    client = TestClient(create_app())
    with image_path.open("rb") as image_file:
        response = client.post(
            "/api/v1/searches",
            data={"request": json.dumps(request, ensure_ascii=False)},
            files={"image": (image_path.name, image_file, _content_type(image_path))},
        )

    output = {
        "http_status": response.status_code,
        "request": request,
        "response": response.json(),
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))


def _set_env(name: str, value: str | None) -> None:
    if value is not None:
        os.environ[name] = value


def _date_range(start: str | None, end: str | None) -> dict[str, str] | None:
    if not start and not end:
        return None
    if not start or not end:
        raise SystemExit("--date-start and --date-end must be provided together")
    return {
        "start_time": start,
        "end_time": end,
    }


def _content_type(path: Path) -> str:
    if path.suffix.lower() in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if path.suffix.lower() == ".png":
        return "image/png"
    return "application/octet-stream"


if __name__ == "__main__":
    main()
