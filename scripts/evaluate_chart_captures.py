"""Replay locally collected mobile screenshots with their independently checked labels.

Run from the repository root: python -m scripts.evaluate_chart_captures [corpus_dir]
The local corpus contains lists of labeled charts and negative controls, their
images, and the exchanges selected for the benchmark.
"""

import argparse
import hashlib
import json
from collections import Counter
from contextlib import nullcontext
from pathlib import Path

from app.application.bootstrap import build_analysis_service
from app.contracts.search import AnalysisSearchRequest, SearchResultsRequest


def request_payload(case, negative):
    payload = {
        "request_id": case["sha256"][:32],
        "search_options": {"search_profile": "fixed_window"},
    }
    if negative:
        payload.update(
            symbol="BTCUSDT",
            interval="1h",
            date_range={
                "start_time": "2024-01-01T00:00:00Z",
                "end_time": "2024-01-03T00:00:00Z",
            },
        )
    return payload


def evaluate(service, data, case, negative):
    request = AnalysisSearchRequest.model_validate(request_payload(case, negative))
    filename = "BTCUSDT_1h.png" if negative else "chart.png"
    prepared = service.extract_input_pattern(request, data, filename)
    pattern = prepared.input_pattern
    warnings = [warning.code for warning in prepared.warnings]
    result = {
        "file": case["file"],
        "exchange": case.get("exchange"),
        "negative": negative,
        "status": prepared.status,
        "warnings": warnings,
    }
    if negative:
        result["pass"] = (
            prepared.status == "needs_clarification"
            and prepared.missing_fields == ["image"]
            and "image_replacement_required" in warnings
            and pattern is None
            and prepared.search_context is None
        )
        return result
    source = pattern.source_chart if pattern else None
    result.update(
        expected=[case["symbol"], case["interval"]],
        symbol=source.symbol if source else None,
        interval=source.interval if source else None,
        points=pattern.point_count if pattern else 0,
        results_status=None,
        result_count=0,
    )
    if pattern and prepared.search_context and prepared.effective_search_options:
        completion = service.search_results(
            SearchResultsRequest(
                request_id=request.request_id,
                input_pattern=pattern,
                search_context=prepared.search_context,
                search_options=prepared.effective_search_options,
            )
        )
        result["results_status"] = completion.status
        if completion.result_set:
            result["result_count"] = len(completion.result_set.results)
    result["pass"] = (
        prepared.status == "ok"
        and result["expected"] == [result["symbol"], result["interval"]]
        and result["points"] > 0
        and result["results_status"] == "ok"
        and result["result_count"] > 0
    )
    return result


def evaluate_http(client, data, case, negative):
    filename = "BTCUSDT_1h.png" if negative else "chart.png"
    response = client.post(
        "/api/v1/searches",
        data={"request": json.dumps(request_payload(case, negative))},
        files={"image": (filename, data, "image/png")},
    )
    body = response.json()
    query = body.get("query") or {}
    matches = body.get("results") or []
    warnings = [warning["code"] for warning in body.get("warnings", [])]
    result = {
        "exchange": case.get("exchange"),
        "file": case["file"],
        "negative": negative,
        "sha256": case["sha256"],
        "http": response.status_code,
        "status": body.get("status"),
        "warnings": warnings,
        "result_count": len(matches),
        "first_match": matches[0].get("chart_data_ref") if matches else None,
        "symbol": query.get("symbol"),
        "interval": query.get("interval"),
    }
    if negative:
        valid = (
            result["status"] == "needs_clarification"
            and body.get("missing_fields") == ["image"]
            and "image_replacement_required" in warnings
            and not matches
            and body.get("input_pattern") is None
            and body.get("search_context") is None
        )
    else:
        result["expected"] = [case["symbol"], case["interval"]]
        valid = (
            result["status"] == "ok"
            and result["expected"] == [result["symbol"], result["interval"]]
            and len(matches) > 0
        )
    result["pass"] = response.status_code == 200 and valid
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "corpus", type=Path, nargs="?", default=Path("testImg/chart-captures")
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help="Replay multipart uploads through the integrated FastAPI endpoint using the configured market repository.",
    )
    args = parser.parse_args()
    if args.http:
        from fastapi.testclient import TestClient

        from app.main import create_app

        context = TestClient(create_app())
        replay = evaluate_http
    else:
        context = nullcontext(build_analysis_service())
        replay = evaluate
    with context as service: return audit_corpus(args.corpus, service, replay)  # fmt: skip # noqa: E701


def audit_corpus(corpus, service, replay):
    seen = set()
    passed = Counter()
    collected = Counter()
    wrong_metadata = 0
    accepted_controls = 0
    failed = 0
    for manifest, negative in [("cases.json", False), ("negative.json", True)]:
        for case in json.loads((corpus / manifest).read_text(encoding="utf8")):
            folder = "controls" if negative else "charts"
            data = (corpus / folder / case["file"]).read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest != case["sha256"] or digest in seen:
                raise ValueError(f"Changed or duplicate capture: {case['file']}")
            seen.add(digest)
            result = replay(service, data, case, negative)
            group = "negative" if negative else case["exchange"]
            collected[group] += 1
            if result["pass"]:
                passed[group] += 1
            else:
                failed += 1
                if negative and result["status"] == "ok": accepted_controls += 1  # fmt: skip # noqa: E701
                elif (
                    not negative
                    and result["status"] == "ok"
                    and result["expected"] != [result["symbol"], result["interval"]]
                ):
                    wrong_metadata += 1
            print(json.dumps(result), flush=True)
    target = json.loads((corpus / "scope.json").read_text(encoding="utf8"))
    missing = {
        exchange: target["minimum_per_exchange"] - passed[exchange]
        for exchange in target["exchanges"]
        if passed[exchange] < target["minimum_per_exchange"]
    }
    print(
        json.dumps(
            {
                "collected": collected,
                "passed": passed,
                "failed": failed,
                "wrong_metadata": wrong_metadata,
                "accepted_controls": accepted_controls,
                "shortfall": missing,
            }
        ),
        flush=True,
    )
    return int(bool(failed or missing))


if __name__ == "__main__":
    raise SystemExit(main())
