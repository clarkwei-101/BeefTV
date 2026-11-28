#!/bin/zsh
# clarkweiTV ngrok 隧道守护脚本：Vercel 通过 bogged-scoff-compare.ngrok-free.dev
# 访问本机后端。Vercel 的 rewrite 是硬编码的固定域名，隧道一挂整站 API 立刻
# 502（Vercel 报 ROUTER_EXTERNAL_TARGET_CONNECTION_ERROR），所以这里必须常驻拉起。
#
# 2026-11-05 修复：脚本原来用裸命令 `ngrok`，而 launchd 给的 PATH 只有系统目录
# （不含 /opt/homebrew/bin），于是 nohup 报 "ngrok: No such file or directory"，
# 隧道永远拉不起来 —— 表现为整站 API 404，日志里却是 "ngrok 仍未就绪"。
# 现在改成绝对路径 + 显式 PATH，并且真正校验隧道是否可访问（而不是只看进程）。
#
# 2026-11-12 修复（上传中断的真实根因）：
#   1. 探针打的是已经删除的 /api/auth/status。账号系统退役后该路由 404，
#      于是 tunnel_reachable() 永远返回假，watchdog 每 ~70s 重拉一次隧道。
#      隧道被掐断的那一刻正好有 multipart 上行在进行，客户端只收到半个报文，
#      后端归一化成 reason=upload_truncated，用户看到「上传连接被中断」。
#      现在改打 /api/health/live（2026-11-07 起放行的只读探针）。
#   2. 重拉用 pkill + 立即重连，会把正在上行的连接一起打断。改成先让隧道
#      自然恢复（只重启 ngrok 进程，不动后端），并给重连留足稳定窗口。
#   3. 只在连续多次探测失败后才重拉，避免网络抖动引发重拉风暴。

set -uo pipefail

NGROK_DOMAIN="bogged-scoff-compare.ngrok-free.dev"
NGROK_TARGET="18080"
LOG="/tmp/clarkwei-ngrok-watchdog.log"

# launchd 的 PATH 不含 Homebrew，必须自己补，并且用绝对路径兜底。
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
NGROK_BIN="${NGROK_BIN:-/opt/homebrew/bin/ngrok}"

# 连续探测失败多少次才判定隧道真的坏了。
# 单次失败可能是网络抖动；连续失败才重拉。
FAIL_THRESHOLD="${CLARKWEITV_NGROK_FAIL_THRESHOLD:-3}"

log() { echo "[$(date '+%H:%M:%S')] $*" >> "$LOG"; }

tunnel_alive() {
  pgrep -f "ngrok http $NGROK_TARGET" >/dev/null 2>&1
}

# 进程在 != 隧道可用。ngrok 进程可能活着但会话已断开（网络变更、账号掉线），
# 所以必须真的打一次公网地址确认通不通。
#
# 探针必须用只读且长期存在的路由：
#   - /api/auth/status 已在账号系统退役时删除，打它会永远拿到 404，
#     于是 watchdog 误判隧道已死并无限重拉（2026-11-12 上传中断的真实根因）。
#   - /api/health/live 属于 isReadOnlyPublicPath 放行的只读探针前缀，
#     永远返回 200，且不触碰任何业务状态。
tunnel_reachable() {
  local code
  code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 12 \
    -H "ngrok-skip-browser-warning: 1" \
    "https://$NGROK_DOMAIN/api/health/live" 2>/dev/null)
  [ "$code" = "200" ]
}

# 连续失败计数。用文件持久化，这样 watchdog 被 launchd 重启后不会丢失历史。
FAIL_FILE="/tmp/clarkwei-ngrok-fail-count"

reset_fail_count() { echo "0" > "$FAIL_FILE" 2>/dev/null || true; }

current_fail_count() {
  local n
  n=$(cat "$FAIL_FILE" 2>/dev/null)
  case "$n" in ''|*[!0-9]*) echo 0 ;; *) echo "$n" ;; esac
}

bump_fail_count() {
  echo $(( $(current_fail_count) + 1 )) > "$FAIL_FILE" 2>/dev/null || true
}

ensure_tunnel() {
  if tunnel_alive && tunnel_reachable; then
    reset_fail_count
    return 0
  fi

  bump_fail_count
  local fails
  fails=$(current_fail_count)

  if [ "$fails" -lt "$FAIL_THRESHOLD" ]; then
    # 单次失败先不动手：重拉会掐断正在上行的连接，正是「上传连接被中断」的来源。
    log "ngrok 探测失败（连续第 $fails 次，阈值 $FAIL_THRESHOLD）→ 暂不重拉"
    return 1
  fi

  if tunnel_alive; then
    log "ngrok 连续 $fails 次探测失败 → 重拉…"
  else
    log "ngrok DOWN → 重拉…"
  fi
  reset_fail_count

  pkill -f "ngrok http $NGROK_TARGET" 2>/dev/null || true
  # 等旧连接彻底收尾再起新的：立刻重连会让上一次未完成的请求留下悬挂 socket。
  sleep 3

  if [ ! -x "$NGROK_BIN" ]; then
    log "找不到 ngrok 可执行文件：$NGROK_BIN"
    return 1
  fi

  cd /tmp || exit 1
  ( nohup "$NGROK_BIN" http "$NGROK_TARGET" --domain "$NGROK_DOMAIN" \
      --log=stdout --log-format=json > /tmp/clarkwei-ngrok.log 2>&1 & )

  # 等隧道真正可用，而不是只等固定秒数。
  for _ in $(seq 1 15); do
    sleep 2
    if tunnel_alive && tunnel_reachable; then
      log "ngrok 已恢复 → https://$NGROK_DOMAIN"
      return 0
    fi
  done

  log "ngrok 仍未就绪，日志尾部："
  tail -3 /tmp/clarkwei-ngrok.log 2>/dev/null
  return 1
}

while true; do
  ensure_tunnel
  sleep 20
done
