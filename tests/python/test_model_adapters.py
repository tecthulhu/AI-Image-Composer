"""SD WebUI client error classification (retryable vs terminal)."""

import io
from urllib import error

import pytest
from apps.worker import model_adapters
from apps.worker.adapters import http
from apps.worker.job_queue import RetryableJobError


def _call(monkeypatch, exc: Exception):
    def fake_urlopen(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(http.request, "urlopen", fake_urlopen)
    client = model_adapters.SdWebUiClient("http://sd.local:7860")
    client.txt2img(prompt="p", negative_prompt="", width=64, height=64, steps=1, cfg_scale=1.0)


def _http_error(code: int, body: bytes = b"detail") -> error.HTTPError:
    return error.HTTPError("http://sd.local", code, "err", {}, io.BytesIO(body))


@pytest.mark.parametrize(
    "exc",
    [
        error.URLError("connection refused"),
        TimeoutError("timed out"),
        ConnectionResetError("reset"),
        _http_error(503),
        _http_error(429),
    ],
)
def test_transient_failures_are_retryable(monkeypatch, exc: Exception) -> None:
    with pytest.raises(RetryableJobError):
        _call(monkeypatch, exc)


def test_client_errors_are_terminal(monkeypatch) -> None:
    with pytest.raises(RuntimeError) as raised:
        _call(monkeypatch, _http_error(400, b"bad sampler"))

    assert not isinstance(raised.value, RetryableJobError)
    assert "bad sampler" in str(raised.value)


def test_error_detail_is_bounded(monkeypatch) -> None:
    with pytest.raises(RuntimeError) as raised:
        _call(monkeypatch, _http_error(400, b"x" * 100_000))

    assert len(str(raised.value)) < model_adapters.MAX_ERROR_DETAIL_BYTES + 100
