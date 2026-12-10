# lmcat 0.2

[中文](README.md)

lmcat runs scheduled LMCache-Ascend tests on one Linux control machine and serves the results together with per-host HBM occupancy. This document covers deploying those processes and checking that they are up. Cases, starting a test, and reading results will be documented separately.

## What gets deployed

Two long-running processes run on the control machine. A collector agent is installed on each Ascend machine.

```
control machine
  lmcat serve          pulls LMCache-Ascend on a schedule, starts vLLM locally,
                       and runs that day's test. The same process serves the
                       0.2 site on serve.web_port (results plus the /hbm/ board;
                       the HBM sampler runs in this process)
        │
        │  SSH (the control host connects, then talks to 127.0.0.1 on the target)
        ▼
  hbm-agent on each Ascend machine   bound to 127.0.0.1, reads local HBM via DCMI
```

`lmcat serve` starts vLLM and the benchmark on the **control machine itself**. That machine must be able to run the configured `vllm` command, and it must be able to `git pull` and `pip install` inside `benchmark.source_repository`.

The site has one port, `serve.web_host` and `serve.web_port`, default `0.0.0.0:8999`. `lmcat serve start` and `lmcat serve now` listen on it. `lmcat serve once` runs a single cycle and does not open the site.

## Requirements

Control machine:

- Linux. Process locking uses `fcntl`. Windows is not supported.
- [uv](https://docs.astral.sh/uv/). It installs dependencies and provides the `lmcat` command.
- Python 3.10 or newer. `uv sync` selects an interpreter that satisfies `requires-python`.
- `git` and an OpenSSH client.
- A checkout of LMCache-Ascend for `benchmark.source_repository`. The directory must be a Git repository whose `serve.source_branch` can `git pull --ff-only`, including submodules.
- Whatever `vllm` and `pip` the config invokes must be on `PATH` **in the environment that starts the scheduler**. The `lmcat` executable's shebang does not change `PATH` for child processes.
- Passwordless SSH to every Ascend machine (`BatchMode`: no password prompt and no host-key prompt).

Each Ascend machine that should report HBM:

- `/usr/local/dcmi/libdcmi.so` (override with the `DCMI_LIB` environment variable).
- `python3`. The agent uses the standard library only.
- A systemd user instance is preferred. The deploy script tries `loginctl enable-linger`, so the agent comes back after a reboot. Without systemd it falls back to `nohup`, which does not survive a reboot until you deploy again.
- If DCMI returns `rc=-8005`, set `agent_group` on that machine (for example `HwHiAiUser`) so the agent process starts in that group.

The agent does not listen on a network interface. The control host SSHes in and calls the loopback port locally.

## Install on the control machine

Install the checkout in editable mode so `src/lmcat/site/app.py` stays inside it and can walk up to `services/hbm_monitor`.

Install it as a uv tool:

```bash
uv tool install --editable git+https://github.com/jing-qifeng/lmcat.git@lmcat-v0.2
```

Upgrade:

```bash
uv tool upgrade lmcat
```

When GitHub is not reachable, copy the repository and install from the local directory:

```bash
uv tool install --editable /path/to/lmcat-v0.2
```

`lmcat` is placed on `uv tool dir --bin` (default `~/.local/bin`). An editable install uses the sources in the checkout. After a Git install, `uv tool list --show-paths` prints that checkout; use it wherever this document says `/path/to/lmcat-v0.2`.

Sync the locked environment at the repository root. This creates `.venv`, which the boot unit below calls:

```bash
cd /path/to/lmcat-v0.2
uv sync
lmcat --help
```

After pulling new code or changing dependencies, run `uv sync` again in that directory. When `lmcat` came from `uv tool install`, also run `uv tool upgrade lmcat`.

## Initialize the runtime directory

Runtime data lives in `~/.lmcat` unless `LMCAT_HOME` is set. Export it before init. The parent directory of the config file is the runtime directory; the scheduler and the site must use the same one.

```bash
export LMCAT_HOME="$HOME/.lmcat"    # or another absolute path
lmcat init
```

This creates:

| Path | Contents |
|---|---|
| `$LMCAT_HOME/config.yaml` | Main config. `lmcat init` refuses to overwrite an existing file |
| `$LMCAT_HOME/lmcache-ascend_configs/lmca_config.yaml` | LMCache config referenced by `vllm.env.LMCACHE_CONFIG_FILE` |
| `$LMCAT_HOME/logs/`, `run/`, `artifacts/` | Logs, process state, artifacts |
| `$LMCAT_HOME/lmcat.db` | Test-result database. Created on the first recorded result |

Do not commit `config.yaml`, the databases, or the logs.

## Fill in the main config

Edit `$LMCAT_HOME/config.yaml`. For deployment, point the following at this machine's real paths and commands. The rest of the test parameters belong in the later usage notes.

- `vllm.command`: argument list used to start vLLM on the control machine. Do not add `nohup` or `&`. lmcat owns the process lifetime.
- `vllm.env`: environment passed to that process. The generated `LMCACHE_CONFIG_FILE` already points at `lmca_config.yaml`.
- `vllm.health_url`: readiness URL reachable on this machine. The default is `http://127.0.0.1:8055/v1/models`.
- `benchmark.command`, `benchmark.model`, `benchmark.base_url`: the benchmark program and the server it calls. The model name and port must match `vllm.command`.
- `benchmark.source_repository`: Git checkout of LMCache-Ascend. `lmcat serve` checks out `serve.source_branch`, runs `pull --ff-only`, updates submodules, then runs the two commands below.
- `serve.source_branch`: `main` by default.
- `serve.uninstall_command` / `serve.install_command`: default to `pip uninstall -y lmcache-ascend` and `pip install -v --no-build-isolation -e .`. If vLLM and LMCache live in a different environment, use that environment's absolute `pip` path.
- `serve.schedule`: `HH:MM` in the control machine's local time. Default `02:00`.
- `serve.web_host` / `serve.web_port`: the only site address. Default `0.0.0.0:8999`. Set `web_host` to `127.0.0.1` when it should not be reachable off-box. Results are read from `$LMCAT_HOME/lmcat.db`. An empty results page before the first run is expected.

## Fill in the HBM machine list

```bash
cp services/hbm_monitor/config.example.yaml services/hbm_monitor/config.yaml
```

`services/hbm_monitor/.gitignore` ignores `config.yaml`. Names and addresses in the example are only a shape sample; replace them. At least one machine is required.

```yaml
server:
  bind: 127.0.0.1          # used only by a standalone server.py; lmcat serve ignores this port
  port: 18080
collector:
  interval_seconds: 60
  retention_days: 30
  ssh_fallback: true       # if the agent cannot be queried over SSH, sample over SSH directly
agent:
  port: 18081              # loopback port on the target machine
  remote_dir: /mnt/sdb/jqf/hbm-agent
machines:
  - name: hwb25
    ip: 192.168.0.122      # address the control host SSHes to
    external_ip: 203.0.113.25
    user: jqf
    local: true            # lmcat serve runs here: read DCMI locally, do not install an agent
  - name: hwb8
    ip: 192.168.0.110
    external_ip: 203.0.113.8
    user: jqf
    # agent_group: HwHiAiUser
```

Mark `local: true` only on the machine that actually runs `lmcat serve`. The sampler re-reads the file every round, so adding or removing a machine does not require a restart. Field notes and failure symptoms are in [services/hbm_monitor/README.md](services/hbm_monitor/README.md) (Chinese).

## Deploy the collector agents

Run this on the **control machine that will run `lmcat serve`**. SSH to `user@ip` from the config must already work without a password. Machines with `local: true` are skipped.

```bash
cd /path/to/lmcat-v0.2
uv run services/hbm_monitor/deploy.py deploy
uv run services/hbm_monitor/deploy.py status
```

Update one machine with `uv run services/hbm_monitor/deploy.py deploy --only <name>`.

The script copies `agent.py` and `probe.py` to `agent.remote_dir` and installs a user service named `hbm-agent.service` (or `nohup` if systemd is unavailable). The agent listens on `127.0.0.1` only.

## Start the scheduler

The shell's `PATH` must contain the `vllm` and `pip` named by the config, and `LMCAT_HOME` must be the directory you initialized.

```bash
lmcat serve start
lmcat serve status
```

`start` places the worker in a new session and returns. State is `$LMCAT_HOME/run/serve.json`. The log is `$LMCAT_HOME/logs/serve.log`. `Web health` of `healthy` means the site is answering on `serve.web_port`. HBM is sampled from `services/hbm_monitor/config.yaml` into `services/hbm_monitor/data/hbm.db`. If that config is missing, the example file is used.

Stop the scheduler and the site with `lmcat serve stop`.

From another machine, open an SSH tunnel to `serve.web_port`:

```bash
ssh -N -L 8999:127.0.0.1:8999 <user>@<control-host>
# open http://127.0.0.1:8999/
```

When `web_host` is `0.0.0.0`, the tunnel target is still `127.0.0.1` on the control host.

## Start on boot

The repository does not ship a systemd unit. `lmcat serve start` survives the current shell exiting, but not a reboot. Run it from the user's systemd instance, with linger enabled:

```bash
loginctl enable-linger "$USER"
mkdir -p ~/.config/systemd/user
```

`~/.config/systemd/user/lmcat-serve.service`:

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

Replace `%h/lmcat-v0.2` and `LMCAT_HOME` with the real paths. `.venv` is the environment `uv sync` creates in that directory. To call the uv tool executable, replace the three `.venv/bin/lmcat` paths with `lmcat` from `uv tool dir --bin` (default `%h/.local/bin/lmcat`). `PATH` must include `vllm` and the `pip` used by `serve.install_command`. The site address comes only from `serve.web_host` and `serve.web_port` in `$LMCAT_HOME/config.yaml`.

```bash
systemctl --user daemon-reload
systemctl --user enable --now lmcat-serve.service
```

## Deployment check

```bash
lmcat serve status
curl -fsS http://127.0.0.1:8999/healthz
curl -fsS http://127.0.0.1:8999/api/health
uv run services/hbm_monitor/deploy.py status
```

`/healthz` returns `{"status":"ok"}`. `/api/health` includes the latest sample from each machine. In `deploy.py status`, every remote machine's local self-test and SSH path should succeed. DCMI errors, a missed host, and `rc=-8005` are covered in [services/hbm_monitor/README.md](services/hbm_monitor/README.md).

## Upgrade

```bash
cd /path/to/lmcat-v0.2
git pull --ff-only
uv sync
uv tool upgrade lmcat
lmcat serve stop
lmcat serve start
```

`uv tool upgrade` matches the uv tool install above. Skip it when this checkout was only synced with `uv sync`. For an editable Git install, `uv tool upgrade lmcat` moves that tool to the latest commit on the branch.

If `services/hbm_monitor/agent.py` or `probe.py` changed, run `uv run services/hbm_monitor/deploy.py deploy` again on the control machine. Sampler settings are re-read on the next round; the site does not have to restart for those.

## Backups

| Data | Path |
|---|---|
| Main config and LMCache config | `$LMCAT_HOME/config.yaml`, `$LMCAT_HOME/lmcache-ascend_configs/` |
| Test results | `$LMCAT_HOME/lmcat.db` |
| HBM machine list | `services/hbm_monitor/config.yaml` |
| HBM samples | `services/hbm_monitor/data/hbm.db` |

## Not in this document

Registering cases, starting or stopping a test by hand, and reading or exporting results will be covered in a later usage document.
