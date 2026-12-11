# lmcat 0.2

[English](README.en.md)

lmcat 在一台 Linux 控制机上跑 LMCache-Ascend 的定时测试，并把测试结果和各机 HBM 占用放到同一个网站上。本文只说明如何把这套进程部署起来、如何确认它们在运行。用例、开测、看结果等用法以后另写。

## 部署出来的是什么

`uv tool install` 把 lmcat 和 HBM 监控（hbmm）一起装好。控制机上的长期进程是 `lmcat web` 和 `lmcat serve`。采集 agent 不在安装时下发；机器在网站上添加。

```
控制机
  lmcat web            在 web.port 提供 0.2 网站
                       （测试结果 + /hbm/ 看板；HBM 采集线程也在这个进程里）
  lmcat serve          定时拉取 LMCache-Ascend、在本机拉起 vLLM、跑当日测试
        │
        │  SSH（只连目标机，再访问它的 127.0.0.1）
        ▼
  各昇腾机器上的 hbm-agent   只监听 127.0.0.1，用 DCMI 读本机 HBM
```

定时测试的 vLLM 和基准进程由 `lmcat serve` 在**控制机本机**启动。控制机需要能跑配置里的 `vllm` 命令，也需要能在 `benchmark.source_repository` 里执行 `git pull` 和 `pip install`。

网站只有这一个端口，由 `web.host` 和 `web.port` 决定，默认 `0.0.0.0:8999`。`lmcat web start` 监听它。旧配置里的 `serve.web_host` / `serve.web_port` 仍然有效。`lmcat serve` 不再打开网站。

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
- 采集 agent 以后由网站上的环境初始化下发。安装 lmcat 时不部署这些脚本。
- DCMI 返回 `rc=-8005` 时，给这台机器配置 `agent_group`（例如 `HwHiAiUser`）。

agent 不对网卡监听。控制机 SSH 进去，在目标机本机访问回环端口。

## 安装控制机

HBM 监控在 `lmcat.hbmm` 里，随安装包一起发布。装好就能用，不必另外部署采集脚本，也不必保留一份检出目录。

```bash
uv tool install git+https://github.com/jing-qifeng/lmcat.git@lmcat-v0.2
```

更新：

```bash
uv tool upgrade lmcat
```

内网不能访问 GitHub 时，先复制仓库，再从本地目录安装：

```bash
uv tool install /path/to/lmcat-v0.2
```

`lmcat` 位于 `uv tool dir --bin`（默认 `~/.local/bin`）。

在仓库里开发时，用锁定文件同步环境：

```bash
cd /path/to/lmcat-v0.2
uv sync
uv run lmcat --help
```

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
| `$LMCAT_HOME/results-demo.db` | 演示用测试结果。`lmcat init` 从安装包复制，已存在则不覆盖 |
| `$LMCAT_HOME/hbmm/config.yaml` | HBM 机器清单。网站第一次启动时生成，机器列表为空 |
| `$LMCAT_HOME/hbmm/hbm.db` | HBM 采样库。第一次采集时出现 |
| `$LMCAT_HOME/hbmm/hbm-demo.db` | 演示用 HBM 采样。同样在 init 时复制 |

运行目录里的 `config.yaml`、数据库和日志不要提交进 Git。安装包里的演示库会在 init 时复制过来。

## 演示模式

两份演示库随安装包发布。`lmcat init` 把它们放到运行目录，不替换 `lmcat.db` 和 `hbmm/hbm.db`。

```bash
lmcat demo results on     # 结果页、lmcat res、新的测试记录改用 results-demo.db
lmcat demo results off    # 改回 lmcat.db
lmcat demo hbm on         # 网站 HBM 改读 hbm-demo.db，采集不写入这份快照
lmcat demo hbm off        # 改回 hbmm/hbm.db
```

已经在跑的 `lmcat web` 要重启后才换库。结果演示库是先前 16 个 LMCache-Ascend 提交的 prefix-repetition 对比，定速和饱和各 16 条。HBM 演示库是本机已部署监控的采样快照，机器名为 hwb8、hwb12、hwb25、hwb137。配置里的机器名要一致，页面才会画出这些采样。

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
- `web.host` / `web.port`：唯一的网站地址，默认 `0.0.0.0:8999`。只在本机看的话把 `host` 改成 `127.0.0.1`。还没改成 `web` 段的旧配置继续读 `serve.web_host` / `serve.web_port`。测试结果读 `$LMCAT_HOME/lmcat.db`。库还不存在时结果页是空的。

## HBM 监控

`lmcat web` 打开网站。采集默认就是开的，用下面两条开关，不必重启网站：

```bash
lmcat hbmm stop
lmcat hbmm start
```

还没有机器时，HBM 页是纳管入口，不是一张空的监控图。可以一键添加本机，或填写其他机器。机器写进配置之后才初始化：本机直接采样，其他机器再部署采集 agent。安装阶段不往目标机拷贝脚本。

`local: true` 只能标在实际运行 `lmcat web` 的那一台。增删机器后，采集线程下一轮会重读配置。

## 启动网站

`LMCAT_HOME` 要和初始化时一致。

```bash
lmcat web start
lmcat web status
```

`start` 把网站进程放到新会话后立即返回。状态记在 `$LMCAT_HOME/run/web.json`，日志在 `$LMCAT_HOME/logs/web.log`。`Web health` 为 `healthy` 表示网站已在 `web.port` 上应答。HBM 读取 `$LMCAT_HOME/hbmm/config.yaml`，采样写入 `$LMCAT_HOME/hbmm/hbm.db`。还没有机器时，看板是空的。

停掉网站：`lmcat web stop`。调度进程不受影响。

从别的机器看默认绑定地址时，用 SSH 隧道（端口与 `web.port` 一致）：

```bash
ssh -N -L 8999:127.0.0.1:8999 <user>@<控制机>
# 浏览器打开 http://127.0.0.1:8999/
```

`host` 为 `0.0.0.0` 时，隧道的目标仍是控制机的 `127.0.0.1`。

## 启动调度进程

先确认当前 shell 的 `PATH` 里有配置要调用的 `vllm` 和 `pip`，并且 `LMCAT_HOME` 与初始化时一致。

```bash
lmcat serve start
lmcat serve status
```

`start` 把工作进程放到新会话后立即返回。状态记在 `$LMCAT_HOME/run/serve.json`，日志在 `$LMCAT_HOME/logs/serve.log`。这个进程不监听网站。

停掉调度：`lmcat serve stop`。

## 开机自启

仓库不带 systemd 单元。`lmcat web start` 和 `lmcat serve start` 能熬过当前 shell 退出，但机器重启后不会自己起来。用 systemd 用户实例托管，并打开 linger：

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
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin
ExecStart=%h/.local/bin/lmcat serve start
ExecStop=%h/.local/bin/lmcat serve stop

[Install]
WantedBy=default.target
```

网站用另一份单元，`~/.config/systemd/user/lmcat-web.service`：

```ini
[Unit]
Description=lmcat site

[Service]
Type=oneshot
RemainAfterExit=yes
Environment=LMCAT_HOME=%h/.lmcat
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin
ExecStart=%h/.local/bin/lmcat web start
ExecStop=%h/.local/bin/lmcat web stop

[Install]
WantedBy=default.target
```

把 `LMCAT_HOME` 换成实际路径。`lmcat` 用 `uv tool dir --bin` 里的可执行文件（默认 `%h/.local/bin/lmcat`）。调度单元的 `PATH` 里要有 `vllm` 和 `serve.install_command` 使用的 `pip`。网站地址只由 `$LMCAT_HOME/config.yaml` 里的 `web.host` / `web.port` 决定；旧的 `serve.web_host` / `serve.web_port` 仍可用。

```bash
systemctl --user daemon-reload
systemctl --user enable --now lmcat-web.service
systemctl --user enable --now lmcat-serve.service
```

## 部署检查

```bash
lmcat web status
lmcat serve status
curl -fsS http://127.0.0.1:8999/healthz
curl -fsS http://127.0.0.1:8999/api/health
```

`/healthz` 返回 `{"status":"ok"}`。`/api/health` 里能看到各机最近一次采集。还没有添加机器时，`machines` 是空列表。

## 升级

```bash
uv tool upgrade lmcat
lmcat web stop
lmcat web start
lmcat serve stop
lmcat serve start
```

在检出目录里用 `uv sync` 开发时，先 `git pull --ff-only`，再 `uv sync`，然后同样重启 `lmcat web` 和 `lmcat serve`。网页上改过的机器清单留在 `$LMCAT_HOME/hbmm/config.yaml`，升级不会覆盖它。

## 备份

| 数据 | 路径 |
|---|---|
| 主配置与 LMCache 配置 | `$LMCAT_HOME/config.yaml`、`$LMCAT_HOME/lmcache-ascend_configs/` |
| 测试结果 | `$LMCAT_HOME/lmcat.db` |
| HBM 机器清单 | `$LMCAT_HOME/hbmm/config.yaml` |
| HBM 采样 | `$LMCAT_HOME/hbmm/hbm.db` |

## 本文不写的内容

如何登记用例、手动开测、停止一次测试、阅读或导出结果，留待后续用法文档。
