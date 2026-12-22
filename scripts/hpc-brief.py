#!/usr/bin/env python3
"""Short summary of one or more Slurm clusters, kept cheap for them.

Every reply is cached, and a cluster is asked at most once per MAX_AGE
however often this runs, failures included. Standard library only.
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "hpc_ui", os.path.join(HERE, "hpc-ui.py"))
ui = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(ui)

MAX_AGE, MIN_AGE = 600, 60
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or
                     os.path.expanduser("~/.cache"), "taskfiles", "hpc")
EXTRA = """
echo "@@about"; sinfo --version
scontrol show config | sed -n 's/^ClusterName *= *//p'
echo "@@past"; sacct -X -P -n -S now-1days -o JobID,JobName,State 2>/dev/null
echo "@@starts"; squeue --me --start -h -t PD -o '%i|%S' 2>/dev/null
echo "@@quota"; quota -s 2>/dev/null
"""
SCRIPT = ui.SNAPSHOT.replace('echo "@@end"', EXTRA + 'echo "@@end"')
BAD = re.compile("DOWN|DRAIN|FAIL|NOT_RESP|MAINT")
CODES = {"b": "1", "d": "2", "r": "31", "g": "32", "y": "33", "c": "1;36"}


def paint(code, text, on=True):
    return "\x1b[%sm%s\x1b[0m" % (CODES[code], text) if on else str(text)


def span(secs):
    secs = int(secs)
    if secs < 90:
        return "%d s" % secs
    if secs < 5400:
        return "%d min" % round(secs / 60)
    if secs < 172800:
        return "%d h" % round(secs / 3600)
    return "%d days" % round(secs / 86400)


def plural(n, word):
    return "%s %s%s" % (format(n, ","), word, "" if n == 1 else "s")


def few(items, n=3):
    more = len(items) - n
    return ", ".join(items[:n]) + (" and %d more" % more if more > 0 else "")


def size(text):
    m = re.match(r"^(\d+)([KMGT])", text)
    if not m:
        return 0
    return int(m.group(1)) * 1024.0 ** ("KMGT".index(m.group(2)) - 2)


def facts(text, gpu_parts=()):
    """The numbers behind the summary, from one reply."""
    b = ui.split_blocks(text)
    s = ui.Snapshot(text, gpu_parts)
    about = b.get("about", []) + ["", ""]
    mine = [j for j in s.jobs if j.user == s.me]
    past = [ln.split("|") for ln in b.get("past", [])]
    past = [(p[0], ui.clean("|".join(p[1:-1])), p[-1].split(" ")[0])
            for p in past if len(p) >= 3]
    quota = re.search(r"(\d+[KMGT])\*?\s+(\d+[KMGT])\s+(\d+[KMGT])",
                      " ".join(b.get("quota", [])))
    return {
        "snap": s, "slurm": about[0], "name": about[1],
        "run": [j for j in mine if j.state == "RUNNING"],
        "wait": [j for j in mine if j.state == "PENDING"],
        "past": past, "quota": quota.groups() if quota else None,
        "starts": dict(ln.rsplit("|", 1) for ln in b.get("starts", [])
                       if "|" in ln)}


def failed(f):
    return [p for p in f["past"] if p[2] in (
        "FAILED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "BOOT_FAIL",
        "DEADLINE")]


def group(jobs):
    """Names with counts, so an array of 200 is one item."""
    return ["%s%s" % (n, " ×%d" % c if c > 1 else "")
            for n, c in Counter(jobs).most_common()]


def brief(host, f, age, colour=True):
    def p(code, text):
        return paint(code, text, colour)
    s, out = f["snap"], []

    def row(label, text):
        out.append("  %s %s" % (p("d", "%-10s" % label), text))
    up = [n for n in s.nodes if not BAD.search(n.state)]
    cpus, used = sum(n.cpus for n in up), sum(n.cpus_used for n in up)
    gpus, gused = sum(n.gpus for n in up), sum(n.gpus_used for n in up)
    name = f["name"] or host
    out.append("%s  %s" % (p("b", name), p("d", "·  ".join(
        ([host + "  "] if host != name else []) +
        ["asked %s ago" % span(age)]))))
    what = [plural(len(s.nodes), "node"), plural(cpus, "CPU")]
    if gpus:
        what.append(plural(gpus, "GPU"))
    row("what", ", ".join(what) + p("d", "  " + f["slurm"]))

    def meter(label, u, t):
        x = u / t
        col = "r" if x >= .85 else "y" if x >= .6 else "g"
        return "%s %s %d%%" % (label, p(col, ui.bar(x, 12)), round(x * 100))
    busy = [meter(*m) for m in (("CPUs", used, cpus), ("GPUs", gused, gpus))
            if m[2]]
    down = len(s.nodes) - len(up)
    if down:
        busy.append(p("r", plural(down, "node") + " out of service"))
    row("busy", "   ".join(busy) or "no nodes in service")
    first = True
    for part in s.parts:
        on = [n for n in up if part.name in n.parts]
        if not on:
            continue
        free = sum(n.cpus - n.cpus_used for n in on)
        most = max(n.cpus - n.cpus_used for n in on)
        text = "%-10s %5d CPUs, up to %d on one node" % (
            part.name, free, most)
        g = sum(n.gpus for n in on)
        if g:
            gfree = g - sum(n.gpus_used for n in on)
            text += ", " + p("g" if gfree else "y",
                             "%d of %s" % (gfree, plural(g, "GPU")))
        text += p("d", "  limit %s%s" % (
            part.limit, ", %d waiting" % part.pending
            if part.pending else ""))
        row("free now" if first else "", text)
        first = False
    run, wait = f["run"], f["wait"]
    if run or wait:
        c = sum(int(j.cpus) for j in run if j.cpus.isdigit())
        g = sum(j.ngpu for j in run)
        row("you", "%s running (%s%s), %d waiting" % (
            p("c", len(run)), plural(c, "CPU"),
            ", " + plural(g, "GPU") if g else "", len(wait)))
    else:
        row("you", "no jobs")
    left = []
    for j in run:
        lim = ui.seconds(j.limit)
        if lim:
            left.append((lim - (ui.seconds(j.elapsed) or 0) - age, j.name))
    soon = sorted(x for x in left if x[0] < 21600)
    if soon:
        row("limit near", few(["%s in %s" % (n, span(max(0, t)))
                               for t, n in soon]))
    when = sorted((f["starts"].get(j.id, "N/A"), j.name) for j in wait)
    when = ["%s about %s" % (n, t[5:16].replace("T", " "))
            for t, n in when if t[:1].isdigit()]
    if when:
        row("starting", few(when))
    bad = failed(f)
    done = sum(x[2] == "COMPLETED" for x in f["past"])
    text = "%d done" % done
    if bad:
        text += ", " + p("r", "%d failed" % len(bad)) + ": " + few(
            group("%s (%s)" % (x[1], x[2].lower().replace("_", " "))
                  for x in bad))
    row("last day", text)
    if used:
        top = max(s.users, key=lambda u: u.run_cpu, default=None)
        if top and top.run_cpu > used / 2:
            row("note", "%s holds %d%% of the CPUs in use" % (
                "you" if top.name == s.me else top.name,
                min(100, round(100 * top.run_cpu / used))))
    if f["quota"]:
        u, q, _ = f["quota"]
        x = size(u) / size(q) if size(q) else 0
        row("disk", p("r" if x > .9 else "y" if x > .75 else "g",
                      "%.0f of %.0f GB" % (size(u), size(q))))
    return out


def line(host, f):
    """One line for a status bar: share of CPUs taken, then your jobs."""
    parts = f["snap"].parts
    total = sum(p.cpus for p in parts)
    used = sum(p.cpus_used for p in parts)
    load = " %d%%" % round(100 * used / total) if total else ""
    bits = ["●%d" % len(f["run"])] if f["run"] else []
    bits += ["○%d" % len(f["wait"])] if f["wait"] else []
    bits += ["✗%d" % len(failed(f))] if failed(f) else []
    return " ".join([(f["name"] or host) + load] + bits)


# ---- cache ---------------------------------------------------------------


def path(host):
    return os.path.join(CACHE, re.sub(r"[^\w.@-]", "_", host) + ".json")


def load(host):
    try:
        with open(path(host), encoding="utf-8") as fh:
            c = json.load(fh)
        return {"asked": float(c["asked"]), "time": float(c["time"]),
                "text": str(c["text"]), "error": str(c["error"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"asked": 0, "time": 0, "text": "", "error": ""}


def store(host, c):
    tmp = "%s.%d.tmp" % (path(host), os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(c, fh)
    os.replace(tmp, path(host))


def ask(host):
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host,
             "bash -s"], input=SCRIPT, capture_output=True, timeout=60,
            encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        return "", "no reply: " + type(e).__name__
    try:
        ui.split_blocks(r.stdout)
    except ValueError as e:
        err = ui.clean(r.stderr.strip().split("\n")[-1])
        return "", err or str(e)
    return r.stdout, ""


def update(host, max_age):
    """The cached reply, renewed first if older than max_age seconds."""
    c = load(host)
    if time.time() - c["asked"] < max_age:
        return c
    # Marked before asking, so runs at the same time do not all ask, and a
    # cluster that is down is not tried again and again.
    c["asked"] = time.time()
    store(host, c)
    text, c["error"] = ask(host)
    if text:
        c["text"], c["time"] = text, time.time()
    store(host, c)
    return c


def main():
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--hosts", default="")
    a.add_argument("--gpu-partitions", default="")
    a.add_argument("--fresh", action="store_true")
    a.add_argument("--line", action="store_true")
    a.add_argument("--plain", action="store_true")
    a = a.parse_args()
    hosts = a.hosts.replace(",", " ").split()
    if not hosts:
        sys.exit("set HPC_HOST or HPC_HOSTS in ~/.config/taskfiles/env")
    os.makedirs(CACHE, mode=0o700, exist_ok=True)
    got = {}
    threads = [threading.Thread(target=lambda h=h: got.__setitem__(
        h, update(h, MIN_AGE if a.fresh else MAX_AGE))) for h in hosts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    parts = [x for x in a.gpu_partitions.split(",") if x]
    out, colour = [], not a.plain
    for h in hosts:
        c = got[h]
        if not c["text"]:
            if not a.line:
                out += ["%s  %s" % (paint("b", h, colour), paint(
                    "r", c["error"] or "being asked now, try again",
                    colour)), ""]
            continue
        f = facts(c["text"], parts)
        if a.line:
            out.append(line(h, f))
            continue
        out += brief(h, f, time.time() - c["time"], colour)
        if c["error"]:
            out.append("  " + paint(
                "r", "could not renew this: " + c["error"], colour))
        out.append("")
    if a.line:
        print("  ".join(x for x in out if x))
    else:
        print("\n".join(out).rstrip())


if __name__ == "__main__":
    main()
