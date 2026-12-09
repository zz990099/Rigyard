# Invoked with /bin/sh -c by the host Supervisor launcher.
set -eu
set +m
umask 077

fail() {
    printf 'Rigyard Supervisor: %s\n' "$*" >&2
    exit 125
}

probe() {
    for tool in flock setsid id stat readlink sed grep mkdir mv rm sleep; do
        command -v "$tool" >/dev/null 2>&1 || fail "required container command is missing: $tool"
    done
    [ -r /proc/sys/kernel/random/boot_id ] && [ -r /proc/self/stat ] &&
        [ -r /proc/uptime ] || fail "the container needs a readable Linux /proc"
    printf 'rigyard\000' | grep -z -F -x 'rigyard' >/dev/null ||
        fail "the container needs grep with -z support"
    [ -w /tmp ] && [ -x /tmp ] || fail "the container user needs a writable /tmp"
    setsid /bin/sh -c ':' || fail "setsid cannot create a container process session"
}

private_directory() {
    mkdir "$1" 2>/dev/null || [ -d "$1" ] || fail "cannot create $1"
    [ ! -L "$1" ] && [ "$(stat -c '%u:%a' "$1")" = "$uid:700" ] ||
        fail "expected a private directory owned by UID $uid: $1"
}

# Linux stat fields 3, 6 and 22. Strip the command first, since it may
# contain whitespace and parentheses. The remaining fields are numeric or a state.
proc_fields() {
    { IFS= read -r proc_entry <"/proc/$1/stat"; } 2>/dev/null || return 1
    set -f
    set -- ${proc_entry##*) }
    set +f
    [ "$#" -ge 20 ] || return 1
    proc_state=$1 proc_session=$4 proc_start=${20}
}

read_record() {
    old_attempt=
    [ -f "$state" ] || return 0
    # Keep the existing record format so an upgraded host can stop or identify
    # attempts started by the previous launcher.
    entry=$(sed -n 's/^{"attempt": "\([0-9a-zA-Z_-][0-9a-zA-Z_-]*\)", "session": \([0-9][0-9]*\), "start_time": \([0-9][0-9]*\), "namespace": "\([^"]*\)"}$/\1 \2 \3 \4/p' "$state")
    [ -n "$entry" ] || fail "invalid process record: $state"
    IFS=' ' read -r old_attempt old_session old_start old_namespace <<EOF
$entry
EOF
}

members() (
    [ -n "$old_attempt" ] && [ "$old_namespace" = "$namespace" ] || return 0
    # A reused session leader PID must not select a different session.
    session_valid=true
    if proc_fields "$old_session" && [ "$proc_start" != "$old_start" ]; then
        session_valid=false
    fi

    # Find detached descendants with one scan. Process environments are
    # NUL-delimited, so a newline in an unrelated value cannot imitate a tag.
    tagged=$(grep -Fzxl -- "RIGYARD_SUPERVISOR_ATTEMPT=$old_attempt" \
        /proc/[0-9]*/environ 2>/dev/null || :)
    if [ "$session_valid" = true ]; then
        for process in /proc/[0-9]*; do
            pid=${process##*/}
            proc_fields "$pid" || continue
            case $proc_state in Z|X) continue ;; esac
            if [ "$proc_session" = "$old_session" ]; then
                printf '%s:%s\n' "$pid" "$proc_start"
            fi
        done
    fi
    # shellcheck disable=SC2086 # grep returns safe /proc/<pid>/environ names.
    set -- $tagged
    for environment do
        pid=${environment%/environ}
        pid=${pid##*/}
        proc_fields "$pid" || continue
        case $proc_state in Z|X) continue ;; esac
        if [ "$session_valid" = false ] || [ "$proc_session" != "$old_session" ]; then
            printf '%s:%s\n' "$pid" "$proc_start"
        fi
    done
)

signal_members() (
    signum=$1
    # shellcheck disable=SC2086 # Split PID:start-time records from members.
    set -- $2
    for member do
        pid=${member%:*}
        start=${member#*:}
        proc_fields "$pid" && [ "$proc_start" = "$start" ] || continue
        if ! kill -s "$signum" "$pid" 2>/dev/null; then
            proc_fields "$pid" && [ "$proc_start" = "$start" ] || continue
            case $proc_state in
                Z|X) ;;
                *) fail "cannot signal container PID $pid" ;;
            esac
        fi
    done
)

read_monotonic_time() {
    IFS=' ' read -r uptime idle </proc/uptime
    # Prefix the hundredths so shell arithmetic never treats them as octal.
    now=$((${uptime%.*} * 100 + 1${uptime#*.} - 100))
}

drain() {
    remaining=$(members)
    signal_members "$1" "$remaining"
    read_monotonic_time
    deadline=$((now + 100 * $2))
    while [ "$now" -lt "$deadline" ]; do
        [ -n "$(members)" ] || return 0
        read_monotonic_time
        if [ "$now" -lt "$deadline" ]; then
            sleep 0.1
            read_monotonic_time
        fi
    done
    deadline=$((now + 200))
    while :; do
        remaining=$(members)
        [ -n "$remaining" ] || return 0
        read_monotonic_time
        [ "$now" -lt "$deadline" ] || fail "previous process group is still alive"
        signal_members KILL "$remaining"
        sleep 0.1
    done
}

run_job() {
    if [ -f "$directory/cancel-$attempt" ]; then
        rm -f "$directory/cancel-$attempt"
        exit 125
    fi
    [ -z "$(members)" ] || fail "previous process group is still alive; stop it before retrying"

    # A foreground child keeps normal INT and QUIT dispositions. Job
    # control is off, so setsid can exec in place without forking a waiter.
    # Publish the identity under fd 9 before allowing user code to run.
    unset RIGYARD_SUPERVISOR_ATTEMPT
    setsid /bin/sh -c '
        set -eu
        state=$1 attempt=$2 namespace=$3
        shift 3
        IFS= read -r entry <"/proc/$$/stat"
        # Preserve the workload argv. Split only the stat fields after comm.
        start=$(set -f; set -- ${entry##*) }; printf "%s" "${20}")
        printf "{\"attempt\": \"%s\", \"session\": %s, \"start_time\": %s, \"namespace\": \"%s\"}\n" \
            "$attempt" "$$" "$start" "$namespace" >"$state.new"
        mv -f "$state.new" "$state"
        flock -u 9
        exec 9>&-
        export RIGYARD_SUPERVISOR_ATTEMPT="$attempt"
        exec "$@"
    ' rigyard-register "$state" "$attempt" "$namespace" "$@" || return "$?"
}

action=$1
if [ "$action" = probe ]; then
    probe
    exit 0
fi

key=$2 attempt=$3
shift 3
case $key in ''|*[!a-zA-Z0-9_-]*) fail "invalid job key" ;; esac
case $attempt in *[!a-zA-Z0-9_-]*) fail "invalid attempt" ;; esac
uid=$(id -u)
root="/tmp/rigyard-worker-$uid"
directory="$root/$key"
private_directory "$root"
private_directory "$directory"
state="$directory/job.json"
IFS= read -r boot_id </proc/sys/kernel/random/boot_id
namespace="$boot_id:$(readlink /proc/self/ns/pid)"

exec 9>>"$directory/lock"
flock -x 9
read_record

case $action in
    run)
        [ -n "$attempt" ] && [ "$#" -gt 0 ] || fail "missing attempt or workload command"
        run_job "$@"
        ;;
    stop)
        case $1 in TERM|INT|HUP|QUIT|USR1|USR2|KILL) ;; *) fail "invalid stop signal" ;; esac
        case $2 in ''|*[!0-9]*) fail "invalid stop grace period" ;; esac
        if [ -n "$old_attempt" ] && { [ -z "$attempt" ] || [ "$attempt" = "$old_attempt" ]; }; then
            drain "$1" "$2"
            rm -f "$state"
        elif [ -n "$attempt" ]; then
            : >"$directory/cancel-$attempt"
        fi
        ;;
    *) fail "unknown container worker action: $action" ;;
esac
