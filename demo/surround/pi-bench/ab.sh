#!/bin/bash
# Run on the Pi, beside the roombench binary: alternating rest / load windows, audio counters for each.
cd "$(dirname "$0")"; SECS=${SECS:-40}
for arm in rest 45000 rest 45000 rest 90000 rest 45000; do
  a=$(date +%s); sleep 1
  echo "=== $arm"
  [ $arm = rest ] || nice -n 5 taskset -c 0-1 ./roombench paced $arm 60 $SECS 2>/dev/null &
  nice -n 5 taskset -c 0-1 ./roombench watch $SECS
  wait; b=$(date +%s)
  journalctl --since "@$((a+1))" --until "@$b" -o cat --no-pager > j.txt
  echo "spdif: $(grep -c 'spdif-out: locked' j.txt) ticks, dropouts $(grep -oE '[0-9]+ dropout' j.txt | awk '{s+=$1} END{print s+0}'), unlocks $(grep -oE '[0-9]+ unlock' j.txt | awk '{s+=$1} END{print s+0}'), xruns $(grep -oE '[0-9]+ xrun' j.txt | awk '{s+=$1} END{print s+0}'), lateness ms $(grep -oE '[0-9.]+ ms lateness' j.txt | cut -d' ' -f1 | tr '\n' ' ') worst gap ms $(grep -oE 'worst [0-9.]+' j.txt | cut -d' ' -f2 | tr '\n' ' ')"
  echo "other: tee dropped $(grep -oE 'dropped [0-9]+' j.txt | awk '{s+=$2} END{print s+0}'); $(grep -iE 'xrun|underrun|overrun|starv|prepar' j.txt | grep -v 'spdif-out: locked' | sort | uniq -c | head -4 | cut -c1-160)"
  curl -s --max-time 5 http://127.0.0.1:8080/agent/engine | python3 -c "import json,sys; d=json.load(sys.stdin); e=list(d['engines'].values())[0]; print('engine', e['servo'], 'watchdog', d['watchdog']['attempts'], d['watchdog']['failures'])"
  vcgencmd measure_temp
done
vcgencmd get_throttled; echo ALLDONE
