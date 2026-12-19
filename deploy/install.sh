#!/usr/bin/env bash
# xnitter 一键安装：建系统用户 → 装到 INSTALL_DIR → 写 systemd unit → 启动 → 自检。
#
#   sudo bash deploy/install.sh
#   sudo INSTALL_DIR=/srv/xnitter bash deploy/install.sh
#
# 可用环境变量：INSTALL_DIR（默认 /opt/xnitter）、SERVICE_USER（默认 xnitter）、
#               ENV_FILE（默认 /etc/xnitter.env）、XNITTER_BASE_URL、XNITTER_PORT。
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/xnitter}"
SERVICE_USER="${SERVICE_USER:-xnitter}"
SERVICE_NAME="${SERVICE_NAME:-xnitter}"
ENV_FILE="${ENV_FILE:-/etc/xnitter.env}"
UNIT_FILE="${UNIT_FILE:-/etc/systemd/system/${SERVICE_NAME}.service}"
SKIP_SYSTEMD="${SKIP_SYSTEMD:-0}"
PORT="${XNITTER_PORT:-8090}"
BASE_URL="${XNITTER_BASE_URL:-http://127.0.0.1:${PORT}}"

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 root 运行：sudo bash deploy/install.sh" >&2
  exit 1
fi

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-$(command -v python3 || true)}"
if [ -z "$PYTHON" ]; then
  echo "找不到 python3，请先安装（apt install python3）" >&2
  exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "需要 Python 3.9+，当前：$("$PYTHON" -V)" >&2
  exit 1
fi
echo "==> python: $PYTHON ($("$PYTHON" -V 2>&1))"

echo "==> 用户 $SERVICE_USER"
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
fi

echo "==> 安装到 $INSTALL_DIR"
install -d -m 0755 "$INSTALL_DIR"
install -m 0644 "$SRC_DIR"/*.py "$INSTALL_DIR"/
for doc in README.md LICENSE; do
  [ -f "$SRC_DIR/$doc" ] && install -m 0644 "$SRC_DIR/$doc" "$INSTALL_DIR/$doc"
done
chown -R root:"$SERVICE_USER" "$INSTALL_DIR"
chmod 0755 "$INSTALL_DIR"

if [ ! -f "$ENV_FILE" ]; then
  echo "==> 写 $ENV_FILE"
  cat > "$ENV_FILE" <<EOF
# xnitter 配置。改完执行 systemctl restart xnitter
XNITTER_HOST=127.0.0.1
XNITTER_PORT=${PORT}
XNITTER_BASE_URL=${BASE_URL}
XNITTER_NAME=xnitter
XNITTER_CACHE_TTL=60
XNITTER_LOG_LEVEL=INFO
EOF
  chmod 0640 "$ENV_FILE"
else
  echo "==> $ENV_FILE 已存在，保持不动"
fi

echo "==> 写 $UNIT_FILE"
sed -e "s#@INSTALL_DIR@#${INSTALL_DIR}#g" \
    -e "s#@PYTHON@#${PYTHON}#g" \
    -e "s#@SERVICE_USER@#${SERVICE_USER}#g" \
    "$SRC_DIR/deploy/xnitter.service" > "$UNIT_FILE"
chmod 0644 "$UNIT_FILE"

if [ "$SKIP_SYSTEMD" = "1" ]; then
  echo "==> SKIP_SYSTEMD=1，跳过 systemctl（unit 已渲染到 $UNIT_FILE）"
  exit 0
fi

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1 || true
systemctl restart "$SERVICE_NAME"
sleep 1

echo "==> 健康检查"
if command -v curl >/dev/null 2>&1; then
  code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/" || true)"
  echo "    http://127.0.0.1:${PORT}/ -> HTTP ${code}"
fi
systemctl --no-pager --lines=5 status "$SERVICE_NAME" || true

cat <<EOF

完成。接下来：
  1. 把 ${ENV_FILE} 里的 XNITTER_BASE_URL 改成对外域名，再 systemctl restart ${SERVICE_NAME}
  2. 写 /etc/xnitter-auth.env（chmod 600）：XNITTER_COOKIE=auth_token=...; ct0=...
  3. nginx 把该域名反代到 127.0.0.1:${PORT}
  4. 自测（会真连 X）：sudo -u ${SERVICE_USER} ${PYTHON} ${INSTALL_DIR}/xn_test.py
EOF
