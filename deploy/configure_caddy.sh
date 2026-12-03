#!/usr/bin/env bash
set -euo pipefail

CADDYFILE="/etc/caddy/Caddyfile"
if [ ! -f "$CADDYFILE" ]; then
  echo "❌ 找不到 ${CADDYFILE}"
  exit 1
fi

BACKUP="${CADDYFILE}.bak.$(date +%Y%m%d%H%M%S)"
cp "$CADDYFILE" "$BACKUP"

python3 - "$CADDYFILE" <<'PY'
import re, sys
p = sys.argv[1]
txt = open(p, encoding="utf-8").read()
if "127.0.0.1:8790" in txt or "/swim-timer/*" in txt:
    print("Caddyfile 已包含 /swim-timer 路由，跳过修改。")
    sys.exit(0)

snippet = (
    "\n\tredir /swim-timer /swim-timer/ 308\n"
    "\thandle /swim-timer/* {\n"
    "\t\treverse_proxy 127.0.0.1:8790\n"
    "\t}\n"
)

m = re.search(r'(?m)^[^\n#]*ruyusports\.cn[^\n]*\{\s*$', txt)
if not m:
    print("❌ 未在 Caddyfile 中找到 ruyusports.cn 站点块")
    sys.exit(2)

pos = m.end()
new_txt = txt[:pos] + snippet + txt[pos:]
open(p, "w", encoding="utf-8").write(new_txt)
print("✅ 已将 /swim-timer/* 路由写入 ruyusports.cn 站点块。")
PY

if ! caddy validate --config "$CADDYFILE" >/dev/null 2>&1; then
  echo "❌ Caddyfile 校验未通过，正在自动回滚到 ${BACKUP}..."
  cp "$BACKUP" "$CADDYFILE"
  exit 1
fi

systemctl reload caddy
echo "✅ Caddy 已重载生效！"
sleep 1
curl -fsS https://ruyusports.cn/swim-timer/api/health && echo ""
echo "🎉 部署完成！管理密码："
grep SWIM_TIMER_ADMIN_PASS /etc/swim-timer-license.env || true
