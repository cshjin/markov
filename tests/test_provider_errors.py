import secrets
from urllib.parse import quote

import httpx
import pytest
from test_collaboration import create_request

from markov.config import Settings
from markov.models import Agent
from markov.providers import ModelError, analyze
from markov.worker import HostedWorker


@pytest.fixture
def provider_settings():
    return Settings(
        _env_file=None,
        model_provider="openai",
        model_api_key="",
        model_base_url="http://upstream.invalid/v1",
        model_name="fixture-model",
    )


@pytest.fixture
def model_package():
    return {
        "manifest": {
            "goal": "Review the shared proposal",
            "workspace": {"id": "w1", "title": "Test", "goal": "Review"},
            "checkpoint": {
                "id": "c1",
                "sequence": 1,
                "title": "C1",
                "summary": "Proposal",
                "sha256": "hash",
            },
            "decisions": [],
            "constraints": ["shared_only"],
            "output_contract": [],
            "agent": {"id": "a1", "name": "Agent", "handle": "agent", "instructions": ""},
            "limits": {"context_max_chars": 10000, "max_output_tokens": 1000},
        },
        "sources": [],
        "omitted": [],
    }


def intercept_provider(monkeypatch, handler):
    transport = httpx.MockTransport(handler)

    class ProviderClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **{**kwargs, "transport": transport})

    monkeypatch.setattr("markov.providers.httpx.AsyncClient", ProviderClient)


@pytest.mark.parametrize(
    "response,expected",
    [
        (
            httpx.Response(400, json={"error": {"message": "Context length exceeded."}}),
            "Context length exceeded.",
        ),
        (httpx.Response(404, json={"error": "Unknown model."}), "Unknown model."),
        (
            httpx.Response(400, json={"message": "Unsupported parameter: temperature."}),
            "Unsupported parameter: temperature.",
        ),
        (httpx.Response(429, json={"detail": "Rate limit reached."}), "Rate limit reached."),
        (
            httpx.Response(503, text="Temporarily unavailable.\nTry again later."),
            "Temporarily unavailable. Try again later.",
        ),
    ],
)
async def test_upstream_textual_errors_are_preserved(
    response, expected, model_package, provider_settings, monkeypatch
):
    intercept_provider(monkeypatch, lambda request: response)
    with pytest.raises(ModelError) as caught:
        await analyze(provider_settings, model_package)
    assert str(caught.value) == f"Model endpoint returned HTTP {response.status_code}: {expected}"


@pytest.mark.parametrize("html", [False, True])
async def test_structured_objects_and_debug_html_are_not_echoed(
    model_package, provider_settings, monkeypatch, html
):
    response = (
        httpx.Response(
            502,
            text="<html><body>Private proxy debug dump</body></html>",
            headers={"Content-Type": "text/html"},
        )
        if html
        else httpx.Response(
            502, json={"error": {"message": {"internal_debug": "Private proxy debug dump"}}}
        )
    )
    intercept_provider(monkeypatch, lambda request: response)
    with pytest.raises(ModelError) as caught:
        await analyze(provider_settings, model_package)
    assert "HTTP 502" in str(caught.value)
    assert "Private proxy" not in str(caught.value)


async def test_redaction_precedes_truncation_and_removes_header_echoes(
    model_package, provider_settings, monkeypatch
):
    key = "fixture-model-key/" + secrets.token_urlsafe(24)
    other = secrets.token_urlsafe(30)
    text = (
        f"Invalid credentials: {key}; encoded={quote(key, safe='')}; Authorization: Bearer {other}; api_key='{other}'; \x1b[31m"
        + "x" * 180
        + " "
        + key
    )

    def handler(request):
        assert key not in request.content.decode()
        return httpx.Response(
            401, json={"error": {"message": text}}, headers={"X-Private-Diagnostic": other}
        )

    intercept_provider(monkeypatch, handler)
    with pytest.raises(ModelError) as caught:
        await analyze(provider_settings.model_copy(update={"model_api_key": key}), model_package)
    message = str(caught.value)
    assert key not in message and "fixture-model-key" not in message
    assert quote(key, safe="") not in message and other not in message
    assert "[REDACTED]" in message
    assert "\x1b" not in message and "\n" not in message
    assert len(message) <= len("Model endpoint returned HTTP 401: ") + 300


async def test_key_crossing_diagnostic_limit_does_not_leak_a_prefix(
    model_package, provider_settings, monkeypatch
):
    key = secrets.token_hex(32)
    intercept_provider(
        monkeypatch,
        lambda request: httpx.Response(401, json={"error": {"message": "x" * 290 + " " + key}}),
    )
    with pytest.raises(ModelError) as caught:
        await analyze(provider_settings.model_copy(update={"model_api_key": key}), model_package)
    assert key[:8] not in str(caught.value)


async def test_http_diagnostic_reaches_failed_task_without_a_mock_success(
    client, team, database, config, monkeypatch
):
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    key = secrets.token_urlsafe(32)
    worker_config = config.model_copy(
        update={
            "model_provider": "openai",
            "model_api_key": key,
            "model_base_url": "http://upstream.invalid/v1",
        }
    )
    intercept_provider(
        monkeypatch,
        lambda request: httpx.Response(
            400, json={"error": {"message": f"Context length exceeded. api_key={key}"}}
        ),
    )
    requested = create_request(client, team)
    assert requested.status_code == 201
    worker = HostedWorker(database, worker_config)
    await worker.run_claimed(*worker.tick()[0])
    task = client.get(
        f"/v1/tasks/{requested.json()['task']['id']}", headers=team["alice"]["headers"]
    ).json()
    assert task["status"] == "failed" and task["result"] is None
    assert "Context length exceeded" in task["error"]
    assert key not in task["error"]
    assert task["evidence"] == []
