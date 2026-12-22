#!/usr/bin/env python3
"""Interactive Slurm browser: tabs, drill-down, logs. Runs on your machine.

One snapshot of the queue and nodes comes over ssh every EVERY seconds (and none once left alone), and
the tables are all cut from it, so moving between them needs no new call.
The graph tabs run hpc-graph.sh on the login node. Standard library only.
"""
import argparse
import curses
import locale
import os
import re
import shlex
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import namedtuple

HERE = os.path.dirname(os.path.abspath(__file__))
SEP = "\x1f"
JOB_FIELDS = (
    "id name state elapsed limit partition cpus mem workdir comment "
    "command where user gres start nodes reason"
).split()
JOB_FORMAT = SEP.join("%" + c for c in "ijTMlPCmZkoRubSNr")
HIST_FIELDS = (
    "id name partition state exit elapsed cpus mem tres start workdir"
).split()
SNAPSHOT = """set -u
echo "@@me"; id -un
echo "@@jobs"; squeue -h -o '{fmt}' || exit 1
echo "@@tres"; squeue -h -O 'JobArrayID:40,tres-alloc:200' 2>/dev/null
echo "@@parts"; sinfo -h -o '%P|%a|%l' || exit 1
echo "@@nodes"; scontrol show node -o || exit 1
echo "@@end"
""".format(fmt=JOB_FORMAT)

Job = namedtuple("Job", JOB_FIELDS + ["ngpu", "kind"])
Past = namedtuple("Past", HIST_FIELDS + ["ngpu"])
Node = namedtuple(
    "Node", "name state cpus cpus_used mem mem_used gpus gpus_used parts")
Part = namedtuple(
    "Part", "name limit nodes cpus cpus_used gpus gpus_used running pending")
User = namedtuple("User", "name run_cpu wait_cpu run_gpu wait_gpu running "
                          "pending")

# ---- parsing (no curses below, so it can be tested) ----------------------


def clean(text):
    """Drop control characters: job names are other people's text."""
    return "".join(c for c in text if c == "\t" or
                   unicodedata.category(c) not in ("Cc", "Cf", "Cs"))


def seconds(text):
    """Slurm duration ([D-]H:M:S, M:S, M) in seconds, or None."""
    m = re.match(r"^(?:(\d+)-)?(\d+)(?::(\d+))?(?::(\d+))?$", text or "")
    if not m:
        return None
    days, a, b, c = m.groups()
    a, b, c = int(a), int(b or 0), int(c or 0)
    if days is not None or m.group(4) is not None:
        return int(days or 0) * 86400 + a * 3600 + b * 60 + c
    return a * 60 + b


def gpu_count(gres):
    """GPUs in a GRES or TRES string such as gres/gpu:a100:2 or gpu=2."""
    if "gpu" not in (gres or ""):
        return 0
    total = 0
    for item in re.sub(r"\([^)]*\)", "", gres).split(","):
        if "gpu" not in item:
            continue
        m = re.search(r"[:=](\d+)$", item)
        n = int(m.group(1)) if m else 1
        # AllocTRES lists gres/gpu=2 and gres/gpu:a100=2 for the same GPUs.
        total = max(total, n) if "gres/" in item else total + n
    return total


def expand_nodes(text):
    """c[01-03,7],g1 -> [c01, c02, c03, c7, g1]."""
    out = []
    for item in re.findall(r"(?:[^,\[]|\[[^\]]*\])+", text or ""):
        m = re.match(r"^([^\[]*)\[([^\]]*)\](.*)$", item)
        if not m:
            out.append(item)
            continue
        for span in m.group(2).split(","):
            lo, _, hi = span.partition("-")
            if not lo.isdigit() or (hi and not hi.isdigit()):
                continue
            for i in range(int(lo), int(hi or lo) + 1):
                out += expand_nodes(
                    m.group(1) + str(i).zfill(len(lo)) + m.group(3))
    return out


def parse_nodes(lines):
    nodes = []
    for line in lines:
        kv = dict(re.findall(r"(?:^|\s)(\w+)=(\S*)", line))
        if "NodeName" not in kv:
            continue

        def num(key):
            return int(kv[key]) if kv.get(key, "").isdigit() else 0
        nodes.append(Node(
            kv["NodeName"], kv.get("State", "?"), num("CPUTot"),
            num("CPUAlloc"), num("RealMemory"), num("AllocMem"),
            gpu_count(kv.get("Gres")), gpu_count(kv.get("AllocTRES")),
            [p for p in kv.get("Partitions", "").split(",") if p]))
    return nodes


def split_blocks(text):
    """{name: lines} from a reply with an @@name line above each part."""
    blocks, name = {}, None
    for line in text.split("\n"):
        if line.startswith("@@"):
            name = line[2:]
            blocks[name] = []
        elif name and line:
            blocks[name].append(line)
    if "end" not in blocks:
        raise ValueError("incomplete reply from the cluster")
    return blocks


class Snapshot:
    def __init__(self, text, gpu_parts=()):
        blocks = split_blocks(text)
        self.me = (blocks["me"] or [""])[0].strip()
        self.nodes = parse_nodes(blocks["nodes"])
        gpu_parts = set(gpu_parts) or {
            p for n in self.nodes if n.gpus for p in n.parts}
        # %b misses GPUs asked for with --gpus; the allocation has them.
        tres = dict((ln.split(None, 1) + [""])[:2]
                    for ln in blocks.get("tres", []) if ln.strip())
        self.jobs = []
        for line in blocks["jobs"]:
            f = [clean(x) for x in line.split(SEP)]
            if len(f) != len(JOB_FIELDS):
                continue
            job = dict(zip(JOB_FIELDS, f))
            n = max(gpu_count(job["gres"]),
                    gpu_count(tres.get(job["id"], "").strip()))
            gpu = n > 0 or job["partition"] in gpu_parts
            self.jobs.append(Job(ngpu=n, kind="GPU" if gpu else "CPU", **job))
        self.parts = []
        seen = set()
        for line in blocks["parts"]:
            name, _, limit = line.split("|")
            name = name.rstrip("*")
            if name in seen:
                continue
            seen.add(name)
            on = [n for n in self.nodes if name in n.parts]
            here = [j for j in self.jobs if name in j.partition.split(",")]
            self.parts.append(Part(
                name, limit, len(on), sum(n.cpus for n in on),
                sum(n.cpus_used for n in on), sum(n.gpus for n in on),
                sum(n.gpus_used for n in on),
                sum(j.state == "RUNNING" for j in here),
                sum(j.state == "PENDING" for j in here)))
        self.users = self._users()

    def _users(self):
        by = {}
        for j in self.jobs:
            u = by.setdefault(j.user, dict.fromkeys(User._fields[1:], 0))
            state = {"RUNNING": "run", "PENDING": "wait"}.get(j.state)
            if not state:
                continue
            u["running" if state == "run" else "pending"] += 1
            if j.kind == "GPU":
                u[state + "_gpu"] += j.ngpu
            else:
                u[state + "_cpu"] += int(j.cpus) if j.cpus.isdigit() else 0
        return [User(name, **v) for name, v in by.items()]


def parse_history(text):
    out = []
    for line in text.split("\n"):
        f = [clean(x) for x in line.split(SEP)]
        if len(f) == len(HIST_FIELDS):
            d = dict(zip(HIST_FIELDS, f))
            out.append(Past(ngpu=gpu_count(d["tres"]), **d))
    return sorted(out, key=lambda p: p.start, reverse=True)


def base_id(jid):
    """The id scontrol accepts: a pending array 12_[3-9%2] becomes 12."""
    m = re.match(r"^(\d+(?:[_+]\d+)?)(?:_\[.*)?$", jid)
    return m.group(1) if m else None


def cancel_command(jid):
    """Shell to cancel a job of yours, or None if the id looks wrong."""
    base = base_id(jid)
    if not base:
        return None
    pend = "-t PENDING " if "[" in jid else ""
    return ("squeue -j {0} --me -h -o %i | grep -q . || "
            "{{ echo 'not in your queue'; exit 1; }}; "
            "scancel {1}{0} && echo 'cancelled {0}'").format(base, pend)


ANSI = re.compile(r"\x1b\[([0-9;]*)m")
OTHER_ESC = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-ln-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[^\[\]]")


def parse_ansi(line):
    """[(text, (colour, bold, dim)), ...] from a line with SGR colours."""
    line = OTHER_ESC.sub("", line.rstrip("\r"))
    line = line.rsplit("\r", 1)[-1].expandtabs(8)  # progress bars
    out, col, bold, dim = [], 0, False, False
    pieces = ANSI.split(line)
    for i, piece in enumerate(pieces):
        if i % 2 == 0:
            piece = clean(piece)
            if piece:
                out.append((piece, (col, bold, dim)))
            continue
        codes = [int(c or 0) for c in piece.split(";")]
        while codes:
            c = codes.pop(0)
            if c == 0:
                col, bold, dim = 0, False, False
            elif c == 1:
                bold = True
            elif c == 2:
                dim = True
            elif c == 22:
                bold = dim = False
            elif 31 <= c <= 37:
                col = c - 30
            elif 91 <= c <= 97:
                col = c - 90
            elif c in (30, 39):
                col = 0
            elif c == 90:
                col, dim = 0, True
            elif c in (38, 48):  # skip 256-colour and RGB arguments
                del codes[:2 if codes[:1] == [5] else 4]
    return out


def width(text):
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in text)


def fit(text, w, right=False):
    """Text cut or padded to exactly w columns."""
    if width(text) > w:
        out = ""
        for c in text:
            if width(out + c) > max(w - 1, 0):
                break
            out += c
        text = (out + "…") if w > 0 else ""
    pad = " " * (w - width(text))
    return pad + text if right else text + pad


def bar(frac, w):
    n = max(0, min(w, int(frac * w + 0.5)))
    return "█" * n + "░" * (w - n)


def layout(cols, total):
    """Widths for the columns that fit: [(index, width)].

    A column is (title, width, right, rank): higher ranks are dropped first,
    and the columns with a negative width share what is left.
    """
    keep = list(range(len(cols)))
    while len(keep) > 1 and \
            sum(abs(cols[i][1]) + 1 for i in keep) > total:
        keep.remove(max(keep, key=lambda i: (cols[i][3], i)))
    spare = max(0, total - sum(abs(cols[i][1]) + 1 for i in keep))
    flex = [i for i in keep if cols[i][1] < 0]
    out = []
    for i in keep:
        w = abs(cols[i][1])
        if i in flex:
            w += min(spare // len(flex), 40)
        out.append((i, w))
    return out


# ---- remote calls --------------------------------------------------------


class Remote:
    """Runs commands on the login node in threads and keeps the results."""

    def __init__(self, host):
        self.host = host
        self.results = {}   # key -> (time, text, error)
        self.busy = {}      # key -> start time
        self.lock = threading.Lock()
        self.changed = threading.Event()
        self.opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
        self.tmp = None
        self._share_connection()

    def _share_connection(self):
        """Reuse one connection, unless the user's ssh config does already."""
        try:
            conf = subprocess.run(
                ["ssh", "-G", self.host], capture_output=True, text=True,
                timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return
        if re.search(r"^controlmaster (auto|yes|true)", conf, re.M):
            return
        # Short folder: socket paths are limited to about 100 characters.
        self.tmp = tempfile.mkdtemp(prefix="hpcui", dir="/tmp")
        self.opts += ["-o", "ControlMaster=auto", "-o", "ControlPersist=60",
                      "-o", "ControlPath=" + self.tmp + "/s"]

    def close(self):
        if self.tmp:
            subprocess.run(["ssh"] + self.opts + ["-O", "exit", self.host],
                           capture_output=True)
            try:
                os.rmdir(self.tmp)
            except OSError:
                pass

    def run(self, command, script=""):
        try:
            p = subprocess.run(
                ["ssh"] + self.opts + [self.host, command], input=script,
                capture_output=True, timeout=90, encoding="utf-8",
                errors="replace")
        except subprocess.TimeoutExpired:
            return "", "no reply after 90 s"
        except OSError as e:
            return "", str(e)
        if p.returncode:
            err = clean((p.stderr.strip() or p.stdout.strip())
                        .split("\n")[-1])
            return p.stdout, err or "exit code %d" % p.returncode
        return p.stdout, ""

    def fetch(self, key, command, script="", then=None):
        with self.lock:
            if key in self.busy:
                return
            self.busy[key] = time.time()

        def work():
            text, err = self.run(command, script)
            if then and not err:
                try:
                    text = then(text)
                except (ValueError, KeyError, IndexError) as e:
                    err = str(e)
            with self.lock:
                if err and key in self.results:
                    text = self.results[key][1]  # keep the last good one
                elif err:
                    text = None
                self.results[key] = (time.time(), text, err)
                self.busy.pop(key, None)
            self.changed.set()
        threading.Thread(target=work, daemon=True).start()

    def get(self, key):
        return self.results.get(key, (0, None, ""))


# ---- views ---------------------------------------------------------------

DIM = (0, False, True)
PLAIN = (0, False, False)
BOLD = (0, True, False)
RED, GREEN, YELLOW, MAGENTA, CYAN = 1, 2, 3, 5, 6


def tint(colour, bold=False):
    return (colour, bold, False)


def load(frac):
    return tint(RED if frac >= .85 else YELLOW if frac >= .6 else GREEN)


def share(used, total, w):
    """Cells for a used/total bar and its numbers."""
    if not total:
        return ("", PLAIN), ("-", DIM)
    f = used / total
    return (bar(f, w), load(f)), ("%d/%d" % (used, total), PLAIN)


class View:
    title = ""
    every = None        # seconds between refreshes, None for the default
    sorts = ()

    def __init__(self, app):
        self.app = app
        self.sel = self.top = 0
        self.filter = ""
        self.sort = 0

    def key(self):
        return "snapshot"

    def refresh(self):
        self.app.snapshot()

    def change_range(self, step):
        pass

    def note(self):
        return ""


class Table(View):
    columns = ()
    hint = "enter open"

    def items(self):
        return []

    def cells(self, item):
        return []

    def ident(self, item):
        return item[0]

    def shown(self):
        words = self.filter.lower().split()
        out = []
        for item in self.items():
            cells = self.cells(item)
            text = (" ".join(c[0] for c in cells) + " " +
                    self.search(item)).lower()
            if all(w in text for w in words):
                out.append((item, cells))
        return out

    def search(self, item):
        return ""

    def open(self, item):
        return None


class Jobs(Table):
    columns = (("", 1, False, 0), ("job", 11, False, 1),
               ("name", -18, False, 0), ("user", 10, False, 4),
               ("type", 5, False, 2), ("partition", 10, False, 6),
               ("cpus", 4, True, 5), ("mem", 7, True, 8),
               ("time used", 12, False, 7), ("elapsed", 10, True, 3),
               ("limit", 10, True, 7), ("node or reason", -14, False, 3))
    sorts = ("state", "time left", "size", "user")
    hint = "enter details  l log  c cancel  u user  t cpu/gpu"

    def __init__(self, app, title, **match):
        View.__init__(self, app)
        self.title, self.match = title, match

    def items(self):
        s = self.app.snap
        if not s:
            return []
        m, jobs = self.match, s.jobs
        if m.get("mine"):
            jobs = [j for j in jobs if j.user == s.me]
        if "user" in m:
            jobs = [j for j in jobs if j.user == m["user"]]
        if "part" in m:
            jobs = [j for j in jobs if m["part"] in j.partition.split(",")]
        if "node" in m:
            jobs = [j for j in jobs if m["node"] in expand_nodes(j.nodes)]
        if self.app.kind:
            jobs = [j for j in jobs if j.kind == self.app.kind]

        def left(j):
            limit = seconds(j.limit)
            if j.state != "RUNNING" or limit is None:
                return float("inf")
            return limit - (seconds(j.elapsed) or 0)
        order = {"RUNNING": 0, "PENDING": 2}
        keys = {
            "state": lambda j: (order.get(j.state, 1), j.user != s.me),
            "time left": left,
            "size": lambda j: (-j.ngpu, -int(j.cpus or 0)
                               if j.cpus.isdigit() else 0),
            "user": lambda j: (j.user, order.get(j.state, 1)),
        }
        return sorted(jobs, key=keys[self.sorts[self.sort]])

    def search(self, j):
        return " ".join((j.workdir, j.command, j.comment, j.state))

    def cells(self, j):
        run, wait = j.state == "RUNNING", j.state == "PENDING"
        mark = ("●", tint(GREEN)) if run else \
            ("○", tint(YELLOW)) if wait else ("◌", DIM)
        e, lim = seconds(j.elapsed), seconds(j.limit)
        prog = ("", PLAIN)
        if run and lim:
            prog = (bar((e or 0) / lim, 12), load((e or 0) / lim))
        mine = self.app.snap and j.user == self.app.snap.me
        kind = ("GPU×%d" % j.ngpu if j.ngpu else "GPU",
                tint(MAGENTA, True)) if j.kind == "GPU" else ("CPU", DIM)
        return [mark, (j.id, PLAIN),
                (j.name, tint(CYAN, True) if mine else PLAIN),
                (j.user, PLAIN), kind, (j.partition, PLAIN), (j.cpus, PLAIN),
                (j.mem, PLAIN), prog, (j.elapsed if not wait else "-", PLAIN),
                (j.limit, DIM), (j.where, tint(YELLOW) if wait else DIM)]

    def open(self, j):
        return Detail(self.app, j)

    def note(self):
        js = [x[0] for x in self.shown()]
        run = sum(j.state == "RUNNING" for j in js)
        wait = sum(j.state == "PENDING" for j in js)
        return "%d running, %d waiting" % (run, wait)


class Users(Table):
    title = "Users"
    columns = (("user", -10, False, 0), ("CPUs running", 16, False, 3),
               ("run", 6, True, 0), ("wait", 6, True, 0),
               ("GPUs running", 12, False, 4), ("run", 5, True, 1),
               ("wait", 5, True, 1), ("jobs run", 8, True, 2),
               ("jobs wait", 9, True, 2))
    sorts = ("CPUs", "GPUs", "waiting", "name")
    hint = "enter their jobs"

    def items(self):
        us = self.app.snap.users if self.app.snap else []
        return sorted(us, key=[
            lambda u: (-u.run_cpu, -u.wait_cpu),
            lambda u: (-u.run_gpu, -u.wait_gpu),
            lambda u: -u.pending,
            lambda u: u.name][self.sort])

    def cells(self, u):
        us = self.app.snap.users
        c = max([x.run_cpu for x in us] + [1])
        g = max([x.run_gpu for x in us] + [1])
        me = u.name == self.app.snap.me

        def n(v, style=PLAIN):
            return (str(v), style) if v else ("-", DIM)
        return [(u.name, tint(CYAN, True) if me else PLAIN),
                (bar(u.run_cpu / c, 16), tint(GREEN)), n(u.run_cpu),
                n(u.wait_cpu, tint(YELLOW)),
                (bar(u.run_gpu / g, 12), tint(MAGENTA)), n(u.run_gpu),
                n(u.wait_gpu, tint(YELLOW)), n(u.running), n(u.pending)]

    def open(self, u):
        return Jobs(self.app, u.name, user=u.name)


class Parts(Table):
    title = "Partitions"
    columns = (("partition", -10, False, 0), ("CPUs", 20, False, 3),
               ("used", 11, True, 0), ("GPUs", 10, False, 4),
               ("used", 6, True, 1), ("nodes", 5, True, 5),
               ("running", 7, True, 1), ("waiting", 7, True, 1),
               ("limit", 11, True, 6))
    hint = "enter its jobs  n its nodes"

    def items(self):
        return self.app.snap.parts if self.app.snap else []

    def cells(self, p):
        return [(p.name, BOLD), *share(p.cpus_used, p.cpus, 20),
                *share(p.gpus_used, p.gpus, 10), (str(p.nodes), DIM),
                (str(p.running), PLAIN),
                (str(p.pending), tint(YELLOW) if p.pending else DIM),
                (p.limit, DIM)]

    def open(self, p):
        return Jobs(self.app, p.name, part=p.name)


class Nodes(Table):
    columns = (("node", -8, False, 0), ("state", 16, False, 1),
               ("CPUs", 16, False, 3), ("used", 8, True, 0),
               ("memory", 12, False, 5), ("GB", 10, True, 2),
               ("GPUs", 8, False, 4), ("used", 5, True, 1),
               ("partitions", -12, False, 6))
    sorts = ("name", "free CPUs", "free GPUs")
    hint = "enter jobs on it"

    def __init__(self, app, title="Nodes", part=None):
        View.__init__(self, app)
        self.title, self.part = title, part

    def items(self):
        ns = self.app.snap.nodes if self.app.snap else []
        if self.part:
            ns = [n for n in ns if self.part in n.parts]
        return sorted(ns, key=[
            lambda n: [int(x) if x.isdigit() else x
                       for x in re.split(r"(\d+)", n.name)],
            lambda n: n.cpus_used - n.cpus,
            lambda n: n.gpus_used - n.gpus][self.sort])

    def cells(self, n):
        bad = re.search("DOWN|DRAIN|FAIL|NOT_RESP", n.state)
        mem = share(n.mem_used // 1024, n.mem // 1024, 12)
        return [(n.name, BOLD),
                (n.state.lower(), tint(RED) if bad else DIM),
                *share(n.cpus_used, n.cpus, 16), *mem,
                *share(n.gpus_used, n.gpus, 8), (",".join(n.parts), DIM)]

    def open(self, n):
        return Jobs(self.app, n.name, node=n.name)


class History(Table):
    title = "History"
    columns = (("", 1, False, 0), ("job", 12, False, 1),
               ("name", -18, False, 0), ("state", 13, False, 0),
               ("exit", 5, True, 4), ("partition", 10, False, 5),
               ("cpus", 4, True, 3), ("gpus", 4, True, 3),
               ("mem", 7, True, 6), ("elapsed", 11, True, 2),
               ("started", 16, False, 2))
    sorts = ("newest", "longest", "state")
    hint = "enter details  +/- days"
    days = 7
    every = 120

    def key(self):
        return "history%d" % self.days

    def refresh(self):
        cmd = ("sacct -X -P -n --delimiter=$'\\x1f' -S $(date -d '-%d days' "
               "+%%F) -o JobID,JobName,Partition,State,ExitCode,Elapsed,"
               "AllocCPUS,ReqMem,AllocTRES,Start,WorkDir" % self.days)
        self.app.remote.fetch(self.key(), "bash -s", cmd, parse_history)

    def items(self):
        ps = self.app.remote.get(self.key())[1] or []
        if self.sort == 1:
            return sorted(ps, key=lambda p: -(seconds(p.elapsed) or 0))
        return sorted(ps, key=lambda p: p.state) if self.sort == 2 else ps

    def cells(self, p):
        st = p.state.split(" ")[0]
        mark, col = {"COMPLETED": ("✓", GREEN), "RUNNING": ("●", GREEN),
                     "PENDING": ("○", YELLOW),
                     "CANCELLED": ("–", YELLOW)}.get(st, ("✗", RED))
        return [(mark, tint(col)), (p.id, PLAIN), (p.name, PLAIN),
                (st.lower(), tint(col)), (p.exit, DIM), (p.partition, PLAIN),
                (p.cpus, PLAIN), (str(p.ngpu or "-"), PLAIN), (p.mem, DIM),
                (p.elapsed, PLAIN), (p.start[:16].replace("T", " "), DIM)]

    def search(self, p):
        return p.workdir

    def open(self, p):
        return Detail(self.app, p)

    def change_range(self, step):
        opts = [1, 3, 7, 14, 30, 90]
        i = opts.index(self.days) + step
        self.days = opts[max(0, min(i, len(opts) - 1))]

    def note(self):
        return "last %d days" % self.days


class Text(View):
    """Scrolling text with colours."""
    follow = False
    hint = "up/down scroll"

    def raw(self):
        return self.app.remote.get(self.key())[1]

    def lines(self):
        raw = self.raw()
        if raw is None:
            return None
        out = [parse_ansi(x) for x in raw.rstrip("\n").split("\n")]
        if self.filter:
            words = self.filter.lower().split()
            out = [ln for ln in out if all(
                w in "".join(t for t, _ in ln).lower() for w in words)]
        return out


class Graph(Text):
    """A tab drawn by hpc-graph.sh on the login node."""
    ranges = {"usage": ("N", [6, 12, 25, 50], 1, "top %d"),
              "timeline": ("HOURS", [6, 12, 24, 48, 96, 168], 2, "%d hours"),
              "hours": ("DAYS", [7, 14, 30, 60], 1, "%d days")}
    every = 60

    def __init__(self, app, title, part):
        Text.__init__(self, app)
        self.title, self.part = title, part
        self.var, self.opts, self.at, self.label = self.ranges[part]
        self.hint = "+/- " + {"N": "more or fewer", "HOURS": "hours",
                              "DAYS": "days"}[self.var]

    def key(self):
        return "%s:%d:%d" % (self.part, self.opts[self.at], self.app.cols)

    def refresh(self):
        env = {"PART": self.part, self.var: self.opts[self.at],
               "COLOR": 1, "COLS": self.app.cols - 1,
               "HPC_GPU_PARTITIONS": ",".join(self.app.gpu_parts)}
        if self.part == "timeline":
            env["N"] = max(15, self.app.rows - 10)
        pre = " ".join("%s=%s" % (k, shlex.quote(str(v)))
                       for k, v in env.items())
        with open(os.path.join(HERE, "hpc-graph.sh"), encoding="utf-8") as f:
            self.app.remote.fetch(self.key(), pre + " bash -s", f.read())

    def change_range(self, step):
        self.at = max(0, min(self.at + step, len(self.opts) - 1))

    def note(self):
        return self.label % self.opts[self.at]


class Detail(Text):
    every = 30
    hint = "l log  c cancel  o shell in its folder  n nvidia-smi"

    def __init__(self, app, job):
        Text.__init__(self, app)
        self.job, self.id = job, base_id(job.id)
        self.title = "%s %s" % (job.id, job.name)

    def key(self):
        return "detail" + str(self.id)

    def refresh(self):
        if not self.id:
            return
        done = "true" if isinstance(self.job, Past) and \
            self.job.state not in ("RUNNING", "PENDING") else "false"
        self.app.remote.fetch(self.key(), "bash -s", """
scontrol show job {0} 2>/dev/null || echo "Slurm no longer holds this job's settings"
if {1}; then echo; echo "== accounting"
sacct -j {0} -o JobID%20,State%14,ExitCode,Elapsed,TotalCPU,MaxRSS,ReqMem
echo; echo "== efficiency"; seff {0} 2>/dev/null; fi; true
""".format(self.id, done))

    def lines(self):
        j = self.job
        head = [("job", j.id), ("name", j.name), ("state", j.state.lower())]
        if isinstance(j, Job):
            head += [("user", j.user),
                     ("time", "%s of %s" % (j.elapsed, j.limit)),
                     ("asked for", "%s CPUs, %s memory%s" % (
                         j.cpus, j.mem,
                         ", %d GPUs" % j.ngpu if j.ngpu else "")),
                     ("partition", j.partition),
                     ("node or reason", j.where), ("start", j.start),
                     ("runs", j.command)]
            if j.comment not in ("", "(null)"):
                head.append(("note", j.comment))
        else:
            head += [("elapsed", j.elapsed), ("exit code", j.exit),
                     ("partition", j.partition)]
        head.append(("folder", j.workdir))
        out = [[(fit(k, 16), DIM), (v, BOLD if k == "name" else PLAIN)]
               for k, v in head] + [[]]
        raw = self.raw()
        if raw is None:
            return out
        return out + [[(t, DIM if s == PLAIN else s) for t, s in
                       parse_ansi(x)] for x in raw.rstrip().split("\n")]


class Log(Text):
    every = 10
    hint = "e stderr/stdout  f follow  / filter lines"

    def __init__(self, app, job):
        Text.__init__(self, app)
        self.job, self.stream, self.follow = job, "StdOut", True

    @property
    def title(self):
        return "log" if self.stream == "StdOut" else "error log"

    def key(self):
        return "log" + self.stream + str(base_id(self.job.id))

    def refresh(self):
        self.app.remote.fetch(self.key(), "bash -s", """
f=$(scontrol show job {0} 2>/dev/null | sed -n 's/^ *{1}=//p' | head -n 1)
[ -n "$f" ] || {{ echo "Slurm no longer knows where this job's log is"; exit 0; }}
printf '\\033[2m%s\\033[0m\\n' "$f"
[ -e "$f" ] || {{ echo "not written yet, or in a folder you cannot see"; exit 0; }}
[ -r "$f" ] || {{ echo "you do not have permission to read it"; exit 0; }}
tail -n 1000 "$f"
""".format(base_id(self.job.id), self.stream))

    def note(self):
        return "following" if self.follow else "paused, f follows"


class Smi(Text):
    title = "nvidia-smi"
    every = 10

    def __init__(self, app, job):
        Text.__init__(self, app)
        self.job = job

    def key(self):
        return "smi" + self.job.id

    def refresh(self):
        self.app.remote.fetch(
            self.key(), "srun --jobid %s --overlap nvidia-smi </dev/null"
            % base_id(self.job.id))


HELP = """
 Move between layers
   1-9, tab, left/right   switch tab
   enter                  go in: partition or user or node, then job
   esc, backspace         back out
   mouse                  click a tab or row, click again to open, wheel

 In a list
   up/down, j/k, pgup/pgdn, g/G    move
   /     filter by any text (user, name, folder, script, reason); esc clears
   s     next sort order
   t     all jobs, GPU only, CPU only
   u     all jobs of the selected job's user
   n     nodes of the selected partition

 On a job
   l     log, following as it grows (e swaps stdout and stderr)
   c     cancel it, after asking (your jobs only)
   n     nvidia-smi inside it (your running GPU jobs, from its details)
   o     shell on the login node in the job's folder

 Anywhere
   +/-   longer or shorter range (graphs, history)
   r     refresh now
   ?     this help
   q     quit

 ● running   ○ waiting   ✓ done   ✗ failed   your own jobs are in cyan
"""


class Help(Text):
    title = "Help"

    def raw(self):
        return HELP

    def refresh(self):
        pass


# ---- the app -------------------------------------------------------------


class App:
    IDLE = 600  # stop asking the cluster after this long without a key

    def __init__(self, host, every=60, gpu_parts=()):
        self.touched = time.time()
        self.remote = Remote(host)
        self.host, self.every, self.gpu_parts = host, every, gpu_parts
        self.kind = None
        self.message, self.message_until = "", 0
        self.rows, self.cols = 24, 80
        self.tabs = [
            Jobs(self, "My jobs", mine=True), Jobs(self, "Queue"),
            Users(self), Parts(self), Nodes(self), History(self),
            Graph(self, "Usage", "usage"),
            Graph(self, "Timeline", "timeline"),
            Graph(self, "Hours", "hours")]
        self.tab, self.stack = 0, []
        self.hits = []      # clickable tabs: (x0, x1, index)
        self.body = (3, 0)  # first row of the list, how many

    @property
    def snap(self):
        return self.remote.get("snapshot")[1]

    @property
    def view(self):
        return self.stack[-1] if self.stack else self.tabs[self.tab]

    def snapshot(self):
        self.remote.fetch("snapshot", "bash -s", SNAPSHOT,
                          lambda t: Snapshot(t, self.gpu_parts))

    def say(self, text, secs=5):
        self.message, self.message_until = text, time.time() + secs

    def go(self, tab):
        self.tab, self.stack = tab % len(self.tabs), []

    def push(self, view):
        if view:
            self.stack.append(view)

    # -- drawing --

    def attr(self, style):
        colour, bold, dim = style
        a = curses.color_pair(colour) if self.colour else 0
        return a | (curses.A_BOLD if bold else 0) | \
            (curses.A_DIM if dim else 0)

    def put(self, y, x, text, style=PLAIN, extra=0):
        """Write, clipped to the screen; returns the next column."""
        room = self.cols - 1 - x
        if room <= 0 or not 0 <= y < self.rows:
            return x
        if width(text) > room:
            text = fit(text, room)
        try:
            self.scr.addstr(y, x, text, self.attr(style) | extra)
        except curses.error:
            pass
        return x + width(text)

    def draw(self):
        self.scr.erase()
        self.rows, self.cols = self.scr.getmaxyx()
        v = self.view
        self.draw_tabs()
        self.draw_status(v)
        bottom = 1
        if isinstance(v, Jobs) and self.rows >= 18:
            bottom += 3
        if isinstance(v, Table):
            self.draw_table(v, self.rows - 3 - bottom)
        else:
            self.draw_text(v, self.rows - 2 - bottom)
        self.draw_footer(v)
        self.scr.refresh()

    def draw_tabs(self):
        names = ["%d %s" % (i + 1, t.title) for i, t in enumerate(self.tabs)]
        if sum(len(n) + 2 for n in names) > self.cols - 1:
            names = [n if i == self.tab else n[:1]
                     for i, n in enumerate(names)]
        x, self.hits = 0, []
        for i, n in enumerate(names):
            on = i == self.tab
            end = self.put(0, x, " " + n + " ", BOLD if on else DIM,
                           curses.A_REVERSE if on else 0)
            self.hits.append((x, end, i))
            x = end

    def draw_status(self, v):
        when, _, err = self.remote.get(v.key())
        crumbs = [self.tabs[self.tab].title] + [s.title for s in self.stack]
        x = self.put(1, 1, " › ".join(crumbs), BOLD)
        bits = [v.note()] if v.note() else []
        if self.kind and isinstance(v, Jobs):
            bits.append(self.kind + " only")
        if v.sorts:
            bits.append("by " + v.sorts[v.sort])
        if v.filter:
            bits.append("filter: " + v.filter)
        self.put(1, x + 2, "  ·  ".join(bits), DIM)
        if self.asleep():
            right, st = "paused, any key wakes it", tint(YELLOW)
        elif v.key() in self.remote.busy:
            right, st = "loading…", tint(YELLOW)
        elif err:
            right, st = "error: " + err, tint(RED)
        elif when:
            right, st = "%ds ago" % (time.time() - when), DIM
        else:
            right, st = "", DIM
        right = fit(right, min(width(right), self.cols // 2))
        self.put(1, self.cols - 2 - width(right), right, st)

    def empty(self, v):
        _, data, err = self.remote.get(v.key())
        if err and data is None:
            return "Could not read from %s: %s" % (self.host, err)
        if data is None:
            return "Asking %s…" % self.host
        return "Nothing matches. Esc clears the filter." if v.filter \
            else "Nothing here."

    def draw_table(self, v, n):
        rows = v.shown()
        self.body = (3, n)
        v.sel = max(0, min(v.sel, len(rows) - 1))
        v.top = max(0, min(v.top, v.sel, max(0, len(rows) - n)))
        if v.sel >= v.top + n:
            v.top = v.sel - n + 1
        plan = layout(v.columns, self.cols - 3)
        x = 1
        for i, w in plan:
            title, _, right, _ = v.columns[i]
            x = self.put(2, x, fit(title, w, right) + " ", DIM,
                         curses.A_UNDERLINE)
        if not rows:
            self.put(4, 2, self.empty(v), DIM)
        for y, (item, cells) in enumerate(rows[v.top:v.top + n]):
            on = v.top + y == v.sel
            extra = curses.A_REVERSE if on else 0
            x = self.put(3 + y, 0, "▸" if on else " ")
            for i, w in plan:
                text, style = cells[i]
                if on and style == DIM:
                    style = PLAIN
                x = self.put(3 + y, x, fit(text, w, v.columns[i][2]), style,
                             extra)
                x = self.put(3 + y, x, " ", PLAIN, extra)
        if isinstance(v, Jobs) and rows and self.rows >= 18:
            self.draw_preview(rows[v.sel][0])

    def draw_preview(self, j):
        y = self.rows - 4
        self.put(y, 1, "─" * (self.cols - 3), DIM)
        x = self.put(y + 1, 1, "in ", DIM)
        x = self.put(y + 1, x, j.workdir)
        x = self.put(y + 2, 1, "runs ", DIM)
        x = self.put(y + 2, x, os.path.basename(j.command) or "-")
        if j.comment not in ("", "(null)"):
            x = self.put(y + 2, x + 2, "note ", DIM)
            x = self.put(y + 2, x, j.comment)
        if j.state == "PENDING":
            x = self.put(y + 2, x + 2, "starts ", DIM)
            self.put(y + 2, x, j.start.replace("T", " ")
                     if j.start != "N/A" else "no estimate yet")

    def draw_text(self, v, n):
        lines = v.lines()
        self.body = (2, n)
        if not lines:
            self.put(3, 2, self.empty(v), DIM)
            return
        last = max(0, len(lines) - n)
        v.top = last if v.follow else max(0, min(v.top, last))
        for y, line in enumerate(lines[v.top:v.top + n]):
            x = 1
            for text, style in line:
                x = self.put(2 + y, x, text, style)

    def draw_footer(self, v):
        y = self.rows - 1
        if time.time() < self.message_until:
            self.put(y, 1, self.message, tint(YELLOW, True))
            return
        keys = [v.hint, "/ filter"]
        if v.sorts:
            keys.append("s sort")
        if self.stack:
            keys.insert(0, "esc back")
        self.put(y, 1, "  ".join(keys + ["? help", "q quit"]), DIM)

    # -- input --

    def ask(self, prompt, text=""):
        """One-line input on the footer; None if cancelled."""
        while True:
            self.scr.move(self.rows - 1, 0)
            self.scr.clrtoeol()
            self.put(self.rows - 1, 1, prompt + text + "▏", BOLD)
            try:
                c = self.scr.get_wch()
            except curses.error:
                continue
            if c in ("\n", "\r", curses.KEY_ENTER):
                return text
            if c == "\x1b":
                return None
            if c in ("\x7f", "\b", curses.KEY_BACKSPACE):
                text = text[:-1]
            elif isinstance(c, str) and c.isprintable():
                text += c
            self.view.filter = text
            self.draw()

    def confirm(self, question):
        self.scr.timeout(-1)
        self.scr.move(self.rows - 1, 0)
        self.scr.clrtoeol()
        self.put(self.rows - 1, 1, question + "  y / n", tint(RED, True))
        try:
            return self.scr.get_wch() in ("y", "Y")
        except curses.error:
            return False
        finally:
            self.scr.timeout(200)

    def selected(self):
        v = self.view
        if isinstance(v, Table):
            rows = v.shown()
            return rows[v.sel][0] if v.sel < len(rows) else None
        return getattr(v, "job", None)

    def mine(self, job):
        return isinstance(job, Past) or \
            bool(self.snap and job.user == self.snap.me)

    def cancel(self, job):
        if not isinstance(job, Job):
            return self.say("Only jobs in the queue can be cancelled")
        if not self.mine(job):
            return self.say("That job belongs to %s" % job.user)
        command = cancel_command(job.id)
        if not command:
            return self.say("Cannot read the job id " + job.id)
        what = "the waiting tasks of array" if "[" in job.id else "job"
        if not self.confirm("Cancel %s %s (%s)?" % (what, base_id(job.id),
                                                    job.name)):
            return self.say("Not cancelled")
        self.say("Cancelling…", 30)

        def work():
            text, err = self.remote.run(command)
            self.say(err or clean(text.strip()), 8)
            self.snapshot()
        threading.Thread(target=work, daemon=True).start()

    def shell(self, job):
        curses.endwin()
        folder = shlex.quote(job.workdir)
        print("Shell on %s in %s, exit returns here" % (
            self.host, job.workdir))
        subprocess.run(
            ["ssh", "-t"] + self.remote.opts +
            [self.host, "cd %s; exec $SHELL -l" % folder])
        self.scr.clear()
        self.scr.refresh()

    def move(self, step):
        v = self.view
        if isinstance(v, Table):
            v.sel = max(0, v.sel + step)
        else:
            if v.follow and step < 0:
                v.follow = False
            v.top = max(0, v.top + step)

    def enter(self):
        item = self.selected()
        if isinstance(self.view, Table) and item is not None:
            self.push(self.view.open(item))
        elif isinstance(self.view, Detail):
            self.push(Log(self, item))

    def mouse(self):
        try:
            _, x, y, _, state = curses.getmouse()
        except curses.error:
            return
        if state & curses.BUTTON4_PRESSED:
            return self.move(-3)
        if state & getattr(curses, "BUTTON5_PRESSED", 0):
            return self.move(3)
        if not state & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED |
                        curses.BUTTON1_DOUBLE_CLICKED):
            return
        if y == 0:
            for x0, x1, i in self.hits:
                if x0 <= x < x1:
                    self.go(i)
            return
        v, (first, n) = self.view, self.body
        if isinstance(v, Table) and first <= y < first + n:
            row = v.top + y - first
            if row >= len(v.shown()):
                return
            again = row == v.sel
            v.sel = row
            if again or state & curses.BUTTON1_DOUBLE_CLICKED:
                self.enter()

    def back(self):
        if self.view.filter:
            self.view.filter = ""
        elif self.stack:
            self.stack.pop()

    def handle(self, c):
        """Act on a key; False to quit."""
        v, page = self.view, max(1, self.body[1] - 1)
        moves = {curses.KEY_UP: -1, "k": -1, curses.KEY_DOWN: 1, "j": 1,
                 curses.KEY_PPAGE: -page, curses.KEY_NPAGE: page, " ": page,
                 curses.KEY_HOME: -10**6, "g": -10**6,
                 curses.KEY_END: 10**6, "G": 10**6}
        job = self.selected()
        on_job = isinstance(job, (Job, Past))
        if c == "q":
            return False
        if c in moves:
            self.move(moves[c])
        elif isinstance(c, str) and c in "123456789":
            self.go(int(c) - 1)
        elif c in ("\t", curses.KEY_RIGHT):
            self.go(self.tab + 1)
        elif c in (curses.KEY_BTAB, curses.KEY_LEFT):
            self.go(self.tab - 1)
        elif c in ("\n", "\r", curses.KEY_ENTER):
            self.enter()
        elif c in ("\x1b", "\x7f", "\b", curses.KEY_BACKSPACE):
            self.back()
        elif c == curses.KEY_MOUSE:
            self.mouse()
        elif c == "?":
            if not isinstance(v, Help):
                self.push(Help(self))
        elif c == "/":
            if self.ask("filter: ", v.filter) is None:
                v.filter = ""
        elif c == "s" and v.sorts:
            v.sort, v.sel = (v.sort + 1) % len(v.sorts), 0
        elif c == "t":
            self.kind = {None: "GPU", "GPU": "CPU", "CPU": None}[self.kind]
            self.say("Showing %s jobs" % (self.kind or "all"), 2)
        elif c == "r":
            v.refresh()
        elif c in ("+", "="):
            v.change_range(1)
        elif c == "-":
            v.change_range(-1)
        elif c == "n" and isinstance(v, Parts) and job:
            self.push(Nodes(self, job.name + " nodes", part=job.name))
        elif c == "f" and isinstance(v, Log):
            v.follow = not v.follow
        elif c == "e" and isinstance(v, Log):
            v.stream = "StdErr" if v.stream == "StdOut" else "StdOut"
        elif c == "l" and on_job and not isinstance(v, Log):
            self.push(Log(self, job))
        elif c == "c" and on_job:
            self.cancel(job)
        elif c == "u" and isinstance(job, Job):
            self.push(Jobs(self, job.user, user=job.user))
        elif c == "o" and on_job:
            self.shell(job)
        elif c == "n" and isinstance(v, Detail):
            if isinstance(job, Job) and self.mine(job) and \
                    job.kind == "GPU" and job.state == "RUNNING":
                self.push(Smi(self, job))
            else:
                self.say("nvidia-smi needs a running GPU job of yours")
        return True

    def asleep(self):
        return time.time() - self.touched > self.IDLE

    def tick(self):
        """Refresh what is on screen when it is due."""
        v = self.view
        if isinstance(v, Help) or self.asleep():
            return
        for key, every, run in (
                ("snapshot", self.every, self.snapshot),
                (v.key(), v.every or self.every, v.refresh)):
            if key not in self.remote.busy and \
                    time.time() - self.remote.get(key)[0] > every:
                run()

    def main(self, scr):
        self.scr = scr
        self.colour = curses.has_colors()
        if self.colour:
            curses.use_default_colors()
            for i in range(1, 8):
                curses.init_pair(i, i, -1)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        curses.mouseinterval(0)
        scr.timeout(200)
        drawn = 0
        while True:
            self.tick()
            if self.remote.changed.is_set() or time.time() - drawn > 1:
                self.remote.changed.clear()
                self.draw()
                drawn = time.time()
            try:
                c = scr.get_wch()
            except curses.error:
                continue
            except KeyboardInterrupt:
                return
            woke, self.touched = self.asleep(), time.time()
            if not woke and not self.handle(c):
                return
            self.tick()
            self.draw()


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--host", default=os.environ.get("HPC_HOST"))
    p.add_argument("--every", type=int, default=60, help="seconds")
    p.add_argument("--gpu-partitions", default="")
    a = p.parse_args()
    if not a.host:
        p.error("set HPC_HOST or pass --host")
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    app = App(a.host, max(5, a.every),
              [x for x in a.gpu_partitions.split(",") if x])
    try:
        curses.wrapper(app.main)
    except KeyboardInterrupt:
        pass
    finally:
        app.remote.close()


if __name__ == "__main__":
    main()
