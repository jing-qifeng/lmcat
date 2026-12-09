#!/usr/bin/env bash
# 部署机使用：拉取中央仓最新代码，重启后端；--agents 时同步目标机 agent
set -euo pipefail
cd "$(dirname "$0")"
git pull --ff-only
systemctl --user restart hbm-monitor.service
sleep 1
systemctl --user is-active hbm-monitor.service
if [ "${1:-}" = "--agents" ]; then
  python3 deploy.py deploy
fi
