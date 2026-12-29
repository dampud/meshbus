#!/bin/bash
# Runs meshbus-button against a simulated button, with simulated time.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
run_case() { # name seconds-held update-running expected-action
    local t action
    t=$(mktemp -d); mkdir "$t/bin" "$t/run"; echo 0 >"$t/clock"
    stub() { printf '#!/bin/bash\n%s\n' "$2" >"$t/bin/$1"; chmod +x "$t/bin/$1"; }
    stub gpiomon "[ -e $t/done ] && { kill \$PPID; exit 1; }; touch $t/done"
    stub sleep "echo \$((\$(cat $t/clock) + 100000000)) >$t/clock"
    stub date "cat $t/clock"
    stub pinctrl "[ \$1 = lev ] || exit 0; [ \$(cat $t/clock) -lt $(($2 * 1000000000)) ] && echo 0 || echo 1"
    stub systemctl "[ $3 = yes ]"
    stub meshbus-handover "echo \"\$*\" >$t/reset"
    MESHBUS_RUN=$t/run PATH="$t/bin:$PATH" "$root/guard/meshbus-button" >/dev/null 2>&1 || true
    action=none
    [ -e "$t/run/open-setup" ] && action=setup
    [ -e "$t/reset" ] && action="reset $(cat "$t/reset")"
    rm -rf "$t"
    [ "$action" = "$4" ] || { echo "FAIL $1: got $action, want $4"; exit 1; }
    echo "ok $1"
}
run_case "short press does nothing" 3 no none
run_case "5 seconds open the setup network" 7 no setup
run_case "15 seconds reset" 17 no "reset --factory-reset"
run_case "no reset during an update" 17 yes none
run_case "a stuck button does nothing" 40 no none
