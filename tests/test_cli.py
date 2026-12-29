from __future__ import annotations

import io
import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from clawifi import cli
from clawifi.mcp_setup import REMOTE_MCP_URL, detect_clients, mask_key, run_init, write_config

SECRET = "clawifi_live_supersecretvalue123"


@pytest.fixture
def home(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    empty_bin = tmp_path / "bin"
    empty_bin.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", str(empty_bin))
    monkeypatch.setenv("CLAWIFI_API_KEY", SECRET)
    monkeypatch.delenv("APPDATA", raising=False)
    return fake_home


def _which(found: dict[str, str]):
    return lambda name: found.get(name)


def _init(home: Path, **kwargs) -> tuple[int, str]:
    out = io.StringIO()
    kwargs.setdefault("environ", {"CLAWIFI_API_KEY": SECRET})
    kwargs.setdefault("platform", "darwin")
    kwargs.setdefault("which", _which({}))
    code = run_init(home=home, out=out, **{"write": None, "remote": False, "show_all": False, **kwargs})
    return code, out.getvalue()


def test_init_detects_each_client_from_path_and_home(home, tmp_path):
    (home / ".cursor").mkdir()
    (home / "Library" / "Application Support" / "Claude").mkdir(parents=True)
    which = _which({"claude": "/x/claude", "codex": "/x/codex", "code": "/x/code"})

    clients = {c.key: c for c in detect_clients(home=home, environ={}, platform="darwin", which=which)}
    assert all(c.detected for c in clients.values())

    bare = {c.key: c.detected for c in detect_clients(home=tmp_path / "nobody", environ={}, platform="linux", which=_which({}))}
    assert bare == {"claude-code": False, "codex": False, "cursor": False, "claude-desktop": False, "vscode": False}


def test_claude_desktop_config_path_per_os(home):
    win = {c.key: c for c in detect_clients(home=home, environ={"APPDATA": str(home / "AppData")}, platform="win32", which=_which({}))}
    assert win["claude-desktop"].config_path == home / "AppData" / "Claude" / "claude_desktop_config.json"
    mac = {c.key: c for c in detect_clients(home=home, environ={}, platform="darwin", which=_which({}))}
    assert mac["claude-desktop"].config_path == home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"


def test_init_prints_verified_lines_and_never_the_key(home):
    code, output = _init(home, which=_which({"claude": "/x/claude", "codex": "/x/codex"}), show_all=True)

    assert code == 0
    assert SECRET not in output and "supersecret" not in output
    assert "clawifi_live_****" in output
    assert f'claude mcp add --transport http clawifi {REMOTE_MCP_URL} --header "Authorization: Bearer $CLAWIFI_API_KEY"' in output
    assert "claude mcp add --env CLAWIFI_API_KEY=$CLAWIFI_API_KEY --transport stdio clawifi -- clawifi-mcp" in output
    assert f"codex mcp add clawifi --url {REMOTE_MCP_URL} --bearer-token-env-var CLAWIFI_API_KEY" in output
    assert "codex mcp add clawifi --env CLAWIFI_API_KEY=$CLAWIFI_API_KEY -- clawifi-mcp" in output
    assert "Bearer ${env:CLAWIFI_API_KEY}" in output
    assert "${input:clawifi-api-key}" in output
    assert "clawifi quicktest --url https://example.com" in output


def test_init_shows_only_found_clients_by_default(home):
    code, output = _init(home, which=_which({"codex": "/x/codex"}))
    assert code == 0
    assert "== Codex (found" in output
    assert "== Claude Code" not in output
    assert "Not found: Claude Code, Cursor, Claude Desktop, VS Code" in output


def test_init_writes_nothing_by_default(home):
    (home / ".cursor").mkdir()
    _init(home)
    assert list((home / ".cursor").iterdir()) == []


def _desktop_config(home: Path) -> Path:
    path = home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "other-mcp"}}, "theme": "dark"}), encoding="utf-8")
    return path


def test_write_refuses_without_confirmation_and_leaves_the_file_alone(home):
    path = _desktop_config(home)
    before = path.read_text()

    code, output = _init(home, write="claude-desktop", is_tty=True, input_fn=lambda prompt: "n")

    assert code == 1
    assert path.read_text() == before
    assert not list(path.parent.glob("*.bak-*"))
    assert SECRET not in output


def test_write_backs_up_then_merges_after_yes(home):
    path = _desktop_config(home)
    before = path.read_text()

    code, output = _init(home, write="claude-desktop", is_tty=True, input_fn=lambda prompt: "y", which=_which({"clawifi-mcp": "/venv/bin/clawifi-mcp"}))

    assert code == 0
    backups = list(path.parent.glob("claude_desktop_config.json.bak-*"))
    assert len(backups) == 1 and backups[0].read_text() == before
    merged = json.loads(path.read_text())
    assert merged["theme"] == "dark"
    assert merged["mcpServers"]["other"] == {"command": "other-mcp"}
    assert merged["mcpServers"]["clawifi"] == {"command": "/venv/bin/clawifi-mcp", "env": {"CLAWIFI_API_KEY": SECRET}}
    assert SECRET not in output


def test_write_cursor_remote_uses_env_reference_not_the_key(home):
    (home / ".cursor").mkdir()
    code, _ = _init(home, write="cursor", remote=True, is_tty=True, input_fn=lambda prompt: "yes")

    assert code == 0
    written = (home / ".cursor" / "mcp.json").read_text()
    assert SECRET not in written
    assert json.loads(written)["mcpServers"]["clawifi"] == {"url": REMOTE_MCP_URL, "headers": {"Authorization": "Bearer ${env:CLAWIFI_API_KEY}"}}


def test_write_needs_a_terminal_and_a_valid_file(home):
    path = _desktop_config(home)
    code, output = _init(home, write="claude-desktop", is_tty=False, input_fn=lambda prompt: pytest.fail("must not prompt"))
    assert code == 2 and "interactive terminal" in output

    path.write_text("{not json")
    code, output = _init(home, write="claude-desktop", is_tty=True, input_fn=lambda prompt: pytest.fail("must not prompt"))
    assert code == 2 and "not valid JSON" in output
    assert path.read_text() == "{not json"


def test_write_rejects_remote_for_claude_desktop(home):
    _desktop_config(home)
    code, output = _init(home, write="claude-desktop", remote=True, is_tty=True, input_fn=lambda prompt: pytest.fail("must not prompt"))
    assert code == 2 and "local servers only" in output


def test_backup_name_is_timestamped(home):
    path = _desktop_config(home)
    client = next(c for c in detect_clients(home=home, environ={}, platform="darwin", which=_which({})) if c.key == "claude-desktop")
    write_config(client, remote=False, api_key=SECRET, which=_which({}), input_fn=lambda p: "y", is_tty=True, out=io.StringIO(), now=lambda: datetime(2026, 10, 21, 9, 5, 7))
    assert (path.parent / "claude_desktop_config.json.bak-20261021-090507-000000").exists()


def test_written_config_and_backups_are_private_and_never_overwrite_each_other(home):
    import stat

    path = _desktop_config(home)
    os.chmod(path, 0o644)
    client = next(c for c in detect_clients(home=home, environ={}, platform="darwin", which=_which({})) if c.key == "claude-desktop")
    same_instant = lambda: datetime(2026, 10, 22, 9, 5, 7, 123456)  # noqa: E731
    for _ in range(3):
        assert write_config(client, remote=False, api_key=SECRET, which=_which({}), input_fn=lambda p: "y", is_tty=True, out=io.StringIO(), now=same_instant) == 0
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    backups = sorted(p.name for p in path.parent.glob("claude_desktop_config.json.bak-*"))
    assert backups == [
        "claude_desktop_config.json.bak-20261022-090507-123456",
        "claude_desktop_config.json.bak-20261022-090507-123456-1",
        "claude_desktop_config.json.bak-20261022-090507-123456-2",
    ]
    for name in backups:
        assert stat.S_IMODE((path.parent / name).stat().st_mode) == 0o600
    assert not list(path.parent.glob(".*.tmp"))


def test_a_new_cursor_config_is_private_too(home):
    import stat

    (home / ".cursor").mkdir()
    code, _ = _init(home, write="cursor", is_tty=True, input_fn=lambda prompt: "y")
    assert code == 0
    assert stat.S_IMODE((home / ".cursor" / "mcp.json").stat().st_mode) == 0o600


def test_mask_key():
    assert mask_key(SECRET) == "clawifi_live_****"
    assert mask_key("other-format-key") == "****"
    assert mask_key(None) == "not set"


def test_cli_init_entrypoint_uses_the_temp_home(home, capsys):
    (home / ".cursor").mkdir()
    with pytest.raises(SystemExit) as raised:
        cli.run(["init"])
    output = capsys.readouterr().out
    assert raised.value.code == 0
    assert f"== Cursor (found: {home / '.cursor' / 'mcp.json'})" in output
    assert SECRET not in output


def test_cli_credits_prints_credit_costs_without_a_key(monkeypatch, capsys):
    monkeypatch.delenv("CLAWIFI_API_KEY", raising=False)
    seen = []

    def fake_request(method, url, *, json_body=None, token=None):
        seen.append((method, url, token))
        return {"credit_costs": [{"operation": "search", "credits": 1, "unit": "call", "notes": "plain fetch"}, {"operation": "crawl", "credits": 1, "unit": "page", "notes": ""}]}

    monkeypatch.setattr(cli, "_request", fake_request)
    with pytest.raises(SystemExit):
        cli.run(["--api-base", "https://api.example.test", "credits"])
    output = capsys.readouterr().out
    assert seen == [("GET", "https://api.example.test/billing/plans", None)]
    assert "search" in output and "1 per call  (plain fetch)" in output
    assert "1 per page" in output

    with pytest.raises(SystemExit):
        cli.run(["credits", "--json"])
    assert json.loads(capsys.readouterr().out)[1]["operation"] == "crawl"


def test_init_output_uses_the_clawifi_dev_hosts(home):
    (home / ".cursor").mkdir()
    code, output = _init(home, show_all=True)
    assert code == 0
    assert REMOTE_MCP_URL == "https://api.clawifi.dev/mcp"
    assert "https://api.clawifi.dev/mcp" in output
    assert "qzz" not in output


def test_cli_default_api_base_is_clawifi_dev_and_the_old_host_still_works(monkeypatch, capsys):
    seen = []

    def fake_request(method, url, *, json_body=None, token=None):
        seen.append(url)
        return {"credit_costs": []}

    monkeypatch.setattr(cli, "_request", fake_request)
    monkeypatch.delenv("CLAWIFI_API_BASE", raising=False)
    with pytest.raises(SystemExit):
        cli.run(["credits"])
    monkeypatch.setenv("CLAWIFI_API_BASE", "https://api.clawifi.qzz.io")
    with pytest.raises(SystemExit):
        cli.run(["credits"])
    assert seen == ["https://api.clawifi.dev/billing/plans", "https://api.clawifi.qzz.io/billing/plans"]


def test_signup_tells_the_api_it_came_from_the_cli(monkeypatch, capsys):
    sent = {}

    def fake_request(method, url, *, json_body=None, token=None):
        sent.update(method=method, url=url, body=json_body)
        return {"account": {"email": "a@example.com"}, "credits": {"available": 1000}, "requires_email_verification": True}

    monkeypatch.setattr(cli, "_request", fake_request)
    cli.run(["--api-base", "https://api.example", "signup", "--email", "a@example.com", "--password", "pw-123456"])
    assert sent["url"] == "https://api.example/auth/signup"
    assert sent["body"]["utm"] == {"utm_source": "cli", "utm_medium": "cli", "utm_content": f"clawifi-{cli.CLI_VERSION}"}
    # only slugs travel as the source: nothing from the account or the machine
    assert all(isinstance(v, str) and "@" not in v for v in sent["body"]["utm"].values())
    assert "Email verification is required" in capsys.readouterr().out


# --- from sign-up to a key, and errors a person can read ----------------------------------------------------------


@pytest.fixture
def server(monkeypatch):
    """A local stub: answers[(method, path)] = (status, body); returns (base URL, answers, requests)."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    answers, got = {}, []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            got.append((self.command, self.path, json.loads(body or b"{}")))
            status, text = answers[(self.command, self.path)]
            if status is None:  # hang up without an answer
                self.close_connection = True
                return
            self.send_response(status)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text.encode())

        do_GET = do_POST = do_DELETE = _answer

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("CLAWIFI_API_BASE", f"http://127.0.0.1:{httpd.server_port}")
    yield answers, got
    httpd.shutdown()
    httpd.server_close()


VERIFIED = json.dumps({"account": {"email": "a@example.com"}, "credits": {"available": 1000}, "session_token": "s1", "api_key": "clawifi_test_new"})


def test_signup_names_the_next_command_and_that_command_gives_the_key(server, monkeypatch, capsys):
    answers, got = server
    answers[("POST", "/auth/signup")] = (200, json.dumps({"account": {"email": "a@example.com"}, "credits": {"available": 1000}, "requires_email_verification": True}))
    answers[("POST", "/auth/verify-email")] = (200, VERIFIED)
    prompts = []
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: prompts.append(prompt) or "pw-secret-1")
    cli.run(["signup", "--email", "a@example.com"])
    output = capsys.readouterr().out
    assert "clawifi verify-email --token" in output and "link in the mail" in output
    with pytest.raises(SystemExit) as ended:
        cli.run(["verify-email", "--token", "t" * 20])
    assert ended.value.code == 0
    output += capsys.readouterr().out
    assert "export CLAWIFI_API_KEY=clawifi_test_new" in output and "pw-secret-1" not in output
    assert got[0][2]["password"] == "pw-secret-1"
    assert got[1][2] == {"token": "t" * 20, "password": "pw-secret-1"}
    assert len(prompts) == 3  # chosen twice at sign-up, asked once at verification


def test_verify_email_takes_the_password_as_an_option_too(server, monkeypatch):
    answers, got = server
    answers[("POST", "/auth/verify-email")] = (200, VERIFIED)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: pytest.fail("should not ask"))
    with pytest.raises(SystemExit):
        cli.run(["verify-email", "--token", "t" * 20, "--password", "pw-1"])
    assert got[0][2]["password"] == "pw-1"


def test_two_different_passwords_or_no_terminal_send_nothing(server, monkeypatch):
    _, got = server
    typed = iter(["one-password", "another-one"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(typed))
    with pytest.raises(SystemExit, match="do not match"):
        cli.run(["signup", "--email", "a@example.com"])

    def shown(prompt):
        import warnings

        warnings.warn("Can not control echo on the terminal.", cli.getpass.GetPassWarning, stacklevel=2)
        pytest.fail("the password would have been shown")

    monkeypatch.setattr(cli.getpass, "getpass", shown)
    with pytest.raises(SystemExit, match="--password"):
        cli.run(["login", "--email", "a@example.com"])
    assert got == []


def test_api_errors_are_a_sentence_and_a_refused_login_names_the_verification(server):
    answers, _ = server
    refused = {"detail": "Invalid email or password", "error": {"code": "http_error", "message": "Invalid email or password"}}
    answers[("POST", "/auth/login")] = (401, json.dumps(refused))
    with pytest.raises(SystemExit) as ended:
        cli.run(["login", "--email", "a@example.com", "--password", "pw"])
    text = str(ended.value.code)
    assert text.startswith("Clawifi API error 401: Invalid email or password\n") and "verify-email" in text and "{" not in text


@pytest.mark.parametrize("status,body,expected", [
    (200, "<html>", "not JSON"),
    (502, "<html>Bad gateway</html>", "error 502: the answer was not JSON"),
    (None, "", "No full answer"),
])
def test_a_broken_answer_is_a_message_and_not_a_traceback(server, status, body, expected):
    answers, _ = server
    answers[("GET", "/billing/plans")] = (status, body)
    with pytest.raises(SystemExit, match=expected):
        cli.run(["credits"])


def test_a_delete_without_a_body_is_a_success(server, monkeypatch, capsys):
    answers, _ = server
    answers[("DELETE", "/monitors/m1")] = (204, "")
    monkeypatch.setenv("CLAWIFI_API_KEY", "k")
    with pytest.raises(SystemExit) as ended:
        cli.run(["monitors", "delete", "m1"])
    assert ended.value.code == 0 and "Monitor result: ok" in capsys.readouterr().out


def test_version(capsys):
    with pytest.raises(SystemExit) as ended:
        cli.run(["--version"])
    assert ended.value.code == 0 and capsys.readouterr().out == f"clawifi {cli.CLI_VERSION}\n"
