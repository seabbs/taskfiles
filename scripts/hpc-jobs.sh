#!/usr/bin/env bash
# Your Slurm jobs with context: what each runs, where, and how far through
# its time limit it is. Runs on the login node: ssh host bash -s < this.
# Settings: COLOR (1), WIDTH (bar width, 20), ME ($USER), ALL (1 for everyone's).
set -u
COLOR=${COLOR:-1}; W=${WIDTH:-20}; ME=${ME:-$USER}; ALL=${ALL:-0}
if [ "$COLOR" = 1 ]; then
  B=$'\e[1m'; D=$'\e[2m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[1;36m'; Z=$'\e[0m'
else B=; D=; G=; Y=; R=; C=; Z=; fi
AV="-v B=$B -v D=$D -v G=$G -v Y=$Y -v R=$R -v C=$C -v Z=$Z"
LIB='
function rep(n, ch,  s, i) { s = ""; for (i = 0; i < n; i++) s = s ch; return s }
function bar(f, w, col,  n) {
  n = int(f * w + 0.5); if (n > w) n = w; if (n < 0) n = 0
  return col rep(n, "█") Z D rep(w - n, "░") Z
}
function dur(t,  d, a, n) {
  if (t == "UNLIMITED") return -1
  if (t !~ /^[0-9]/) return -1
  d = 0
  if (index(t, "-")) { split(t, a, "-"); d = a[1]; t = a[2] }
  n = split(t, a, ":")
  if (n == 3) return d * 86400 + a[1] * 3600 + a[2] * 60 + a[3]
  if (n == 2) return d * 86400 + a[1] * 60 + a[2]
  return d * 86400 + a[1] * 60
}
function tilde(p) { return (h != "" && index(p, h) == 1) ? "~" substr(p, length(h) + 1) : p }
'
U="--me"; [ "$ALL" = 1 ] && U=""
# id|name|state|elapsed|limit|partition|cpus|mem|workdir|comment|command|reason|user
squeue -h $U -o "%i|%j|%T|%M|%l|%P|%C|%m|%Z|%k|%o|%R|%u" |
awk -F'|' $AV -v W="$W" -v h="$HOME" -v me="$ME" "$LIB"'
{
  st = $3; lab = (st == "RUNNING") ? G "●" Z : (st == "PENDING" ? Y "○" Z : D "◌" Z)
  e = dur($4); l = dur($5)
  if (st == "RUNNING" && l > 0) { f = e / l; col = (f >= 0.85) ? R : (f >= 0.6 ? Y : G)
    tm = sprintf("%s of %s", $4, $5); b = bar(f, W, col) }
  else { b = D rep(W, "·") Z; tm = (st == "PENDING") ? "waiting: " $12 : $4 }
  u = ($13 == me || $13 == "") ? "" : D " " $13 Z
  nm = ($13 == me) ? C $2 Z : $2
  printf "%s %-10s %s%s  %s  %s%s %s%s%s\n", lab, $1, nm, u, b, D, tm, $6, "", Z
  printf "    %s%dc  %s mem%s", D, $7, $8, Z
  if ($9 != "") printf "  %sin%s %s", D, Z, tilde($9)
  printf "\n"
  c = $11; sub(/^.*\//, "", c)
  if (c != "") printf "    %sruns%s %s\n", D, Z, c
  if ($10 != "" && $10 != "(null)") printf "    %snote%s %s\n", D, Z, $10
  n++
}
END { if (!n) print "  " D "no jobs" Z }'
