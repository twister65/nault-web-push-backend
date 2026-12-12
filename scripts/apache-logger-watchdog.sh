#!/bin/bash
# Optional Debian/Ubuntu Apache privacy logger watchdog. No backend access.
# Functions can be sourced by the isolated unit tests; running the script
# directly always uses the fixed, root-managed paths below.
PATTERN='^/usr/bin/python3 -I /usr/local/sbin/nault-push-error-filter[.]py$'
PIDFILE=/run/apache2/apache2.pid
LOGDIR=/var/log/apache2
LOG="$LOGDIR/nault-push-redacted.log"
STATE=/run/nault-push-logger-watchdog
COOLDOWN=300

error() {
    printf 'ERROR: %s\n' "$1" >&2
    return 0
}

# 0 = active, 1 = inactive/transitioning (do not intervene), 2 = unknown.
apache_active() {
    local state
    state=$(systemctl show apache2.service -p ActiveState --value) ||
        { error "Apache state unavailable"; return 2; }
    case "$state" in
        active) return 0 ;;
        inactive|failed|activating|deactivating|reloading|maintenance|refreshing)
            return 1 ;;
        *) error "Apache state unknown"; return 2 ;;
    esac
}

check_destination() {
    [[ ! -L "$LOGDIR" && -d "$LOGDIR" && ! -L "$LOG" && -f "$LOG" ]] &&
        [[ "$(stat -c '%a %U:%G' "$LOGDIR")" == "750 root:adm" ]] &&
        [[ "$(stat -c '%a %U:%G %h' "$LOG")" == "640 root:adm 1" ]] ||
        { error "unsafe logger destination"; return 2; }
}

native_pid() {
    local dir owner mode pid
    dir=$(dirname "$PIDFILE")
    [[ ! -L "$dir" && -d "$dir" && ! -L "$PIDFILE" && -f "$PIDFILE" ]] ||
        { error "unsafe Apache PID file"; return 2; }
    read -r owner mode < <(stat -c '%u %a' "$dir") || return 2
    [[ "$owner" == 0 && "$mode" =~ ^[0-7]{3,4}$ ]] &&
        (( (8#$mode & 0022) == 0 )) &&
        [[ "$(stat -c '%U:%G %a %h' "$PIDFILE")" == "root:root 644 1" ]] ||
        { error "unsafe Apache PID file"; return 2; }
    pid=$(cat "$PIDFILE") || { error "Apache PID file unreadable"; return 2; }
    [[ "$pid" =~ ^[1-9][0-9]{0,9}$ ]] ||
        { error "invalid Apache PID file"; return 2; }
    printf '%s\n' "$pid"
}

apache_identity() {
    local pid=$1 group=$2 uid state
    uid=$(ps -p "$pid" -o euid=) || return 1
    state=$(ps -p "$pid" -o stat=) || return 1
    [[ "$(readlink "/proc/$pid/exe")" == /usr/sbin/apache2 &&
       "$uid" =~ ^[[:space:]]*0[[:space:]]*$ &&
       "$state" =~ ^[[:space:]]*[RSDI] ]] &&
        grep -Fxq "0::$group" "/proc/$pid/cgroup"
}

filter_identity() {
    local child=$1 pid=$2 group=$3 parent state exe
    parent=$(ps -p "$child" -o ppid=) || return 1
    state=$(ps -p "$child" -o stat=) || return 1
    exe=$(readlink -f /usr/bin/python3) || return 1
    [[ "$(readlink "/proc/$child/exe")" == "$exe" &&
       "$parent" =~ ^[[:space:]]*$pid[[:space:]]*$ &&
       "$state" =~ ^[[:space:]]*[RSDI] ]] &&
        grep -Fxq "0::$group" "/proc/$child/cgroup"
}

# 0 = healthy process, 1 = confirmed missing, 2 = uncertain identity.
# A missing MainPID is not evidence that the filter is missing.
logger_present() {
    local main native pid group found rc child
    main=$(systemctl show apache2.service -p MainPID --value) ||
        { error "Apache MainPID unavailable"; return 2; }
    group=$(systemctl show apache2.service -p ControlGroup --value) ||
        { error "Apache control group unavailable"; return 2; }
    [[ "$group" == /* && "$group" != / ]] ||
        { error "Apache control group unavailable"; return 2; }
    native=$(native_pid) || return 2
    if [[ "$main" == 0 ]]; then
        pid=$native
        printf 'Using native Apache PID: %s\n' "$pid"
    elif [[ "$main" == "$native" ]]; then
        pid=$main
    else
        error "inconsistent Apache PID"
        return 2
    fi
    apache_identity "$pid" "$group" ||
        { error "Apache process identity not verified"; return 2; }

    found=$(pgrep -u root -P "$pid" -f "$PATTERN") || {
        rc=$?
        if [[ "$rc" == 1 ]]; then
            # Recheck Apache identity in case it exited during the lookup.
            apache_identity "$pid" "$group" ||
                { error "Apache process changed during lookup"; return 2; }
            return 1
        fi
        error "logger process lookup failed"
        return 2
    }
    for child in $found; do
        if [[ "$child" =~ ^[1-9][0-9]*$ ]] &&
           filter_identity "$child" "$pid" "$group"; then
            return 0
        fi
    done
    error "logger process identity uncertain"
    return 2
}

uptime_seconds() {
    cut -d. -f1 /proc/uptime
}

watchdog() {
    local rc now last i
    exec 9>"$STATE/lock"
    if flock -n -E 75 9; then
        :
    else
        rc=$?
        [[ "$rc" == 75 ]] && return 0
        error "watchdog lock unavailable"
        return 1
    fi
    if apache_active; then
        :
    else
        rc=$?
        [[ "$rc" == 1 ]] || return 1
        echo "Apache inactive or transitioning; no action"
        return 0
    fi
    check_destination || return 1

    if logger_present; then
        echo "Logger healthy: process present"
        return 0
    else
        rc=$?
        [[ "$rc" == 1 ]] || return 1
    fi
    sleep 3
    if apache_active; then
        :
    else
        rc=$?
        [[ "$rc" == 1 ]] || return 1
        echo "Apache inactive or transitioning; no action"
        return 0
    fi
    if logger_present; then
        echo "Logger recovered without intervention"
        return 0
    else
        rc=$?
        [[ "$rc" == 1 ]] || return 1
    fi
    now=$(uptime_seconds) || return 1
    [[ "$now" =~ ^[0-9]{1,12}$ ]] || return 1
    if [[ -e "$STATE/last-attempt" ]]; then
        read -r last < "$STATE/last-attempt" || return 1
        [[ "$last" =~ ^(0|[1-9][0-9]{0,11})$ ]] ||
            { error "invalid recovery state"; return 1; }
        if (( now < last || now - last < COOLDOWN )); then
            error "recovery cooldown active"
            return 1
        fi
    fi
    printf '%s\n' "$now" > "$STATE/last-attempt" || return 1
    echo "Logger missing; checking Apache configuration"
    apache2ctl configtest || return 1

    # Recheck immediately before the reload. Never start a stopped Apache.
    if apache_active; then
        :
    else
        rc=$?
        [[ "$rc" == 1 ]] || return 1
        echo "Apache inactive or transitioning; no action"
        return 0
    fi
    check_destination || return 1
    if logger_present; then
        echo "Logger recovered without intervention"
        return 0
    else
        rc=$?
        [[ "$rc" == 1 ]] || return 1
    fi

    echo "Requesting graceful Apache reload"
    systemctl reload apache2.service || return 1
    for ((i=0; i<15; i++)); do
        if logger_present; then
            echo "Logger process recovered successfully"
            return 0
        else
            rc=$?
            [[ "$rc" == 1 ]] || return 1
        fi
        sleep 1
    done
    error "logger recovery failed"
    return 1
}

if [[ "$0" == "${BASH_SOURCE[0]}" ]]; then
    set -euo pipefail
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
    umask 0077
    [[ "$EUID" == 0 && ! -L "$STATE" && -d "$STATE" &&
       "$(stat -c '%a %U:%G' "$STATE")" == "700 root:root" ]] ||
        { error "unsafe watchdog runtime directory or non-root execution"; exit 1; }
    watchdog
fi
