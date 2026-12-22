# taskfiles

Global [Task](https://taskfile.dev) tasks, run from any folder with `task -g <name>`.

## Install

```sh
git clone https://github.com/seabbs/taskfiles ~/code/taskfiles
mkdir -p ~/.config/taskfiles
echo "HPC_HOST=myhpc" >> ~/.config/taskfiles/env
cat > ~/Taskfile.yml <<'YML'
version: "3"
dotenv: ["{{.HOME}}/.config/taskfiles/env"]
includes:
  all:
    taskfile: ~/code/taskfiles/Taskfile.yml
    flatten: true
YML
task -g --list
```

`~/Taskfile.yml` stays a small local file: Task reads `dotenv` only there, and includes the repository's tasks.

Settings live in `~/.config/taskfiles/env` (or the environment), so nothing personal goes in the repository.

## Settings

| Variable | Used by | Meaning |
|---|---|---|
| `BOX_HOST` | `box:*` | SSH alias of the machine to check; unset means this machine (`BOX=` overrides per call) |
| `HPC_HOST` | `hpc:*` | SSH alias of the cluster's login node |
| `HPC_HOSTS` | `hpc:brief` | Several clusters to summarise, e.g. `"a b"` (default: `HPC_HOST`) |
| `HPC_GPU_PARTITIONS` | `hpc:*` | GPU partitions, if Slurm's GRES does not show them |
| `CODE_DIR`, `CODE_DEPTH`, `CODE_SKIP` | `git:*` | Where your repos are (default `~/code`, 3 deep), and paths to skip (default `/archive/`) |
| `CACHE_PATHS` | `box:caches` | Extra cache folders to size |
| `GH_ME` | `gh:prs`, `gh:issues` | Who `@me` means in queries (default: gh's active account) |
| `GH_AS` | `gh:*` | A logged-in gh account to run as, e.g. your own when a bot account is active |
| `GH_DASH_CONFIG` | `gh:prs`, `gh:issues` | gh-dash config whose sections they follow (default `~/.config/gh-dash/config.yml`) |

## Tasks

| Area | Tasks |
|---|---|
| Any task, live | `watch` repeats any task in place: `task -g watch EVERY=30 -- hpc:usage`; the shell shorthands take `-w` (30 seconds, or `-w 10`), e.g. `hpc usage -w` |
| Any machine | `box` (overview), `box:top`, `box:gpu`, `box:disk DIR=`, `box:caches`, `box:prune` (asks first), `box:ports`, `box:attach S=`, `box:btop`, `box:nvtop` |
| GitHub | `gh:prs`, `gh:issues` (the sections of your gh-dash config, as text; built-in defaults without one), `gh:status` (your open PRs in one table with check status, failing first), `gh:runs`, `gh:dash` (the gh-dash extension) |
| Git | `git:worktrees` and `git:dirty` (by org, ● uncommitted, ↑ unpushed), `git:prune` (asks first), `git:ui` (lazygit here) |
| SSH | `ssh:check HOST=`, `ssh:key HOST= GATEWAY=` (asks first) |
| macOS | `awake HOURS=`, `awake:status`, `asleep` |
| Slurm | see below |

Everything is read-only unless it says it asks first; try `--dry` to see what a task would run.
Overview tasks (`box`, `box:disk`, `box:caches`, `git:dirty`, `git:worktrees`, `gh:prs`, `hpc:usage`, `hpc:jobs`) draw bars and glyphs in colour. Set `COLOR=0` for plain text.

## HPC (Slurm)

`HPC_HOST` names an SSH alias in `~/.ssh/config` that reaches the cluster's login node, with its user, key and any gateway (`ProxyJump`).
GPU partitions are found from Slurm's GRES; set `HPC_GPU_PARTITIONS=a,b` to name them instead.
A `ControlMaster`/`ControlPersist` entry on the alias reuses one connection across tasks.

| Task | What it does |
|---|---|
| `task -g hpc` | Overview: your jobs with context, GPU nodes and who is on them, your quota |
| `task -g hpc:ui` | Browse it all interactively: your jobs, the queue, users, partitions, nodes, history and the graphs as tabs. Enter goes in, esc goes back, `l` log, `c` cancel (asks first), `/` filter, `?` every key. Refreshes every `EVERY` seconds (default 60), and stops after 10 minutes without a key |
| `task -g hpc:brief` | Short summary per cluster: what it is, how busy, what is free, your jobs, what ended or failed in the last day. Cached, so each cluster is asked at most every 10 minutes; `FRESH=1` lowers that to 1 minute, `LINE=1` gives one line |
| `task -g hpc:push [SRC=. DEST=name]` | Copy a local folder to the cluster (default: here to `~/<its name>`), skipping gitignored files and `.git` (`GIT=1` keeps it); `DRY=1` lists; `DELETE=1` mirrors, after asking |
| `task -g hpc:pull SRC=path [DEST=.]` | Copy a file or folder from the cluster (path relative to home) to here; `DRY=1` lists |
| `task -g hpc:usage` | Usage as graphs: CPU use per partition, GPU nodes, CPUs and GPUs in use and queued per user (you marked `▸`), and why jobs wait, in one to three columns by terminal width. Settings `N=12 WIDTH=40 COLOR=0` |
| `task -g hpc:hours DAYS=14` | Your CPU- and GPU-hours by the day each job started, side by side when wide |
| `task -g hpc:timeline HOURS=24 N=25` | When jobs run or are due to start: yours and the largest others, one bar per job, full terminal width |
| `task -g hpc:usage-text N=10` | The same facts as plain text, with memory and node states |
| `task -g hpc:top` | Live view of your jobs and their logs: [turm](https://github.com/karimknaebel/turm) if installed on the login node (`ALL=1` for everyone's jobs, whose logs you cannot read; refresh every `EVERY`, default 10 s; args after `--` go to turm), else `hpc:usage` on a loop |
| `task -g hpc:jobs` | Your jobs with context: name, time used of limit, working folder, script, notes, why pending ones wait (`ALL=1` for everyone's); start estimates |
| `task -g hpc:gpus` | GPU partitions and every job on them |
| `task -g hpc:queue P=part` | Queue by partition with CPU and GPU kept apart (running v pending), then everyone's jobs; optionally one partition |
| `task -g hpc:nodes` | Partitions, time limits, node states, GPUs |
| `task -g hpc:access` | Your Slurm association and whether each partition accepts a test job |
| `task -g hpc:history SINCE=date` | Your jobs since a date (default today) |
| `task -g hpc:job JOB=id` | One job in detail, with efficiency (`seff`) |
| `task -g hpc:log JOB=id N=40` | Tail a job's output |
| `task -g hpc:gpu-use JOB=id` | `nvidia-smi` inside your running job |
| `task -g hpc:cancel JOB=id` | Cancel your job, after asking |
| `task -g hpc:ssh` | A shell on the login node |

To install turm on the login node (a static binary in your home folder, checked against its published checksum):

```sh
v=0.17.0; f=turm-x86_64-unknown-linux-musl.tar.gz
u=https://github.com/karimknaebel/turm/releases/download/v$v/$f
cd "$(mktemp -d)" && curl -sSfLO "$u" && curl -sSfLO "$u.sha256" &&
  sha256sum -c "$f.sha256" && tar xzf "$f" &&
  install -Dm755 turm ~/.local/bin/turm
```

Timeline bars for running jobs stop at the time limit, which is an upper bound.
Pending jobs appear once Slurm has an estimated start, and Slurm gives none for some.
`hpc:usage` needs only `bash` and `awk` on the cluster, and the script it sends is `scripts/hpc-graph.sh`.

`hpc:ui` and `hpc:brief` run on your machine and need only `python3` there (`scripts/hpc-ui.py`, `scripts/hpc-brief.py`, tests in `tests/`: `python3 -m unittest discover tests`).
To point any other `hpc:*` task at another cluster, set the host in front: `HPC_HOST=other task -g hpc:usage`.

`nvidia-smi` on the login node shows nothing about compute nodes: use `hpc:gpu-use` on a job.
