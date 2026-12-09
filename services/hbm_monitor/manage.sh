#!/usr/bin/env bash
# HBM 监控后端的启动/停止/状态管理（优先 systemd 用户服务，否则 nohup）。
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
PORT=$("$PY" -c 'import yaml;print((yaml.safe_load(open("config.yaml")) or {}).get("server",{}).get("port",18080))' 2>/dev/null || echo 18080)
SERVICE="hbm-monitor.service"
UNIT="$HOME/.config/systemd/user/$SERVICE"
mkdir -p logs run data

systemd_ok() { systemctl --user show-environment >/dev/null 2>&1; }

install_service() {
  mkdir -p "$(dirname "$UNIT")"
  cat > "$UNIT" <<EOF
[Unit]
Description=HBM monitor backend
After=network.target

[Service]
Type=simple
WorkingDirectory=$PWD
ExecStart=$PY $PWD/server.py --config $PWD/config.yaml
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=5
StandardOutput=append:$PWD/logs/server.log
StandardError=append:$PWD/logs/server.log

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable "$SERVICE" >/dev/null 2>&1 || true
  systemctl --user restart "$SERVICE"
  loginctl enable-linger "$USER" >/dev/null 2>&1 || true
  sleep 1
  echo "service $SERVICE: $(systemctl --user is-active "$SERVICE" || true)"
}

start() {
  if [ -f "$UNIT" ] && systemd_ok; then
    systemctl --user restart "$SERVICE"
    sleep 1
    echo "service $SERVICE: $(systemctl --user is-active "$SERVICE" || true)"
    return 0
  fi
  if [ -f run/server.pid ] && kill -0 "$(cat run/server.pid)" 2>/dev/null; then
    echo "already running (pid $(cat run/server.pid))"
    return 0
  fi
  nohup "$PY" server.py --config config.yaml >> logs/server.log 2>&1 &
  echo $! > run/server.pid
  echo "started (pid $(cat run/server.pid))"
}

stop() {
  if [ -f "$UNIT" ] && systemd_ok; then
    systemctl --user stop "$SERVICE" 2>/dev/null || true
  fi
  if [ -f run/server.pid ]; then
    kill "$(cat run/server.pid)" 2>/dev/null || true
    rm -f run/server.pid
  fi
  pkill -f "server[.]py --config" 2>/dev/null || true
  echo "stopped"
}

status() {
  if [ -f "$UNIT" ] && systemd_ok; then
    echo "systemd: $(systemctl --user is-active "$SERVICE" 2>/dev/null || true)"
  elif [ -f run/server.pid ] && kill -0 "$(cat run/server.pid)" 2>/dev/null; then
    echo "pid $(cat run/server.pid) running"
  else
    echo "not running"
  fi
  if command -v curl >/dev/null 2>&1; then
    curl -sS --noproxy '*' -m 5 "http://127.0.0.1:${PORT}/api/health" 2>/dev/null || echo "health: unreachable"
    echo
  fi
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) status ;;
  logs) tail -f logs/server.log ;;
  install-service) install_service ;;
  *) echo "用法: $0 {start|stop|restart|status|logs|install-service}"; exit 1 ;;
esac
