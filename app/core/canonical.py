import json
from hashlib import sha256
from typing import Any


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def canonical_json_hash(value: Any) -> str:
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()


def canonical_payload_hash(
    payload: Any,
    *,
    image_bytes: bytes | None = None,
) -> tuple[str, str | None]:
    image_hash = sha256(image_bytes).hexdigest() if image_bytes is not None else None
    normalized = {"payload": payload, "image_sha256": image_hash}
    return canonical_json_hash(normalized), image_hash
