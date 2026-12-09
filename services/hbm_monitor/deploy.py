#!/usr/bin/env python3
"""把 HBM 采集 agent 部署到 config.yaml 里的各台机器，并托管为 systemd 用户服务。

在**后端所在机器**上执行（它需要能免密 SSH 到各目标机）：

    python3 deploy.py deploy                 # 部署/更新所有非 local 机器
    python3 deploy.py deploy --only hwb8     # 只操作指定机器
    python3 deploy.py status                 # 查看各机 agent 状态（含真实采集自检）
    python3 deploy.py restart
    python3 deploy.py stop

local: true 的机器（后端所在机）默认跳过——它由后端直接读本机 DCMI。
"""

import argparse
import base64
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from server import ConfigStore, load_config  # noqa: E402

SERVICE = "hbm-agent.service"
UNIT_PATH = "$HOME/.config/systemd/user/" + SERVICE
SELFTEST_PATTERN = "agent[.]py --config"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def resolve_bind(machine, cfg):
    """agent 监听地址：机器级 agent_bind > 全局 agent.bind > 该机内网 IP。"""
    return machine.get("agent_bind") or cfg["agent"]["bind"] or machine["ip"]


def health_url_host(machine, cfg):
    host = resolve_bind(machine, cfg)
    if host in ("0.0.0.0", "::"):
        host = machine["ip"]
    return host


def ssh_args(machine):
    return [
        "ssh", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=10",
        "-p", str(machine["port"]),
        "%s@%s" % (machine["user"], machine["ip"]),
    ]


class SshError(RuntimeError):
    pass


def run(machine, command, stdin=None, timeout=90):
    try:
        proc = subprocess.run(
            ssh_args(machine) + [command],
            input=stdin, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise SshError("SSH 超时（%d 秒）" % timeout)
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise SshError("rc=%d %s" % (proc.returncode, message[-1][:300] if message else ""))
    return (proc.stdout or "").strip()


def upload(machine, remote_dir, remote_path, content, mode="644"):
    """通过 stdin 写文件（内容里可以包含任意引号）。"""
    if not remote_path.startswith("/"):
        raise ValueError("只支持绝对路径：%s" % remote_path)
    cmd = "mkdir -p %s && cat > %s && chmod %s %s" % (
        shlex.quote(remote_dir), shlex.quote(remote_path), mode, shlex.quote(remote_path))
    run(machine, cmd, stdin=content)


def write_base64(machine, remote_dir, remote_path, text, mode="600"):
    if not remote_path.startswith("/"):
        raise ValueError("只支持绝对路径：%s" % remote_path)
    blob = base64.b64encode(text.encode("utf-8")).decode("ascii")
    cmd = "mkdir -p %s && printf %%s %s | base64 -d > %s && chmod %s %s" % (
        shlex.quote(remote_dir), blob, shlex.quote(remote_path), mode, shlex.quote(remote_path))
    run(machine, cmd)


def exec_command(remote_dir, python_bin, group):
    base = "%s %s/agent.py --config %s/agent.json" % (python_bin, remote_dir, remote_dir)
    if group:
        return '/usr/bin/sg %s -c "%s"' % (group, base)
    return base


def unit_text(remote_dir, python_bin, group):
    return """[Unit]
Description=HBM monitor agent
After=network.target

[Service]
Type=simple
WorkingDirectory={dir}
ExecStart={cmd}
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=5
StandardOutput=append:{dir}/logs/agent.log
StandardError=append:{dir}/logs/agent.log

[Install]
WantedBy=default.target
""".format(dir=remote_dir, cmd=exec_command(remote_dir, python_bin, group))


def run_text(remote_dir, python_bin, group):
    base = "%s agent.py --config agent.json" % python_bin
    if group:
        base = '/usr/bin/sg %s -c "%s"' % (group, base)
    return """#!/bin/sh
cd "$(dirname "$0")"
exec %s >> logs/agent.log 2>&1
""" % base


def deploy_machine(machine, cfg, dry_run=False):
    ag = cfg["agent"]
    remote_dir = ag["remote_dir"]
    result = {"name": machine["name"], "ip": machine["ip"], "service": "—", "health": "—",
              "direct": "—"}

    if dry_run:
        result["service"] = "dry-run"
        result["health"] = "dry-run"
        return result

    env = run(machine, "command -v python3 && "
                       "(systemctl --user show-environment >/dev/null 2>&1 "
                       "&& echo SYSTEMD=yes || echo SYSTEMD=no)")
    lines = [ln.strip() for ln in env.splitlines() if ln.strip()]
    python_bin = next((ln for ln in lines if ln.startswith("/")), "/usr/bin/python3")
    has_systemd = any(ln == "SYSTEMD=yes" for ln in lines)
    result["python"] = python_bin

    run(machine, "mkdir -p %s %s/logs %s/run && chmod 700 %s" % (
        shlex.quote(remote_dir), shlex.quote(remote_dir),
        shlex.quote(remote_dir), shlex.quote(remote_dir)))

    upload(machine, remote_dir, remote_dir + "/probe.py",
           open(os.path.join(BASE_DIR, "probe.py"), encoding="utf-8").read())
    upload(machine, remote_dir, remote_dir + "/agent.py",
           open(os.path.join(BASE_DIR, "agent.py"), encoding="utf-8").read())

    bind = resolve_bind(machine, cfg)
    group = machine.get("agent_group") or ""
    result["bind"] = bind
    result["group"] = group or "—"
    agent_cfg = json.dumps({"port": ag["port"], "bind": bind, "token": ag["token"]},
                           ensure_ascii=False)
    write_base64(machine, remote_dir, remote_dir + "/agent.json", agent_cfg, mode="600")

    write_base64(machine, remote_dir, remote_dir + "/run.sh",
                 run_text(remote_dir, python_bin, group), mode="755")

    # 停掉旧进程（systemd 或上一次 nohup 启动的）
    run(machine, "systemctl --user stop %s >/dev/null 2>&1 || true; "
                 "pkill -f '%s' >/dev/null 2>&1 || true; sleep 0.3; true" % (
                     SERVICE, SELFTEST_PATTERN))

    if has_systemd:
        write_base64(machine, remote_dir,
                     "/tmp/hbm-agent.service.tmp", unit_text(remote_dir, python_bin, group),
                     mode="644")
        run(machine, "mkdir -p $(dirname %s) && cp /tmp/hbm-agent.service.tmp %s && "
                     "systemctl --user daemon-reload && "
                     "(loginctl show-user $(id -un) 2>/dev/null | grep -q 'Linger=yes' "
                     "|| loginctl enable-linger $(id -un) >/dev/null 2>&1 || true) && "
                     "systemctl --user enable %s >/dev/null 2>&1 || true; "
                     "systemctl --user restart %s && sleep 1 && "
                     "systemctl --user is-active %s" % (
                         UNIT_PATH, UNIT_PATH, SERVICE, SERVICE, SERVICE))
        result["service"] = "systemd"
    else:
        run(machine, "cd %s && (nohup ./run.sh >/dev/null 2>&1 & echo $! > run/agent.pid); sleep 1" %
            shlex.quote(remote_dir))
        result["service"] = "nohup"

    health = selftest(machine, remote_dir, python_bin)
    if health is None:
        # systemd 启了但服务没起来时，退回 nohup 再试一次
        run(machine, "systemctl --user stop %s >/dev/null 2>&1 || true; "
                     "cd %s && (nohup ./run.sh >/dev/null 2>&1 & echo $! > run/agent.pid); "
                     "sleep 1" % (SERVICE, shlex.quote(remote_dir)))
        result["service"] = "nohup"
        health = selftest(machine, remote_dir, python_bin)
    result["health"] = health or "FAILED"
    result["direct"] = direct_health(machine, cfg)
    return result


def direct_health(machine, cfg):
    """从部署机（后端所在机）直接访问 agent，验证内网数据链路。"""
    ag = cfg["agent"]
    url = "http://%s:%d/health" % (health_url_host(machine, cfg), ag["port"])
    req = urllib.request.Request(url, headers={"X-Agent-Token": ag["token"]})
    try:
        start = time.time()
        with _OPENER.open(req, timeout=6) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if payload.get("ok"):
            return "ok · %.0fms" % ((time.time() - start) * 1000)
    except Exception:  # noqa: BLE001
        pass
    return "不可达（后端将回退 SSH 直采）"


def selftest(machine, remote_dir, python_bin, attempts=6, delay=0.6):
    """agent 刚拉起时 DCMI 初始化可能还没就绪，多试几次再判失败。"""
    for _ in range(attempts):
        try:
            out = run(machine, "cd %s && %s agent.py --config agent.json --selftest" % (
                shlex.quote(remote_dir), shlex.quote(python_bin)), timeout=30)
            payload = json.loads(out.splitlines()[-1])
            if payload.get("ok"):
                return "ok · %s 卡 · 平均 %.1f%%" % (
                    payload.get("chips", 0), payload.get("avg_pct") or 0.0)
        except (SshError, IndexError, json.JSONDecodeError):
            pass
        time.sleep(delay)
    return None


def targets(cfg, only, include_local):
    machines = cfg["machines"]
    if not include_local:
        machines = [m for m in machines if not m["local"]]
    if only:
        wanted = {name.strip() for name in only.split(",") if name.strip()}
        machines = [m for m in machines if m["name"] in wanted]
    return machines


def main():
    parser = argparse.ArgumentParser(description="部署/管理 HBM 采集 agent")
    parser.add_argument("action", nargs="?", default="deploy",
                        choices=["deploy", "status", "restart", "stop"])
    parser.add_argument("--config", default=os.path.join(BASE_DIR, "config.yaml"))
    parser.add_argument("--only", default=None, help="只操作指定机器，逗号分隔，如 hwb8,hwb12")
    parser.add_argument("--include-local", action="store_true", help="也给 local: true 的机器装 agent")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if not cfg["agent"]["token"]:
        print("警告：agent.token 为空，agent 将不做鉴权", file=sys.stderr)

    machines = targets(cfg, args.only, args.include_local)
    if not machines:
        print("没有匹配的机器（local: true 的机器默认跳过，可用 --include-local）")
        return 1

    rows, failed = [], 0
    for machine in machines:
        print("→ %s (%s)" % (machine["name"], machine["ip"]), flush=True)
        try:
            if args.action in ("deploy", "restart"):
                row = deploy_machine(machine, cfg, dry_run=args.dry_run)
                if args.action == "restart" and not args.dry_run:
                    row["health"] = selftest(machine, cfg["agent"]["remote_dir"],
                                             row.get("python") or "/usr/bin/python3") or "FAILED"
            elif args.action == "status":
                python_bin = run(machine, "command -v python3")
                state = run(machine, "systemctl --user is-active %s 2>/dev/null || echo unknown" % SERVICE)
                row = {"name": machine["name"], "ip": machine["ip"], "service": state,
                       "health": selftest(machine, cfg["agent"]["remote_dir"], python_bin) or "DOWN",
                       "direct": direct_health(machine, cfg)}
            else:  # stop
                run(machine, "systemctl --user stop %s >/dev/null 2>&1 || true; "
                             "pkill -f '%s' >/dev/null 2>&1 || true; true" % (
                                 SERVICE, SELFTEST_PATTERN))
                row = {"name": machine["name"], "ip": machine["ip"], "service": "stopped",
                       "health": "—", "direct": "—"}
        except Exception as exc:  # noqa: BLE001
            failed += 1
            row = {"name": machine["name"], "ip": machine["ip"], "service": "ERROR",
                   "health": str(exc)[:180], "direct": "—"}
        if row["health"].endswith("FAILED") or row["health"] == "DOWN":
            failed += 1
        rows.append(row)

    print("\n%-10s %-16s %-10s %-24s %s" % ("机器", "内网地址", "服务", "本机自检", "后端直连"))
    print("-" * 96)
    for row in rows:
        print("%-10s %-16s %-10s %-24s %s" % (
            row["name"], row["ip"], row["service"], row["health"], row.get("direct", "—")))

    if args.action == "deploy" and not args.dry_run:
        print("\n提示：后端会在下一个采集周期自动使用 agent（无需重启后端）。")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
