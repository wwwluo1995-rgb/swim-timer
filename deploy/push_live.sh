#!/usr/bin/env bash
set -euo pipefail

# 泳鲨计时台 PRO · 本机 2 秒直连阿里云免弹窗部署脚本
DIR="$(cd "$(dirname "$0")/.." && pwd)"
TMP_TAR="/tmp/swim-timer-pro-deploy.tar.gz"

COPYFILE_DISABLE=1 tar -czf "$TMP_TAR" -C "$DIR" index.html v3.html voice-pack.js server.py admin.html deploy
scp -o BatchMode=yes "$TMP_TAR" ruyusports:/home/admin/swim-timer-pro.tar.gz
rm -f "$TMP_TAR"

ssh -o BatchMode=yes ruyusports "sudo tar -xzf /home/admin/swim-timer-pro.tar.gz -C /opt/swim-timer && sudo systemctl restart swim-timer-license && sleep 1 && curl -fsS https://ruyusports.cn/swim-timer/api/health"
echo ""
echo "✅ 已直连阿里云完成更新上线！"
