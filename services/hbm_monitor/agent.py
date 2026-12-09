#!/usr/bin/env python3
"""HBM 采集 agent —— 部署在每台 Ascend 机器上。

在本机通过 DCMI 读取逐芯片 HBM 占用，暴露两个 HTTP 接口供后端轮询：

    GET /health   {"ok":true,"hostname":...,"uptime":...}
    GET /collect  完整的逐芯片快照（与 probe.py 输出一致）

默认只监听 127.0.0.1，由后端通过 SSH 端口转发访问；若安全组放行了端口，
也可以把 bind 改成 0.0.0.0 让后端直连。两个接口都需要 X-Agent-Token。

自检：python3 agent.py --config agent.json --selftest
"""

import argparse
import hmac
import json
import os
import signal
import socket
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import probe  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

VERSION = "1.0"
STARTED = time.time()
CFG = {"port": 18081, "bind": "127.0.0.1", "token": ""}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hbm-agent/" + VERSION

    def log_message(self, fmt, *args):
        if os.environ.get("HBM_AGENT_DEBUG"):
            sys.stderr.write("[agent] %s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _authorized(self):
        token = CFG.get("token") or ""
        if not token:
            return True
        return hmac.compare_digest(self.headers.get("X-Agent-Token", ""), token)

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if not self._authorized():
            return self._json(401, {"ok": False, "error": "unauthorized"})
        if path == "/health":
            return self._json(200, {
                "ok": True,
                "hostname": socket.gethostname(),
                "version": VERSION,
                "uptime_seconds": int(time.time() - STARTED),
            })
        if path == "/collect":
            try:
                payload = probe.collect()
            except Exception as exc:  # noqa: BLE001
                return self._json(500, {"ok": False, "chips": [],
                                        "error": "%s: %s" % (type(exc).__name__, exc)})
            return self._json(200, payload)
        return self._json(404, {"ok": False, "error": "not found"})


def load_config(path):
    with open(path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    CFG.update({
        "port": int(cfg.get("port", 18081)),
        "bind": str(cfg.get("bind", "127.0.0.1")),
        "token": str(cfg.get("token", "")),
    })
    return CFG


def selftest(path):
    cfg = load_config(path)
    host = cfg.get("bind") or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    url = "http://%s:%d/collect" % (host, cfg["port"])
    req = urllib.request.Request(url, headers={"X-Agent-Token": cfg.get("token", "")})
    with _OPENER.open(req, timeout=8) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    chips = payload.get("chips") or []
    pcts = [c["pct"] for c in chips if c.get("pct") is not None]
    print(json.dumps({
        "ok": True,
        "hostname": payload.get("hostname"),
        "chips": len(chips),
        "avg_pct": round(sum(pcts) / len(pcts), 1) if pcts else None,
    }, ensure_ascii=False))
    return 0


def serve(path):
    cfg = load_config(path)
    server = ThreadingHTTPServer((cfg["bind"], cfg["port"]), Handler)
    server.daemon_threads = True

    def _term(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    print("[agent] listening on %s:%d (token %s)" % (
        cfg["bind"], cfg["port"], "on" if cfg["token"] else "OFF"), flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
    return 0


def main():
    parser = argparse.ArgumentParser(description="HBM 采集 agent")
    parser.add_argument("--config", default=os.path.join(BASE_DIR, "agent.json"))
    parser.add_argument("--selftest", action="store_true", help="访问本机 agent 并打印自检结果")
    args = parser.parse_args()
    if args.selftest:
        return selftest(args.config)
    return serve(args.config)


if __name__ == "__main__":
    sys.exit(main())
