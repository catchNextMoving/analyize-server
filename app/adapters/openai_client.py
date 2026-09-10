from collections.abc import Callable
from threading import Lock
from typing import Any

from app.core.deadline import SearchDeadlineExceeded, remaining_timeout_seconds
from app.core.monitoring import observed_stage
from app.shared.external_io import ProviderError, ProviderTimeout, ProviderUnavailable


class OpenAIClient:
    """Owns one reusable OpenAI SDK client and its underlying HTTP connection pool."""

    def __init__(
        self,
        api_key: str,
        timeout_seconds: float,
        *,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._client_factory = client_factory
        self._client: Any | None = None
        self._lock = Lock()

    def open(self) -> Any:
        if self._client is not None:
            return self._client
        with self._lock:
            if self._client is None:
                factory = self._client_factory or _openai_factory()
                self._client = factory(
                    api_key=self._api_key,
                    timeout=self._timeout_seconds,
                )
        return self._client

    def close(self) -> None:
        with self._lock:
            client, self._client = self._client, None
        if client is not None:
            close = getattr(client, "close", None)
            if close is not None:
                close()

    @observed_stage("openai_request")
    def create_response(self, *, timeout_seconds: float, **kwargs: Any) -> Any:
        try:
            timeout = remaining_timeout_seconds(timeout_seconds)
            client = self.open()
            configured_client = client.with_options(timeout=timeout)
            return configured_client.responses.create(**kwargs)
        except SearchDeadlineExceeded as exc:
            raise ProviderTimeout(
                "OpenAI call exceeded the search time budget"
            ) from exc
        except ProviderError:
            raise
        except Exception as exc:
            translated = _translate_openai_error(exc)
            if translated is None:
                raise
            raise translated from exc


def _openai_factory() -> Callable[..., Any]:
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise ProviderUnavailable(
            "openai package is required for OpenAI providers"
        ) from exc
    return OpenAI


def _translate_openai_error(exc: Exception) -> ProviderError | None:
    if isinstance(exc, TimeoutError):
        return ProviderTimeout("OpenAI request timed out")
    try:
        from openai import APIError, APITimeoutError
    except ImportError:
        APIError = ()  # type: ignore[assignment,misc]
        APITimeoutError = ()  # type: ignore[assignment,misc]
    if isinstance(exc, APITimeoutError):
        return ProviderTimeout("OpenAI request timed out")
    if isinstance(exc, APIError):
        return ProviderUnavailable("OpenAI request failed")
    if isinstance(exc, OSError):
        return ProviderUnavailable("OpenAI transport failed")
    return None
