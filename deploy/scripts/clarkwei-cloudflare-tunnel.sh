#!/bin/bash
# clarkweiTV Cloudflare quick tunnel 守护脚本（方案 A：Cloudflare Tunnel）。
#
# 为什么需要它：
#   公网形态是 Vercel(前端) → 隧道 → 本机后端。Cloudflare quick tunnel 每次
#   重启都会换一个随机域名（*.trycloudflare.com），而 Vercel 的 /api rewrite
#   指向的是一个写死的地址 —— 隧道一换域名，整站 API 立刻 502/404。
#   所以这个脚本必须常驻：拉起隧道 → 解析出当前域名 → 写进 /tmp 文件 →
#   同步到 Vercel 环境变量 CLARKWEITV_BACKEND_ORIGIN。
#
# 关键约束：
#   1. 隧道只暴露 /api 这一个上游。后端端口是本机的，只有 Vercel 的 rewrite
#      能访问到它 —— 隧道地址本身是公开的，任何人拿到域名都能直连后端 API。
#      这是"单实例 + 无账号系统"部署的固有边界，生产上依赖 CANVAS_ACCESS_TOKEN
#      做写路径鉴权。
#   2. CORS：Vercel rewrite 会把浏览器的 Origin 头原样带给后端，所以后端必须
#      把 Vercel 的域名写进 CANVAS_CORS_ORIGINS，否则后端返回 403
#      「不允许的跨域来源」。隧道地址本身不需要进白名单（它是服务端到服务端），
#      但后端重启时要一起带上。
#   3. cloudflared 的 quick tunnel 不能在带命名隧道凭证的 HOME 下启动：
#      ~/.cloudflared/ 里存在 config.yml 时 cloudflared 会加载命名隧道的 ingress
#      路由，所有 Host 都 404。所以这里用独立的干净 HOME。
#
# 用法：
#   clarkwei-cloudflare-tunnel.sh start   # 前台运行守护循环
#   clarkwei-cloudflare-tunnel.sh once    # 只拉一次隧道，打印域名后退出
#   clarkwei-cloudflare-tunnel.sh status  # 打印当前隧道地址与健康状态

set -uo pipefail

BACKEND_PORT="${CLARKWEITV_BACKEND_PORT:-8080}"
TUNNEL_TARGET="http://127.0.0.1:${BACKEND_PORT}"
RUNTIME_DIR="${CLARKWEITV_RUNTIME_DIR:-/tmp/clarkwei-cloudflare}"
URL_FILE="${CLARKWEITV_CLOUD_URL_FILE:-/tmp/clarkweitv_cloudflare_url}"
LOG_FILE="${CLARKWEITV_CLOUD_LOG:-/tmp/clarkwei-cloudflare.log}"
TUNNEL_LOG="${CLARKWEITV_CLOUD_TUNNEL_LOG:-/tmp/clarkwei-cloudflare-tunnel.log}"
# 干净 HOME：避免加载 ~/.cloudflared 的命名隧道凭证导致 Host 全 404。
CLEAN_HOME="$RUNTIME_DIR/home"
CLOUDFLARED_BIN="${CLOUDFLARED_BIN:-/opt/homebrew/bin/cloudflared}"
# 仓库根（有 .vercel/project.json），用于同步 Vercel 环境变量。
REPO_DIR="${CLARKWEITV_REPO_DIR:-/Users/yahweh/Desktop/ai应用社/beeftv-web}"
# 连续探测失败多少次才判定隧道真的坏了（单次失败可能只是网络抖动）。
FAIL_THRESHOLD="${CLARKWEITV_CLOUD_FAIL_THRESHOLD:-3}"

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

log() { echo "[$(date '+%H:%M:%S')] $*" >> "$LOG_FILE"; }

mkdir -p "$RUNTIME_DIR" "$CLEAN_HOME"

# 解析当前隧道域名。cloudflared 把 quick tunnel 的地址写在日志里。
parse_tunnel_url() {
    local candidate
    candidate=$(grep -ohE "https://[a-z0-9-]+\.trycloudflare\.com" "$TUNNEL_LOG" 2>/dev/null | tail -1)
    if [ -z "$candidate" ]; then
        candidate=$(grep -ohE "https://[a-z0-9-]+\.trycloudflare\.com" "$RUNTIME_DIR/tunnel.out" 2>/dev/null | tail -1)
    fi
    printf '%s' "$candidate"
}

tunnel_process_alive() {
    pgrep -f "cloudflared tunnel --url $TUNNEL_TARGET" >/dev/null 2>&1
}

# 探针打只读路由：/api/health/live 在账号系统退役后属于 isReadOnlyPublicPath
# 放行的前缀，永远返回 200，不触碰任何业务状态。
tunnel_reachable() {
    local url code
    url=$(cat "$URL_FILE" 2>/dev/null)
    [ -n "$url" ] || return 1
    code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 12 "${url}/api/health/live" 2>/dev/null)
    [ "$code" = "200" ]
}

stop_tunnel() {
    pkill -f "cloudflared tunnel --url $TUNNEL_TARGET" 2>/dev/null || true
    sleep 2
}

start_tunnel() {
    if [ ! -x "$CLOUDFLARED_BIN" ]; then
        log "找不到 cloudflared 可执行文件：$CLOUDFLARED_BIN"
        return 1
    fi
    rm -f "$TUNNEL_LOG"
    (
        cd "$RUNTIME_DIR" || exit 1
        HOME="$CLEAN_HOME" nohup "$CLOUDFLARED_BIN" tunnel --url "$TUNNEL_TARGET" \
            --no-autoupdate --logfile "$TUNNEL_LOG" > "$RUNTIME_DIR/tunnel.out" 2>&1 &
    )
    # 等隧道真正可用，而不是只等固定秒数。
    for _ in $(seq 1 20); do
        sleep 2
        local url
        url=$(parse_tunnel_url)
        if [ -n "$url" ]; then
            printf '%s' "$url" > "$URL_FILE"
            if tunnel_reachable; then
                log "隧道就绪 → $url"
                return 0
            fi
        fi
    done
    log "隧道未就绪，日志尾部："
    tail -3 "$TUNNEL_LOG" 2>/dev/null
    return 1
}

# 把当前隧道地址同步给 Vercel。vercel.json 的 /api rewrite 在请求时展开
# CLARKWEITV_BACKEND_ORIGIN，所以换隧道地址只需要改环境变量，不必重新构建前端。
#
# 注意：Vercel CLI 54 已经移除了 `vercel env add --project` 这个选项，
# 只能在已链接的项目目录里执行（仓库根有 .vercel/project.json）。所以这里
# 先 cd 到仓库根再调用 vercel，而不是传 --project。
sync_vercel_env() {
    local url
    url=$(cat "$URL_FILE" 2>/dev/null)
    [ -n "$url" ] || return 1
    command -v vercel >/dev/null 2>&1 || {
        log "找不到 vercel CLI，跳过环境变量同步"
        return 1
    }
    [ -d "$REPO_DIR/.vercel" ] || {
        log "仓库根没有 .vercel/project.json，跳过环境变量同步"
        return 1
    }
    local current
    current=$(cd "$REPO_DIR" && vercel env ls 2>/dev/null | grep -F "$url" || true)
    if [ -n "$current" ]; then
        return 0
    fi
    (cd "$REPO_DIR" && vercel env add CLARKWEITV_BACKEND_ORIGIN production --value "$url" --force --yes --no-sensitive >/dev/null 2>&1) && \
        log "Vercel 环境变量 CLARKWEITV_BACKEND_ORIGIN 已更新为 $url" || \
        log "Vercel 环境变量同步失败（需要 vercel login 且有项目权限）"
}

ensure_tunnel() {
    local url
    url=$(cat "$URL_FILE" 2>/dev/null)
    if tunnel_process_alive && tunnel_reachable && [ -n "$url" ]; then
        return 0
    fi

    if ! tunnel_process_alive; then
        log "隧道 DOWN → 重启中…"
        stop_tunnel
        start_tunnel
    else
        log "隧道探针失败 → 重启中…"
        stop_tunnel
        start_tunnel
    fi

    sync_vercel_env
}

case "${1:-start}" in
    once)
        stop_tunnel
        start_tunnel && { cat "$URL_FILE"; echo; }
        ;;
    status)
        url=$(cat "$URL_FILE" 2>/dev/null)
        echo "tunnel_url=${url:-<none>}"
        if tunnel_process_alive; then echo "process=alive"; else echo "process=dead"; fi
        if tunnel_reachable; then echo "health=ok"; else echo "health=fail"; fi
        ;;
    start|*)
        # 连续失败计数，持久化到文件，避免 watchdog 重启后丢失历史。
        fail_file="$RUNTIME_DIR/fail-count"
        while true; do
            url=$(cat "$URL_FILE" 2>/dev/null)
            if tunnel_process_alive && tunnel_reachable && [ -n "$url" ]; then
                echo "0" > "$fail_file" 2>/dev/null || true
            else
                fails=$(cat "$fail_file" 2>/dev/null || echo 0)
                case "$fails" in ''|*[!0-9]*) fails=0 ;; esac
                fails=$((fails + 1))
                echo "$fails" > "$fail_file" 2>/dev/null || true
                if [ "$fails" -ge "$FAIL_THRESHOLD" ]; then
                    echo "0" > "$fail_file" 2>/dev/null || true
                    ensure_tunnel
                else
                    log "隧道探针失败（连续第 $fails 次，阈值 $FAIL_THRESHOLD）→ 暂不重启"
                fi
            fi
            sleep 20
        done
        ;;
esac
