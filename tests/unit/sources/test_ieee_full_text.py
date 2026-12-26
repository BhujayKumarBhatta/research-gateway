"""One-article contract with synthetic metadata, text and credentials only."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest
from mcp.client import Client
from typer.testing import CliRunner

from research_gateway.cli import app
from research_gateway.config import IeeeSettings, Settings
from research_gateway.mcp.server import create_mcp_server
from research_gateway.runtime import GatewayRuntime
from research_gateway.services.ieee import read_article
from research_gateway.sources.ieee_xplore import IeeeXploreAdapter

KEY = "fixture-key-private"
NUMBER = "8181"
META = {
    "article_number": NUMBER,
    "accessType": "Open Access",
    "doi": "10.1234/demo",
    "title": "Fixture paper",
}
BODY = b"""<article xmlns="urn:example">
<front><article-id pub-id-type="doi">10.1234/demo</article-id>
<abstract>Summary only</abstract></front>
<body><sec><title>Evaluation</title><p>We use <bold>four</bold> trials.</p>
<table><tr><td>Load</td><td>30</td></tr></table></sec></body></article>"""


def adapter(reply: httpx.Response, meta=None, **settings):
    def handle(request: httpx.Request):
        assert request.url.host == "ieeexploreapi.ieee.org"
        assert request.url.params["apikey"] == KEY
        if request.url.path == "/api/v1/search/articles":
            assert request.url.params["article_number"] == NUMBER
            assert "querytext" not in request.url.params
            return httpx.Response(200, json={"articles": [meta or META]})
        assert request.url.path == f"/api/v1/search/document/{NUMBER}/fulltext"
        assert dict(request.url.params) == {"format": "xml", "apikey": KEY}
        return reply

    config = {"enabled": True, "approval_status": "active", "api_key": KEY, **settings}
    return IeeeXploreAdapter(
        IeeeSettings.model_validate(config),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True),
    )


async def test_probe_and_read_are_distinct(caplog):
    caplog.set_level(logging.INFO)
    source = adapter(httpx.Response(200, content=BODY))
    async with source.client:
        probe = await read_article(source, NUMBER)
        assert probe["status"] == "available"
        assert probe["access_type"] == "Open Access"
        assert "text" not in probe and KEY not in json.dumps(probe)
        full = await read_article(source, NUMBER, check_only=False)
        assert "We use four trials." in full["text"]
        assert "Load" in full["text"] and "30" in full["text"]
        assert "Summary only" not in full["text"]
        assert full["total_chars"] == len(full["text"])
        assert full["next_offset"] is None
        first = await read_article(source, NUMBER, check_only=False, limit=7)
        second = await read_article(source, NUMBER, check_only=False, offset=first["next_offset"])
        assert first["text"] + second["text"] == full["text"]
        assert KEY not in caplog.text


@pytest.mark.parametrize(
    "code,status",
    [
        (401, "authentication_error"),
        (403, "access_denied"),
        (404, "unavailable"),
        (429, "rate_limit_error"),
        (503, "provider_error"),
        (302, "provider_error"),
    ],
)
async def test_no_redirect_no_credential_or_raw_error(code, status):
    reply = httpx.Response(code, headers={"location": "https://example.org"}, text=KEY)
    source = adapter(reply, meta={**META, "accessType": "Locked"})
    async with source.client:
        result = await read_article(source, NUMBER, check_only=False)
        assert result["status"] == status
        assert result["http_status"] == code
        assert result["access_type"] == "Locked"
        assert KEY not in json.dumps(result) and "text" not in result


@pytest.mark.parametrize(
    "body",
    [
        b"<html><body>Sign in</body></html>",
        b"<article><abstract>Only</abstract></article>",
        b"<article><body/></article>",
        b"<error>unavailable</error>",
        b"not xml",
        b'<!DOCTYPE article [<!ENTITY name "bad">]><article><body>&name;</body></article>',
        BODY.replace(b"10.1234/demo", b"10.1234/wrong"),
        BODY.replace(b"four", KEY.encode()),
        b"x" * (8 * 1024 * 1024 + 1),
    ],
)
async def test_invalid_full_text_is_never_reported_as_access(body):
    source = adapter(httpx.Response(200, content=body))
    async with source.client:
        result = await read_article(source, NUMBER, check_only=False)
        assert result["status"] == "provider_payload_error"
        assert "text" not in result and KEY not in json.dumps(result)


async def test_metadata_must_match_and_query_failures_are_distinct():
    source = adapter(httpx.Response(200, content=BODY), meta={**META, "article_number": "22"})
    async with source.client:
        result = await read_article(source, NUMBER)
        assert result["status"] == "provider_payload_error"
        assert result["stage"] == "metadata"


@pytest.mark.parametrize(
    "settings",
    [
        {"enabled": False},
        {"approval_status": "pending"},
        {"api_key": ""},
        {"base_url": "https://example.org"},
    ],
)
async def test_respect_configuration(settings):
    source = adapter(httpx.Response(200, content=BODY), **settings)
    async with source.client:
        result = await read_article(source, NUMBER)
        assert result["status"] == "configuration_error"


async def test_reject_bad_input_and_scrub_network_errors():
    def timeout(request):
        raise httpx.ReadTimeout(f"secret {KEY}", request=request)

    source = adapter(httpx.Response(200))
    await source.aclose()
    source.client = httpx.AsyncClient(transport=httpx.MockTransport(timeout))
    async with source.client:
        for number in ("1/2", "44?apikey=abc", "0", "", "4\n", "\uff14"):
            with pytest.raises(ValueError):
                await read_article(source, number)
        with pytest.raises(ValueError):
            await read_article(source, NUMBER, offset=-1)
        with pytest.raises(ValueError):
            await read_article(source, NUMBER, limit=99999999)
        result = await read_article(source, NUMBER)
        assert result["status"] == "provider_timeout" and KEY not in json.dumps(result)


async def test_mcp_read_only_no_local_output_or_db(tmp_path):
    runtime = GatewayRuntime.build(Settings(database={"path": tmp_path / "test.db"}))
    await runtime.sources.get("ieee_xplore").aclose()
    runtime.sources.add(adapter(httpx.Response(200, content=BODY)))
    try:
        async with Client(create_mcp_server(runtime)) as client:
            tools = (await client.list_tools()).tools
            tool = next(item for item in tools if item.name == "ieee_full_text")
            assert tool.annotations.read_only_hint and tool.annotations.open_world_hint
            result = await client.call_tool("ieee_full_text", {"article_number": NUMBER})
            assert result.structured_content["status"] == "available"
            assert "text" not in result.structured_content
            page = await client.call_tool(
                "ieee_full_text",
                {
                    "article_number": NUMBER,
                    "check_only": False,
                },
            )
            assert "four trials" in page.structured_content["text"]
        assert not (tmp_path / "test.db").exists()
    finally:
        await runtime.aclose()


def test_local_output_only_on_request(monkeypatch, tmp_path: Path):
    config = tmp_path / "local.toml"
    config.write_text(f'[ieee_xplore]\nenabled=true\napproval_status="active"\napi_key="{KEY}"')
    target = tmp_path / "one.txt"
    command = ["ieee-full-text", NUMBER, "--config", str(config)]
    monkeypatch.setattr(
        "research_gateway.cli.IeeeXploreAdapter",
        lambda _: adapter(httpx.Response(200, content=BODY)),
    )
    runner = CliRunner()
    check = runner.invoke(app, command)
    assert check.exit_code == 0 and json.loads(check.stdout)["status"] == "available"
    assert not target.exists()
    write = runner.invoke(app, [*command, "--output", str(target)])
    assert write.exit_code == 0 and "four trials" in target.read_text()
    assert "four trials" not in write.stdout and KEY not in write.stdout
    target.write_text("preserve")
    assert runner.invoke(app, [*command, "--output", str(target)]).exit_code != 0
    assert target.read_text() == "preserve"


@pytest.mark.parametrize(
    "body",
    [
        b"<full-text><section><title>Findings</title><p>Full response</p></section></full-text>",
        b"<article><body><p>Full response</p></body></article>",
        b"<document><full_text>Full response</full_text></document>",
    ],
)
async def test_verified_article_body_overrides_metadata_label(body):
    source = adapter(httpx.Response(200, content=body), meta={**META, "accessType": "Locked"})
    async with source.client:
        result = await read_article(source, NUMBER, check_only=False)
        assert result["status"] == "available"
        assert "Full response" in result["text"]


@pytest.mark.parametrize(
    "body",
    [
        b"<document><fulltext>Not authorized</fulltext></document>",
        b"<article><body><error>Access restricted</error></body></article>",
        b"<response><body>Invalid API key</body></response>",
        b"<document><article_number>123</article_number><body>No</body></document>",
        b"<article><body>One</body><body>Two</body></article>",
        b"<html><body>Login</body></html>",
    ],
)
async def test_reject_non_articles(body):
    source = adapter(httpx.Response(200, content=body))
    async with source.client:
        assert (await read_article(source, NUMBER))["status"] == "provider_payload_error"


async def test_denied_article_creates_no_file(tmp_path):
    path = tmp_path / "local.txt"
    source = adapter(httpx.Response(403, text="Restricted"), meta={**META, "accessType": "Locked"})
    async with source.client:
        result = await read_article(source, NUMBER, local_copy=path, check_only=False)
        assert result["status"] == "access_denied" and not path.exists()


@pytest.mark.parametrize(
    "reply,expected",
    [
        (httpx.Response(200, json={"total_records": 0, "articles": []}), "unavailable"),
        (
            httpx.Response(200, json={"articles": [{**META, "title": KEY}]}),
            "provider_payload_error",
        ),
        (httpx.Response(401, text=KEY), "authentication_error"),
        (httpx.Response(503), "provider_error"),
    ],
)
async def test_metadata_errors_skip_content_request(reply, expected):
    def handle(request):
        assert request.url.path == "/api/v1/search/articles"
        return reply

    source = IeeeXploreAdapter(
        IeeeSettings(enabled=True, api_key=KEY, approval_status="active"),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )
    async with source.client:
        result = await read_article(source, NUMBER)
        assert result["status"] == expected and result["stage"] == "metadata"
        assert KEY not in json.dumps(result)
