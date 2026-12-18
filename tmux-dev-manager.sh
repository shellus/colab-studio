#!/usr/bin/env bash
# colab-studio 开发会话管理。前端与后端各占一个 tmux 窗口，均带热重载。
#
#   ./tmux-dev-manager.sh start|stop|restart|status|attach|health
set -euo pipefail

SESSION="colab-studio-dev"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${COLAB_STUDIO_HOME:-$ROOT}"
PY="$ROOT/.venv/bin/python"
PORT="$("$PY" -c "import yaml;print(yaml.safe_load(open('$HOME_DIR/config.yaml'))['server']['port'])" 2>/dev/null || echo 3018)"

die() { echo "错误：$*" >&2; exit 1; }

ensure_config() {
  [[ -f "$HOME_DIR/config.yaml" ]] || die "缺少 config.yaml（$HOME_DIR/config.yaml），请先从 config.example.yaml 复制"
  [[ -x "$PY" ]] || die "缺少 .venv"
}

cmd_start() {
  ensure_config
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    echo "会话 $SESSION 已存在，使用 attach 进入"
    return 0
  fi

  [[ -d "$ROOT/frontend/node_modules" ]] || (cd "$ROOT/frontend" && npm install --no-audit --no-fund)

  tmux new-session -d -s "$SESSION" -c "$ROOT" -n server
  tmux send-keys -t "$SESSION:server" "COLAB_STUDIO_HOME=$HOME_DIR COLAB_STUDIO_RELOAD=1 $PY -m backend.run" C-m

  tmux new-window -t "$SESSION" -c "$ROOT/frontend" -n web
  tmux send-keys -t "$SESSION:web" "npm run dev" C-m

  echo "已启动会话 $SESSION"
  echo "  后端  http://127.0.0.1:$PORT"
  echo "  前端  http://$(hostname -I | awk '{print $1}'):5178"
}

cmd_stop() {
  tmux has-session -t "$SESSION" 2>/dev/null || { echo "会话未运行"; return 0; }
  tmux kill-session -t "$SESSION"
  echo "已停止会话 $SESSION"
}

cmd_status() {
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    echo "会话 $SESSION 运行中："
    tmux list-windows -t "$SESSION" -F "  窗口 #{window_index} #{window_name}（#{window_panes} 个 pane）"
  else
    echo "会话 $SESSION 未运行"
  fi
}

cmd_health() {
  local url="http://127.0.0.1:$PORT/health"
  local code
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$url" || true)"
  if [[ "$code" == "200" ]]; then
    echo "后端健康（$url）"
    curl -s --max-time 5 "$url"
    echo
  else
    die "后端无响应（$url，HTTP ${code:-超时}）"
  fi
}

case "${1:-}" in
  start)   cmd_start ;;
  stop)    cmd_stop ;;
  restart) cmd_stop; cmd_start ;;
  status)  cmd_status ;;
  attach)  tmux attach -t "$SESSION" ;;
  health)  cmd_health ;;
  *)       echo "用法：$0 {start|stop|restart|status|attach|health}" >&2; exit 1 ;;
esac
