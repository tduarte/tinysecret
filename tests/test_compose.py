"""The MCP tools tell an agent how to mount a secret, without revealing it."""

import pytest
from starlette.testclient import TestClient

from conftest import CANARY, PASSWORD, TOKEN, mcp_tool
from tinysecret.main import create_app


def _app(tmp_path, **kw):
    return create_app(secrets_dir=str(tmp_path / "s"), ui_password=PASSWORD, mcp_token=TOKEN, **kw)


def _call(app, tool, args):
    with TestClient(app, base_url="http://nas:8790") as c:
        return mcp_tool(c, tool, args)["structuredContent"]


def test_request_and_check_return_host_path_and_snippet(tmp_path):
    app = _app(tmp_path, host_secrets_dir="/mnt/pool/secrets/", pgid=568)
    with TestClient(app, base_url="http://nas:8790") as c:
        requested = mcp_tool(c, "request_secret", {"name": "DB_PASSWORD"})["structuredContent"]
        (app.store.dir / "DB_PASSWORD").write_text(CANARY)
        checked = mcp_tool(c, "check_secret", {"name": "DB_PASSWORD"})["structuredContent"]
        listed = mcp_tool(c, "list_secrets")["structuredContent"]["secrets"][0]
    assert checked["status"] == "set"
    for r in (requested, checked):
        assert r["host_path"] == "/mnt/pool/secrets/DB_PASSWORD"
        assert 'source: "/mnt/pool/secrets/DB_PASSWORD"' in r["compose"]
        assert "DB_PASSWORD_FILE: /secrets/DB_PASSWORD" in r["compose"]
        assert 'group_add: ["568"]' in r["compose"]
        assert "read_only: true" in r["compose"]
        # Otherwise Docker creates a folder where the missing secret file belongs.
        assert "create_host_path: false" in r["compose"]
        assert CANARY not in str(r)
    assert listed["host_path"] == "/mnt/pool/secrets/DB_PASSWORD"
    assert "compose" not in listed  # keep the list short


def test_snippet_escapes_compose_interpolation(tmp_path):
    r = _call(_app(tmp_path, host_secrets_dir='/mnt/a $b "c'), "request_secret", {"name": "K"})
    assert r["host_path"] == '/mnt/a $b "c/K'
    assert 'source: "/mnt/a $$b \\"c/K"' in r["compose"]


def test_no_snippet_without_host_dir(tmp_path):
    r = _call(_app(tmp_path), "request_secret", {"name": "K"})
    assert r["path"] == "/secrets/K" and r["host_path"] is None and r["compose"] is None


def test_no_snippet_for_missing_secret(tmp_path):
    r = _call(_app(tmp_path, host_secrets_dir="/mnt/s"), "check_secret", {"name": "NOPE"})
    assert r["status"] == "missing" and r["compose"] is None


@pytest.mark.parametrize("bad", ["secrets", "./secrets", "/mnt/a\nb"])
def test_host_dir_must_be_absolute(tmp_path, bad):
    with pytest.raises(ValueError, match="HOST_SECRETS_DIR"):
        _app(tmp_path, host_secrets_dir=bad)
