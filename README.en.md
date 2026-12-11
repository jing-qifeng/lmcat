# lmcat 0.2

[中文](README.md)

lmcat runs scheduled LMCache-Ascend tests on one Linux control machine and serves the results together with per-host HBM occupancy. This document covers deploying those processes and checking that they are up. Cases, starting a test, and reading results will be documented separately.

## What gets deployed

`uv tool install` installs lmcat and the HBM monitor (hbmm) together. The long-running processes on the control machine are `lmcat web` and `lmcat serve`. Collector agents are not pushed at install time; machines are added on the site.

```
control machine
  lmcat web            serves the 0.2 site on web.port
                       (results plus the /hbm/ board; the HBM sampler runs here)
  lmcat serve          pulls LMCache-Ascend on a schedule, starts vLLM locally,
                       and runs that day's test
        │
        │  SSH (the control host connects, then talks to 127.0.0.1 on the target)
        ▼
  hbm-agent on each Ascend machine   bound to 127.0.0.1, reads local HBM via DCMI
```

`lmcat serve` starts vLLM and the benchmark on the **control machine itself**. That machine must be able to run the configured `vllm` command, and it must be able to `git pull` and `pip install` inside `benchmark.source_repository`.

The site has one port, `web.host` and `web.port`, default `0.0.0.0:8999`. `lmcat web start` listens on it. An older config that still has `serve.web_host` / `serve.web_port` keeps working. `lmcat serve` does not open the site.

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
- Collector agents are initialized later from the site. Installing lmcat does not copy those scripts.
- If DCMI returns `rc=-8005`, set `agent_group` on that machine (for example `HwHiAiUser`).

The agent does not listen on a network interface. The control host SSHes in and calls the loopback port locally.

## Install on the control machine

The HBM monitor lives in `lmcat.hbmm` and is part of the installed package. Nothing else has to be deployed, and a separate checkout is not required.

```bash
uv tool install git+https://github.com/jing-qifeng/lmcat.git@lmcat-v0.2
```

Upgrade:

```bash
uv tool upgrade lmcat
```

When GitHub is not reachable, copy the repository and install from the local directory:

```bash
uv tool install /path/to/lmcat-v0.2
```

`lmcat` is placed on `uv tool dir --bin` (default `~/.local/bin`).

To work inside a checkout, sync the lockfile:

```bash
cd /path/to/lmcat-v0.2
uv sync
uv run lmcat --help
```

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
| `$LMCAT_HOME/results-demo.db` | Demo test results. `lmcat init` copies this from the package and does not overwrite an existing file |
| `$LMCAT_HOME/hbmm/config.yaml` | HBM machine list. Created on the first site start, with no machines |
| `$LMCAT_HOME/hbmm/hbm.db` | HBM samples. Created on the first collection |
| `$LMCAT_HOME/hbmm/hbm-demo.db` | Demo HBM samples. Copied at init, same as the results snapshot |

Do not commit `config.yaml`, databases, or logs from the runtime directory. The packaged demo databases are copied in at init.

## Demo mode

Both demo databases ship in the package. `lmcat init` places them in the runtime directory and leaves `lmcat.db` and `hbmm/hbm.db` alone.

```bash
lmcat demo results on     # results page, lmcat res, and new runs use results-demo.db
lmcat demo results off    # back to lmcat.db
lmcat demo hbm on         # the site reads hbm-demo.db; collection does not write into it
lmcat demo hbm off        # back to hbmm/hbm.db
```

Restart a running `lmcat web` before the switch takes effect. The results snapshot is the earlier prefix-repetition comparison of 16 LMCache-Ascend commits, with 16 steady runs and 16 saturation runs. The HBM snapshot is samples from the deployed monitor for hwb8, hwb12, hwb25, and hwb137. The site draws those samples only when the config lists the same machine names.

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
- `web.host` / `web.port`: the only site address. Default `0.0.0.0:8999`. Set `host` to `127.0.0.1` when it should not be reachable off-box. A config that has not moved to the `web` section still reads `serve.web_host` / `serve.web_port`. Results are read from `$LMCAT_HOME/lmcat.db`. An empty results page before the first run is expected.

## HBM monitor

`lmcat web` opens the site. Collection is on by default. These commands switch it without restarting the site:

```bash
lmcat hbmm stop
lmcat hbmm start
```

With no machines enrolled, the HBM page is the enrollment screen. Add this host in one click, or enter another machine. Setup runs after the machine is saved: this host is sampled directly, and other hosts then receive the collector agent. Install does not copy scripts onto target machines.

Mark `local: true` only on the machine that actually runs `lmcat web`. The sampler re-reads the file every round.

## Start the site

`LMCAT_HOME` must be the directory you initialized.

```bash
lmcat web start
lmcat web status
```

`start` places the site process in a new session and returns. State is `$LMCAT_HOME/run/web.json`. The log is `$LMCAT_HOME/logs/web.log`. `Web health` of `healthy` means the site is answering on `web.port`. HBM reads `$LMCAT_HOME/hbmm/config.yaml` and writes samples to `$LMCAT_HOME/hbmm/hbm.db`. The board is empty until a machine is added.

Stop the site with `lmcat web stop`. The scheduler keeps running.

From another machine, open an SSH tunnel to `web.port`:

```bash
ssh -N -L 8999:127.0.0.1:8999 <user>@<control-host>
# open http://127.0.0.1:8999/
```

When `host` is `0.0.0.0`, the tunnel target is still `127.0.0.1` on the control host.

## Start the scheduler

The shell's `PATH` must contain the `vllm` and `pip` named by the config, and `LMCAT_HOME` must be the directory you initialized.

```bash
lmcat serve start
lmcat serve status
```

`start` places the worker in a new session and returns. State is `$LMCAT_HOME/run/serve.json`. The log is `$LMCAT_HOME/logs/serve.log`. This process does not listen for the site.

Stop the scheduler with `lmcat serve stop`.

## Start on boot

The repository does not ship a systemd unit. `lmcat web start` and `lmcat serve start` survive the current shell exiting, but not a reboot. Run them from the user's systemd instance, with linger enabled:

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
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin
ExecStart=%h/.local/bin/lmcat serve start
ExecStop=%h/.local/bin/lmcat serve stop

[Install]
WantedBy=default.target
```

The site uses a second unit, `~/.config/systemd/user/lmcat-web.service`:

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

Replace `LMCAT_HOME` with the real path. `lmcat` is the executable from `uv tool dir --bin` (default `%h/.local/bin/lmcat`). The scheduler unit's `PATH` must include `vllm` and the `pip` used by `serve.install_command`. The site address comes from `web.host` and `web.port` in `$LMCAT_HOME/config.yaml`. The older `serve.web_host` / `serve.web_port` keys still work.

```bash
systemctl --user daemon-reload
systemctl --user enable --now lmcat-web.service
systemctl --user enable --now lmcat-serve.service
```

## Deployment check

```bash
lmcat web status
lmcat serve status
curl -fsS http://127.0.0.1:8999/healthz
curl -fsS http://127.0.0.1:8999/api/health
```

`/healthz` returns `{"status":"ok"}`. `/api/health` lists the latest sample from each machine. Before any machine is added, `machines` is an empty list.

## Upgrade

```bash
uv tool upgrade lmcat
lmcat web stop
lmcat web start
lmcat serve stop
lmcat serve start
```

When developing from a checkout with `uv sync`, run `git pull --ff-only` and `uv sync`, then restart `lmcat web` and `lmcat serve` the same way. The machine list in `$LMCAT_HOME/hbmm/config.yaml` is left in place across upgrades.

## Backups

| Data | Path |
|---|---|
| Main config and LMCache config | `$LMCAT_HOME/config.yaml`, `$LMCAT_HOME/lmcache-ascend_configs/` |
| Test results | `$LMCAT_HOME/lmcat.db` |
| HBM machine list | `$LMCAT_HOME/hbmm/config.yaml` |
| HBM samples | `$LMCAT_HOME/hbmm/hbm.db` |

## Not in this document

Registering cases, starting or stopping a test by hand, and reading or exporting results will be covered in a later usage document.
