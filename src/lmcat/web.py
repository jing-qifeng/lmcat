"""Run the lmcat site inside the serve worker."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI


class WebServerError(RuntimeError):
    """The site server could not start or stop cleanly."""


def web_health_url(host: str, port: int) -> str:
    """Return the loopback URL used to probe a locally bound web listener."""
    probe_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    if ":" in probe_host and not probe_host.startswith("["):
        probe_host = f"[{probe_host}]"
    return f"http://{probe_host}:{port}/healthz"


def web_is_healthy(host: str, port: int, *, timeout: float = 0.5) -> bool:
    try:
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            response = client.get(web_health_url(host, port))
    except httpx.HTTPError:
        return False
    return response.status_code == 200


class WebServer:
    """Run the site in a thread owned by the serve worker."""

    def __init__(
        self,
        home: Path,
        *,
        host: str,
        port: int,
        app: FastAPI | None = None,
    ):
        self.host = host
        self.port = port
        if app is None:
            from lmcat.site.app import serve_site_app

            app = serve_site_app(home)
        self.server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=host,
                port=port,
                access_log=False,
                log_level="warning",
            )
        )
        self.start_error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, name="lmcat-site")

    def _run(self) -> None:
        try:
            self.server.run()
        except BaseException as exc:
            self.start_error = exc

    def start(self, *, timeout: float = 10) -> None:
        self.thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server.started and web_is_healthy(self.host, self.port):
                return
            if not self.thread.is_alive():
                detail = f": {self.start_error}" if self.start_error else ""
                raise WebServerError(f"site exited before becoming healthy{detail}")
            time.sleep(0.05)
        self.stop()
        raise WebServerError("site did not become healthy before timeout")

    def stop(self, *, timeout: float = 10) -> None:
        self.server.should_exit = True
        self.thread.join(timeout)
        if self.thread.is_alive():
            raise WebServerError("site did not stop before timeout")
