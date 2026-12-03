#!/usr/bin/env bash
set -euo pipefail

# 泳鲨计时台 PRO · 阿里云 Ubuntu 全自动一键部署脚本（含 Caddy 安全备份与自动回滚）
# 用法：curl -fsSL https://raw.githubusercontent.com/wwwluo1995-rgb/swim-timer/main/deploy/deploy_all.sh | sudo bash

APP_DIR="/opt/swim-timer"
REPO_URL="https://github.com/wwwluo1995-rgb/swim-timer.git"
CADDYFILE="/etc/caddy/Caddyfile"

echo "==> 1/4 同步最新代码到 ${APP_DIR}"
if [ -d "${APP_DIR}/.git" ]; then
  git -C "$APP_DIR" fetch --all --prune
  git -C "$APP_DIR" reset --hard origin/main
else
  rm -rf "$APP_DIR"
  git clone "$REPO_URL" "$APP_DIR"
fi

echo "==> 2/4 安装并启动授权与云同步服务（127.0.0.1:8790）"
bash "${APP_DIR}/deploy/install.sh"

echo "==> 3/4 配置 Caddy 路由 /swim-timer/*（先备份，校验失败自动回滚）"
if [ ! -f "$CADDYFILE" ]; then
  echo "❌ 找不到 ${CADDYFILE}，请手动检查 Caddy 配置位置。"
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

# Find ruyusports.cn site block opening brace
m = re.search(r'(?m)^[^\n#]*ruyusports\.cn[^\n]*\{\s*$', txt)
if not m:
    print("❌ 未在 Caddyfile 中找到 ruyusports.cn 站点块，请手动添加路由。")
    sys.exit(2)

pos = m.end()
new_txt = txt[:pos] + snippet + txt[pos:]
open(p, "w", encoding="utf-8").write(new_txt)
print("✅ 已将 /swim-timer/* 路由写入 ruyusports.cn 站点块。")
PY

if ! caddy validate --config "$CADDYFILE" >/dev/null 2>&1; then
  echo "❌ Caddyfile 校验未通过，正在自动回滚到 ${BACKUP}..."
  cp "$BACKUP" "$CADDYFILE"
  caddy validate --config "$CADDYFILE" || true
  exit 1
fi

systemctl reload caddy
echo "✅ Caddy 已重载生效！"

echo "==> 4/4 验证线上接口"
sleep 1
curl -fsS https://ruyusports.cn/swim-timer/api/health && echo ""
echo ""
echo "=================================================="
echo "🎉 泳鲨计时台 PRO 已成功上线！"
echo "买家用户端：https://ruyusports.cn/swim-timer/"
echo "你的管理端：https://ruyusports.cn/swim-timer/admin"
echo "查看管理密码：sudo grep SWIM_TIMER_ADMIN_PASS /etc/swim-timer-license.env"
echo "=================================================="
