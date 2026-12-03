from __future__ import annotations

from types import SimpleNamespace

from mistralai_vibe_local_harness.vibe.adapters._provider_failure import (
    ProviderStreamError,
)
from mistralai_vibe_local_harness.vibe.adapters.mistral import _stream_error_event


def _error(body: str, status_code: int = 200) -> SimpleNamespace:
    return SimpleNamespace(
        body=body, raw_response=SimpleNamespace(status_code=status_code)
    )


def test_a_data_wrapped_error_event_is_translated() -> None:
    error = _error(
        '{"data": {"error": {"message": "upstream down", "raw_status_code": 503}}}'
    )

    translated = _stream_error_event(error)  # type: ignore[arg-type]

    assert isinstance(translated, ProviderStreamError)
    assert translated.status == 503
    assert "upstream down" in str(translated)


def test_a_flat_error_body_is_translated() -> None:
    # A nested unmarshaller can report the chunk's body without the SSE wrapper.
    error = _error(
        '{"error": {"object": "error", "message": "bad gateway",'
        ' "raw_status_code": 502}}'
    )

    translated = _stream_error_event(error)  # type: ignore[arg-type]

    assert isinstance(translated, ProviderStreamError)
    assert translated.status == 502
    assert "bad gateway" in str(translated)


def test_an_unreadable_error_body_falls_back_to_the_http_status() -> None:
    error = _error("<html>Bad gateway</html>", status_code=502)

    translated = _stream_error_event(error)  # type: ignore[arg-type]

    assert isinstance(translated, ProviderStreamError)
    assert translated.status == 502
    assert "HTTP 502" in str(translated)


def test_an_accepted_stream_with_no_error_body_stays_untranslated() -> None:
    error = _error("not an error", status_code=200)

    assert _stream_error_event(error) is None  # type: ignore[arg-type]
