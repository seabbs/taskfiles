#!/usr/bin/env bash
# Graphical Slurm usage. Runs on the login node: ssh host bash -s < this.
# Plain bash and awk, so nothing needs installing on the cluster.
# Settings (environment): HOURS timeline span (24), N other users and jobs
# shown (12), DAYS history for your CPU-hours (7), WIDTH bar width (40,
# multiple of 4), COLOR 1 for ANSI colour, ME user to highlight ($USER).
set -u
HOURS=${HOURS:-24}; N=${N:-12}; DAYS=${DAYS:-7}; W=${WIDTH:-40}
COLOR=${COLOR:-1}; ME=${ME:-$USER}
if [ "$COLOR" = 1 ]; then
  B=$'\e[1m'; D=$'\e[2m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'
  C=$'\e[1;36m'; Z=$'\e[0m'
else
  B=; D=; G=; Y=; R=; C=; Z=
fi
LABEL=38

sec() { printf '\n%s%s%s  %s·  %s%s\n' "$B" "$1" "$Z" "$D" "$2" "$Z"; }
AV="-v B=$B -v D=$D -v G=$G -v Y=$Y -v R=$R -v C=$C -v Z=$Z"

# Shared awk helpers: coloured bar, load colour, repeated glyph.
LIB='
function rep(n, ch,  s, i) { s = ""; for (i = 0; i < n; i++) s = s ch; return s }
function lcol(f) { return f >= 0.85 ? R : (f >= 0.6 ? Y : G) }
function bar(f, w, col,  n) {
  n = int(f * w + 0.5); if (n > w) n = w; if (n < 0) n = 0
  return col rep(n, "█") Z D rep(w - n, "░") Z
}
'


# GPU partitions (named in HPC_GPU_PARTITIONS, else found from Slurm's GRES).
GP=${HPC_GPU_PARTITIONS:-}
[ -n "$GP" ] || GP=$(sinfo -h -o "%P %G" | awk '$2 ~ /gpu/ {sub(/\*$/, "", $1); print $1}' | sort -u | paste -sd, -)

# Jobs, one line each: user, state, CPUs, partitions, what Slurm gives it,
# reason. GPUs are read from tres-alloc: the usual %b column is N/A for a job
# that asked with --gpus. -r counts each task of a waiting array.
jobs() {
  squeue -h -r -t R,PD "$@" -O "UserName:40,StateCompact:6,NumCPUs:10,Partition:100,tres-alloc:200,Reason:60"
}

# Shared awk: is this job a GPU job, and how many GPUs does it ask for.
KIND='
BEGIN { ng = split(gp, gl, ","); for (i = 1; i <= ng; i++) isg[gl[i]] = 1 }
function gpus(b) { if (b !~ /gpu/) return 0; if (match(b, /[0-9]+$/)) return substr(b, RSTART, RLENGTH) + 0; return 1 }
function isgpu(part, b,  m, pl) { if (gpus(b) > 0) return 1; sub(/\*$/, "", part)
  m = split(part, pl, ","); return (m == 1 && (part in isg)) }
'

# ---- CPUs by partition ---------------------------------------------------
s_part() {
  sec "CPUs by partition" "█ in use  ░ free"
  sinfo -h -o "%P %C" | awk $AV -v W="$W" "$LIB"'
  { p = $1; sub(/\*$/, "", p); split($2, c, "/"); t = c[4]; f = t ? c[1] / t : 0
    printf "  %-12s %s %s%4.0f%%%s  %s%d / %d%s\n", p, bar(f, W, lcol(f)), lcol(f), f * 100, Z, D, c[1], t, Z }'
}

# ---- GPU nodes -----------------------------------------------------------
s_gpu() {
  P=${HPC_GPU_PARTITIONS:-}
  [ -n "$P" ] || P=$(sinfo -h -o "%P %G" | awk '$2 ~ /gpu/ {sub(/\*$/, "", $1); print $1}' | sort -u | paste -sd, -)
  if [ -n "$P" ]; then
    local W=$(( W > 18 ? W - 10 : 8 ))
  sec "GPU nodes" "partitions $P"
    for n in $(sinfo -h -N -p "$P" -o "%N" | sort -u); do
      scontrol show node "$n" | tr ' ' '\n' | awk $AV -v W="$W" -v n="$n" -F= "$LIB"'
        $1=="State"{s=$2} $1=="CPUAlloc"{ca=$2} $1=="CPUTot"{ct=$2}
        $1=="Gres"{g=$0; sub(/^Gres=/, "", g); sub(/\(.*/, "", g); sub(/.*:/, "", g)}
        $1=="AllocTRES"{a=$0}
        END{ga = match(a, /gres\/gpu[^=]*=[0-9]+/) ? substr(a, RSTART, RLENGTH) : "=0"; sub(/.*=/, "", ga)
            f = g + 0 ? ga / g : 0; sc = (s ~ /DRAIN|DOWN|FAIL/) ? R : D
            printf "  %-9s %s %s%d/%d GPUs%s  %s%-9s cpus %d/%d%s\n",
              n, bar(f, W, lcol(f)), lcol(f), ga, g, Z, sc, s, ca, ct, Z}'
    done
  fi
}

# ---- Running versus queued, by user --------------------------------------
# CPUs for every job, and GPUs as well for jobs on the GPU partitions, which
# hold CPUs too.
s_users() {
  local W=$(( W > 26 ? W - 14 : 12 ))
  sec "In use and queued, by user" "█ in use  ▒ queued"
  jobs | awk $AV -v W="$W" -v me="$ME" -v N="$N" -v gp="$GP" "$LIB$KIND"'
  {
    g = gpus($5); k = isgpu($4, $5) ? "g" : "c"
    seen[k, $1] = 1
    if ($2 == "R") { rj[k]++; rc[k] += $3; rg[k] += g; uj[k, $1]++; uc[k, $1] += $3; ug[k, $1] += g }
    else { pj[k]++; pc[k] += $3; pg[k] += g; qj[k, $1]++; qc[k, $1] += $3; qg[k, $1] += g }
  }
  END {
    lim = int(N / 2); if (lim < 5) lim = 5
    for (ki = 1; ki <= 2; ki++) {
      k = (ki == 1) ? "c" : "g"; name = (k == "c") ? "CPU jobs" : "GPU jobs"
      if (ki == 2) print ""
      if (!(rj[k] + pj[k])) { printf "  %s%s%s  %snone%s\n", B, name, Z, D, Z; continue }
      printf "  %s%s%s  %s%s%d CPUs in use%s  %s%s%d queued%s\n", B, name, Z,
        G, (k == "g" ? rg[k] + 0 " GPUs, " : ""), rc[k], Z,
        Y, (k == "g" ? pg[k] + 0 " GPUs, " : ""), pc[k], Z
      printf "  %s%s %s%6s %5s  %6s %5s%s\n", D, rep(13 + W, " "),
        (k == "g" ? " GPUs" : ""), "CPUs", "jobs", "queued", "jobs", Z
      mx = 0; nu = 0
      for (key in seen) { split(key, kk, SUBSEP); if (kk[1] != k) continue; u = kk[2]
        tot[u] = uc[k, u] + qc[k, u]; if (tot[u] > mx) mx = tot[u]; names[++nu] = u }
      for (r = 0; r < lim && r < nu; r++) {
        best = ""; bt = -1
        for (i = 1; i <= nu; i++) { u = names[i]; if (!(u in done) && tot[u] > bt) { bt = tot[u]; best = u } }
        done[best] = 1; u = best
        n1 = int(uc[k, u] / mx * W + 0.5); n2 = int(qc[k, u] / mx * W + 0.5)
        if (n1 + n2 > W) n2 = W - n1
        lab = (u == me) ? (C "▸ " sprintf("%-10.10s", u) Z) : ("  " sprintf("%-10.10s", u))
        printf "  %s %s%s%s%s%s%s%s %s%6d %s%5d%s  %s%6d%s %s%5d%s\n", lab,
          (u == me ? C : G), rep(n1, "█"), Z, Y, rep(n2, "▒"), Z, rep(W - n1 - n2, " "),
          (k == "g" ? sprintf("%5d", ug[k, u]) : ""), uc[k, u], D, uj[k, u], Z,
          (qc[k, u] ? Y : D), qc[k, u], Z, D, qj[k, u], Z
      }
      delete done; delete tot; delete names
      if (nu > lim) printf "    %s+ %d more users%s\n", D, nu - lim, Z
    }
  }'
}

# ---- Why jobs wait -------------------------------------------------------
s_why() {
  sec "Why pending jobs wait" "share of pending"
  jobs | awk $AV -v W="$W" -v gp="$GP" "$LIB$KIND"'
  $2 == "PD" { k = isgpu($4, $5) ? "g" : "c"; $1 = $2 = $3 = $4 = $5 = ""; sub(/^ +/, "")
    c[k, $0]++; t[k]++; seen[k, $0] = 1 }
  END {
    for (ki = 1; ki <= 2; ki++) {
      k = (ki == 1) ? "c" : "g"; name = (k == "c") ? "CPU queue" : "GPU queue"
      if (ki == 2) print ""
      printf "  %s%s%s  %s%d pending%s\n", B, name, Z, D, t[k], Z
      if (!t[k]) { print "    " D "nothing pending" Z; continue }
      nr = 0
      for (key in seen) { split(key, kk, SUBSEP); if (kk[1] == k) rs[++nr] = kk[2] }
      for (r = 0; r < 4 && r < nr; r++) {
        best = ""; bt = -1
        for (i = 1; i <= nr; i++) if (!(rs[i] in done) && c[k, rs[i]] > bt) { bt = c[k, rs[i]]; best = rs[i] }
        done[best] = 1
        printf "    %-22.22s %s %s%d%s\n", best, bar(c[k, best] / t[k], W, Y), D, c[k, best], Z
      }
      delete done; delete rs
    }
  }'
}

# ---- Queue by partition --------------------------------------------------
s_queue() {
  sec "Queue by partition" "█ running  ▒ pending jobs"
  jobs ${PF:+-p "$PF"} | awk $AV -v W="$W" -v gp="$GP" "$LIB$KIND"'
  { part = $4; k = isgpu(part, $5) ? "g" : "c"; g = gpus($5); amt = (k == "g") ? g : $3
    kind[part] = (kind[part] == "g" || k == "g") ? "g" : "c"; seen[part] = 1
    if ($2 == "R") { rj[part]++; ra[part] += amt } else { pj[part]++; pa[part] += amt } }
  END {
    for (p in seen) { t = rj[p] + pj[p]; if (t > mx[kind[p]]) mx[kind[p]] = t; list[++n] = p }
    for (r = 1; r <= n; r++) {
      best = ""; bt = -1
      for (i = 1; i <= n; i++) if (!(list[i] in done)) {
        v = (kind[list[i]] == "g" ? 1e6 : 0) + rj[list[i]] + pj[list[i]]
        if (v > bt) { bt = v; best = list[i] } }
      done[best] = 1; p = best
      m = mx[kind[p]]; n1 = int(rj[p] / m * W + 0.5); n2 = int(pj[p] / m * W + 0.5); u = (kind[p] == "g") ? "GPUs" : "CPUs"
      tag = (kind[p] == "g") ? (Y "GPU" Z) : (G "CPU" Z)
      printf "  %-12.12s %s  %s%s%s%s%s%s%s  %s%d run · %d pending, %d %s asked%s\n", p, tag,
        G, rep(n1, "█"), Z, Y, rep(n2, "▒"), Z, rep(W - n1 - n2, " "), D, rj[p], pj[p], pa[p], u, Z
    }
  }'
}

# ---- Timeline ------------------------------------------------------------
s_time() {
  local W=$WT
  sec "Timeline, next ${HOURS}h" "█ running  ▒ pending, from est. start"
  # Axis above the rows, aligned to the bar column.
  awk -v W="$W" -v H="$HOURS" -v L="$LABEL" -v D="$D" -v Z="$Z" 'BEGIN {
    seg = W / 4; pad = sprintf("%" (L + 3) "s", "")
    ax = ""; for (i = 0; i < W; i++) ax = ax ((i % seg == 0) ? "┼" : "─")
    fmt = "%-" seg "s"; lb = sprintf(fmt, "now")
    for (q = 1; q < 4; q++) lb = lb sprintf(fmt, sprintf("+%gh", H * q / 4))
    printf "%s%s%s%s\n%s%s%s%s\n", pad, D, ax, Z, pad, D, lb, Z }'
  squeue -h -t R,PD -o "%i|%u|%P|%C|%t|%S|%l|%L" | awk -F'|' $AV -v W="$W" -v H="$HOURS" \
    -v me="$ME" -v N="$N" -v now="$(date +%Y-%m-%dT%H:%M:%S)" "$LIB"'
  function days(y, m, d,  era, yoe, doy, doe) {
    if (m <= 2) y--
    era = int(y / 400); yoe = y - era * 400
    doy = int((153 * (m + (m > 2 ? -3 : 9)) + 2) / 5) + d - 1
    doe = yoe * 365 + int(yoe / 4) - int(yoe / 100) + doy
    return era * 146097 + doe - 719468
  }
  function ep(ts,  a) {
    if (split(ts, a, /[-T:]/) < 6) return -1
    return days(a[1] + 0, a[2] + 0, a[3] + 0) * 86400 + a[4] * 3600 + a[5] * 60 + a[6]
  }
  function dur(t,  d, a, n) {
    if (t == "UNLIMITED") return 1e9
    if (t !~ /^[0-9]/) return -1
    d = 0
    if (index(t, "-")) { split(t, a, "-"); d = a[1]; t = a[2] }
    n = split(t, a, ":")
    if (n == 3) return d * 86400 + a[1] * 3600 + a[2] * 60 + a[3]
    if (n == 2) return d * 86400 + a[1] * 60 + a[2]
    return d * 86400 + a[1] * 60
  }
  BEGIN { T = H * 3600; n0 = ep(now) }
  {
    if ($5 == "R") { s = 0; e = dur($8); if (e < 0) e = dur($7); if (e < 0) e = T }
    else {
      p = ep($6); if (p < 0) { unk++; next }
      s = p - n0; if (s < 0) s = 0
      if (s >= T) { late++; next }
      l = dur($7); e = s + (l < 0 ? T : l)
    }
    k++; id[k] = $1; us[k] = $2; pa[k] = $3; cp[k] = $4; st[k] = $5; ss[k] = s; ee[k] = e
  }
  END {
    for (i = 1; i <= k; i++) sel[i] = (us[i] == me)
    for (r = 0; r < N; r++) {
      best = 0; bc = -1
      for (i = 1; i <= k; i++) if (!sel[i] && cp[i] + 0 > bc) { bc = cp[i] + 0; best = i }
      if (best) sel[best] = 1
    }
    for (i = 1; i <= k; i++) if (sel[i]) {
      a = int(ss[i] / T * W); b = int(ee[i] / T * W + 0.999)
      over = (ee[i] > T); if (b > W) b = W; if (b <= a) b = a + 1
      col = (us[i] == me) ? C : (st[i] == "R" ? G : Y); ch = (st[i] == "R") ? "█" : "▒"
      lab = sprintf("%-9.9s %-8.8s %5dc  %-11.11s", us[i], pa[i], cp[i], id[i])
      if (us[i] == me) lab = C lab Z
      printf "%d%012d\t%s%s %s%s%s\n", (us[i] == me ? 0 : 1), ss[i],
        (us[i] == me ? C "▸ " Z : "  "), lab,
        rep(a, " ") col rep(b - a, ch) Z, rep(W - b, " "), (over ? D "▶" Z : " ")
    }
    printf "9\t  %sPending, not shown: %d start later than +%dh, %d have no start estimate yet%s\n", D, late + 0, H, unk + 0, Z
  }' | sort -t"$(printf '\t')" -k1,1 | cut -f2-
  printf '  %sBars stop at the time limit, so jobs usually end sooner.  ▶ runs past the window.%s\n' "$D" "$Z"
}

# ---- Your CPU and GPU hours by day ---------------------------------------
s_hours() {
  sec "Your hours, last ${DAYS} days" "$ME, by the day each job started"
  list=""
  for i in $(seq $((DAYS - 1)) -1 0); do
    list="$list $(date -d "$i days ago" +%F 2>/dev/null || date -v-"$i"d +%F)"
  done
  sacct -X -n -P -u "$ME" -S "now-${DAYS}days" -o Start,ElapsedRaw,AllocCPUS,AllocTRES 2>/dev/null \
    | awk -F'|' $AV -v W="$W" -v compact="${COMPACT:-0}" -v list="$list" "$LIB"'
  function chart(title, h, col, unit,  i, mx, tot) {
    for (i = 1; i <= n; i++) { if (h[d[i]] > mx) mx = h[d[i]]; tot += h[d[i]] }
    if (!mx) return
    printf "  %s%s%s  %s%.0f %s in total%s\n", B, title, Z, D, tot, unit, Z
    for (i = 1; i <= n; i++)
      printf "  %s %s %s%.0f%s\n", d[i], bar(h[d[i]] / mx, W, col), D, h[d[i]], Z
  }
  NF >= 3 && $1 !~ /Unknown/ {
    k = substr($1, 1, 10); hrs = $2 / 3600
    c[k] += hrs * $3
    if (match($4, /gres\/gpu[^=,]*=[0-9]+/)) { g = substr($4, RSTART, RLENGTH); sub(/.*=/, "", g); gp[k] += hrs * g }
  }
  END { n = split(list, d, " ")
    for (i = 1; i <= n; i++) if (gp[d[i]]) any = 1
    if (compact && any) {
      for (i = 1; i <= n; i++) { if (c[d[i]] > mc) mc = c[d[i]]; if (gp[d[i]] > mg) mg = gp[d[i]]; tc += c[d[i]]; tg += gp[d[i]] }
      bw = int((W - 8) / 2); if (bw < 6) bw = 6
      printf "  %s", rep(11, " ")
      printf "%sCPU-hours%s%s%sGPU-hours%s\n", B, Z, rep(bw - 1, " "), B, Z
      for (i = 1; i <= n; i++)
        printf "  %s %s %s%5.0f%s  %s %s%4.0f%s\n", d[i], bar(mc ? c[d[i]] / mc : 0, bw, C), D, c[d[i]], Z, bar(mg ? gp[d[i]] / mg : 0, bw, Y), D, gp[d[i]], Z
      exit
    }
    chart("CPU-hours", c, C, "CPU-hours")
    if (any) { print ""; chart("GPU-hours", gp, Y, "GPU-hours") }
    else print "\n  " D "no GPU jobs in this period" Z
    if (!tot_c(c)) print "  " D "no jobs in this period" Z }
  function tot_c(h,  i, t) { for (i = 1; i <= n; i++) t += h[d[i]]; return t }'
}


# ---- Layout --------------------------------------------------------------
# COLS (the caller's terminal width) picks one, two or three columns, with the
# timeline full width underneath. Narrow terminals get one stacked column.
COLS=${COLS:-80}
WT=$(( (COLS - 44) / 4 * 4 )); [ "$WT" -gt 120 ] && WT=120; [ "$WT" -lt 24 ] && WT=24
if [ "${PART:-usage}" = timeline ]; then
  printf '%s%s%s  %s%s%s\n' "$B" "Slurm timeline" "$Z" "$D" "$(date '+%a %d %b %H:%M')" "$Z"
  s_time
  exit 0
fi
if [ "${PART:-usage}" = queue ]; then
  printf '%s%s%s  %s%s%s\n' "$B" "Slurm queue" "$Z" "$D" "$(date '+%a %d %b %H:%M')" "$Z"
  s_queue
  exit 0
fi
if [ "${PART:-usage}" = hours ]; then
  printf '%s%s%s  %s%s%s\n' "$B" "Slurm hours" "$Z" "$D" "$(date '+%a %d %b %H:%M')" "$Z"
  if [ "$COLS" -ge 100 ]; then COMPACT=1; W=60; fi
  s_hours
  exit 0
fi
printf '%s%s%s  %s%s%s\n' "$B" "Slurm usage" "$Z" "$D" "$(date '+%a %d %b %H:%M')" "$Z"
if [ "$COLS" -ge 110 ]; then
  nc=2; [ "$COLS" -ge 200 ] && nc=3
  Wc=$(( (COLS - 3 * (nc - 1)) / nc )); W=$(( Wc - 40 ))
  [ "$W" -gt 44 ] && W=44; [ "$W" -lt 12 ] && W=12
  T=$(mktemp -d "${TMPDIR:-/tmp}/hpcg.XXXXXX"); trap 'rm -rf "$T"' EXIT
  if [ "$nc" = 3 ]; then
    { s_part; s_gpu; } >"$T/1"; { s_users; } >"$T/2"; { s_why; } >"$T/3"
  else
    { s_part; s_gpu; } >"$T/1"; { s_users; s_why; } >"$T/2"
  fi
  LC_ALL=C awk -v Wc="$Wc" -v D="$D" -v Z="$Z" '
    function vis(s) { gsub(/\033\[[0-9;]*m/, "", s); gsub(/[\200-\277]/, "", s); return length(s) }
    FNR == 1 { f++ }
    { L[f, FNR] = $0; if (FNR > n) n = FNR }
    END { for (i = 1; i <= n; i++) { out = ""
      for (c = 1; c <= f; c++) { a = L[c, i]
        if (c < f) { pad = Wc - vis(a); sp = ""; for (j = 0; j < pad; j++) sp = sp " "
          out = out a sp " " D "│" Z " " } else out = out a }
      print out } }' "$T"/[123]
else
  s_part; s_gpu; s_users; s_why
fi
