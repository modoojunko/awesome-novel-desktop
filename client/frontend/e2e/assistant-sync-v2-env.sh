#!/usr/bin/env bash
# c-agent-client-sync v2 浏览器 e2e 隔离栈（仅测试用，不碰共享栈/真实数据）。
#
#   e2e/assistant-sync-v2-env.sh up       # 建隔离 client-backend + 起带 v2 flag 的 vite dev
#   ... status                           # 查看端口/容器/进程
#   ... down                             # 停容器与 vite（保留数据目录）
#
# 依赖已存在的 e2e-iso S端（19001）与本地 docker。数据目录固定为
# <root>/.docker-data-verify-client-sync（gitignored，名字带 verify 防误用）。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
FRONTEND="$ROOT/client/frontend"
CONTAINER="${VCS_E2E_CLIENT_CONTAINER:-vcs-e2e-client-backend}"
IMAGE="${VCS_E2E_CLIENT_IMAGE:-vcs-e2e-client-backend:local}"
BACKEND_PORT="${VCS_E2E_BACKEND_PORT:-18081}"
VITE_PORT="${VCS_E2E_VITE_PORT:-15174}"
S_API="${VCS_E2E_S_API:-http://127.0.0.1:19001/api/web}"
DATA_ROOT="${VCS_E2E_DATA_ROOT:-$ROOT/.docker-data-verify-client-sync}"
CLIENT_DATA_DIR="$DATA_ROOT/client"
RUNTIME="$ROOT/.dev-runtime"
VITE_LOG="$RUNTIME/vsc-e2e-vite.log"
VITE_PIDFILE="$RUNTIME/vsc-e2e-vite.pid"

wait_for() { # wait_for <seconds> <label> <command...>
  local n="$1" label="$2"; shift 2
  for _ in $(seq 1 "$n"); do
    if "$@" >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  echo "超时等待 $label" >&2; return 1
}

build_image() {
  if docker image inspect "$IMAGE" >/dev/null 2>&1; then return 0; fi
  echo "构建隔离 client-backend 镜像 $IMAGE ..."
  (cd "$ROOT/client/backend" && docker buildx build --load \
    --build-context brand=../../brand -t "$IMAGE" .)
}

up() {
  mkdir -p "$RUNTIME"
  if ! curl -sf -m 3 -o /dev/null "http://127.0.0.1:19001/" ; then
    # S端对 / 返回 404，curl 视为失败；用连接是否建立判断。
    curl -s -m 3 -o /dev/null "http://127.0.0.1:19001/" || true
  fi
  curl -s -m 3 -o /dev/null "http://127.0.0.1:19001/api/web/login" || {
    echo "e2e-iso S端 19001 不可达；请先启动现有 e2e-iso-server-backend" >&2; exit 1; }
  build_image
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  # 每次重建隔离数据目录：只可能删本脚本固定命名的 verify 目录。
  case "$CLIENT_DATA_DIR" in
    "$ROOT"/.docker-data-verify-client-sync/*) rm -rf "$DATA_ROOT" ;;
    *) echo "拒绝清理非 verify 数据目录: $CLIENT_DATA_DIR" >&2; exit 1 ;;
  esac
  mkdir -p "$CLIENT_DATA_DIR"
  docker run -d --name "$CONTAINER" --add-host host.docker.internal:host-gateway \
    -p "127.0.0.1:$BACKEND_PORT:8000" \
    -v "$CLIENT_DATA_DIR:/app/data" \
    -e DATA_ROOT=/app/data \
    -e SERVER_API_BASE=http://host.docker.internal:19001/api \
    -e PUBLIC_SERVER_API=http://127.0.0.1:19001/api \
    -e ENTITLEMENT_LEGACY_TRIAL=1 \
    "$IMAGE" >/dev/null
  wait_for 30 "client-backend /docs" curl -s -m 2 -o /dev/null "http://127.0.0.1:$BACKEND_PORT/docs"
  wait_for 30 "client-backend config.json" test -f "$CLIENT_DATA_DIR/config.json"
  # 首次启动后重启一次：Docker Desktop 卷上 fresh boot 的首轮偶发 disk I/O error /
  # malformed（多次实测首跑 e2e 12 failed，restart 后 46 passed），启动迁移已完成后再跑
  # 可避免测试把坏库写进后续用例。只重启隔离容器，不动共享栈。
  docker restart "$CONTAINER" >/dev/null 2>&1 || true
  wait_for 30 "client-backend /docs (after restart)" curl -s -m 2 -o /dev/null "http://127.0.0.1:$BACKEND_PORT/docs"
  echo "隔离 client-backend: 127.0.0.1:$BACKEND_PORT (数据: $CLIENT_DATA_DIR)"

  if curl -s -m 2 -o /dev/null "http://127.0.0.1:$VITE_PORT/"; then
    echo "vite 已在 127.0.0.1:$VITE_PORT 运行（复用）"
  else
    # 用子 shell 先重定向 stdout/stderr 再 exec：后台子 shell 不会持有工具管道；
    # pid 就是 vite 进程，down 能准确停掉（nohup 抵御 SIGHUP）。
    ( cd "$FRONTEND" && exec nohup env VITE_ASSISTANT_SYNC_V2=1 \
        VITE_API_PROXY="http://127.0.0.1:$BACKEND_PORT" \
        ./node_modules/.bin/vite --host 127.0.0.1 --port "$VITE_PORT" --strictPort ) \
        >"$VITE_LOG" 2>&1 </dev/null &
    echo $! >"$VITE_PIDFILE"
    wait_for 30 "vite dev" curl -s -m 2 -o /dev/null "http://127.0.0.1:$VITE_PORT/"
    echo "vite dev (VITE_ASSISTANT_SYNC_V2=1): 127.0.0.1:$VITE_PORT"
  fi
  cat <<MSG

export E2E_BASE_URL=http://127.0.0.1:$VITE_PORT
export E2E_S_API=$S_API
export E2E_CLIENT_DATA=$CLIENT_DATA_DIR
export E2E_CLIENT_CONTAINER=$CONTAINER
cd $FRONTEND
npx playwright test e2e/assistant-sync-*.spec.ts --reporter=list
MSG
}

down() {
  if [ -f "$VITE_PIDFILE" ]; then kill "$(cat "$VITE_PIDFILE")" 2>/dev/null || true; rm -f "$VITE_PIDFILE"; fi
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  echo "已停止隔离容器 $CONTAINER 与 vite（数据目录保留: $DATA_ROOT）"
}

status() {
  docker ps --filter "name=$CONTAINER" --format '{{.Names}} {{.Status}} {{.Ports}}' || true
  curl -s -m 2 -o /dev/null -w "vite $VITE_PORT: %{http_code}\n" "http://127.0.0.1:$VITE_PORT/" || true
  curl -s -m 2 -o /dev/null -w "client-backend $BACKEND_PORT: %{http_code}\n" "http://127.0.0.1:$BACKEND_PORT/docs" || true
}

case "${1:-status}" in
  up) up ;;
  down) down ;;
  status) status ;;
  *) echo "用法: $0 {up|status|down}" >&2; exit 2 ;;
esac
