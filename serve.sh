#!/usr/bin/env bash
# Background process manager for the drone-sim uvicorn server.
# Usage: ./serve.sh [start|stop|status|restart]   (default: start)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# ponytail: 0.0.0.0 binds all interfaces (LAN-reachable); set HOST=127.0.0.1 for loopback-only
: "${HOST:=0.0.0.0}"
: "${PORT:=9000}"

PIDFILE="serve.pid"
LOGFILE="serve.log"

is_running() {
    [[ -f "$PIDFILE" ]] || return 1
    local pid
    pid="$(cat "$PIDFILE")"
    kill -0 "$pid" 2>/dev/null || return 1
    # guard against a stale/reused pid (e.g. after a reboot) being trusted as ours
    ps -p "$pid" -o command= 2>/dev/null | grep -q "server.app:app"
}

start() {
    if is_running; then
        echo "Already running (pid $(cat "$PIDFILE"))"
        return 0
    fi
    rm -f "$PIDFILE"
    nohup uv run uvicorn server.app:app --host "$HOST" --port "$PORT" >>"$LOGFILE" 2>&1 &
    echo $! > "$PIDFILE"
    disown
    # poll instead of a fixed sleep, so a startup crash (port in use, bad import)
    # is caught even if it takes a moment to surface
    for _ in $(seq 1 10); do
        sleep 0.5
        is_running || break
    done
    if is_running; then
        echo "Started (pid $(cat "$PIDFILE")) on http://$HOST:$PORT -- logging to $LOGFILE"
    else
        echo "Failed to start -- check $LOGFILE" >&2
        rm -f "$PIDFILE"
        exit 1
    fi
}

stop() {
    if ! is_running; then
        echo "Not running"
        rm -f "$PIDFILE"
        return 0
    fi
    local pid
    pid="$(cat "$PIDFILE")"
    # uv forwards signals to its child and exits with it, but also signal any
    # direct children defensively in case that ever isn't true.
    pkill -TERM -P "$pid" 2>/dev/null || true
    kill "$pid"
    for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.5
    done
    if kill -0 "$pid" 2>/dev/null; then
        echo "Did not stop gracefully, sending SIGKILL (pid $pid)" >&2
        pkill -KILL -P "$pid" 2>/dev/null || true
        kill -9 "$pid"
    fi
    rm -f "$PIDFILE"
    echo "Stopped"
}

status() {
    if ! is_running; then
        echo "Not running"
        exit 1
    fi
    echo "Running (pid $(cat "$PIDFILE"))"
    if command -v curl >/dev/null 2>&1; then
        # 0.0.0.0 is a bind address, not a connect target -- curl loopback instead
        if curl -fsS --connect-timeout 2 --max-time 5 "http://${HOST/0.0.0.0/127.0.0.1}:$PORT/healthz"; then
            echo
        else
            echo "Process alive but /healthz did not respond (still warming up?)" >&2
            exit 1
        fi
    fi
}

case "${1:-start}" in
    start)   start ;;
    stop)    stop ;;
    status)  status ;;
    restart) stop; start ;;
    *) echo "Usage: $0 [start|stop|status|restart]" >&2; exit 2 ;;
esac
