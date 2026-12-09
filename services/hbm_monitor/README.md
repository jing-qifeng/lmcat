# HBM 占用监控（Ascend 910 × 64 卡）

每分钟采集 4 台机器、每台 16 个芯片的 HBM 占用，网页按机器切换展示当前快照、
最近 180 分钟热力条和按天分布；颜色由冷（蓝）到暖（红）表示占用率。

## 访问方式

后端只监听 `127.0.0.1`，从本机打通 SSH 隧道后访问：

```bash
ssh -N -L 18080:127.0.0.1:18080 jqf@115.120.90.25
# 然后浏览器打开 http://127.0.0.1:18080
```

若本机 18080 被占用，换一个本地端口即可（例如 `-L 18081:127.0.0.1:18080`）。

## 架构

```
浏览器 ──SSH 隧道──> hwb25 后端 (127.0.0.1:18080, systemd: hbm-monitor)
                       ├── 本地 DCMI                         → hwb25 (192.168.0.122)
                       ├── ssh jqf@192.168.0.110 → 127.0.0.1:18081 → hwb8   agent
                       ├── ssh jqf@192.168.0.50  → 127.0.0.1:18081 → hwb12  agent
                       └── ssh jqf@192.168.0.223 → 127.0.0.1:18081 → hwb137 agent
```

- 公网只开放 22 端口。后端到各机只走 SSH，不向目标机网卡发 HTTP。
- agent 只绑定 `127.0.0.1`。后端 SSH 进去执行 `agent.py --port <端口> --dump`，
  由目标机本机进程访问这个回环端口。
- agent 不可用时自动回退 SSH 直采（`probe.py` 经 stdin 在目标机执行），页面可看到“采集方式”。

## 文件

| 文件 | 说明 |
|---|---|
| `config.yaml` | 机器列表、采集间隔、agent 端口与安装目录 |
| `server.py` | 后端：定时采集、SQLite、HTTP API、静态页面 |
| `agent.py` | 目标机本地采集 agent（DCMI 直读，HTTP 服务） |
| `probe.py` | DCMI 采集实现；也可单独运行调试 `python3 probe.py --pretty` |
| `deploy.py` | 把 agent 部署/更新到各目标机（systemd 用户服务 + linger） |
| `manage.sh` | 后端启停/状态/日志 |
| `static/` | 看板前端（原生 JS，无外部依赖） |
| `data/hbm.db` | 采样库（WAL，默认保留 30 天） |
| `logs/` | 后端、隧道（历史）、agent 日志 |

## 配置说明（config.yaml）

```yaml
server:      {bind: 127.0.0.1, port: 18080}   # 改这里需要重启后端
collector:   {interval_seconds: 60, ...}      # 采集间隔 / 保留天数 / SSH 回退
agent:       {port: 18081, remote_dir: ...}  # 回环端口与目标机安装目录
machines:
  - name: hwb8
    ip: 192.168.0.110        # 内网地址：后端和部署工具用它访问
    external_ip: 115.120.47.8
    user: jqf
    # local: true            # 后端本机（直接读本地 DCMI，不需要 agent）
    # transport: ssh         # 强制走 SSH 直采（默认 auto：经 SSH 问 agent，失败再直采）
    # agent_group: HwHiAiUser  # systemd 启动 agent 时附加的组，DCMI 报 -8005 时用
```

采集线程每轮重读配置，**增删机器、改 IP 后无需重启后端**（下一分钟生效）。

### 新增一台机器

1. 确保后端机（hwb25）能 `ssh jqf@<内网IP>` 免密登录；
2. 在 `machines` 追加一段（`name` / `ip` / `external_ip`）；
3. 部署 agent：
   ```bash
   ssh hwb25 'cd /mnt/sdb/jqf/hbm-monitor && python3 deploy.py deploy --only <name>'
   ```
4. 看板的机器标签会在下一分钟自动出现。

删除机器：删掉配置项即可；历史采样仍保留在库里（可选手动清理）。

## 运维命令

```bash
# 后端（hwb25）
cd /mnt/sdb/jqf/hbm-monitor
./manage.sh status           # 服务状态 + /api/health
./manage.sh restart
./manage.sh logs             # tail -f logs/server.log
systemctl --user status hbm-monitor

# agent（在 hwb25 上执行）
python3 deploy.py status     # 各机服务状态 / 本机自检 / 后端直连延迟
python3 deploy.py deploy     # 重新部署全部（local: true 的机器默认跳过）
python3 deploy.py restart --only hwb8
python3 deploy.py stop --only hwb137

# agent 本机
systemctl --user status hbm-agent
ss -ltn | grep 18081
tail -n 50 /mnt/sdb/jqf/hbm-agent/logs/agent.log
```

四个服务都是 `systemd --user` + `linger=yes`，重启机器后会自动拉起。

## API

- `GET /api/state?machine=<name>&date=YYYY-MM-DD`
  返回机器列表、当前快照、最近 N 分钟热力数据、指定日期 10 分钟粒度日分布。
- `GET /api/health` 服务与各机采集状态。
- 页面每 60 秒自动刷新，带倒计时和“刷新”按钮。

## 故障排查

| 现象 | 检查 |
|---|---|
| 页面打不开 | 隧道是否在跑；`./manage.sh status`；`curl 127.0.0.1:18080/api/health` |
| 某机显示失联 | `python3 deploy.py status`；该机 `systemctl --user status hbm-agent`；`ss -ltn \| grep 18081` |
| 采集方式变成 SSH 直采 | 经 SSH 问 agent 失败，先看 `logs/` 与目标机 agent 日志；修好后下一分钟自动回到 Agent（SSH） |
| DCMI 报 `rc=-8005` | systemd 启动时缺 `HwHiAiUser` 组（hwb137 已遇到）。给该机配 `agent_group: HwHiAiUser` 后重新 deploy |

## 说明

- 历史曲线从后端首次启动开始累积；`retention_days` 到期自动清理。
- 本机开发可用演示数据（不访问 NPU）：
  `python3 server.py --demo --db data/demo.db`
- 数据只在 SQLite 里，备份 `data/hbm.db` 即可。

## 代码仓

| 角色 | 路径 |
|---|---|
| 中央 bare 仓 | `/mnt/sdb/jqf/git/hbm-monitor.git`（hwb25） |
| 部署工作副本 | `/mnt/sdb/jqf/hbm-monitor`（服务运行目录，分支 `main`） |
| 开发仓 | `/mnt/sdb/jqf/Work/AI-Daily/hbm-monitor`（从 bare 仓 clone） |

`config.yaml`、`data/`、`logs/`、`run/`、`__pycache__/` 不进版本库；
`config.example.yaml` 是脱敏模板，新机器参照它创建自己的 `config.yaml`。

### 开发与发布

```bash
# 1. 在开发仓改代码并推送
cd /mnt/sdb/jqf/Work/AI-Daily/hbm-monitor
git add -A && git commit -m "说明"
git push

# 2. 部署机拉取并重启后端
ssh hwb25 'cd /mnt/sdb/jqf/hbm-monitor && ./deploy.sh'

# 3. 若改了 agent.py / probe.py，还要同步到各目标机
ssh hwb25 'cd /mnt/sdb/jqf/hbm-monitor && ./deploy.sh --agents'
```

`./deploy.sh` 做三件事：`git pull --ff-only` → 重启 `hbm-monitor.service` → 校验服务状态。
