#!/bin/bash
# JMComic Downloader — Linux 便携启动脚本
# 拷贝到任意 Linux 机器：双击或终端运行，自动建 venv、装依赖、启动服务

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR/web"

# ── Python 检查 ──
if ! command -v python3 &>/dev/null; then
    echo "[错误] 未找到 python3，请先安装 Python 3.9+"
    echo "  Ubuntu/Debian: sudo apt install python3 python3-venv python3-pip"
    read -p "按回车退出..." ; exit 1
fi
echo "Python: $(python3 --version)"

# ── 虚拟环境（不存在或损坏则重建）──
VENV="$SCRIPT_DIR/web/venv"
if [ ! -f "$VENV/bin/python" ] || ! "$VENV/bin/python" -c "import sys" 2>/dev/null; then
    echo "[初始化] 创建虚拟环境..."
    python3 -m venv "$VENV"
fi

PY="$VENV/bin/python"
PIP="$VENV/bin/pip"

# ── 权限自检：当前用户是否能写 venv / web/ ──
if [ ! -w "$VENV" ] || [ ! -w "$SCRIPT_DIR/web" ]; then
    echo "[警告] 当前用户对 venv 或 web 目录无写权限"
    echo "        这会导致依赖更新或 settings.json 保存失败。"
    echo "        建议执行：  sudo chown -R \$(whoami) \"$SCRIPT_DIR\""
fi

# ── 依赖（一键自检，缺失时批量安装）──
export PYTHONPATH="$SCRIPT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
if ! "$PY" -c "import jmcomic, flask, curl_cffi, waitress, requests, zhconv, PIL, Crypto, yaml" 2>/dev/null; then
    echo "[初始化] 安装依赖（首次可能需一两分钟）..."
    "$PIP" install -q \
        flask \
        waitress \
        curl-cffi \
        zhconv \
        Pillow \
        pycryptodome \
        PyYAML \
        requests
    echo "[初始化] 依赖安装完毕"
fi

# ── LAN IP 探测 ──
get_lan_ips() {
    if command -v hostname &>/dev/null && hostname -I &>/dev/null; then
        hostname -I 2>/dev/null | awk '{for(i=1;i<=NF;i++) print $i}' | grep -v '^127\.'
        return
    fi
    if command -v ip &>/dev/null; then
        ip -4 -o addr show scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1
        return
    fi
    if command -v ifconfig &>/dev/null; then
        ifconfig 2>/dev/null | awk '/inet / && !/127.0.0.1/ {print $2}'
    fi
}

LAN_IPS="$(get_lan_ips | head -3 | tr '\n' ' ')"

# 从 config 取端口（默认 5000）
PORT=5000
if [ -f "$SCRIPT_DIR/web/config.py" ]; then
    PORT=$("$PY" -c "import sys; sys.path.insert(0,'$SCRIPT_DIR/web'); from config import SERVER_PORT; print(SERVER_PORT)" 2>/dev/null || echo 5000)
fi

echo
echo "========================================"
echo "  JMComic Downloader Web UI"
echo "  本机访问: http://127.0.0.1:$PORT"
if [ -n "$LAN_IPS" ]; then
    for ip in $LAN_IPS; do
        echo "  局域网:   http://$ip:$PORT"
    done
fi
echo "  按 Ctrl+C 停止"
echo "========================================"
echo

# 尝试打开浏览器
(
  sleep 1.5
  if   command -v xdg-open &>/dev/null; then xdg-open "http://127.0.0.1:$PORT"
  elif command -v open     &>/dev/null; then open     "http://127.0.0.1:$PORT"
  fi
) &

exec "$PY" app.py