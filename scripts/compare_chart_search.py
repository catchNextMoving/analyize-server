"""Compare the same multipart V2 request in two local checkouts, including the actual result candles."""

import argparse
import base64
import html
import json
import math
import mimetypes
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4


def run_worker():
    from dotenv import load_dotenv
    from fastapi.testclient import TestClient

    job = json.load(sys.stdin)
    sys.path.insert(0, job["checkout"])
    load_dotenv(job["env"], override=False)
    os.environ.update(
        APP_ENV="local",
        SEARCH_REPOSITORY_BACKEND="postgres",
        METADATA_EXTRACTOR_BACKEND="local_ocr",
        SEARCH_INTENT_RESOLVER_BACKEND="heuristic",
    )
    from app.core.config import Settings, get_settings

    index_root = os.environ.get(
        "SEARCH_WINDOW_INDEX_ROOT", getattr(Settings, "search_window_index_root", None)
    )
    if index_root:
        # Both workers resolve the same read index even when their checkouts are separate.
        os.environ["SEARCH_WINDOW_INDEX_ROOT"] = str(
            (Path(job["index_base"]) / index_root).resolve()
        )
    from app.adapters.postgres import PostgresConnectionFactory
    from app.main import create_app
    from app.similarity_search.adapters.postgres_rows import (
        _fetch_candidate_candles_batch,
    )

    parts = {"request": (None, json.dumps(job["request"]), "application/json")}
    if job["image"]:
        path = Path(job["image"])
        parts["image"] = (
            path.name,
            path.read_bytes(),
            mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        )
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        start = perf_counter()
        response = client.post("/api/v1/searches", files=parts)
        elapsed = perf_counter() - start
    try: data = response.json()  # fmt: skip # noqa: E701
    except ValueError: data = {"status": "failed", "error": {"code": f"HTTP_{response.status_code}"}}  # fmt: skip # noqa: E701
    data["measured_seconds"] = elapsed
    data["http_status"] = response.status_code
    rows = data.get("results", [])
    if rows:
        factory = PostgresConnectionFactory(get_settings())
        try:
            with factory.connect() as connection:
                listings = connection.execute(
                    "select id,listing_id from market_symbol where listing_id=any(%s)",
                    ([r["candidateListing"]["listingId"] for r in rows],),
                ).fetchall()
                ids = {r["listing_id"]: r["id"] for r in listings}
                windows = [
                    dict(
                        market_symbol_id=ids[r["candidateListing"]["listingId"]],
                        interval_code=r["interval"],
                        window_start_time=datetime.fromisoformat(r["start_time"]),
                        window_end_time=datetime.fromisoformat(r["end_time"]),
                    )
                    for r in rows
                ]
                for result, bars in zip(
                    rows,
                    _fetch_candidate_candles_batch(
                        connection, windows, completed_only=True
                    ),
                    strict=True,
                ):
                    result["preview"] = [
                        [b.open, b.high, b.low, b.close, b.quote_volume] for b in bars
                    ]
        finally:
            factory.close()
    Path(job["destination"]).write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


def chart(bars):
    if not bars: return ""  # fmt: skip # noqa: E701
    values = [[math.log(v) for v in bar[:4]] for bar in bars]
    floor_price, ceiling_price = min(b[2] for b in values), max(b[1] for b in values)
    step = 340 / len(values)

    def y(v): return 90 - 84 * (v - floor_price) / (ceiling_price - floor_price) if ceiling_price > floor_price else 48  # fmt: skip # noqa: E701

    parts = []
    for i, (opening, high, low, closing) in enumerate(values):
        x = 6 + (i + 0.5) * step
        color = "#087963" if closing >= opening else "#b74244"
        parts.append(
            f'<path stroke="{color}" d="M{x:.2f} {y(high):.2f}V{y(low):.2f}"/><rect fill="{color}" x="{x - step * 0.31:.2f}" y="{min(y(opening), y(closing)):.2f}" width="{step * 0.62:.2f}" height="{max(1, abs(y(opening) - y(closing))):.2f}"/>'
        )
    volumes = [bar[4] for bar in bars]
    peak = max((v for v in volumes if v is not None), default=None)
    height = 98 if peak is None else 128
    if peak is not None:
        for i, volume in enumerate(volumes):
            x = 6 + (i + 0.5) * step
            if volume is None:
                parts.append(
                    f'<path stroke="#b74244" d="M{x:.2f} 122v3"><title>거래대금 결측</title></path>'
                )
            elif volume > 0:
                parts.append(
                    f'<path stroke="#71879e" stroke-width="{step * 0.65:.2f}" d="M{x:.2f} 125v-{29 * (volume / peak):.2f}"><title>거래대금 {volume:g}</title></path>'
                )
    detail = (
        "거래대금 자료 없음"
        if peak is None
        else "거래대금 0"
        if peak == 0
        else "하단 막대는 이 구간의 최대 거래대금 기준"
    )
    return (
        f'<svg role="img" aria-label="검색된 과거 캔들" viewBox="0 0 352 {height}">'
        + "".join(parts)
        + f"</svg><small>{detail}</small>"
    )


def panel(data, title):
    esc = html.escape
    if "status" not in data: return f"<section><h2>{title}</h2><pre>{esc(str(data))}</pre></section>"  # fmt: skip # noqa: E701
    parts = [
        f"<section><h2>{title}</h2><p>HTTP {data['http_status']} · {esc(data['status'])} · {data['measured_seconds']:.2f}초 · 결과 {len(data.get('results', []))}개</p>"
        f"<p>{esc(str(data.get('query_source') or ''))}</p>"
    ]
    warnings = ", ".join(w["code"] for w in data.get("warnings", []))
    if warnings: parts.append(f"<p>{esc(warnings)}</p>")  # fmt: skip # noqa: E701
    error = data.get("error") or {}
    if error.get("code"): parts.append(f"<p>{esc(error['code'])}</p>")  # fmt: skip # noqa: E701
    if data.get("missing_fields"): parts.append(f"<p>필요한 입력 · {esc(', '.join(data['missing_fields']))}</p>")  # fmt: skip # noqa: E701
    points = (data.get("input_pattern") or {}).get("points", [])
    if points:
        ys = [float(p["y"]) for p in points]
        bottom, top = min(ys), max(ys)
        xy = " ".join(
            f"{6 + 340 * i / max(1, len(ys) - 1):.2f},{90 - 84 * (v - bottom) / (top - bottom) if top > bottom else 48:.2f}"
            for i, v in enumerate(ys)
        )
        parts.append(
            f'<article><b>해석된 입력 곡선 · {len(points)}점</b><svg viewBox="0 0 352 98"><polyline fill="none" stroke="#295480" stroke-width="2" points="{xy}"/></svg></article>'
        )
    for r in data.get("results", []):
        market = r["candidateListing"].get("marketType") or ""
        parts.append(
            f"<article><b>{r['rank']}위 · {esc(r['symbol'])} {esc(market)}</b><small>{esc(r['interval'])} · {len(r['preview'])}봉 · 엔진 점수 {r['score']:.6f}</small>"
            f"<small>{esc(r['start_time'])} ~ {esc(r['end_time'])}</small>{chart(r['preview'])}</article>"
        )
    return "".join(parts) + "</section>"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="Unmodified engine checkout")
    parser.add_argument("--env-file", type=Path, help="Local search DB configuration")
    parser.add_argument("--image", type=Path)
    parser.add_argument("--request", type=Path, help="AnalysisSearchRequest JSON")
    parser.add_argument("--prompt")
    parser.add_argument("--symbol")
    parser.add_argument("--interval")
    parser.add_argument("--output", type=Path, default=Path("chart-comparison.html"))
    args = parser.parse_args()
    current = Path(__file__).resolve().parents[1]
    common = Path(
        subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=current,
            text=True,
        ).strip()
    ).parent
    baseline = (
        args.baseline or common / "build/worktrees/chart-shape-baseline"
    ).resolve()
    if not (baseline/"app/main.py").is_file() or baseline==current: parser.error("Supply a separate baseline checkout with --baseline")  # fmt: skip # noqa: E701
    request = (
        json.loads(args.request.read_text(encoding="utf-8-sig")) if args.request else {}
    )
    request.setdefault("request_id", str(uuid4()))
    request.setdefault("search_pipeline_version", "v2")
    request.setdefault("search_options", {}).setdefault(
        "search_profile", "fixed_window"
    )
    for field, value in (
        ("prompt_text", args.prompt),
        ("symbol", args.symbol),
        ("interval", args.interval),
    ):
        if value: request[field]=value  # fmt: skip # noqa: E701
    if not args.image and not args.request: parser.error("Pass --image or --request")  # fmt: skip # noqa: E701
    with tempfile.TemporaryDirectory() as directory:
        panels = []
        for name, checkout in (("기존", baseline), ("개선", current)):
            target = Path(directory) / f"{len(panels)}.json"
            job = dict(
                checkout=str(checkout),
                index_base=str(current),
                env=str((args.env_file or common / ".env").resolve()),
                request=request,
                image=str(args.image.resolve()) if args.image else None,
                destination=str(target),
            )
            subprocess.run(
                [sys.executable, "-I", str(Path(__file__).resolve()), "--worker"],
                cwd=checkout,
                input=json.dumps(job),
                text=True,
                check=True,
            )
            panels.append(panel(json.loads(target.read_text(encoding="utf-8")), name))
    style = "body{margin:24px auto;max-width:1080px;padding:0 12px;color:#192d3b;background:#f6f8fa;font:16px system-ui}main{display:grid;grid-template-columns:1fr 1fr;gap:16px}article{background:white;padding:12px;margin:10px 0;border:1px solid #dae3e9;border-radius:8px}small{display:block;margin:4px 0;color:#4c6475}svg{width:100%;height:auto}pre{white-space:pre-wrap;word-break:break-word}section{min-width:0}"
    original = ""
    if args.image:
        mime = mimetypes.guess_type(args.image.name)[0]
        if mime in {"image/png", "image/jpeg", "image/webp"}:
            encoded = base64.b64encode(args.image.read_bytes()).decode("ascii")
            original = f'<details open><summary>입력 원본</summary><img alt="입력 차트" style="max-width:100%;max-height:320px" src="data:{mime};base64,{encoded}"></details>'
    args.output.write_text(
        '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>검색 결과 비교</title><style>'
        + style
        + "</style><h1>검색 결과 비교</h1>"
        + original
        + "<main>"
        + "".join(panels)
        + "</main></html>",
        encoding="utf-8",
    )
    print(args.output.resolve())


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]: run_worker()  # fmt: skip # noqa: E701
    else: main()  # fmt: skip # noqa: E701
