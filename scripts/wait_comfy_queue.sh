#!/bin/bash
# Watch the DGX ComfyUI queue until it drains, then report the newest
# history entries with their authoritative durations.
#
# Every remote call is bounded and the whole loop is bounded, so this can be
# run in the background without pinning a shell session.
set -u
DEADLINE=$(( $(date +%s) + ${1:-900} ))
COMFY="http://192.168.1.193:8188"

while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  RAW=$(curl -s --max-time 10 "$COMFY/queue" 2>/dev/null)
  N=$(printf '%s' "$RAW" | python3 -c "
import sys,json
try:
    d=json.load(sys.stdin)
    print(len(d.get('queue_running',[]))+len(d.get('queue_pending',[])))
except Exception:
    print('1')
" 2>/dev/null)
  if [ "$N" = "0" ]; then
    echo "$(date +%H:%M:%S) queue drained"
    curl -s --max-time 20 "$COMFY/history?max_items=8" 2>/dev/null | python3 -c "
import sys,json,datetime
d=json.load(sys.stdin)
rows=[]
for pid,info in d.items():
    msgs=info.get('status',{}).get('messages',[])
    ts=[m[1]['timestamp'] for m in msgs if isinstance(m,list) and len(m)>1 and isinstance(m[1],dict) and 'timestamp' in m[1]]
    outs=[im.get('filename') for o in info.get('outputs',{}).values() for im in o.get('images',[])]
    if ts:
        rows.append((min(ts), pid[:8], round((max(ts)-min(ts))/1000,1), outs[0] if outs else '-'))
for t,p,s,o in sorted(rows):
    print(f'{datetime.datetime.fromtimestamp(t/1000):%m-%d %H:%M:%S}  {p}  {s:>8}s  {o}')
"
    exit 0
  fi
  echo "$(date +%H:%M:%S) queue=$N"
  sleep 20
done
echo "timeout waiting for queue to drain"
exit 1
