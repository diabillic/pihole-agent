import io
import json
import threading
import time

from pihole_agent import __main__ as agent_main
from pihole_agent import health


class _FakeSocket:
    def __init__(self, raw_request: bytes):
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    @property
    def response(self) -> bytes:
        return self._wfile.getvalue()


def _dispatch(server, path: str) -> tuple[int, dict | None]:
    sock = _FakeSocket(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode("ascii"))
    server.RequestHandlerClass(sock, ("127.0.0.1", 12345), server)
    head, _, body = sock.response.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    return status, (json.loads(body.decode("utf-8")) if body else None)


def test_status_payload_before_any_beat(tmp_path, monkeypatch):
    monkeypatch.setenv("HEALTH_DIR", str(tmp_path))
    status, payload = health.status_payload("pihole-agent")
    assert status == 503
    assert payload["ok"] is False
    assert payload["agent"] == "pihole-agent"
    assert payload["problems"] == ["nothing has checked in yet"]
    assert payload["checks"] == []


def test_status_payload_after_fresh_beat(tmp_path, monkeypatch):
    monkeypatch.setenv("HEALTH_DIR", str(tmp_path))
    health.beat("daily", within=60)
    status, payload = health.status_payload("pihole-agent")
    assert status == 200
    assert payload["ok"] is True
    assert payload["agent"] == "pihole-agent"
    assert payload["problems"] == []
    assert len(payload["checks"]) == 1
    assert payload["checks"][0].startswith("daily ran ")


def test_status_payload_when_overdue(tmp_path, monkeypatch):
    monkeypatch.setenv("HEALTH_DIR", str(tmp_path))
    health.beat("daily", within=-5)
    time.sleep(0.01)
    status, payload = health.status_payload("pihole-agent")
    assert status == 503
    assert payload["ok"] is False
    assert payload["agent"] == "pihole-agent"
    assert len(payload["problems"]) == 1
    assert payload["problems"][0].startswith("daily: overdue by ")
    assert payload["checks"] == []


def test_serve_health_endpoint_and_404(tmp_path, monkeypatch):
    monkeypatch.setenv("HEALTH_DIR", str(tmp_path))
    server = health.serve(host="127.0.0.1", port=0, name="pihole-agent")
    try:
        assert server.allow_reuse_address is True
        assert server.daemon_threads is True
        assert any(t.name == "pihole-agent-health" and t.daemon for t in threading.enumerate())

        status, body = _dispatch(server, "/health")
        assert status == 503
        assert body["ok"] is False
        assert body["agent"] == "pihole-agent"

        health.beat("daily", within=60)
        status, body = _dispatch(server, "/health")
        assert status == 200
        assert body["ok"] is True
        assert body["agent"] == "pihole-agent"

        status, body = _dispatch(server, "/other")
        assert status == 404
        assert body is None
    finally:
        server.shutdown()
        server.server_close()


def test_main_starts_health_server_only_for_daemon_and_positive_port(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIMARY_URL", "http://primary.example")
    monkeypatch.setenv("PIHOLE_PASSWORD", "pw")
    monkeypatch.setenv("SECONDARY_HOST", "secondary.example")
    monkeypatch.setenv("SECONDARY_HOST_KEY", "ssh-ed25519 AAAA")
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setenv("HEALTH_DIR", str(tmp_path / "health"))

    monkeypatch.setattr(agent_main, "ensure_ssh", lambda *a, **kw: None)
    monkeypatch.setattr(agent_main.Agent, "run", lambda self: None)

    calls = []
    monkeypatch.setattr(health, "serve", lambda **kw: calls.append(kw))

    # Default port 8765 in daemon mode
    monkeypatch.delenv("HEALTH_PORT", raising=False)
    monkeypatch.setattr("sys.argv", ["pihole_agent"])
    agent_main.main()
    assert calls == [{"port": 8765, "name": "pihole-agent"}]

    # Disabled when HEALTH_PORT=0
    calls.clear()
    monkeypatch.setenv("HEALTH_PORT", "0")
    agent_main.main()
    assert calls == []

    # Not started in one-shot check mode
    calls.clear()
    monkeypatch.setenv("HEALTH_PORT", "8765")
    monkeypatch.setattr("sys.argv", ["pihole_agent", "check"])
    monkeypatch.setattr(agent_main, "show", lambda *a, **kw: None)
    agent_main.main()
    assert calls == []
