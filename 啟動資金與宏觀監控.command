#!/bin/zsh

# Monitor 專案的可攜式 macOS 啟動器：使用本資料夾編譯的 Rust 服務。
set -u

PROJECT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"
LOG_FILE="$PROJECT_DIR/server.log"

pause_and_exit() {
  read -r "?按 Enter 結束…"
  exit 1
}

NATIVE="$PROJECT_DIR/rust/monitor/target/release/macro-monitor"
if [[ ! -x "$NATIVE" ]]; then
  echo "Monitor 啟動失敗，請先在專案目錄執行 npm run build:native。"
  pause_and_exit
fi
export MONITOR_ROOT="$PROJECT_DIR"
PORT="$("$NATIVE" port)" || pause_and_exit
SERVER=("$NATIVE" serve)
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
"${SERVER[@]}" >"$LOG_FILE" 2>&1 &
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
