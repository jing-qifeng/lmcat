import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi import FastAPI

from lmcat.config import initialize_home, load_config
from lmcat.site.app import serve_site_app
from lmcat.web import WebServer, WebServerError, web_health_url


def test_serve_site_reads_live_results(monkeypatch, tmp_path: Path):
    captured: dict[str, object] = {}

    def fake_create_app(**kwargs):
        captured.update(kwargs)
        return FastAPI()

    monkeypatch.setattr("lmcat.site.app.create_app", fake_create_app)

    assert serve_site_app(tmp_path) is not None
    assert captured["demo"] is False
    assert captured["mock_results"] is False
    assert captured["results_db"] == tmp_path / "lmcat.db"
    assert captured["hbm_config"] == tmp_path / "hbmm" / "config.yaml"
    assert captured["hbm_db"] == tmp_path / "hbmm" / "hbm.db"
    assert captured["record_hbm"] is True
    text = (tmp_path / "hbmm" / "config.yaml").read_text(encoding="utf-8")
    assert text.rstrip().endswith("machines:")
    assert "name: hwb8" not in text


def test_embedded_server_uses_the_serve_site(monkeypatch, tmp_path: Path):
    sentinel = FastAPI()
    monkeypatch.setattr("lmcat.site.app.serve_site_app", lambda home: sentinel)

    server = WebServer(tmp_path, host="127.0.0.1", port=9)

    assert server.server.config.app is sentinel


def test_web_health_url_wraps_ipv6_hosts():
    assert web_health_url("::1", 8999) == "http://[::1]:8999/healthz"


def test_web_server_rejects_an_occupied_healthy_port(tmp_path: Path):
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    listener = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = threading.Thread(target=listener.serve_forever)
    thread.start()
    port = listener.server_address[1]
    config_path = initialize_home(tmp_path)
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(
        text.replace("host: 0.0.0.0", "host: 127.0.0.1", 1).replace(
            "port: 8999", f"port: {port}", 1
        ),
        encoding="utf-8",
    )
    config = load_config(config_path)
    app = FastAPI()

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    server = WebServer(config.home, host=config.web.host, port=port, app=app)
    try:
        with pytest.raises(WebServerError, match="exited before becoming healthy"):
            server.start(timeout=1)
    finally:
        listener.shutdown()
        thread.join()
