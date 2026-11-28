#!/usr/bin/env bash
# clarkweiTV Web 前端发布到 Vercel。
#
# 两种发布路径：
#   ./scripts/deploy-to-vercel.sh            构建 + 校验 + vercel deploy --prod
#   ./scripts/deploy-to-vercel.sh --git      构建 + 校验 + 推送到 GitHub（由 Vercel 的
#                                           Git 集成自动构建部署）
#
# 关键约束：
#   1. 后端不在 Vercel 上。公网形态是 Vercel(前端) → 隧道 → 本机后端，
#      隧道地址由环境变量 CLARKWEITV_BACKEND_ORIGIN 提供，vercel.json 的 /api
#      rewrite 在请求时展开它。所以换隧道地址只需要改 Vercel 的环境变量，
#      不需要重新构建前端。
#   2. 构建产物不能被污染。web/dist 是一次性产物，构建前清空，避免上一个
#      构建残留的 chunk 被一起上传（AGENTS.md §16 的旧 chunk 404 教训）。
#   3. 发布前必须本地构建通过。`tsc --noEmit && vite build` 已经在
#      web/package.json 的 build 脚本里，失败即中止，不允许把坏包推上去。
set -euo pipefail

cd "$(dirname "$0")/.."
REPO_DIR="$(pwd)"

WEB_DIR="$REPO_DIR/web"
BACKEND_ORIGIN="${CLARKWEITV_BACKEND_ORIGIN:-https://bogged-scoff-compare.ngrok-free.dev}"
VERCEL_PROJECT="${CLARKWEITV_VERCEL_PROJECT:-clarkwei-web}"
DEPLOY_MODE="prod"

log() { echo "[deploy-vercel] $*"; }
fail() {
    echo "[deploy-vercel] 错误：$*" >&2
    exit 1
}

usage() {
    cat <<'EOF'
用法：scripts/deploy-to-vercel.sh [--git] [--preview] [--help]

  --git       推送当前分支到 GitHub，由 Vercel 的 Git 集成自动构建部署。
              适合日常发版：Vercel 侧配置好仓库连接后一次 push 就完事。
  --preview   发到 Vercel 的预览环境（不占用生产域名）。
  --prod      发到生产环境（默认）。
EOF
}

USE_GIT=0
while [ $# -gt 0 ]; do
    case "$1" in
        --git)
            USE_GIT=1
            shift
            ;;
        --preview)
            DEPLOY_MODE="preview"
            shift
            ;;
        --prod)
            DEPLOY_MODE="prod"
            shift
            ;;
        --help | -h)
            usage
            exit 0
            ;;
        *) fail "未知参数：$1（用 --help 看用法）" ;;
    esac
done

command -v bun >/dev/null 2>&1 || fail "找不到 bun，先安装 Bun（https://bun.sh）"
[ -d "$WEB_DIR" ] || fail "仓库里没有 web/ 目录"

log "后端地址（Vercel 环境变量 CLARKWEITV_BACKEND_ORIGIN）：$BACKEND_ORIGIN"

# ---------------------------------------------------------------------------
# 1. 本地构建验证
# ---------------------------------------------------------------------------
log "清理上一次的构建产物…"
rm -rf "$WEB_DIR/dist"

log "安装依赖…"
(cd "$WEB_DIR" && bun install --frozen-lockfile)

log "构建（tsc --noEmit + vite build）…"
(cd "$WEB_DIR" && bun run build)

[ -f "$WEB_DIR/dist/index.html" ] || fail "构建产物缺失：web/dist/index.html"
[ -f "$WEB_DIR/dist/build-stamp.json" ] || fail "构建产物缺失：web/dist/build-stamp.json"
log "构建通过，build stamp = $(cat "$WEB_DIR/dist/build-stamp.json")"

# ---------------------------------------------------------------------------
# 2. 发布
# ---------------------------------------------------------------------------
if [ "$USE_GIT" = "1" ]; then
    BRANCH="$(git rev-parse --abbrev-ref HEAD)"
    git diff --quiet || fail "工作区有未提交的改动，先提交再推送"
    log "推送 $BRANCH 到 GitHub（Vercel 会自动构建部署）…"
    git push origin "$BRANCH"
    log "已推送。Vercel 的 Git 集成会接管构建；确认 CLARKWEITV_BACKEND_ORIGIN 环境变量已配好。"
    exit 0
fi

command -v vercel >/dev/null 2>&1 || fail "找不到 vercel CLI（npm i -g vercel）"

# Vercel CLI 54 移除了 `vercel env add --project` 与 `vercel deploy --project`。
# 这些命令只能在已链接的项目目录里执行，所以先 cd 到仓库根（有
# .vercel/project.json），再按默认的项目执行。
[ -d "$REPO_DIR/.vercel" ] || fail "仓库根没有 .vercel/project.json，先用 vercel link 关联项目"
cd "$REPO_DIR"

# 把后端地址写进项目环境变量，这样 vercel.json 的 /api rewrite 在请求时
# 展开到当前隧道。隧道地址轮换时只需重新跑一次这个脚本。
log "同步 Vercel 环境变量 CLARKWEITV_BACKEND_ORIGIN=$BACKEND_ORIGIN…"
vercel env add CLARKWEITV_BACKEND_ORIGIN production --value "$BACKEND_ORIGIN" --force --yes >/dev/null || \
    fail "写入 Vercel 环境变量失败（需要 vercel login 且有项目权限）"

# VITE_API_BASE_URL 只在构建期注入前端产物。留空表示前端走同源 "/api"，
# 由 vercel.json 的 rewrite 转到 CLARKWEITV_BACKEND_ORIGIN —— 换隧道地址时
# 只需改 CLARKWEITV_BACKEND_ORIGIN，不必重新构建。
if [ -n "${VITE_API_BASE_URL:-}" ]; then
    log "同步 Vercel 环境变量 VITE_API_BASE_URL=$VITE_API_BASE_URL…"
    vercel env add VITE_API_BASE_URL production --value "$VITE_API_BASE_URL" --force --yes >/dev/null || \
        fail "写入 Vercel 环境变量 VITE_API_BASE_URL 失败"
fi

if [ "$DEPLOY_MODE" = "preview" ]; then
    log "发布到预览环境…"
    vercel deploy 2>/dev/null || vercel deploy
else
    log "发布到生产环境…"
    vercel deploy --prod
fi

log "完成。生产地址：https://$VERCEL_PROJECT.vercel.app"
log "核对前端包是否真的换新："
log "  curl -s https://$VERCEL_PROJECT.vercel.app/build-stamp.json"
