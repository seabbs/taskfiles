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

## HPC (Slurm)

`HPC_HOST` names an SSH alias in `~/.ssh/config` that reaches the cluster's login node, with its user, key and any gateway (`ProxyJump`).
GPU partitions are found from Slurm's GRES; set `HPC_GPU_PARTITIONS=a,b` to name them instead.
A `ControlMaster`/`ControlPersist` entry on the alias reuses one connection across tasks.

| Task | What it does |
|---|---|
| `task -g hpc` | Overview: your jobs, GPU nodes and who is on them, your quota |
| `task -g hpc:jobs` | Your jobs, why pending ones wait, start estimates |
| `task -g hpc:gpus` | GPU partitions and every job on them |
| `task -g hpc:queue P=part` | Everyone's jobs, optionally one partition |
| `task -g hpc:nodes` | Partitions, time limits, node states, GPUs |
| `task -g hpc:access` | Your Slurm association and whether each partition accepts a test job |
| `task -g hpc:history SINCE=date` | Your jobs since a date (default today) |
| `task -g hpc:job JOB=id` | One job in detail, with efficiency (`seff`) |
| `task -g hpc:log JOB=id N=40` | Tail a job's output |
| `task -g hpc:gpu-use JOB=id` | `nvidia-smi` inside your running job |
| `task -g hpc:watch EVERY=60` | Refresh the overview |
| `task -g hpc:cancel JOB=id` | Cancel your job, after asking |
| `task -g hpc:ssh` | A shell on the login node |

`nvidia-smi` on the login node shows nothing about compute nodes: use `hpc:gpu-use` on a job.
