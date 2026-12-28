"""MCP tools. None of them accepts or returns a secret value."""

from __future__ import annotations

import json
import os
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from .store import Entry, InvalidName, SecretStore, validate_name

INSTRUCTIONS = """\
tinysecret holds secrets (API keys, passwords) as files that other containers mount.
You can never read or write a secret's value, and you must never ask the user to paste a
secret into the chat. Instead:
1. call request_secret with an UPPER_SNAKE_CASE name, a short note saying what it is for,
   and requested_by (the app or project that needs it);
2. tell the user to open the tinysecret page on their phone and fill it in;
3. call check_secret (or list_secrets) to confirm it is "set" before continuing.
Containers read a secret from the file /secrets/<NAME>. To give a container a secret, adapt the
"compose" snippet from check_secret or request_secret: it mounts only that file, read-only. The
<NAME>_FILE variable in it is an example; use the variable the app documents for reading a value
from a file. If "compose" is null, ask the user which folder on the host holds the secrets.
Only start the container once the secret is "set", and restart it after a value changes.
Never print or read the file's contents.
"""


class SecretInfo(BaseModel):
    """Metadata about one secret. There is deliberately no value field."""

    name: str
    status: Literal["set", "waiting", "missing"]
    note: str = ""
    requested_by: str = ""
    requested_at: str | None = None
    updated_at: str | None = None
    path: str  # inside a container
    host_path: str | None = None  # on the Docker host; None if HOST_SECRETS_DIR is not configured


class SecretDetail(SecretInfo):
    compose: str | None = None


class SecretList(BaseModel):
    secrets: list[SecretInfo]


class RequestResult(SecretDetail):
    changed: bool
    message: str


def _check(name: str) -> str:
    try:
        return validate_name(name)
    except InvalidName as e:
        raise ToolError(str(e)) from None


def _compose(name: str, host_path: str, gid: int) -> str:
    """Compose YAML that mounts one secret file read-only."""
    source = json.dumps(host_path.replace("$", "$$"), ensure_ascii=False)  # $$ = literal $ in Compose
    group = f'    group_add: ["{gid}"]  # lets a non-root app read the file\n' if gid else ""
    # create_host_path: false, or Docker would create a folder where a missing file should go.
    return f"""\
services:
  your-app:
    environment:
      {name}_FILE: /secrets/{name}  # use the variable name your app documents
{group}    volumes:
      - type: bind
        source: {source}
        target: /secrets/{name}
        read_only: true
        bind:
          create_host_path: false
"""


def build_mcp(store: SecretStore, public_url: str = "", host_secrets_dir: str = "") -> MCPServer:
    gid = os.getgid() if store.pgid is None else store.pgid

    def info(e: Entry) -> SecretInfo:
        host_path = f"{host_secrets_dir}/{e.name}" if host_secrets_dir else None
        return SecretInfo(**e.public(), path=f"/secrets/{e.name}", host_path=host_path)

    def detail(e: Entry) -> SecretDetail:
        i = info(e)
        compose = _compose(e.name, i.host_path, gid) if i.host_path else None
        return SecretDetail(**i.model_dump(), compose=compose)

    mcp = MCPServer(name="tinysecret", instructions=INSTRUCTIONS)
    where = f"Ask the user to open {public_url} and fill it in." if public_url \
        else "Ask the user to open the tinysecret page and fill it in."

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
    def list_secrets() -> SecretList:
        """List all secrets with status ("set" or "waiting"), note and requested_by. Never includes values."""
        return SecretList(secrets=[info(e) for e in store.list()])

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
    def check_secret(name: str) -> SecretDetail:
        """Check one secret. status is "set", "waiting" (requested, not filled in yet) or "missing". Also returns the file's path and a Docker Compose snippet for using it. Never includes the value."""
        _check(name)
        entry = store.get(name)
        if entry is None:
            return SecretDetail(name=name, status="missing", path=f"/secrets/{name}")
        return detail(entry)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
    def request_secret(name: str, note: str = "", requested_by: str = "") -> RequestResult:
        """Ask the user for a secret. Creates a "waiting" entry shown at the top of the
        tinysecret page. Never overwrites a value that is already set. Also returns the file's
        path and a Docker Compose snippet for using it.

        name: UPPER_SNAKE_CASE, letters/digits/underscores only (e.g. NORDVPN_USER).
        note: what it is and where the user can find it (e.g. "NordVPN service username, Nord dashboard > Manual setup").
        requested_by: the app or project asking (e.g. "gluetun").
        """
        _check(name)
        entry, changed = store.request(name, note, requested_by)
        msg = f"Waiting for the user. {where}" if changed else "Already set. Nothing changed."
        return RequestResult(**detail(entry).model_dump(), changed=changed, message=msg)

    return mcp
