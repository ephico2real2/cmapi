#!/bin/sh
# One pod owns the tick loop and all in-flight curls. The runner requests
# a drain by creating the stop file. activeDeadlineSeconds also bounds PID 1.
set -eu
command -v curl >/dev/null
probe() {
    rc=0
    metrics=$(curl -s -o /dev/null -w '%{http_code} %{time_total} %{size_download}' \
        --noproxy '*' --max-time "$5" "http://$2:$4$3") || rc=$?
    printf '%s %s %s %s %s %s\n' "$stamp" "$load1" "$1" "$3" "$metrics" "$rc"
}

tick() {
    stamp=$(date +%s.%N)
    load1=$(cat /proc/loadavg)
    load1=${load1%% *}
    while [ "$#" -gt 0 ]; do
        probe "$1" "$2" /livez 9090 5 &
        probe "$1" "$2" /readyz 8080 3 &
        shift 2
    done
}

ticks=0
while [ ! -e "${TMPDIR:-/tmp}/load-probe.stop" ]; do
    tick "$@"
    ticks=$((ticks + 1))
    sleep 1
done
wait
printf 'stopped %d\n' "$ticks"
