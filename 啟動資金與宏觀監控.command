#!/bin/zsh

# Monitor 專案的可攜式 macOS 啟動器：只使用本資料夾的 server.py 與設定。
set -u

PROJECT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
LOG_FILE="$PROJECT_DIR/server.log"

pause_and_exit() {
  read -r "?按 Enter 結束…"
  exit 1
}

if [[ ! -f "$PROJECT_DIR/server.py" ]]; then
  echo "Monitor 啟動失敗：找不到伺服器：$PROJECT_DIR/server.py"
  pause_and_exit
fi

VENV_PYTHON="$PROJECT_DIR/.venv/bin/python"
if [[ -x "$VENV_PYTHON" ]] && "$VENV_PYTHON" -c 'import sys; sys.exit(sys.version_info < (3,10))' >/dev/null 2>&1; then
  PYTHON_BIN="$VENV_PYTHON"
elif command -v python3 >/dev/null 2>&1 && "$(command -v python3)" -c 'import sys; sys.exit(sys.version_info < (3,10))' >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "Monitor 啟動失敗：需要 Python 3.10 或更新版本。"
  pause_and_exit
fi

PORT="$("$PYTHON_BIN" -c 'import json, sys; print(int(json.load(open(sys.argv[1]))["port"]))' "$PROJECT_DIR/config/server_params.json")" || pause_and_exit
TARGET_URL="http://127.0.0.1:${PORT}/monitor"
HEALTH_URL="http://127.0.0.1:${PORT}/health"

http_status() {
  curl -sS -o /dev/null -w '%{http_code}' --max-time 1 "$1" 2>/dev/null || true
}

health_status="$(http_status "$HEALTH_URL")"
if [[ "$health_status" != "000" ]]; then
  page_status="$(http_status "$TARGET_URL")"
  if [[ "$page_status" == "200" ]]; then
    echo "資金與宏觀監控工作區已使用現有服務：$TARGET_URL"
    open "$TARGET_URL"
    exit 0
  fi
  echo "Monitor 啟動失敗：${PORT} 上已有服務回應（/health HTTP $health_status），但監控頁面不可用（HTTP $page_status）。"
  pause_and_exit
fi

cd "$PROJECT_DIR" || pause_and_exit
"$PYTHON_BIN" server.py >"$LOG_FILE" 2>&1 &
SERVER_PID=$!
cleanup() { kill "$SERVER_PID" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

READY=0
for _ in {1..50}; do
  health_status="$(http_status "$HEALTH_URL")"
  if [[ "$health_status" != "000" ]]; then
    page_status="$(http_status "$TARGET_URL")"
    [[ "$page_status" == "200" ]] && READY=1
    break
  fi
  sleep 0.2
done

if [[ "$READY" -ne 1 ]]; then
  echo "Monitor 啟動失敗：服務未就緒或監控頁面不可用。最近的日誌如下："
  tail -40 "$LOG_FILE"
  pause_and_exit
fi

echo "資金與宏觀監控工作區已啟動：$TARGET_URL"
echo "關閉此 launcher 所擁有的終端機會停止 Monitor 服務。"
open "$TARGET_URL"
wait "$SERVER_PID"
