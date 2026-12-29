#!/bin/bash
# Runs meshbus-update against stand-ins: success, a version that does not start, and a failed download.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
run_case() { # name download-works new-version-works expected-state expected-installs
    local t installs state
    t=$(mktemp -d)
    mkdir -p "$t/bin" "$t/opt" "$t/state"
    echo 0.2.0 >"$t/installed"; : >"$t/installs"
    # shellcheck disable=SC2016
    sed -e "s#/var/lib/meshbus#$t/state#; s#^python=.*#python=$t/bin/python#; s#cd /opt/meshbus#cd $t/opt#" \
        -e 's/^\[ "$(id -u)" = 0 \].*//; s/seq 30/seq 2/' "$root/tools/meshbus-update" >"$t/update"
    cat >"$t/bin/python" <<P
#!/bin/bash
case \$1 in -c) echo 0.2.0 ;; *) echo 0.3.0 ;; esac
P
    cat >"$t/bin/curl" <<P
#!/bin/bash
case "\$*" in
    *api/info*) v=\$(cat $t/installed); [ "\$v" = 0.3.0 ] && [ $3 = no ] && exit 7; echo "{\"version\": \"\$v\"}" ;;
    *v0.3.0*) [ $2 = yes ] || exit 22; touch $t/new ;;
    *) rm -f $t/new ;;
esac
P
    cat >"$t/bin/tar" <<P
#!/bin/bash
cat >/dev/null
v=0.2.0; [ -e $t/new ] && v=0.3.0
mkdir -p "\$3/meshbusd"; echo "VERSION = \"\$v\"" >"\$3/meshbusd/__init__.py"
printf '#!/bin/bash\necho %s >>$t/installs; echo %s >$t/installed\n' "\$v" "\$v" >"\$3/install.sh"; chmod +x "\$3/install.sh"
P
    for name in systemctl sleep raspi-config; do printf '#!/bin/bash\nexit 0\n' >"$t/bin/$name"; done
    chmod +x "$t"/bin/*
    PATH="$t/bin:$PATH" bash "$t/update" >"$t/log" 2>&1 || true
    installs=$(paste -sd, "$t/installs"); state=$(cat "$t/state/update.json")
    if [[ $state != *"\"$4\""* ]] || [ "$installs" != "$5" ] || [ -n "$(find "$t/state" -name 'source*')" ]; then
        echo "FAIL $1: $state installs=$installs"; cat "$t/log"; exit 1
    fi
    echo "ok $1"
    rm -rf "$t"
}
run_case "update works" yes yes ok 0.3.0
run_case "new version does not start" yes no failed 0.3.0,0.2.0
run_case "download fails" no yes failed ""
