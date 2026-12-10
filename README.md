# lmcat 0.2

[English](README.en.md)

lmcat 在一台 Linux 控制机上跑 LMCache-Ascend 的定时测试，并把测试结果和各机 HBM 占用放到同一个网站上。本文只说明如何把这套进程部署起来、如何确认它们在运行。用例、开测、看结果等用法以后另写。

## 部署出来的是什么

控制机上有两个长期进程，采集 agent 装在每台昇腾机器上。

```
控制机
  lmcat serve          定时拉取 LMCache-Ascend、在本机拉起 vLLM、跑当日测试
                       同一个进程在 serve.web_port 提供 0.2 网站
                       （测试结果 + /hbm/ 看板；HBM 采集线程也在这个进程里）
        │
        │  SSH（只连目标机，再访问它的 127.0.0.1）
        ▼
  各昇腾机器上的 hbm-agent   只监听 127.0.0.1，用 DCMI 读本机 HBM
```

定时测试的 vLLM 和基准进程由 `lmcat serve` 在**控制机本机**启动。控制机需要能跑配置里的 `vllm` 命令，也需要能在 `benchmark.source_repository` 里执行 `git pull` 和 `pip install`。

网站只有这一个端口，由 `serve.web_host` 和 `serve.web_port` 决定，默认 `0.0.0.0:8999`。`lmcat serve start` 和 `lmcat serve now` 会监听它。`lmcat serve once` 只跑一轮测试，不打开网站。

## 环境

控制机：

- Linux。进程锁用 `fcntl`，不支持在 Windows 上跑。
- [uv](https://docs.astral.sh/uv/)。项目用它安装依赖、提供 `lmcat` 命令。
- Python 3.10 或更高。`uv sync` 会按 `requires-python` 选择解释器。
- `git`、OpenSSH 客户端。
- 一份 LMCache-Ascend 检出，供 `benchmark.source_repository` 使用。该目录必须是 Git 仓库，`serve.source_branch` 能 `git pull --ff-only`，子模块可递归更新。
- 配置里的 `vllm`、`pip` 必须出现在**启动调度进程时的 `PATH`** 里。`lmcat` 可执行文件的 shebang 不会替子进程改 `PATH`。
- 到每台昇腾机器的 SSH 免密登录（`BatchMode`，不能卡在密码或确认提示上）。

每台要采集 HBM 的昇腾机器：

- `/usr/local/dcmi/libdcmi.so`（可用环境变量 `DCMI_LIB` 改路径）。
- `python3`。agent 只用标准库。
- 优先有用户级 systemd。部署脚本会尝试 `loginctl enable-linger`，机器重启后 agent 仍会拉起。没有 systemd 时退回 `nohup`，重启机器后需要重新部署。
- DCMI 返回 `rc=-8005` 时，给这台机器配置 `agent_group`（例如 `HwHiAiUser`），让 agent 带着该组启动。

agent 不对网卡监听。控制机 SSH 进去，在目标机本机访问回环端口。

## 安装控制机

需要可编辑安装：`src/lmcat/site/app.py` 在检出目录里，才能向上找到 `services/hbm_monitor`。

推荐直接安装为 uv tool：

```bash
uv tool install --editable git+https://github.com/jing-qifeng/lmcat.git@lmcat-v0.2
```

更新：

```bash
uv tool upgrade lmcat
```

内网不能访问 GitHub 时，先复制仓库，再从本地目录安装：

```bash
uv tool install --editable /path/to/lmcat-v0.2
```

`lmcat` 位于 `uv tool dir --bin`（默认 `~/.local/bin`）。可编辑安装使用检出里的源码。从 Git 安装后，用 `uv tool list --show-paths` 看检出位置，下文的 `/path/to/lmcat-v0.2` 换成该目录。

在仓库根目录按 `uv.lock` 同步环境。这会创建 `.venv`，开机自启单元使用其中的 `lmcat`：

```bash
cd /path/to/lmcat-v0.2
uv sync
lmcat --help
```

拉过新代码或改过依赖后，在同一目录重新执行 `uv sync`。`lmcat` 来自 `uv tool install` 时，再执行 `uv tool upgrade lmcat`。

## 初始化运行目录

运行时数据默认在 `~/.lmcat`。要换位置，先导出 `LMCAT_HOME`，再初始化。配置文件的父目录就是运行目录；调度进程和网站必须看到同一个目录。

```bash
export LMCAT_HOME="$HOME/.lmcat"    # 可改成别的绝对路径
lmcat init
```

这会创建：

| 路径 | 内容 |
|---|---|
| `$LMCAT_HOME/config.yaml` | 主配置。已存在时 `lmcat init` 会拒绝覆盖 |
| `$LMCAT_HOME/lmcache-ascend_configs/lmca_config.yaml` | 写入 `vllm.env.LMCACHE_CONFIG_FILE` 的 LMCache 配置 |
| `$LMCAT_HOME/logs/`、`run/`、`artifacts/` | 日志、进程状态、产物 |
| `$LMCAT_HOME/lmcat.db` | 测试结果库。第一次写入结果时才出现 |

`config.yaml`、数据库和日志不要提交进 Git。

## 填写主配置

编辑 `$LMCAT_HOME/config.yaml`。部署阶段要把下面几项改成这台机器的真实路径和命令；其余测试参数以后在用法文档里说明。

- `vllm.command`：在控制机上启动 vLLM 的参数列表。不要加 `nohup` 或 `&`，生命周期由 lmcat 管。
- `vllm.env`：传给该进程的环境变量。生成的 `LMCACHE_CONFIG_FILE` 已指向上面的 `lmca_config.yaml`。
- `vllm.health_url`：本机可访问的就绪检查，默认 `http://127.0.0.1:8055/v1/models`。
- `benchmark.command`、`benchmark.model`、`benchmark.base_url`：基准程序及其要打的服务地址，需与 `vllm.command` 里的模型名和端口一致。
- `benchmark.source_repository`：LMCache-Ascend 的 Git 检出。`lmcat serve` 会在这里 `checkout` 配置的分支、`pull --ff-only`、更新子模块，再执行下面两条命令。
- `serve.source_branch`：默认 `main`。
- `serve.uninstall_command` / `serve.install_command`：默认是 `pip uninstall -y lmcache-ascend` 和 `pip install -v --no-build-isolation -e .`。如果 vLLM 和 LMCache 不在当前虚拟环境里，把这两条改成那个环境的 `pip` 绝对路径。
- `serve.schedule`：本机时区的 `HH:MM`，默认 `02:00`。
- `serve.web_host` / `serve.web_port`：唯一的网站地址，默认 `0.0.0.0:8999`。只在本机看的话把 `web_host` 改成 `127.0.0.1`。测试结果读 `$LMCAT_HOME/lmcat.db`。库还不存在时结果页是空的。

## 填写 HBM 机器列表

```bash
cp services/hbm_monitor/config.example.yaml services/hbm_monitor/config.yaml
```

`config.yaml` 已被 `services/hbm_monitor/.gitignore` 忽略。示例里的机器名和地址只是格式样例，换成自己的清单。至少一台。

```yaml
server:
  bind: 127.0.0.1          # 仅独立运行 server.py 时使用；lmcat serve 不读这个端口
  port: 18080
collector:
  interval_seconds: 60
  retention_days: 30
  ssh_fallback: true       # 经 SSH 问 agent 失败时，改为 SSH 上直接采
agent:
  port: 18081              # 目标机 127.0.0.1 上的端口
  remote_dir: /mnt/sdb/jqf/hbm-agent
machines:
  - name: hwb25
    ip: 192.168.0.122      # 控制机用来 SSH 的地址
    external_ip: 203.0.113.25
    user: jqf
    local: true            # lmcat serve 就跑在这台机器上：直接读本机 DCMI，不部署 agent
  - name: hwb8
    ip: 192.168.0.110
    external_ip: 203.0.113.8
    user: jqf
    # agent_group: HwHiAiUser
```

`local: true` 只能标在实际运行 `lmcat serve` 的那一台。增删机器后，采集线程下一轮会重读配置，不用为了改清单而重启。字段说明和故障现象见 [services/hbm_monitor/README.md](services/hbm_monitor/README.md)。

## 部署采集 agent

在**即将运行 `lmcat serve` 的那台控制机**上执行。它要用配置里的 `user@ip` 免密 SSH 出去。`local: true` 的机器默认跳过。

```bash
cd /path/to/lmcat-v0.2
uv run services/hbm_monitor/deploy.py deploy
uv run services/hbm_monitor/deploy.py status
```

只更新一台：`uv run services/hbm_monitor/deploy.py deploy --only <name>`。

脚本把 `agent.py` 和 `probe.py` 拷到 `agent.remote_dir`，并写成用户级 systemd 服务 `hbm-agent.service`（失败时退回 `nohup`）。agent 只监听 `127.0.0.1`。

## 启动调度进程

先确认当前 shell 的 `PATH` 里有配置要调用的 `vllm` 和 `pip`，并且 `LMCAT_HOME` 与初始化时一致。

```bash
lmcat serve start
lmcat serve status
```

`start` 把工作进程放到新会话后立即返回。状态记在 `$LMCAT_HOME/run/serve.json`，日志在 `$LMCAT_HOME/logs/serve.log`。`Web health` 为 `healthy` 表示网站已在 `serve.web_port` 上应答。HBM 按 `services/hbm_monitor/config.yaml` 真实采集，采样库在 `services/hbm_monitor/data/hbm.db`。还没有这份配置时，会退回 `config.example.yaml`。

停掉调度和网站：`lmcat serve stop`。

从别的机器看默认绑定地址时，用 SSH 隧道（端口与 `serve.web_port` 一致）：

```bash
ssh -N -L 8999:127.0.0.1:8999 <user>@<控制机>
# 浏览器打开 http://127.0.0.1:8999/
```

`web_host` 为 `0.0.0.0` 时，隧道的目标仍是控制机的 `127.0.0.1`。

## 开机自启

仓库不带 systemd 单元。`lmcat serve start` 能熬过当前 shell 退出，但机器重启后不会自己起来。用 systemd 用户实例托管，并打开 linger：

```bash
loginctl enable-linger "$USER"
mkdir -p ~/.config/systemd/user
```

`~/.config/systemd/user/lmcat-serve.service`：

```ini
[Unit]
Description=lmcat daily scheduler

[Service]
Type=oneshot
RemainAfterExit=yes
Environment=LMCAT_HOME=%h/.lmcat
Environment=PATH=%h/lmcat-v0.2/.venv/bin:/usr/local/bin:/usr/bin
WorkingDirectory=%h/lmcat-v0.2
ExecStart=%h/lmcat-v0.2/.venv/bin/lmcat serve start
ExecStop=%h/lmcat-v0.2/.venv/bin/lmcat serve stop

[Install]
WantedBy=default.target
```

把 `%h/lmcat-v0.2` 和 `LMCAT_HOME` 换成实际路径。`.venv` 由该目录下的 `uv sync` 生成。改用 uv tool 的可执行文件时，把三处 `.venv/bin/lmcat` 换成 `uv tool dir --bin` 里的 `lmcat`（默认 `%h/.local/bin/lmcat`）。`PATH` 里要有 `vllm` 和 `serve.install_command` 使用的 `pip`。网站地址只由 `$LMCAT_HOME/config.yaml` 里的 `serve.web_host` / `serve.web_port` 决定。

```bash
systemctl --user daemon-reload
systemctl --user enable --now lmcat-serve.service
```

## 部署检查

```bash
lmcat serve status
curl -fsS http://127.0.0.1:8999/healthz
curl -fsS http://127.0.0.1:8999/api/health
uv run services/hbm_monitor/deploy.py status
```

`/healthz` 返回 `{"status":"ok"}`。`/api/health` 里能看到各机最近一次采集。`deploy.py status` 里每台非本机的「本机自检」和「SSH 链路」都应成功。DCMI、失联和 `rc=-8005` 的处理见 [services/hbm_monitor/README.md](services/hbm_monitor/README.md)。

## 升级

```bash
cd /path/to/lmcat-v0.2
git pull --ff-only
uv sync
uv tool upgrade lmcat
lmcat serve stop
lmcat serve start
```

`uv tool upgrade` 对应上面的 uv tool 安装。只在检出里做了 `uv sync`、没有安装 tool 时，省去这一条。从 Git 可编辑安装时，`uv tool upgrade lmcat` 会更新到该分支的最新提交。

若改了 `services/hbm_monitor/agent.py` 或 `probe.py`，还要在控制机上重新执行 `uv run services/hbm_monitor/deploy.py deploy`。采集配置的变更下一轮自动生效，不必为此重启网站。

## 备份

| 数据 | 路径 |
|---|---|
| 主配置与 LMCache 配置 | `$LMCAT_HOME/config.yaml`、`$LMCAT_HOME/lmcache-ascend_configs/` |
| 测试结果 | `$LMCAT_HOME/lmcat.db` |
| HBM 机器清单 | `services/hbm_monitor/config.yaml` |
| HBM 采样 | `services/hbm_monitor/data/hbm.db` |

## 本文不写的内容

如何登记用例、手动开测、停止一次测试、阅读或导出结果，留待后续用法文档。
