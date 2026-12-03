#!/usr/bin/env bash
set -euo pipefail

# 泳鲨计时台 PRO · 阿里云 Ubuntu 一键部署/更新脚本
# 用法：在服务器 Workbench 终端执行 sudo bash /opt/swim-timer/deploy/install.sh

APP_DIR="/opt/swim-timer"
DATA_DIR="/var/lib/swim-timer"
ENV_FILE="/etc/swim-timer-license.env"
SERVICE_FILE="/etc/systemd/system/swim-timer-license.service"

mkdir -p "$APP_DIR" "$DATA_DIR"

if [ ! -f "$ENV_FILE" ]; then
  RAND_PASS=$(python3 -c 'import secrets; print("YS" + secrets.token_hex(4).upper())')
  RAND_SECRET=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
  cat > "$ENV_FILE" <<EOF
SWIM_TIMER_HOST=127.0.0.1
SWIM_TIMER_PORT=8790
SWIM_TIMER_DB=${DATA_DIR}/licenses.db
SWIM_TIMER_PUBLIC_URL=https://ruyusports.cn/swim-timer/
SWIM_TIMER_ADMIN_PASS=${RAND_PASS}
SWIM_TIMER_SECRET=${RAND_SECRET}
EOF
  chmod 600 "$ENV_FILE"
  echo "=================================================="
  echo "已生成首次管理密码（保存在 ${ENV_FILE}）："
  echo "管理后台地址：https://ruyusports.cn/swim-timer/admin"
  echo "初始管理密码：${RAND_PASS}"
  echo "=================================================="
else
  echo "保留已有环境配置：${ENV_FILE}"
fi

cp "${APP_DIR}/deploy/swim-timer-license.service" "$SERVICE_FILE"
systemctl daemon-reload
systemctl enable swim-timer-license.service
systemctl restart swim-timer-license.service
sleep 1
systemctl is-active --quiet swim-timer-license.service && echo "✅ swim-timer-license 服务已启动（127.0.0.1:8790）"

echo ""
echo "如果 Caddyfile 尚未挂载 /swim-timer，请在 ruyusports.cn 块内（反代到 8000 之前）加入："
echo "    redir /swim-timer /swim-timer/ 308"
echo "    handle /swim-timer/* {"
echo "        reverse_proxy 127.0.0.1:8790"
echo "    }"
echo "然后执行：sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy"
