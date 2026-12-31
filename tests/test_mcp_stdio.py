"""The server as a client starts it: its own process, asked over stdin and stdout. Nothing here imports the mcp library,
so the same lines are asked of every version that pyproject.toml allows."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from clawifi import __version__

SRC = str(Path(__file__).resolve().parents[1] / "src")


@pytest.fixture
def api():
    asked: list[tuple[str, dict]] = []

    class Api(BaseHTTPRequestHandler):
        def do_POST(self):
            asked.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            page = {"title": "Example", "content_markdown": "# Hello", "content_text": "Hello"}
            answer = json.dumps({"success": True, "content_status": "ok", "data": page}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", asked
    server.shutdown()


class Session:
    def __init__(self, base: str, key: str = "clawifi_live_test", protocol: str = "2025-06-18", **settings: str):
        env = {**os.environ, "PYTHONPATH": SRC, "CLAWIFI_API_KEY": key, "CLAWIFI_API_BASE": base, **settings}
        self.process = subprocess.Popen(
            [sys.executable, "-m", "clawifi.mcp_server"], env=env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self.alarm = threading.Timer(30, self.process.kill)  # an answer that never comes ends the test, not the run
        self.alarm.start()
        client = {"protocolVersion": protocol, "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
        self.hello = self.ask("initialize", client)
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.alarm.cancel()
        self.process.stdin.close()
        self.process.wait(10)
        self.process.stdout.close()

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def ask(self, method: str, params: dict | None = None) -> dict:
        self.send({"jsonrpc": "2.0", "id": method, "method": method, "params": params or {}})
        for line in self.process.stdout:
            answer = json.loads(line)
            if answer.get("id") == method:
                return answer["result"]
        raise AssertionError(f"the server ended without an answer to {method}")

    def call(self, name: str, arguments: dict) -> tuple[bool, str]:
        result = self.ask("tools/call", {"name": name, "arguments": arguments})
        return bool(result.get("isError")), result["content"][0]["text"]


@pytest.mark.parametrize("protocol", ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"])
def test_a_client_connects_and_sees_the_server_and_its_tools(api, protocol):
    with Session(api[0], protocol=protocol) as session:
        assert session.hello["protocolVersion"] == protocol
        assert session.hello["serverInfo"]["name"] == "clawifi"
        assert session.hello["serverInfo"]["version"] == __version__
        tools = {tool["name"]: tool for tool in session.ask("tools/list")["tools"]}
        assert len(tools) == 16
        assert tools["fetch"]["inputSchema"]["required"] == ["url"]


def test_a_call_reaches_the_api_and_comes_back(api):
    base, asked = api
    with Session(base) as session:
        failed, text = session.call("fetch", {"url": "https://example.com"})
    assert not failed
    assert json.loads(text)["data"] == {"title": "Example", "content_markdown": "# Hello"}
    assert asked == [("/fetch", {"url": "https://example.com", "timeout_seconds": 15})]


def test_a_misspelt_option_is_named_and_nothing_is_sent(api):
    base, asked = api
    with Session(base) as session:
        failed, text = session.call("fetch", {"url": "https://example.com", "max_char": 10})
    assert failed and "fetch does not take max_char" in text and "nothing was sent" in text
    assert asked == []


def test_a_broken_key_is_explained_to_the_client_without_showing_it(api):
    base, asked = api
    with Session(base, key="clawifi_live_SECRET\nX: y") as session:
        failed, text = session.call("fetch", {"url": "https://example.com"})
    assert failed and "CLAWIFI_API_KEY" in text and "SECRET" not in text
    assert asked == []


@pytest.mark.parametrize(
    "settings,name,arguments,reason",
    [
        ({"CLAWIFI_TIMEOUT": "30s"}, "fetch", {"url": "https://example.com"}, "30s"),
        ({"CLAWIFI_MAX_RETRIES": "two"}, "account", {}, "two"),
        ({}, "get_crawl", {"crawl_id": "a\nb"}, "non-printable"),
    ],
)
def test_a_setting_or_argument_that_cannot_be_used_is_named(api, settings, name, arguments, reason):
    base, asked = api
    with Session(base, **settings) as session:
        failed, text = session.call(name, arguments)
    assert failed and reason in text
    assert asked == []
