"""Entry points exposed by the installed extrio command."""

import json
import tomllib
from pathlib import Path

import pytest

from extrio import user_cli


def test_quickstart_preview_has_no_side_effects(tmp_path, capsys):
    root = tmp_path / "new"
    assert user_cli.main(["quickstart", "--dry-run", "--no-web", "--data-dir", str(root)]) == 0
    assert json.loads(capsys.readouterr().out) == {"url": "http://127.0.0.1:8000", "web": None, "dataDir": str(root.resolve())}
    assert not root.exists()


@pytest.mark.parametrize("kind", ["json", "codex"])
def test_print_mcp_config(tmp_path, capsys, monkeypatch, kind):
    root = tmp_path / "new"
    monkeypatch.setenv("EXTRIO_API_TOKEN", "never-echo-this")
    argv = ["quickstart", "--host", "::1", "--port", "9123", "--data-dir", str(root), "--print-mcp"]
    assert user_cli.main(argv + ([] if kind == "json" else [kind])) == 0
    output = capsys.readouterr().out
    assert not root.exists() and "never-echo-this" not in output
    server = json.loads(output)["mcpServers"]["extrio"] if kind == "json" else tomllib.loads(output)["mcp_servers"]["extrio"]
    assert Path(server["command"]).name == "extrio" and server["args"] == ["mcp"]
    assert server["env"] == {"EXTRIO_API_BASE_URL": "http://[::1]:9123", "EXTRIO_API_TOKEN": "<paste Agent Token>"}


def test_mcp_subcommand_uses_stdio(monkeypatch):
    from extrio import mcp_server

    calls = []
    monkeypatch.setattr(mcp_server.FastMCP, "run", lambda self, transport: calls.append(transport))
    assert user_cli.main(["mcp"]) == 0
    assert calls == ["stdio"]
