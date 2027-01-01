#!/bin/sh
# JavStrm poster/subtitle backlog runner
# 每轮: poster 300 (sleep1, 100/批停30s) + assrt 400 (sleep2, 50/批停30s) 并行
# 轮后: 清 nosub -> sync full(只重核镜像不完整) -> rsync Emby host + 刷 Emby
# 403/429/770004 由 assrt_sub 自行停; poster 失败一轮重试
set -u
LOG=${BACKLOG_LOG:-/app/backlog.log}
exec 9>/tmp/backlog_javstrm.lock
flock -n 9 || { echo "$(date '+%F %T') already running, skip" >> "$LOG"; exit 0; }
count() { find ${MIRROR_ROOT:-/strm/mirror-full} -name "$1" | wc -l; }
echo "$(date '+%F %T') START poster=$(count poster.jpg) folder=$(count folder.jpg) srt=$(count '*.zh-CN.srt')" >> "$LOG"
retry=0
for round in 1 2 3 4 5 6 7 8; do
  echo "$(date '+%F %T') ROUND $round" >> "$LOG"
  docker exec jav-strm302 sh -c 'PATH=/app/chain/bin:$PATH python3 /app/chain/poster_auto.py --from-mirror ${MIRROR_ROOT:-/strm/mirror-full} --limit 300 --sleep 1' >> "$LOG" 2>&1 &
  PPID=$!
  docker exec jav-strm302 sh -c 'PATH=/app/chain/bin:$PATH python3 /app/chain/assrt_sub.py --from-mirror ${MIRROR_ROOT:-/strm/mirror-full} --limit 400 --sleep 2' >> "$LOG" 2>&1 &
  APID=$!
  wait $PPID; echo "$(date '+%F %T') poster exit $?" >> "$LOG"
  wait $APID; echo "$(date '+%F %T') assrt exit $?" >> "$LOG"
  # 清 nosub 让 sync 重核字幕(新下载的字幕才能进镜像), sync 后自动重建
  rm -f ${APP_DIR:-/app/data}/nosub.json
  curl -s -X POST 'http://127.0.0.1:8901/sync?mode=full' >> "$LOG" 2>&1; echo >> "$LOG"
  i=0
  while [ $i -lt 360 ]; do
    sleep 20; i=$((i+1))
    running=$(curl -s http://127.0.0.1:8901/health | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["sync"]["running"])' 2>/dev/null)
    [ "$running" = "False" ] && break
  done
  curl -s http://127.0.0.1:8901/health >> "$LOG"; echo >> "$LOG"
  [ -n "${REMOTE_SYNC_SCRIPT:-}" ] && sh "$REMOTE_SYNC_SCRIPT" >> "$LOG" 2>&1
  echo "$(date '+%F %T') ROUND $round DONE poster=$(count poster.jpg) folder=$(count folder.jpg) srt=$(count '*.zh-CN.srt')" >> "$LOG"
  pdone=$(python3 -c 'import json; print(json.load(open("${APP_DIR:-/app/data}/poster_backlog_state.json"))["done"])' 2>/dev/null)
  adone=$(python3 -c 'import json; print(json.load(open("${APP_DIR:-/app/data}/assrt_backlog_state.json"))["done"])' 2>/dev/null)
  echo "$(date '+%F %T') poster_done=$pdone assrt_done=$adone" >> "$LOG"
  if [ "$pdone" = "True" ] && [ "$adone" = "True" ]; then
    miss=0 # set TOTAL_ITEMS to enable retry accounting
    if [ "$miss" -gt 0 ] && [ "$retry" -eq 0 ]; then
      retry=1
      echo "$(date '+%F %T') poster retry pass, miss=$miss" >> "$LOG"
      rm -f ${APP_DIR:-/app/data}/poster_backlog_state.json
      continue
    fi
    break
  fi
done
echo "$(date '+%F %T') ALL DONE poster=$(count poster.jpg) folder=$(count folder.jpg) srt=$(count '*.zh-CN.srt')" >> "$LOG"
