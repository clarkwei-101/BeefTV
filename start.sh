#!/bin/bash
# clarkweiTV Web Edition - Start Script
# Connects MiniMax H3 + Wan 2.1 on DGX Spark through clarkweiTV web interface

set -e
cd "$(dirname "$0")"
REPO_DIR="$(pwd)"

BACKEND_DATA="${CLARKWEITV_DATA:-./backend/data}"
BACKEND_PORT="${CLARKWEITV_BACKEND_PORT:-8080}"
WEB_PORT="${CLARKWEITV_WEB_PORT:-3000}"
PROXY_PORT="${CLARKWEITV_PROXY_PORT:-8198}"
PYTHON_BIN="${CLARKWEITV_PYTHON:-./.venv/bin/python3}"
SERVER_BIN="/tmp/clarkwei-server"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info()  { echo -e "${GREEN}[INFO]${NC}  $1"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC}  $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

# Check ports
check_port() {
    if lsof -i:$1 -sTCP:LISTEN 2>/dev/null | grep -q .; then
        return 0  # port in use
    fi
    return 1  # port free
}

# Stop all services
stop() {
    log_info "Stopping services..."
    pkill -f "clarkwei-server" 2>/dev/null || true
    pkill -f "clarkwei_proxy.py" 2>/dev/null || true
    pkill -f "vite.*clarkwei" 2>/dev/null || true
    log_info "All services stopped."
}

# Start backend
start_backend() {
    if check_port $BACKEND_PORT; then
        log_warn "Backend already running on port $BACKEND_PORT"
        return 0
    fi
    log_info "Building Go backend..."
    cd backend
    go build -o "$SERVER_BIN" ./cmd/server 2>/dev/null || true
    cd ..
    
    log_info "Starting Go backend on :$BACKEND_PORT..."
    # CORS 白名单必须包含 Vercel 前端域名：公网形态的请求从
    # https://beeftv-web.vercel.app 发出，Vercel 的 rewrite 把原始 Origin
    # 头原样带给后端。后端的白名单里没有这个域名时，所有带 Origin 的请求
    # 都会返回 403「不允许的跨域来源」—— 表现为页面能打开但所有 API 全挂。
    # 隧道地址本身不需要进白名单（服务端到服务端，不带 Origin）。
    CANVAS_BACKEND_DATA_DIR="$BACKEND_DATA" \
    CANVAS_DATABASE_DRIVER=sqlite \
    CANVAS_CORS_ORIGINS="http://localhost:$WEB_PORT,http://127.0.0.1:$WEB_PORT,${CLARKWEITV_EXTRA_CORS_ORIGINS:-https://beeftv-web.vercel.app,https://beeftv-web-clarkwei-101s-projects.vercel.app}" \
    CANVAS_REGISTRATION_ENABLED=true \
    CANVAS_ALLOW_PRIVATE_UPSTREAMS=false \
    CANVAS_ALLOWED_PRIVATE_UPSTREAM_HOSTS="127.0.0.1,localhost,192.168.1.193" \
    CANVAS_BACKEND_ADDR=":$BACKEND_PORT" \
    CLARKWEITV_PROXY_TOKEN="$CLARKWEITV_PROXY_TOKEN" \
    "$SERVER_BIN" &
    
    # Wait for backend to be ready
    for i in $(seq 1 10); do
        sleep 2
        if curl -sf http://localhost:$BACKEND_PORT/api/health/live > /dev/null 2>&1; then
            log_info "Backend ready at http://localhost:$BACKEND_PORT"
            return 0
        fi
        echo -n "."
    done
    log_error "Backend failed to start"
    return 1
}

# Start proxy
start_proxy() {
    if check_port $PROXY_PORT; then
        log_warn "Proxy already running on port $PROXY_PORT"
        return 0
    fi
log_info "Starting ComfyUI proxy on :$PROXY_PORT..."
# macOS IPv4-only by default — the `::` dual-stack listener can refuse IPv4
# connections (curl http://127.0.0.1:8198/health → Connection refused) when
# the asyncio task pool is saturated. Force IPv4 unless the caller overrides.
LISTEN_HOST="${CLARKWEITV_PROXY_LISTEN:-0.0.0.0}"
if [ -n "$CLARKWEITV_PROXY_TOKEN" ]; then
    CLARKWEITV_PROXY_TOKEN="$CLARKWEITV_PROXY_TOKEN" \
        CLARKWEITV_PROXY_LISTEN="$LISTEN_HOST" \
        "$PYTHON_BIN" clarkwei_proxy.py &
else
    CLARKWEITV_PROXY_LISTEN="$LISTEN_HOST" \
        "$PYTHON_BIN" clarkwei_proxy.py &
fi
    
    # Wait for proxy
    for i in $(seq 1 5); do
        sleep 2
        if curl -sf http://localhost:$PROXY_PORT/health > /dev/null 2>&1; then
            log_info "Proxy ready at http://localhost:$PROXY_PORT"
            return 0
        fi
        echo -n "."
    done
    log_error "Proxy failed to start"
    return 1
}

# Start web
start_web() {
    if check_port $WEB_PORT; then
        log_warn "Web already running on port $WEB_PORT"
        return 0
    fi
    log_info "Starting React web on :$WEB_PORT..."
    cd web
    bun run dev &
    cd ..
    
    for i in $(seq 1 10); do
        sleep 3
        if curl -sf http://localhost:$WEB_PORT > /dev/null 2>&1; then
            log_info "Web UI ready at http://localhost:$WEB_PORT"
            return 0
        fi
        echo -n "."
    done
    log_error "Web failed to start"
    return 1
}

# Configure channels
#
# 通道矩阵由数据目录里的 local-model-config.json 快照决定，不是数据库，也不是
# 这里内联的一份 JSON。原因是本地模式下 model_channels / channel_models 两张表
# 是空的，模型清单的唯一真源是数据目录的快照文件，后端每次请求重新读它。
#
# 这里曾经内联一份 5 个模型的 JSON 直接 PUT /api/workspace/model-config。那是
# 一次盲写：一旦执行，代理侧 `/v1/models` 的 36 个模型清单会被打回 5 个，
# 用户挑不到 FLUX.2 Dev / H3 ref2v / AISHELL 音色等条目。现在改成调用
# scripts/heal-model-links.sh —— 它只在快照确实不完整时（缺 logicalModelId、
# 默认选择为空、能力列表为空）才按代理清单重建，并且先落一份带时间戳的备份。
#
# 诊断信息全部写 stderr，任何失败都不阻断启动流程。
configure_channels() {
    log_info "检查本地模型通道配置..."
    local heal="$REPO_DIR/scripts/heal-model-links.sh"
    if [ ! -x "$heal" ]; then
        log_warn "找不到 scripts/heal-model-links.sh — 跳过通道完整性检查"
        return 0
    fi
    CLARKWEITV_BACKEND_URL="http://127.0.0.1:$BACKEND_PORT" \
    CLARKWEITV_PROXY_URL="http://127.0.0.1:$PROXY_PORT" \
    CLARKWEITV_PROXY_TOKEN="$CLARKWEITV_PROXY_TOKEN" \
    CANVAS_ACCESS_TOKEN="${CANVAS_ACCESS_TOKEN:-}" \
    CLARKWEITV_MODEL_CONFIG="${CLARKWEITV_MODEL_CONFIG:-$BACKEND_DATA/local-model-config.json}" \
        "$heal" 2>&1 | sed 's/^/  /' >&2 || log_warn "通道配置检查未完成（已保留现有配置）"
    return 0
}

# Main
case "${1:-start}" in
    start)
        stop
        mkdir -p "$BACKEND_DATA"
        start_backend
        start_proxy
        configure_channels
        start_web
        echo ""
        log_info "=================================="
        log_info "clarkweiTV Web Edition is ready!"
        log_info "Web UI:  http://localhost:$WEB_PORT"
        log_info "Backend: http://localhost:$BACKEND_PORT"
        log_info "Proxy:   http://localhost:$PROXY_PORT"
        log_info "=================================="
        ;;
    stop)   stop ;;
    restart) stop; sleep 1; $0 start ;;
    status)
        echo "Ports:"
        lsof -i:$BACKEND_PORT 2>/dev/null | grep LISTEN && log_info "Backend OK" || log_warn "Backend DOWN"
        lsof -i:$PROXY_PORT 2>/dev/null | grep LISTEN && log_info "Proxy OK" || log_warn "Proxy DOWN"
        lsof -i:$WEB_PORT 2>/dev/null | grep LISTEN && log_info "Web OK" || log_warn "Web DOWN"
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status}"
        exit 1 ;;
esac
