#!/bin/bash
# Runs net-guard against stub commands and checks the escalation order.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd); t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
mkdir "$t/bin"
stub() { printf '#!/bin/sh\n%s\n' "$2" >"$t/bin/$1"; chmod +x "$t/bin/$1"; }
stub nmcli "echo nmcli \"\$@\" >>$t/calls"
stub systemctl "echo systemctl \"\$@\" >>$t/calls"
stub sleep ":"; stub sync ":"
stub ping "[ -e $t/up ]"
stub ip "case \"\$*\" in *route*) echo 'default via 10.0.0.1 dev wlan0' ;; *neigh*) [ -e $t/arp ] && echo '10.0.0.1 lladdr x REACHABLE' || echo '10.0.0.1 FAILED' ;; esac"
export PATH="$t/bin:$PATH" NET_GUARD_STATE=$t/s NET_GUARD_KEEP=$t/k NET_GUARD_AP_FLAG=$t/ap
run() { for _ in $(seq "$1"); do "$here/guard/net-guard" >/dev/null; done; }
count() { grep -c -- "$1" "$t/calls" 2>/dev/null || true; }
check() { [ "$2" = "$3" ] || { echo "FAIL $1: got $2, want $3"; exit 1; }; echo "ok $1"; }
touch "$t/calls"
touch "$t/up"; run 5; check "online does nothing" "$(wc -l <"$t/calls")" 0
rm "$t/up"; touch "$t/arp"; run 5; check "ARP answer counts as online" "$(wc -l <"$t/calls")" 0
rm "$t/arp"; run 2; check "two failures: wait" "$(wc -l <"$t/calls")" 0
run 1; check "third failure reconnects" "$(count 'device connect')" 1
run 7; check "tenth restarts NetworkManager" "$(count 'restart NetworkManager')" 1
run 10; check "twentieth reboots" "$(count 'systemctl reboot')" 1
touch "$t/up"; run 1; check "history kept" "$(wc -l <"$t/k/history")" 2
rm "$t/up"; run 20; check "no second reboot within the gap" "$(count 'systemctl reboot')" 1
touch "$t/ap"; before=$(wc -l <"$t/calls"); run 30; check "idle while access point is on" "$(wc -l <"$t/calls")" "$before"
