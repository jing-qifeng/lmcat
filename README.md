# lmcat

`lmcat`（LMCache-Ascend-Test）是在 Linux + Ascend NPU 环境中管理 vLLM
服务、运行 LMCache benchmark 并保存测试结果的命令行工具。

第一版支持：

- 从一份 YAML 配置启动、检查、查看日志、停止和重启 vLLM；
- 使用 LMCache `multi_round_qa` 执行一次测试；
- 确保 vLLM 可用后持续执行测试，以保持 NPU 利用率；
- 将原始 CSV、终端日志和归一化指标保存到本地；
- 在终端中查看 SQLite 数据，或导出为 Excel。

`lmcat` 不创建容器，也不检查 NPU 驱动、设备挂载或硬件健康。请先在目标物理机
或 vLLM-Ascend 容器内手工验证 vLLM 和 benchmark 命令，再部署 `lmcat`。

## 安装

要求 Python 3.10 或更高版本。推荐直接从 Git 仓库安装为 uv tool：

```bash
uv tool install git+https://github.com/Josh-Jing/lmcat.git
```

更新：

```bash
uv tool upgrade lmcat
```

如果内网环境不能访问 GitHub，可先复制仓库，再从本地目录安装：

```bash
uv tool install /path/to/lmcat
```

## 初始化

```bash
lmcat init
```

默认目录为 `~/.lmcat`。可以在安装或运行前设置：

```bash
export LMCAT_HOME=/workspace/.lmcat
```

初始化后的目录：

```text
~/.lmcat/
├── config.yaml
├── lmcat.db
├── artifacts/
├── logs/
│   └── vllm.log
└── run/
    └── vllm.json
```

`lmcat.db` 和部分文件只会在首次使用相关功能后出现。

## 配置

`lmcat init` 会写入以 Qwen3-32B 示例环境为基础的完整配置。编辑
`~/.lmcat/config.yaml` 后再启动服务。

也可以为任意命令指定另一份配置：

```bash
lmcat -c /path/to/config.yaml vllm status
```

### vLLM

```yaml
vllm:
  command:
    - vllm
    - serve
    - /workspace/models/Qwen3-32B
    - --port
    - "8055"
  env:
    OMP_NUM_THREADS: "8"
    LD_LIBRARY_PATH: "/usr/local/lib:$LD_LIBRARY_PATH"
  health_url: http://127.0.0.1:8055/v1/models
  startup_timeout: 1800
  stop_timeout: 30
```

`command` 必须是 YAML 列表。不要加入 `nohup`、`&`、`tee` 或 shell
重定向：后台化、PID 身份校验以及 stdout/stderr 捕获由 `lmcat` 负责。

环境变量值可以引用当前进程已有的变量，例如 `$LD_LIBRARY_PATH`。

### LMCache multi_round_qa

```yaml
benchmark:
  kind: multi-round-qa
  command:
    - python3
    - /workspace/lmcaches-daily/LMCache/benchmarks/multi_round_qa/multi-round-qa.py
  num_users: 100
  num_rounds: 20
  qps: 0.5
  shared_system_prompt: 1000
  user_history_prompt: 500
  answer_len: 500
  model: Qwen3-32B
  base_url: http://127.0.0.1:8055/v1
  time: 3600
  log_interval: 30
  extra_args: []
  source_repository: /workspace/lmcaches-daily/LMCache-Ascend
```

这些字段会映射到官方脚本的同名参数。`extra_args` 可传入官方脚本的其他开关。
`time` 是每轮测试的秒数；官方脚本在未设置该参数时会持续运行，因此示例使用有限的
3600 秒。不要在 `command` 或 `extra_args` 中重复写由 `lmcat` 管理的
benchmark 参数或 `--output`，输出路径由 `lmcat` 为每次运行单独生成。

若 `source_repository` 指向 Git 仓库，`lmcat` 会在每次测试开始时读取其 HEAD
提交号并和结果一起保存。

## 命令

所有层级都提供帮助：

```bash
lmcat --help
lmcat vllm --help
lmcat vllm start --help
lmcat bench run --help
lmcat res --help
```

### 管理 vLLM

```bash
lmcat vllm start
lmcat vllm start --wait
lmcat vllm status
lmcat vllm logs
lmcat vllm logs -n 500
lmcat vllm logs -f
lmcat vllm stop
lmcat vllm restart
lmcat vllm restart --wait
```

`start` 成功创建并记录后台进程后立即返回。该成功结果只表示启动动作已经触发，
不表示模型服务已经 ready。回显会提示使用以下命令观察状态：

```bash
lmcat vllm status
lmcat vllm logs -f
```

需要显式等待 `health_url` ready 时使用 `lmcat vllm start --wait`，最多等待
`startup_timeout` 秒。`restart` 使用相同约定：默认在触发新进程后返回，
`restart --wait` 才等待新服务 ready。

状态含义：

- `stopped`：没有 lmcat 管理的进程，HTTP 接口也不可用；
- `starting`：进程存在，仍在启动期限内等待接口；
- `ready`：lmcat 管理的进程和 HTTP 接口均正常；
- `unhealthy`：进程存在，但超过启动期限后接口仍不可用；
- `stale`：状态文件存在，但对应进程已经不存在或 PID 已被复用；
- `external`：接口可用，但服务不是当前 `lmcat` 实例启动的。

`stop` 只会停止状态文件中记录且身份匹配的进程组。它先发送 `SIGTERM`；只有显式
使用 `--force` 且优雅停止超时后才发送 `SIGKILL`。

`logs` 显示 `~/.lmcat/logs/vllm.log` 的最后 100 行，`-f` 持续跟随。第一版
尚不执行日志轮转。

### 运行 benchmark

执行一次正式测试：

```bash
lmcat bench run
lmcat bench run multi-round-qa
```

确保 vLLM 已启动，然后重复执行配置中的 benchmark，直至按 Ctrl-C：

```bash
lmcat vllm busy
```

只运行一次，常用于验证配置：

```bash
lmcat vllm busy --once
```

每轮生成独立的 CSV 和终端日志。`lmcat` 从官方 CSV 的逐请求数据计算请求数、
实际 QPS、输入/输出 token 吞吐、单请求平均生成吞吐和平均 TTFT；它不解析彩色
终端摘要。

### 查看和导出结果

```bash
lmcat res
lmcat res --full
lmcat res --limit 10
lmcat res xlsx
lmcat res xlsx -o /workspace/logs/results.xlsx
```

SQLite 数据库位于当前配置文件同目录下的 `lmcat.db`。Excel 默认导出到当前目录。

## 第一版暂不包含

- NPU 驱动、设备挂载和硬件健康检查；
- `lmcat serve` 定时服务；
- LMCache-Ascend 仓库拉取、逐提交构建和两小时调度；
- vLLM 日志轮转；
- `vllm bench` runner；
- 多 profile 管理和多机结果汇总。

这些能力将在目标 Ascend 环境验证第一版后继续设计。
