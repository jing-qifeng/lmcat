#!/usr/bin/env python3
"""HBM 采集 agent —— 部署在每台 Ascend 机器上。

在本机通过 DCMI 读取逐芯片 HBM 占用。HTTP 只监听 127.0.0.1，
后端经 SSH 执行本脚本把结果带回，不向这台机器的网卡发 HTTP。

    GET /health   {"ok":true,"hostname":...,"uptime":...}
    GET /collect  完整的逐芯片快照（与 probe.py 输出一致）

    python3 agent.py --port 18081
    python3 agent.py --port 18081 --selftest
    python3 agent.py --port 18081 --dump      # 完整快照到 stdout
    python3 agent.py --port 18081 --health    # /health 到 stdout
"""

import argparse
import json
import os
import signal
import socket
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import probe  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

VERSION = "1.0"
STARTED = time.time()
BIND = "127.0.0.1"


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

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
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


def _port(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError("端口超出范围：%s" % value)
    return port


def _local_get(port, route, timeout):
    """只访问本机回环上的 agent，供 SSH 进来的进程取数。"""
    url = "http://%s:%d%s" % (BIND, _port(port), route)
    req = urllib.request.Request(url)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:160].decode("utf-8", "replace")
        raise RuntimeError("agent HTTP %d: %s" % (exc.code, detail)) from exc


def selftest(port, timeout):
    payload = _local_get(port, "/collect", timeout)
    chips = payload.get("chips") or []
    pcts = [c["pct"] for c in chips if c.get("pct") is not None]
    print(json.dumps({
        "ok": True,
        "hostname": payload.get("hostname"),
        "chips": len(chips),
        "avg_pct": round(sum(pcts) / len(pcts), 1) if pcts else None,
    }, ensure_ascii=False))
    return 0


def dump_json(port, route, timeout):
    payload = _local_get(port, route, timeout)
    print(json.dumps(payload, ensure_ascii=False))
    if route == "/health" and not payload.get("ok"):
        return 1
    return 0


def serve(port):
    port = _port(port)
    server = ThreadingHTTPServer((BIND, port), Handler)
    server.daemon_threads = True

    def _term(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    print("[agent] listening on %s:%d" % (BIND, port), flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
    return 0


def main():
    parser = argparse.ArgumentParser(description="HBM 采集 agent")
    parser.add_argument("--port", type=int, default=18081, help="只监听 127.0.0.1 的端口")
    parser.add_argument("--selftest", action="store_true", help="访问本机 agent 并打印自检摘要")
    parser.add_argument("--dump", action="store_true", help="读取本机 /collect，把完整 JSON 打到 stdout")
    parser.add_argument("--health", action="store_true", help="读取本机 /health，把 JSON 打到 stdout")
    parser.add_argument("--timeout", type=float, default=8, help="访问本机 agent 的超时（秒）")
    args = parser.parse_args()
    if args.dump:
        return dump_json(args.port, "/collect", args.timeout)
    if args.health:
        return dump_json(args.port, "/health", args.timeout)
    if args.selftest:
        return selftest(args.port, args.timeout)
    return serve(args.port)


if __name__ == "__main__":
    sys.exit(main())
