#!/bin/bash
# shellcheck disable=SC2016  # wait_for conditions are single-quoted and eval-ed later, on purpose
# Runs INSIDE the image (tests/test-image.sh). The repository's tests/ folder is mounted at /t
# and scripts/ at /s.
set -uo pipefail
export LC_ALL=C

pass=0
fail=0
check() { # description, expected, actual
  if [ "$2" = "$3" ]; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    printf 'FAIL %s\n  expected: [%s]\n  actual:   [%s]\n' "$1" "$2" "$3"
  fi
}
status() { "$@" >/dev/null 2>&1; echo $?; }
wait_for() {
  local _
  for _ in $(seq 1 $(($2 * 5))); do
    eval "$1" && return 0
    sleep 0.2
  done
  return 1
}

# --- What the scripts need is in the image -----------------------------------------------------
for tool in steamcmd python3 wine wineboot wineserver pgrep pkill tail tar; do
  check "${tool} is installed" "0" "$(status command -v "${tool}")"
done
check "wine is the pinned build" "0" "$(status bash -c 'wine --version | grep -q "wine-10.0"')"
check "and it has fsync" "0" "$(status bash -c 'wine --version | grep -q "Fsync"')"
check "flux-abiotic is on the PATH" "0" "$(status command -v flux-abiotic)"
check "flux-abiotic starts (usage)" "64" "$(status flux-abiotic)"
for script in flux-entrypoint.sh flux-lib.sh; do
  check "${script} parses" "0" "$(status bash -n "/opt/flux/${script}")"
done
check "the image's scripts are the repository's" "0" "$(status diff -r --exclude=__pycache__ /s /opt/flux)"
check "the unit tests pass with the image's Python" "0" "$(status bash -c 'cd /tmp && rm -rf repo && mkdir repo && cp -r /s repo/scripts && cp -r /t repo/tests && cd repo && ./tests/test-flux.sh')"

# --- The supervisor, around a stand-in Steam and a stand-in server -----------------------------
# steamcmd "installs" the exe (the first call fails with "Missing configuration" like a fresh
# SteamCMD does); wine runs a stand-in that behaves like the server where it matters: it answers
# A2S on the query port, autosaves, and ends AT ONCE on SIGINT without saving.
mkdir -p /usr/local/bin /opt/standin
cat >/usr/local/bin/steamcmd <<'STUB'
#!/bin/bash
dir=""
for a in "$@"; do [ "${prev:-}" = "+force_install_dir" ] && dir="$a"; prev="$a"; done
echo "$*" >>/tmp/steamcmd-calls
[ -n "${dir}" ] || exit 0
if [ ! -f /tmp/.first-failed ]; then touch /tmp/.first-failed; echo "ERROR! Failed to install app '2857200' (Missing configuration)"; exit 8; fi
# Like SteamCMD: an installed build is updated from its manifest in the depot cache; without it the
# manifest is asked of Steam, which refuses any build but the public one (/tmp/standin-build).
acf="${dir}/steamapps/appmanifest_2857200.acf"
steam="${HOME}/.local/share/Steam"
public="$(cat /tmp/standin-build 2>/dev/null || echo 100)"
installed="$(awk -F'"' '$2 == "buildid" { print $4 }' "${acf}" 2>/dev/null)"
if [ -n "${installed}" ] && [ "${installed}" != "${public}" ] && [ ! -f "${steam}/depotcache/2857201_${installed}.manifest" ]; then
  mkdir -p "${steam}/logs"
  echo "[now] CDepotDownloadMgr::BYldRequestDepotManifest(App: 2857200, Depot: 2857201, Manifest: ${installed}, branch: ): Failed to get manifest request code, 'Access Denied'" >>"${steam}/logs/content_log.txt"
  echo "Error! App '2857200' state is 0x6 after update job."
  exit 8
fi
mkdir -p "${dir}/steamapps" "${dir}/AbioticFactor/Binaries/Win64" "${steam}/depotcache"
: >"${dir}/AbioticFactor/Binaries/Win64/AbioticFactorServer-Win64-Shipping.exe"
printf '"AppState"\n{\n\t"buildid"\t\t"%s"\n}\n' "${public}" >"${acf}"
: >"${steam}/depotcache/2857201_${public}.manifest"
if [ "${installed}" = "${public}" ]; then echo "Success! App '2857200' already up to date."; else echo "Success! App '2857200' fully installed."; fi
STUB
cat >/opt/standin/AbioticFactorServer-Win64-Shipping.exe <<'GAME'
#!/usr/bin/env python3
# Named like the server so the supervisor finds it by its exe name.
import os, re, signal, socket, sys, threading, time
cmd = " ".join(sys.argv[1:])
def arg(name, default=""):
    # Wine hands the game each argv item whole, spaces included (measured with the real server).
    for a in sys.argv[1:]:
        if a.lower().startswith("-%s=" % name.lower()):
            return a.split("=", 1)[1]
    return default
port, qport = int(arg("PORT", "7777")), int(arg("QUERYPORT", "27015"))
world, name, maxp = arg("WorldSaveName", "Cascade"), arg("SteamServerName", "x"), int(arg("MaxServerPlayers", "6"))
saved = "/mnt/abiotic/server/AbioticFactor/Saved/SaveGames/Server/Worlds/%s" % world
# The real server makes the world folder itself, with its first autosave. Not before.
sandbox = os.path.join("/mnt/abiotic/server/AbioticFactor/Saved", arg("SandboxIniPath", "none"))
print("LogInit: Command Line:  " + cmd, flush=True)
print("LogOnlineSession: EOS: EOS_SessionModification_AddAttribute() named (GamePort) with value (%d)" % port, flush=True)
print("sandbox=%s" % (open(sandbox).read().replace("\n", ";") if os.path.exists(sandbox) else "none"), flush=True)
print("env DISPLAY=%s" % os.environ.get("DISPLAY", "unset"), flush=True)
signal.signal(signal.SIGINT, lambda *_: os._exit(0))   # Wine: an immediate ExitProcess, no save
def save():
    os.makedirs(saved, exist_ok=True)
    with open(os.path.join(saved, "WorldSave_Facility.sav"), "w") as f:
        f.write("save %s %f\n" % (world, time.time()))
def saver():
    while True:
        # While /tmp/standin-saving exists the "game" is mid-autosave: it keeps the file changing.
        if os.path.exists("/tmp/standin-saving"):
            save()
        time.sleep(0.3)
threading.Thread(target=saver, daemon=True).start()
def cs(s): return s.encode() + b"\0"
info = b"\xff\xff\xff\xffI\x11" + cs(name) + cs("") + cs("AbioticFactor") + cs("Abiotic Factor") + b"\0\0" + bytes([0, maxp, 0]) + b"dw\0\0" + cs("1.0.0.6")
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
time.sleep(float(os.environ.get("STANDIN_BOOT", "1.5")))   # the real one needs ~8 s
sock.bind(("0.0.0.0", qport))
print("Session short code: TEST", flush=True)
while True:
    data, addr = sock.recvfrom(1024)
    if data.startswith(b"\xff\xff\xff\xffTSource Engine Query"):
        sock.sendto(info, addr)
    elif data.startswith(b"\xff\xff\xff\xffU"):
        sock.sendto(b"\xff\xff\xff\xffD\x00", addr)
GAME
chmod +x /usr/local/bin/steamcmd /opt/standin/AbioticFactorServer-Win64-Shipping.exe
cat >/usr/local/bin/wine <<'STUB'
#!/bin/bash
exec /opt/standin/"$1" "${@:2}"
STUB
chmod +x /usr/local/bin/wine
cat >/usr/local/bin/wineboot <<'STUB'
#!/bin/bash
mkdir -p "${WINEPREFIX}/drive_c"
STUB
chmod +x /usr/local/bin/wineboot
export PATH="/usr/local/bin:${PATH}"

data=/mnt/abiotic/data
srv=/mnt/abiotic/server
export FLUX_RESTART_BACKOFF=1 FLUX_UPDATE_CHECK_MINUTES=0 ABIOTIC_SERVER_NAME="Image Test" ABIOTIC_MAX_PLAYERS=4 \
  ABIOTIC_GAME_PORT=31000 ABIOTIC_QUERY_PORT=31001 ABIOTIC_PASSWORD=hunter2 ABIOTIC_SANDBOX_JSON='{"GameDifficulty": 2}'
/opt/flux/flux-entrypoint.sh >/tmp/entry.log 2>&1 &
entry=$!
check "the server comes up (answers A2S)" "0" "$(status wait_for 'grep -q "\"running\"" ${data}/flux/state.json 2>/dev/null' 40)"
check "a fresh SteamCMD's first failure is retried without validate" "0" "$(grep -c validate /tmp/steamcmd-calls)"
check "and it took two calls" "2" "$(wc -l </tmp/steamcmd-calls)"
check "the Wine prefix is made on the install volume" "0" "$(status test -d "${srv}/flux-wine/drive_c")"
check "no virtual display is started" "1" "$(status pgrep -x Xvfb)"
check "and the server gets none" "1" "$(grep -c 'env DISPLAY=unset' /tmp/entry.log)"
check "the sandbox options are on the data volume" "0" "$(status test -f "${data}/SaveGames/Server/Sandbox/Cascade.ini")"
check "and no world folder is made before the game makes one" "1" "$(status test -e "${data}/SaveGames/Server/Worlds/Cascade")"
check "through the link" "${data}/SaveGames" "$(readlink "${srv}/AbioticFactor/Saved/SaveGames")"
check "the game saw the sandbox file" "1" "$(grep -c 'sandbox=\[SandboxSettings\];GameDifficulty=2' /tmp/entry.log)"
check "the name reached the server whole" "Image Test" "$(flux-abiotic status | python3 -c 'import json,sys;print(json.load(sys.stdin)["serverName"])')"
check "A2S says the same" "Image Test" "$(python3 -c '
import sys; sys.path.insert(0, "/opt/flux"); import fluxabiotic
print(fluxabiotic.query(31001)[0]["name"])')"
check "the ports are the environment's" "31000 31001" "$(flux-abiotic status | python3 -c 'import json,sys;d=json.load(sys.stdin)["ports"];print(d["game"],d["query"])')"
check "the container log has no EOS attribute dumps" "0" "$(grep -c 'EOS_SessionModification_AddAttribute' /tmp/entry.log)"
check "but the game's lines reach it" "1" "$(grep -c 'Session short code: TEST' /tmp/entry.log)"
check "the password is not in the container log" "0" "$(grep -c hunter2 /tmp/entry.log)"
check "nor in flux.log" "0" "$(grep -c hunter2 "${srv}/flux-logs/flux.log")"
check "but it reached the game" "1" "$(grep -c -- '-ServerPassword=hunter2' "${srv}/flux-logs/current.log")"
check "the game log is on the install volume" "0" "$(status test -s "${srv}/flux-logs/current.log")"

# A stop waits for an autosave in progress, then ends the server inside Docker's 10 seconds.
touch /tmp/standin-saving
( sleep 2; rm -f /tmp/standin-saving ) &
sleep 0.5
start="$(date +%s.%N)"
flux-abiotic set-settings '{"world": "Second"}' >/dev/null
flux-abiotic restart >/dev/null
check "a panel restart starts again on the new world" "0" "$(status wait_for '[ "$(flux-abiotic status | python3 -c "import json,sys;d=json.load(sys.stdin);print(d[\"state\"],d[\"generation\"],d[\"world\"])")" = "running 2 Second" ]' 40)"
took="$(python3 -c "import time;print(time.time()-$start)")"
check "the restart waited for the autosave (it took over 2 s)" "1" "$(python3 -c "print(1 if $took > 2.0 else 0)")"
check "the restart was not counted as a crash" "0" "$(grep -c 'restarts within' /tmp/entry.log)"
check "an up-to-date install is not retried" "0" "$(grep -c 'steamcmd failed' /tmp/entry.log | awk '{print ($1 > 1) ? 1 : 0}')"

# A restore through the panel's command.
wait_for 'grep -q "\"running\"" ${data}/flux/state.json' 20
flux-abiotic backup "test" force >/dev/null
backup="$(flux-abiotic backups | python3 -c 'import json,sys;print(json.load(sys.stdin)["backups"][0]["name"])')"
rm -rf "${data}/SaveGames/Server/Worlds/Cascade"
check "restore restarts the running server" "True" "$(flux-abiotic restore "${backup}" | python3 -c 'import json,sys;print(json.load(sys.stdin)["restarting"])')"
check "and the third start has the world back" "0" "$(status wait_for '[ "$(flux-abiotic status | python3 -c "import json,sys;print(json.load(sys.stdin)[\"generation\"])")" = 3 ] && test -f ${data}/SaveGames/Server/Worlds/Cascade/WorldSave_Facility.sav' 40)"

# A crash: restarted in place.
wait_for 'grep -q "\"running\"" ${data}/flux/state.json' 20
pkill -KILL -f '[A]bioticFactorServer-Win64-Shipping\.exe'
check "a crashed server is started again" "0" "$(status wait_for '[ "$(flux-abiotic status | python3 -c "import json,sys;d=json.load(sys.stdin);print(d[\"state\"],d[\"generation\"])")" = "running 4" ]' 40)"

# A stop from Docker.
wait_for 'grep -q "\"running\"" ${data}/flux/state.json' 20
start="$(date +%s)"
kill -TERM "${entry}"
check "a stop ends the supervisor" "0" "$(status wait_for '! kill -0 ${entry} 2>/dev/null' 20)"
check "inside Docker's 10 seconds" "0" "$(status test $(($(date +%s) - start)) -le 6)"
check "and says stopped" "stopped" "$(python3 -c 'import json;print(json.load(open("'"${data}"'/flux/state.json"))["state"])')"
check "nothing of the server is left" "1" "$(status pgrep -f '[A]bioticFactorServer-Win64-Shipping\.exe')"

# A port the server cannot use is not a crash: the state says what to change and nothing restarts.
ABIOTIC_GAME_PORT=80 /opt/flux/flux-entrypoint.sh >/tmp/entry2.log 2>&1 &
entry2=$!
check "a bad port gives the needs-fix state" "0" "$(status wait_for 'grep -q "needs-fix" ${data}/flux/state.json 2>/dev/null' 20)"
check "that names the variable" "1" "$(grep -c 'ABIOTIC_GAME_PORT=80' ${data}/flux/state.json)"
check "and keeps the supervisor alive" "0" "$(status kill -0 ${entry2})"
kill -TERM "${entry2}"
check "a stop ends it" "0" "$(status wait_for '! kill -0 ${entry2} 2>/dev/null' 10)"

# --- Steam updates: the depot cache lives on the install volume ----------------------------------
# One container start: until the server runs, then a stop. $1 = the log.
start_once() {
  /opt/flux/flux-entrypoint.sh >"$1" 2>&1 &
  local pid=$!
  wait_for 'grep -q "server is up" '"$1" 40
  kill -TERM "${pid}"
  wait_for '! kill -0 '"${pid}"' 2>/dev/null' 20
}
acf="${srv}/steamapps/appmanifest_2857200.acf"
check "SteamCMD's depot cache is on the install volume" "${srv}/flux-steam/depotcache" "$(readlink "${HOME}/.local/share/Steam/depotcache")"
check "with the installed build's manifest" "0" "$(status test -f "${srv}/flux-steam/depotcache/2857201_100.manifest")"
# A new container (SteamCMD's own folder starts empty) and a new build on Steam.
rm -rf "${HOME}/.local/share/Steam/depotcache"
echo 200 >/tmp/standin-build
: >/tmp/steamcmd-calls
start_once /tmp/entry3.log
check "a new container updates from the kept cache" "200" "$(awk -F'"' '$2 == "buildid" { print $4 }' "${acf}")"
check "in one SteamCMD call" "1" "$(wc -l </tmp/steamcmd-calls)"
# An install whose cache is gone: Steam refuses its manifest, and the update goes on without it.
rm -f "${srv}/flux-steam/depotcache"/*
echo 300 >/tmp/standin-build
: >/tmp/steamcmd-calls
start_once /tmp/entry4.log
check "an install without its cached manifest still updates" "300" "$(awk -F'"' '$2 == "buildid" { print $4 }' "${acf}")"
check "on the second call" "2" "$(wc -l </tmp/steamcmd-calls)"
check "which does not validate" "0" "$(grep -c validate /tmp/steamcmd-calls)"
check "the log names the refused build" "1" "$(grep -c 'Steam refused the manifest of build 200' /tmp/entry4.log)"
check "and nothing is left aside" "1" "$(status test -e "${acf}.pre-fresh")"
# Steam refuses and the update then fails for another reason: the install keeps its appmanifest.
rm -f "${srv}/flux-steam/depotcache"/*
echo 400 >/tmp/standin-build
mv /usr/local/bin/steamcmd /usr/local/bin/steamcmd.real
cat >/usr/local/bin/steamcmd <<'STUB'
#!/bin/bash
for a in "$@"; do [ "${prev:-}" = "+force_install_dir" ] && dir="$a"; prev="$a"; done
[ -n "${dir:-}" ] && [ ! -f "${dir}/steamapps/appmanifest_2857200.acf" ] && { echo "Error! App '2857200' state is 0x202 after update job."; exit 8; }
exec /usr/local/bin/steamcmd.real "$@"
STUB
chmod +x /usr/local/bin/steamcmd
start_once /tmp/entry5.log
check "a failed update keeps the install's appmanifest" "300" "$(awk -F'"' '$2 == "buildid" { print $4 }' "${acf}")"
check "and the server starts on it" "1" "$(grep -c 'starting the build already installed' /tmp/entry5.log)"
# A container stopped in the middle of that install: the next start puts the old build's record back.
mv "${acf}" "${acf}.pre-fresh"
start_once /tmp/entry6.log
check "a stop during the install over the top keeps the build's record" "300" "$(awk -F'"' '$2 == "buildid" { print $4 }' "${acf}")"
mv -f /usr/local/bin/steamcmd.real /usr/local/bin/steamcmd

# --- flux.log is local; the banner ----------------------------------------------------------------
check "flux.log is on the install volume" "0" "$(status test -s "${srv}/flux-logs/flux.log")"
check "and not on the synced data volume" "1" "$(status test -e "${data}/flux/flux.log")"
check "the banner is in the container output" "0" "$(status grep -q 'Abiotic Factor server image by FluxCloud - https://runonflux.com' /tmp/entry.log)"
check "and in flux.log" "0" "$(status grep -q 'Host this and 30+ other games in one click: https://runonflux.com/games' "${srv}/flux-logs/flux.log")"
check "at the container start and again for each generation" "1" "$([ "$(grep -c 'server image by FluxCloud' /tmp/entry.log)" -ge 2 ] && echo 1 || echo 0)"

printf '\n%d passed, %d failed\n' "${pass}" "${fail}"
[ "${fail}" = "0" ] || { echo '--- entrypoint log'; cat /tmp/entry.log; exit 1; }
