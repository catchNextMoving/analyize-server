from hashlib import sha256

import pytest

from app.core.canonical import (
    canonical_json,
    canonical_json_hash,
    canonical_payload_hash,
)


def test_canonical_json_is_stable_and_preserves_unicode() -> None:
    value = {"z": 1, "한글": "값", "nested": {"b": 2, "a": 1}}

    assert canonical_json(value) == '{"nested":{"a":1,"b":2},"z":1,"한글":"값"}'


def test_canonical_json_hash_uses_utf8_sha256() -> None:
    serialized = canonical_json({"answer": 42})

    assert (
        canonical_json_hash({"answer": 42})
        == sha256(serialized.encode("utf-8")).hexdigest()
    )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_canonical_json_rejects_non_finite_numbers(value: float) -> None:
    with pytest.raises(ValueError, match="Out of range float values"):
        canonical_json({"value": value})


def test_canonical_payload_hash_includes_image_digest() -> None:
    image_bytes = b"chart-image"

    payload_hash, image_hash = canonical_payload_hash(
        {"top_k": 10}, image_bytes=image_bytes
    )

    assert image_hash == sha256(image_bytes).hexdigest()
    assert payload_hash == canonical_json_hash(
        {"payload": {"top_k": 10}, "image_sha256": image_hash}
    )


def test_canonical_payload_hash_changes_when_image_changes() -> None:
    first_hash, _ = canonical_payload_hash({"top_k": 10}, image_bytes=b"first")
    second_hash, _ = canonical_payload_hash({"top_k": 10}, image_bytes=b"second")

    assert first_hash != second_hash
