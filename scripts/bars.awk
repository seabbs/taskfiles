function rep(n, ch,  s, i) { s = ""; for (i = 0; i < n; i++) s = s ch; return s }
function lcol(f) { return f >= 0.85 ? R : (f >= 0.6 ? Y : G) }
function bar(f, w, col,  n) {
  n = int(f * w + 0.5); if (n > w) n = w; if (n < 0) n = 0
  return col rep(n, "█") Z D rep(w - n, "░") Z
}
function hum(k) {
  if (k >= 1048576) return sprintf("%.1fG", k / 1048576)
  if (k >= 1024) return sprintf("%.0fM", k / 1024)
  return sprintf("%.0fK", k)
}
