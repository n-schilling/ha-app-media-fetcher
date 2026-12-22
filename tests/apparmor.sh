#!/bin/bash
# Runs the image under the app's AppArmor profile and checks what the profile
# promises: the app starts and answers as user fetcher, the service may use the network,
# ffmpeg, ffprobe and Deno run in the child profile "offline" and reach no
# address, but still convert files and run JavaScript.
# From the start to a regular stop the kernel logs no denial for the profile;
# for the child profile only the network denials the checks provoke, and at
# least one of them. Then a copy of the profile without one rule the app
# needs (writing /data) is loaded under its own name: the app must fail under
# it and the kernel must log the denial, so the check would catch a missing
# rule.
#
# Needs a kernel with AppArmor, sudo for apparmor_parser and dmesg, and the
# profile loaded first:
#   sudo apparmor_parser -r -W media_fetcher/apparmor.txt
# Usage: tests/apparmor.sh <image>
set -euo pipefail
cd "$(dirname "$0")/.."
image=$1
readonly PROFILE=media_fetcher NEGATIVE=media_fetcher_negative
# The rule the copy of the profile leaves out, as it stands in apparmor.txt
readonly NEEDED_RULE='  /data/** rwk,'
data=$(mktemp -d)
work=$(mktemp -d)
echo '{"access": "token", "token": "check", "max_jobs": 2, "keep_minutes": 60, "max_size_mb": 2000, "allow_any_site": false, "log_level": "debug"}' \
    > "${data}/options.json"
start=$(sudo dmesg | wc -l)
cid=$(docker run -d --security-opt "apparmor=${PROFILE}" -v "${data}:/data" "${image}")
negative=""
cleanup() {
    echo "--- app log"
    docker logs "${cid}" 2>&1 | tail -n 30
    docker rm -f "${cid}" ${negative:+"${negative}"} > /dev/null 2>&1 || true
    sudo apparmor_parser -R "${work}/negative.txt" > /dev/null 2>&1 || true
    sudo rm -rf "${data}" "${work}"
}
trap cleanup EXIT

# DENIED lines the kernel logged for exactly profile $1 after line $2
denials() {
    sudo dmesg | tail -n "+$(($2 + 1))" | grep 'apparmor="DENIED"' | grep -F "profile=\"$1\"" || true
}
# Whether the service answers its health endpoint within $2 seconds
answers() { # answers <container> <seconds>
    local end=$((SECONDS + $2))
    while ((SECONDS < end)); do
        docker exec "$1" python3 -c \
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/api/v1/health', timeout=2)" \
            2> /dev/null && return 0
        sleep 1
    done
    return 1
}

echo "--- the app starts under the profile and answers"
for _ in $(seq 1 30); do
    if docker exec "${cid}" python3 -c \
        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/api/v1/health', timeout=2)" 2> /dev/null; then
        break
    fi
    sleep 1
done
docker exec "${cid}" python3 -c \
    "import urllib.request; [print(urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/health', timeout=2).read().decode()) for port in (8099, 8100)]"

docker exec -i "${cid}" bash -s << 'INSIDE'
set -euo pipefail
fail() { echo "FAILED: $*"; exit 1; }
profile() { tr -d '\0' < "/proc/$1/attr/current"; }

for pid in /proc/[0-9]*; do
    if grep -qa "media_fetcher" "${pid}/cmdline" 2> /dev/null && grep -qa "python" "${pid}/cmdline"; then
        service=${pid#/proc/}
    fi
done
[[ -n "${service:-}" ]] || fail "the service does not run"
[[ "$(profile "${service}")" == "media_fetcher (enforce)" ]] || fail "service runs as $(profile "${service}")"
echo "ok: the service runs as media_fetcher (enforce)"
[[ "$(stat -c %U "/proc/${service}")" == fetcher ]] || fail "service runs as user $(stat -c %U "/proc/${service}")"
echo "ok: the service runs as user fetcher"
[[ "$(stat -c %U /data/jobs)" == fetcher ]] || fail "/data/jobs belongs to $(stat -c %U /data/jobs)"
echo "ok: the jobs folder belongs to fetcher"

mkdir -p /tmp/www
ffmpeg -v error -y -f lavfi -i sine=d=1 /tmp/www/a.m4a || fail "ffmpeg cannot convert under the profile"
echo "ok: ffmpeg converts"
python3 -m http.server 8000 --bind 127.0.0.1 -d /tmp/www > /dev/null 2>&1 &
sleep 1
python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/a.m4a', timeout=2)" \
    || fail "the service's profile has no network"
echo "ok: the service's profile reaches the network"

ffmpeg -v error -re -f lavfi -i sine=d=10 -f null - &
sleep 1
child=$(profile $!)
kill $! 2> /dev/null || true
[[ "${child}" == "media_fetcher//offline (enforce)" ]] || fail "ffmpeg runs as ${child}"
echo "ok: ffmpeg runs as ${child}"

ffprobe -v error -show_entries format=duration http://127.0.0.1:8000/a.m4a > /tmp/probe.log 2>&1 &
probe=$!
sleep 0.2
echo "ffprobe runs as $(profile ${probe} 2> /dev/null || echo gone)"
if wait "${probe}"; then
    cat /tmp/probe.log
    fail "ffprobe reached the network"
fi
out=$(cat /tmp/probe.log)
echo "ok: ffprobe reaches no address (${out})"
if out=$(ffmpeg -v error -y -i http://127.0.0.1:8000/a.m4a /tmp/b.m4a 2>&1); then
    fail "ffmpeg reached the network"
fi
echo "ok: ffmpeg reaches no address (${out})"

python3 - << 'PYTHON' || fail "an uploaded file is not converted under the profile"
import json, subprocess, time, urllib.request
base, headers = "http://127.0.0.1:8099/api/v1", {"Authorization": "Bearer check"}
def ask(path, data=None):
    request = urllib.request.Request(base + path, data=data, headers=headers)
    return urllib.request.urlopen(request, timeout=10).read()
def run(name, query):
    job = json.loads(ask("/files?" + query, open(name, "rb").read()))["id"]
    for _ in range(100):
        state = json.loads(ask("/jobs/" + job))
        if state["state"] in ("done", "failed"):
            return job, state
        time.sleep(0.2)
    raise SystemExit("the conversion does not end")
job, state = run("/tmp/www/a.m4a", "kind=audio&format=mp3&title=Check")
assert state["state"] == "done" and state["title"] == "Check", state
assert len(ask(f"/jobs/{job}/file")) == state["size"] > 1000
# Real ffmpeg: Ogg's tags survive, and opus takes a film's 5.1(side)
def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=d=2", *args], check=True)
ffmpeg("-metadata", "title=Tagged", "/tmp/tags.ogg")
ffmpeg("-af", "aformat=channel_layouts=5.1(side)", "-c:a", "ac3", "/tmp/film.mkv")
job, state = run("/tmp/tags.ogg", "kind=audio&format=mp3")
assert state["state"] == "done" and state["title"] == "Tagged", state
assert b"Tagged" in ask(f"/jobs/{job}/file")[:1000]
job, state = run("/tmp/film.mkv", "kind=audio&format=opus")
assert state["state"] == "done", state
# A playlist that names another file is refused as such
open("/tmp/list", "w").write("ffconcat version 1.0\nfile /tmp/www/a.m4a\n")
job, state = run("/tmp/list", "kind=audio&format=mp3")
assert state["state"] == "failed" and state["error"]["code"] == "unsupported_file", state
PYTHON
echo "ok: an uploaded file is converted, a playlist refused"

[[ "$(deno eval 'console.log(6 * 7)')" == "42" ]] || fail "Deno does not run under the profile"
echo "ok: Deno runs JavaScript"
if out=$(deno eval --allow-net 'await fetch("http://127.0.0.1:8000/a.m4a")' 2>&1); then
    fail "Deno reached the network"
fi
echo "ok: Deno reaches no address"
INSIDE

echo "--- no denial from the start to a regular stop"
docker stop -t 20 "${cid}" > /dev/null
# Left out, with the reason: the test's own shell reads the label of ffmpeg
# and ffprobe (/proc/<pid>/attr/current) for the checks above, which the
# kernel counts as reading the child profile's process; the service never does
found=$(denials "${PROFILE}" "${start}" \
    | grep -vE 'operation="ptrace".*comm="bash".*requested_mask="read".*peer="'"${PROFILE}"'//offline"' || true)
if [[ -n "${found}" ]]; then
    echo "${found}"
    echo "FAILED: the kernel denied the profile ${PROFILE} the above"
    exit 1
fi
echo "ok: no DENIED line for ${PROFILE}"
# The child profile: the network denials of ffprobe, ffmpeg and Deno above are
# what it is for (class net, an inet or inet6 socket); anything else fails
# Left out, with the reason: Deno tries to create its cache under $HOME and
# runs without one ("Deno runs JavaScript" above); in the app it runs as user
# fetcher, who may not write to /root anyway
offline=$(denials "${PROFILE}//offline" "${start}" \
    | grep -vE 'operation="mkdir".*name="/root/\.cache/".*comm="(deno|tokio-rt-worker)".*requested_mask="c"' || true)
wanted=$(grep 'class="net"' <<< "${offline}" | grep -E 'family="inet6?"' || true)
unwanted=$(grep -vxF -f <(printf '%s\n' "${wanted}") <<< "${offline}" | grep . || true)
if [[ -n "${unwanted}" ]]; then
    echo "${unwanted}"
    echo "FAILED: the kernel denied the child profile ${PROFILE}//offline more than the network"
    exit 1
fi
[[ -n "${wanted}" ]] || { echo "FAILED: no network denial logged for ${PROFILE}//offline"; exit 1; }
echo "${wanted}" | head -n 5
echo "ok: ${PROFILE}//offline was denied the network only ($(wc -l <<< "${wanted}") lines)"

echo "--- proof: a copy of the profile without writing /data"
grep -vxF "${NEEDED_RULE}" media_fetcher/apparmor.txt \
    | sed "s/^profile ${PROFILE} /profile ${NEGATIVE} /" > "${work}/negative.txt"
if [[ $(($(wc -l < media_fetcher/apparmor.txt) - $(wc -l < "${work}/negative.txt"))) != 1 ]] ||
    ! grep -q "^profile ${NEGATIVE} " "${work}/negative.txt"; then
    echo "FAILED: the copy of the profile is not as expected"
    exit 1
fi
start=$(sudo dmesg | wc -l)
sudo apparmor_parser -r -W "${work}/negative.txt"
sudo rm -rf "${data:?}/jobs"
negative=$(docker run -d --security-opt "apparmor=${NEGATIVE}" -v "${data}:/data" "${image}")
if answers "${negative}" 20; then
    echo "FAILED: the app works without the rule"
    exit 1
fi
echo "ok: the app does not answer without the rule"
found=$(denials "${NEGATIVE}" "${start}")
[[ -n "${found}" ]] || { echo "FAILED: no DENIED line without the rule: the check would miss a missing right"; exit 1; }
echo "${found}" | head -n 5
echo "ok: a missing right shows up as DENIED"
echo "All AppArmor checks passed."
