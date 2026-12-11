#!/usr/bin/env python3
"""HBM 监控后端。

数据链路：
    目标机的 hbm-agent（只监听 127.0.0.1） ← SSH ← 本后端
后端不向目标机网卡发 HTTP。agent 不可用时，自动退回 SSH 直采
（probe.py 经 stdin 在目标机执行）。

- 数据落 SQLite（默认保留 30 天），提供 Web 看板与 JSON API；
- 机器列表来自 config.yaml，采集线程每轮重新读取，增删改无需重启。
  网页上的「管理机器」会改写这份配置里的 machines 段。

用法：
    python3 server.py --config config.yaml
    python3 server.py --demo --db data/demo.db      # 无 NPU 环境下的界面演示
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
LOG_DIR = os.path.join(BASE_DIR, "logs")
sys.path.insert(0, BASE_DIR)

import probe  # noqa: E402

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts        INTEGER NOT NULL,
    machine   TEXT    NOT NULL,
    chip      INTEGER NOT NULL,
    card      INTEGER,
    dev       INTEGER,
    used_mb   INTEGER,
    total_mb  INTEGER,
    pct       REAL,
    aicore    INTEGER,
    hbm_bw    INTEGER,
    temp      INTEGER,
    procs     INTEGER,
    model     TEXT,
    PRIMARY KEY (ts, machine, chip)
);
CREATE INDEX IF NOT EXISTS idx_samples_machine_ts ON samples(machine, ts);

CREATE TABLE IF NOT EXISTS runs (
    ts          INTEGER NOT NULL,
    machine     TEXT    NOT NULL,
    ok          INTEGER NOT NULL,
    chips_ok    INTEGER,
    chips_total INTEGER,
    elapsed_ms  INTEGER,
    method      TEXT,
    error       TEXT,
    PRIMARY KEY (ts, machine)
);
"""

# ---------------------------------------------------------------- config

def load_config(path):
    with open(path, encoding="utf-8") as fh:
        if path.endswith(".json"):
            raw = json.load(fh)
        else:
            if yaml is None:
                raise RuntimeError("读取 YAML 需要 PyYAML：python3 -m pip install pyyaml")
            raw = yaml.safe_load(fh)
    if not isinstance(raw, dict):
        raise ValueError("配置根节点必须是映射（mapping）")

    srv = raw.get("server") or {}
    col = raw.get("collector") or {}
    agt = raw.get("agent") or {}

    machines, seen = [], set()
    for idx, item in enumerate(raw.get("machines") or []):
        if not isinstance(item, dict):
            raise ValueError("machines[%d] 必须是映射" % idx)
        name = str(item.get("name") or item.get("ip") or "machine-%d" % idx).strip()
        ip = str(item.get("ip") or item.get("host") or "").strip()
        if not ip:
            raise ValueError("machines[%d] 缺少 ip" % idx)
        if name in seen:
            raise ValueError("机器名重复：%s" % name)
        seen.add(name)
        transport = str(item.get("transport") or "auto")
        if transport not in ("auto", "agent", "ssh"):
            raise ValueError("machines[%d].transport 只能是 auto/agent/ssh" % idx)
        machines.append({
            "name": name,
            "label": str(item.get("label") or name),
            "ip": ip,
            "external_ip": str(item.get("external_ip") or ""),
            "user": str(item.get("user") or col.get("ssh_user") or "jqf"),
            "port": int(item.get("port") or 22),
            "local": bool(item.get("local", False)),
            "transport": transport,
            "agent_group": str(item.get("agent_group") or ""),
        })
    return {
        "server": {
            "bind": str(srv.get("bind", "127.0.0.1")),
            "port": int(srv.get("port", 18080)),
        },
        "collector": {
            "interval_seconds": max(10, int(col.get("interval_seconds", 60))),
            "history_minutes": max(10, int(col.get("history_minutes", 180))),
            "day_bucket_seconds": max(60, int(col.get("day_bucket_seconds", 600))),
            "retention_days": max(1, int(col.get("retention_days", 30))),
            "agent_timeout_seconds": max(3, int(col.get("agent_timeout_seconds", 15))),
            "ssh_fallback": bool(col.get("ssh_fallback", True)),
            "ssh_timeout_seconds": max(5, int(col.get("ssh_timeout_seconds", 25))),
            "ssh_connect_timeout": max(3, int(col.get("ssh_connect_timeout", 8))),
        },
        "agent": {
            "port": int(agt.get("port", 18081)),
            "remote_dir": str(agt.get("remote_dir", "/mnt/sdb/jqf/hbm-agent")),
        },
        "machines": machines,
        "path": os.path.abspath(path),
    }


_MACHINE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_MACHINE_USER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}$")
_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


def _ipv4(value, label):
    text = str(value or "").strip()
    if not _IPV4.fullmatch(text):
        raise ValueError("%s需要 IPv4 地址" % label)
    if any(int(part) > 255 for part in text.split(".")):
        raise ValueError("%s不是合法 IPv4" % label)
    return text


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def normalize_machine(payload, existing):
    """Check one machine against the other machines already in the config."""
    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")
    name = str(payload.get("name") or "").strip()
    if not _MACHINE_NAME.fullmatch(name):
        raise ValueError("机器名只能包含字母、数字、点、下划线和短横线")
    ip = _ipv4(payload.get("ip"), "内网地址")
    external = str(payload.get("external_ip") or "").strip()
    if external:
        external = _ipv4(external, "公网地址")
    user = str(payload.get("user") or "jqf").strip() or "jqf"
    if not _MACHINE_USER.fullmatch(user):
        raise ValueError("SSH 用户名不合法")
    group = str(payload.get("agent_group") or "").strip()
    if group and not _MACHINE_USER.fullmatch(group):
        raise ValueError("agent 附加组不合法")
    local = _as_bool(payload.get("local"))
    if local and any(machine.get("local") for machine in existing):
        raise ValueError("本机已经在列表里")
    for machine in existing:
        if machine["name"] == name:
            raise ValueError("机器名已存在：%s" % name)
        if machine["ip"] == ip:
            raise ValueError("内网地址已存在：%s" % ip)
    record = {"name": name, "ip": ip, "user": user, "local": local}
    if external:
        record["external_ip"] = external
    if group:
        record["agent_group"] = group
    return record


def public_machine(machine):
    """Fields the machine API may return."""
    return {
        "name": machine["name"],
        "ip": machine["ip"],
        "external_ip": machine.get("external_ip") or "",
        "user": machine.get("user") or "",
        "local": bool(machine.get("local")),
        "agent_group": machine.get("agent_group") or "",
    }


def _yaml_scalar(value):
    text = str(value)
    if re.fullmatch(r"[A-Za-z0-9_./-]+", text):
        return text
    return json.dumps(text, ensure_ascii=False)


def machine_record(machine):
    """Fields worth writing back. Defaults that were never set stay omitted."""
    record = {
        "name": machine["name"],
        "ip": machine["ip"],
        "user": machine.get("user") or "jqf",
    }
    if machine.get("external_ip"):
        record["external_ip"] = machine["external_ip"]
    port = int(machine.get("port") or 22)
    if port != 22:
        record["port"] = port
    if machine.get("local"):
        record["local"] = True
    transport = machine.get("transport") or "auto"
    if transport != "auto":
        record["transport"] = transport
    if machine.get("agent_group"):
        record["agent_group"] = machine["agent_group"]
    return record


def _yaml_machine_block(record):
    lines = []
    for key in (
        "name", "ip", "external_ip", "user", "port", "local", "transport",
        "agent_group",
    ):
        if key not in record:
            continue
        value = record[key]
        if key == "local":
            if not value:
                continue
            rendered = "true"
        else:
            rendered = _yaml_scalar(value)
        prefix = "  - " if not lines else "    "
        lines.append(f"{prefix}{key}: {rendered}")
    return "\n".join(lines) + "\n"


def _yaml_with_machines(text, records):
    match = re.search(r"(?m)^machines:[ \t]*(?:\[\]|#.*)?[ \t]*$", text)
    if match is None:
        raise ValueError("配置里没有 machines 段")
    prefix = text[: match.start()]
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    body = "machines:\n" + "".join(_yaml_machine_block(record) for record in records)
    return prefix + body


def _write_machines(path, records):
    """Replace the machines list. Text before that key stays."""
    with open(path, encoding="utf-8") as fh:
        original = fh.read()
    if path.endswith(".json"):
        raw = json.loads(original)
        raw["machines"] = records
        updated = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    else:
        updated = _yaml_with_machines(original, records)
    _atomic_write(path, updated)
    try:
        loaded = load_config(path)["machines"]
    except Exception:
        _atomic_write(path, original)
        raise
    if [item["name"] for item in loaded] != [item["name"] for item in records]:
        _atomic_write(path, original)
        raise ValueError("配置已写回，但机器列表不一致")
    return loaded


def _kept_fields(machine):
    """Settings the edit form does not show, so a save does not drop them."""
    kept = {}
    port = int(machine.get("port") or 22)
    if port != 22:
        kept["port"] = port
    transport = machine.get("transport") or "auto"
    if transport != "auto":
        kept["transport"] = transport
    return kept


def _atomic_write(path, text):
    mode = os.stat(path).st_mode
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def add_machine(path, payload):
    """Append one machine. Existing machines and the rest of the file stay as they are."""
    existing = load_config(path)["machines"]
    record = normalize_machine(payload, existing)
    loaded = _write_machines(path, [machine_record(item) for item in existing] + [record])
    return next(item for item in loaded if item["name"] == record["name"])


def update_machine(path, name, payload):
    """Replace one machine in place. The list order does not change."""
    existing = load_config(path)["machines"]
    index = next((i for i, item in enumerate(existing) if item["name"] == name), None)
    if index is None:
        raise LookupError(f"没有这台机器：{name}")
    others = [item for item in existing if item["name"] != name]
    record = normalize_machine(payload, others)
    record.update(_kept_fields(existing[index]))
    records = [machine_record(item) for item in existing]
    records[index] = record
    loaded = _write_machines(path, records)
    return loaded[index]


def delete_machine(path, name):
    """Remove one machine. Sample history in the database is left untouched."""
    existing = load_config(path)["machines"]
    if not any(item["name"] == name for item in existing):
        raise LookupError(f"没有这台机器：{name}")
    records = [machine_record(item) for item in existing if item["name"] != name]
    _write_machines(path, records)


class ConfigStore:
    """按 mtime 缓存配置；解析失败时保留上一份可用配置。"""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._mtime = None
        self._cfg = None

    def get(self):
        with self._lock:
            try:
                mtime = os.path.getmtime(self.path)
            except OSError:
                if self._cfg is None:
                    raise
                return self._cfg
            if self._cfg is None or mtime != self._mtime:
                try:
                    cfg = load_config(self.path)
                except Exception as exc:  # noqa: BLE001
                    if self._cfg is None:
                        raise
                    print("[config] 重新加载失败，沿用上一份配置：%s" % exc, flush=True)
                    return self._cfg
                self._cfg, self._mtime = cfg, mtime
            return self._cfg


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self, path):
        self.path = path
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(samples)")}
            if "model" not in columns:
                conn.execute("ALTER TABLE samples ADD COLUMN model TEXT")
            conn.commit()
        finally:
            conn.close()

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _conn(self):
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def record(self, ts, machine, chips, ok, chips_total, error, elapsed_ms, method):
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO runs(ts, machine, ok, chips_ok, chips_total, elapsed_ms, method, error) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (ts, machine, 1 if ok else 0,
                 sum(1 for c in chips if c.get("pct") is not None),
                 chips_total, elapsed_ms, method, error),
            )
            rows = [
                (ts, machine, c["slot"], c.get("card"), c.get("dev"),
                 c.get("used_mb"), c.get("total_mb"), c.get("pct"),
                 c.get("aicore"), c.get("hbm_bw"), c.get("temp"), c.get("procs"),
                 c.get("model"))
                for c in chips
            ]
            if rows:
                conn.executemany(
                    "INSERT OR REPLACE INTO samples(ts, machine, chip, card, dev, used_mb, "
                    "total_mb, pct, aicore, hbm_bw, temp, procs, model) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    rows,
                )

    def latest(self, machine):
        with self._conn() as conn:
            row = conn.execute(
                "SELECT MAX(ts) AS ts FROM samples WHERE machine=?", (machine,)).fetchone()
            ts = row["ts"]
            if ts is None:
                return None
            chips = [dict(r) for r in conn.execute(
                "SELECT chip, card, dev, used_mb, total_mb, pct, aicore, hbm_bw, temp, procs, model "
                "FROM samples WHERE machine=? AND ts=? ORDER BY chip", (machine, ts)).fetchall()]
        return {"ts": ts, "chips": chips}

    def latest_run(self, machine):
        with self._conn() as conn:
            row = conn.execute(
                "SELECT ts, machine, ok, chips_ok, chips_total, elapsed_ms, method, error "
                "FROM runs WHERE machine=? ORDER BY ts DESC LIMIT 1", (machine,)).fetchone()
        return dict(row) if row else None

    def history(self, machine, end_ts, minutes, step=60):
        end = int(end_ts // step * step)
        start = end - (minutes - 1) * step
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT ts, chip, pct FROM samples WHERE machine=? AND ts>=? AND ts<=? "
                "AND pct IS NOT NULL", (machine, start, end)).fetchall()
        cells = {(r["ts"], r["chip"]): r["pct"] for r in rows}
        buckets = [start + i * step for i in range(minutes)]
        return {"step": step, "start": start, "end": end, "times": buckets, "cells": cells}

    def daily(self, machine, day_start, day_end, bucket_seconds):
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT CAST(ts / ? AS INTEGER) * ? AS bucket, chip, AVG(pct) AS pct "
                "FROM samples WHERE machine=? AND ts>=? AND ts<? AND pct IS NOT NULL "
                "GROUP BY bucket, chip",
                (bucket_seconds, bucket_seconds, machine, day_start, day_end)).fetchall()
        return {(r["bucket"], r["chip"]): round(r["pct"], 1) for r in rows}

    def prune(self, before_ts):
        with self._conn() as conn:
            conn.execute("DELETE FROM samples WHERE ts < ?", (before_ts,))
            conn.execute("DELETE FROM runs WHERE ts < ?", (before_ts,))

    def count_samples(self):
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) AS n FROM samples").fetchone()["n"]


# ---------------------------------------------------------------- collector

DEMO_PROFILES = [(58, 34), (16, 18), (74, 18), (30, 24), (44, 26), (8, 12)]
METHOD_LABELS = {"local": "本地 DCMI", "agent": "Agent（SSH）", "ssh": "SSH 直采", "demo": "演示数据"}


def demo_pct(idx, slot, ts):
    base, swing = DEMO_PROFILES[idx % len(DEMO_PROFILES)]
    phase = idx * 0.9 + slot * 0.37
    wave = 0.55 * math.sin(2 * math.pi * ts / 86400.0 + phase) \
        + 0.30 * math.sin(2 * math.pi * ts / 21600.0 + slot * 1.1) \
        + 0.15 * math.sin(2 * math.pi * ts / 3600.0 + phase * 2.0)
    pct = base + swing * wave
    if slot % 7 == 3:
        pct -= 18
    return max(1.0, min(99.0, pct))


def demo_chips(idx, ts):
    chips = []
    for slot in range(16):
        card, dev = divmod(slot, 2)
        pct = round(demo_pct(idx, slot, ts), 1)
        total = 65536
        chips.append({
            "slot": slot, "card": card, "dev": dev,
            "total_mb": total, "used_mb": int(total * pct / 100.0),
            "pct": pct,
            "aicore": max(0, int(60 + 40 * math.sin(2 * math.pi * ts / 1800.0 + slot))),
            "hbm_util": int(pct),
            "hbm_bw": max(0, int(30 + 30 * math.sin(2 * math.pi * ts / 900.0 + slot * 2))),
            "temp": int(40 + 12 * math.sin(2 * math.pi * ts / 7200.0 + slot * 0.6)),
            "procs": (slot % 4),
            "proc_mem_mb": int(total * pct / 100.0 * 0.92),
        })
    return chips


def ssh_argv(machine, cfg):
    col = cfg["collector"]
    return [
        "ssh", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=%d" % col["ssh_connect_timeout"],
        "-p", str(machine["port"]),
        "%s@%s" % (machine["user"], machine["ip"]),
    ]


def ssh_agent_json(machine, cfg, flag="--dump"):
    """经 SSH 让目标机上的 agent 把本机接口结果打到 stdout。

    后端与 agent 之间只有这一条 SSH。不向目标机的网卡地址发 HTTP。
    flag 为 --dump（完整快照）或 --health。
    """
    if flag not in ("--dump", "--health"):
        raise ValueError("flag 只能是 --dump 或 --health")
    remote_dir = cfg["agent"]["remote_dir"]
    col = cfg["collector"]
    remote = " ".join(shlex.quote(part) for part in (
        "python3",
        os.path.join(remote_dir, "agent.py"),
        "--port", str(int(cfg["agent"]["port"])),
        flag,
        "--timeout", str(col["agent_timeout_seconds"]),
    ))
    cmd = ssh_argv(machine, cfg) + [remote]
    timeout = col["agent_timeout_seconds"] + col["ssh_connect_timeout"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("SSH 超时（%ds）" % timeout)
    payload = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            payload = None
    if payload is None:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = tail[-1][:200] if tail else ""
        raise RuntimeError("远端 agent 未返回 JSON (rc=%s) %s" % (proc.returncode, detail))
    return payload


def _collection_enabled(config_path):
    """Missing collector.json means collection is on."""
    from lmcat.hbmm import collection_enabled_for_config

    return collection_enabled_for_config(config_path)


class Collector(threading.Thread):
    def __init__(self, store, config_store, demo=False, record=True):
        super().__init__(name="collector", daemon=True)
        self.store = store
        self.config_store = config_store
        self.demo = demo
        self.record = record
        self.stop_event = threading.Event()
        self._probe_source = None
        self._probe_source_mtime = None

    def stop(self):
        self.stop_event.set()

    def _source(self):
        path = os.path.join(BASE_DIR, "probe.py")
        mtime = os.path.getmtime(path)
        if self._probe_source is None or mtime != self._probe_source_mtime:
            with open(path, encoding="utf-8") as fh:
                self._probe_source = fh.read()
            self._probe_source_mtime = mtime
        return self._probe_source

    def run(self):
        while not self.stop_event.is_set():
            if not self.record or not _collection_enabled(self.config_store.path):
                self.stop_event.wait(2)
                continue
            try:
                cfg = self.config_store.get()
            except Exception:
                traceback.print_exc()
                self.stop_event.wait(5)
                continue
            try:
                self.collect_once(cfg)
            except Exception:
                traceback.print_exc()
            interval = cfg["collector"]["interval_seconds"]
            next_at = (int(time.time()) // interval + 1) * interval
            self.stop_event.wait(max(1.0, next_at - time.time()))

    def collect_once(self, cfg):
        interval = cfg["collector"]["interval_seconds"]
        ts = int(time.time() // interval * interval)
        machines = cfg["machines"]
        results = {}
        if machines:
            with ThreadPoolExecutor(max_workers=min(8, len(machines))) as pool:
                futures = {pool.submit(self._probe_one, m, cfg, ts, i): m
                           for i, m in enumerate(machines)}
                for fut in as_completed(futures):
                    machine = futures[fut]
                    try:
                        results[machine["name"]] = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        results[machine["name"]] = {
                            "ok": False, "chips": [], "method": "?",
                            "error": "%s: %s" % (type(exc).__name__, exc),
                            "elapsed_ms": None,
                        }

        for machine in machines:
            result = results.get(machine["name"]) or {"ok": False, "chips": [],
                                                      "method": "?", "error": "采集无结果"}
            chips = result.get("chips") or []
            ok = bool(result.get("ok")) and any(c.get("pct") is not None for c in chips)
            errors = list(result.get("errors") or [])
            if result.get("error"):
                errors.insert(0, result["error"])
            error_text = "; ".join(str(e) for e in errors)[:800] or None
            self.store.record(ts, machine["name"], chips, ok, len(chips),
                              error_text, result.get("elapsed_ms"),
                              result.get("method") or "?")

        retention = cfg["collector"]["retention_days"]
        if ts % 3600 < interval:
            self.store.prune(int(time.time()) - retention * 86400)

    def _probe_one(self, machine, cfg, ts, index):
        if self.demo:
            t0 = time.perf_counter()
            chips = demo_chips(index, ts)
            return {"ok": True, "chips": chips, "errors": [], "method": "demo",
                    "elapsed_ms": int((time.perf_counter() - t0) * 1000)}

        if machine["local"]:
            t0 = time.perf_counter()
            result = probe.collect()
            result["method"] = "local"
            result["elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
            return result

        if machine["transport"] == "ssh":
            return self._ssh_probe(machine, cfg)

        last_error = None
        for attempt in range(2):
            try:
                t0 = time.perf_counter()
                payload = ssh_agent_json(machine, cfg, "--dump")
                payload["method"] = "agent"
                payload["elapsed_ms"] = int((time.perf_counter() - t0) * 1000)
                return payload
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt == 0:
                    time.sleep(0.2)

        if cfg["collector"]["ssh_fallback"]:
            result = self._ssh_probe(machine, cfg)
            if not result.get("ok") and last_error is not None:
                result["error"] = "agent 不可用（%s）；%s" % (last_error, result.get("error") or "")
            return result

        return {"ok": False, "chips": [], "method": "agent",
                "error": "agent 不可用：%s" % last_error, "elapsed_ms": None}

    def _ssh_probe(self, machine, cfg):
        col = cfg["collector"]
        cmd = ssh_argv(machine, cfg) + ["python3", "-"]
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                cmd, input=self._source(), capture_output=True, text=True,
                timeout=col["ssh_timeout_seconds"],
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "chips": [], "method": "ssh",
                    "error": "SSH 超时（%ds）" % col["ssh_timeout_seconds"],
                    "elapsed_ms": int((time.perf_counter() - t0) * 1000)}

        payload = None
        for line in proc.stdout.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    payload = None
        elapsed = int((time.perf_counter() - t0) * 1000)
        if payload is None:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            return {"ok": False, "chips": [], "method": "ssh",
                    "error": "远端未返回 JSON (rc=%s) %s" % (
                        proc.returncode, tail[-1][:200] if tail else ""),
                    "elapsed_ms": elapsed}
        payload["method"] = "ssh"
        payload["elapsed_ms"] = elapsed
        return payload


# ---------------------------------------------------------------- app / api

def day_start_for(date_str):
    now = time.time()
    if date_str and DATE_RE.match(date_str):
        try:
            return int(time.mktime(time.strptime(date_str, "%Y-%m-%d"))), date_str
        except (ValueError, OverflowError):
            pass
    lt = time.localtime(now)
    return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))), \
        time.strftime("%Y-%m-%d", lt)


def chip_label(chip):
    if chip.get("card") is None or chip.get("dev") is None:
        return "Chip %02d" % chip["chip"]
    return "NPU %d · Chip %d" % (chip["card"], chip["dev"])


class App:
    def __init__(self, store, config_store, demo=False):
        self.store = store
        self.config_store = config_store
        self.demo = demo
        self.started_at = int(time.time())

    def _machine_summary(self, machine, interval):
        now = int(time.time())
        latest = self.store.latest(machine["name"])
        run = self.store.latest_run(machine["name"])
        chips = latest["chips"] if latest else []

        used = sum(c["used_mb"] or 0 for c in chips)
        total = sum(c["total_mb"] or 0 for c in chips)
        pcts = [c["pct"] for c in chips if c["pct"] is not None]
        overall = round(used * 100.0 / total, 1) if total else None
        avg = round(sum(pcts) / len(pcts), 1) if pcts else None
        max_chip = max(chips, key=lambda c: c["pct"]) if pcts else None
        idle = sum(1 for p in pcts if p < 5)

        online = bool(run and run["ok"] and latest and now - latest["ts"] <= interval * 3)
        return {
            "name": machine["name"],
            "label": machine["label"],
            "ip": machine["ip"],
            "external_ip": machine["external_ip"],
            "local": machine["local"],
            "online": online,
            "last_ts": latest["ts"] if latest else None,
            "stale_seconds": 0 if not latest else max(0, now - latest["ts"]),
            "error": (run["error"] if run and not run["ok"] else None),
            "method": (run["method"] if run else None),
            "method_label": METHOD_LABELS.get(run["method"], run["method"]) if run else None,
            "chips_total": len(chips) if chips else (run["chips_total"] if run else 0),
            "cards_total": len({c["card"] for c in chips if c.get("card") is not None}),
            "chips_ok": sum(1 for c in chips if c["pct"] is not None),
            "used_mb": used,
            "total_mb": total,
            "pct": overall,
            "avg_pct": avg,
            "idle_chips": idle,
            "max_pct": max_chip["pct"] if max_chip else None,
            "max_chip": chip_label(max_chip) if max_chip else None,
        }

    def build_state(self, selected_name, date_str):
        cfg = self.config_store.get()
        now = int(time.time())
        interval = cfg["collector"]["interval_seconds"]
        history_minutes = cfg["collector"]["history_minutes"]
        bucket = cfg["collector"]["day_bucket_seconds"]

        machines = cfg["machines"]
        summaries = [self._machine_summary(m, interval) for m in machines]

        selected = None
        for m in machines:
            if m["name"] == selected_name:
                selected = m
                break
        if selected is None and machines:
            selected = machines[0]
        if selected is None:
            return {
                "now": now,
                "started_at": self.started_at,
                "demo": self.demo,
                "refresh_seconds": interval,
                "history_minutes": history_minutes,
                "retention_days": cfg["collector"]["retention_days"],
                "agent_port": cfg["agent"]["port"],
                "today": time.strftime("%Y-%m-%d", time.localtime(now)),
                "machines": [],
                "selected": None,
                "collecting": _collection_enabled(self.config_store.path),
            }

        latest = self.store.latest(selected["name"])
        run = self.store.latest_run(selected["name"])
        chips = latest["chips"] if latest else []
        slots = [c["chip"] for c in chips]
        chips_meta = [{
            "slot": c["chip"], "card": c["card"], "dev": c["dev"],
            "label": chip_label(c),
        } for c in chips]

        end_ts = latest["ts"] if latest else now
        hist = self.store.history(selected["name"], end_ts, history_minutes)
        hist_values = [[hist["cells"].get((t, slot)) for slot in slots] for t in hist["times"]]

        day_start, day_str = day_start_for(date_str)
        day_end = day_start + 86400
        is_today = day_str == time.strftime("%Y-%m-%d", time.localtime(now))
        limit = min(day_end, now + 1) if is_today else day_end
        buckets = list(range(day_start, limit, bucket))
        daily_cells = self.store.daily(selected["name"], day_start, day_end, bucket)
        daily_values = [[daily_cells.get((b, slot)) for slot in slots] for b in buckets]

        return {
            "now": now,
            "started_at": self.started_at,
            "demo": self.demo,
            "refresh_seconds": interval,
            "history_minutes": history_minutes,
            "retention_days": cfg["collector"]["retention_days"],
            "agent_port": cfg["agent"]["port"],
            "today": time.strftime("%Y-%m-%d", time.localtime(now)),
            "machines": summaries,
            "collecting": _collection_enabled(self.config_store.path),
            "selected": {
                "name": selected["name"],
                "label": selected["label"],
                "ip": selected["ip"],
                "external_ip": selected["external_ip"],
                "local": selected["local"],
                "online": bool(run and run["ok"]) and end_ts >= now - interval * 3,
                "last_ts": latest["ts"] if latest else None,
                "error": (run["error"] if run and not run["ok"] else None),
                "method": run["method"] if run else None,
                "chips": chips,
                "chips_meta": chips_meta,
                "history": {"step": hist["step"], "times": hist["times"], "values": hist_values},
                "daily": {
                    "date": day_str,
                    "bucket_seconds": bucket,
                    "times": buckets,
                    "values": daily_values,
                    "is_today": is_today,
                },
            },
        }

    def health(self):
        cfg = self.config_store.get()
        now = int(time.time())
        interval = cfg["collector"]["interval_seconds"]
        machines = []
        for m in cfg["machines"]:
            latest = self.store.latest(m["name"])
            run = self.store.latest_run(m["name"])
            machines.append({
                "name": m["name"],
                "ip": m["ip"],
                "online": bool(run and run["ok"] and latest and now - latest["ts"] <= interval * 3),
                "last_ts": latest["ts"] if latest else None,
                "method": run["method"] if run else None,
                "error": run["error"] if run and not run["ok"] else None,
            })
        return {
            "ok": all(m["online"] for m in machines),
            "demo": self.demo,
            "now": now,
            "interval_seconds": interval,
            "machines": machines,
            "samples": self.store.count_samples(),
        }


def _machine_path_name(path):
    prefix = "/api/machines/"
    if not path.startswith(prefix):
        return None
    name = unquote(path[len(prefix):]).strip()
    if not name or "/" in name:
        return None
    return name


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "hbm-monitor/1.1"

    def log_message(self, fmt, *args):  # noqa: D102
        if os.environ.get("HBM_DEBUG"):
            super().log_message(fmt, *args)

    def _send(self, status, body, content_type="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload, status=200):
        self._send(status, json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                   "application/json; charset=utf-8")

    def _file(self, name, content_type):
        path = os.path.join(STATIC_DIR, name)
        try:
            with open(path, "rb") as fh:
                body = fh.read()
        except OSError:
            return self._json({"error": "not found"}, 404)
        self._send(200, body, content_type, {"Cache-Control": "no-cache"})

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 8192:
            self._json({"error": "payload too large"}, 413)
            return None
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json({"error": "invalid json"}, 400)
            return None

    def _machine_result(self, fn, *args, status=200):
        try:
            machine = fn(self.server.app.config_store.path, *args)
        except LookupError as exc:
            return self._json({"error": str(exc)}, 404)
        except ValueError as exc:
            return self._json({"error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._json({"error": "%s: %s" % (type(exc).__name__, exc)}, 500)
        if machine is None:
            return self._json({"ok": True}, status)
        return self._json({"ok": True, "machine": public_machine(machine)}, status)

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/api/machines":
            return self._json({"error": "not found"}, 404)
        payload = self._read_json()
        if payload is None:
            return None
        return self._machine_result(add_machine, payload, status=201)

    def do_PUT(self):  # noqa: N802
        name = _machine_path_name(urlparse(self.path).path)
        if name is None:
            return self._json({"error": "not found"}, 404)
        payload = self._read_json()
        if payload is None:
            return None
        return self._machine_result(update_machine, name, payload)

    def do_DELETE(self):  # noqa: N802
        name = _machine_path_name(urlparse(self.path).path)
        if name is None:
            return self._json({"error": "not found"}, 404)
        return self._machine_result(delete_machine, name)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path in ("/", "/index.html"):
                return self._file("index.html", "text/html; charset=utf-8")
            if path == "/app.js":
                return self._file("app.js", "application/javascript; charset=utf-8")
            if path == "/style.css":
                return self._file("style.css", "text/css; charset=utf-8")
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")

            app = self.server.app
            if path == "/api/state":
                qs = parse_qs(parsed.query)
                machine = (qs.get("machine") or [None])[0]
                date_str = (qs.get("date") or [None])[0]
                return self._json(app.build_state(machine, date_str))
            if path == "/api/health":
                return self._json(app.health())
            if path == "/api/machines":
                cfg = app.config_store.get()
                return self._json({
                    "machines": [public_machine(item) for item in cfg["machines"]],
                })
            return self._json({"error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._json({"error": "%s: %s" % (type(exc).__name__, exc)}, 500)


# ---------------------------------------------------------------- demo seed

def seed_demo(store, cfg, hours=24):
    if store.count_samples() > 0:
        return
    machines = cfg["machines"]
    now = int(time.time())
    interval = cfg["collector"]["interval_seconds"]
    start = (now // interval) * interval - int(hours * 3600)
    ts_list = list(range(start, now, interval))
    print("[demo] 预生成 %d 分钟 × %d 台的演示历史数据…" % (len(ts_list), len(machines)),
          flush=True)
    for idx, machine in enumerate(machines):
        with store._conn() as conn:
            for ts in ts_list:
                chips = demo_chips(idx, ts)
                conn.execute(
                    "INSERT OR REPLACE INTO runs(ts, machine, ok, chips_ok, chips_total, "
                    "elapsed_ms, method, error) VALUES (?,?,?,?,?,?,?,?)",
                    (ts, machine["name"], 1, 16, 16, 3, "demo", None))
                conn.executemany(
                    "INSERT OR REPLACE INTO samples(ts, machine, chip, card, dev, used_mb, total_mb, "
                    "pct, aicore, hbm_bw, temp, procs) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(ts, machine["name"], c["slot"], c["card"], c["dev"], c["used_mb"],
                      c["total_mb"], c["pct"], c["aicore"], c["hbm_bw"], c["temp"], c["procs"])
                     for c in chips])
    print("[demo] 完成", flush=True)


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description="Ascend HBM 监控服务")
    parser.add_argument("--config", default=os.path.join(BASE_DIR, "config.yaml"))
    parser.add_argument("--db", default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--demo", action="store_true", help="用合成数据演示界面（不访问真实 NPU）")
    parser.add_argument("--seed-demo-hours", type=float, default=24)
    args = parser.parse_args()

    os.makedirs(LOG_DIR, exist_ok=True)
    config_store = ConfigStore(args.config)
    cfg = config_store.get()

    db_path = args.db or os.path.join(BASE_DIR, "data", "demo.db" if args.demo else "hbm.db")
    store = Store(db_path)
    if args.demo:
        seed_demo(store, cfg, args.seed_demo_hours)

    bind = args.host or cfg["server"]["bind"]
    port = args.port or cfg["server"]["port"]

    app = App(store, config_store, demo=args.demo)
    server = ThreadingHTTPServer((bind, port), Handler)
    server.daemon_threads = True
    server.app = app

    collector = Collector(store, config_store, demo=args.demo)
    collector.start()

    def _term(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)

    print("HBM 监控服务启动：http://%s:%d  (机器 %d 台，间隔 %ds%s)" % (
        bind, port, len(cfg["machines"]), cfg["collector"]["interval_seconds"],
        "，演示模式" if args.demo else ""), flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        collector.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
