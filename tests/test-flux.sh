#!/bin/bash
# Unit tests: the pure decisions in flux-lib.sh and fluxabiotic.py's file handling. No Docker, no
# Steam, no Wine, no game. Run from the repository root.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
export TZ=UTC

# shellcheck source=scripts/flux-lib.sh
FLUX_LOG="" source scripts/flux-lib.sh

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
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

# --- Inputs ------------------------------------------------------------------------------------
check "7777 is a port" "7777" "$(flux_port 7777 1)"
check "empty takes the default" "27015" "$(flux_port '' 27015)"
check "a leading zero is not octal" "9700" "$(flux_port 09700 1)"
check "port 80 is refused" "1" "$(status flux_port 80 1)"
check "a word is not a port" "1" "$(status flux_port abc 1)"
check "distinct ports" "0" "$(status flux_ports_distinct 7777 27015)"
check "a port used twice" "1" "$(status flux_ports_distinct 7777 7777)"
check "restart time 5:00" "05:00" "$(flux_restart_time 5:00)"
check "restart time off" "" "$(flux_restart_time off)"
check "restart time 24:00 refused" "1" "$(status flux_restart_time 24:00)"
# 2026-10-11 12:00 UTC = 1791720000
check "next 05:00 after noon is tomorrow" "$((1791720000 - 43200 + 86400 + 18000))" "$(flux_next_daily 1791720000 05:00)"
check "next 13:30 after noon is today" "$((1791720000 + 5400))" "$(flux_next_daily 1791720000 13:30)"
check "the wine path of a folder" 'Z:\mnt\abiotic\data\SaveGames' "$(flux_wine_path /mnt/abiotic/data/SaveGames)"
check "the game is found by its exe name" "AbioticFactorServer-Win64-Shipping.exe" "$(printf 'x\nAbioticFactorServer-Win64-Shipping.exe -log -newconsole\n' | grep -o -E "${FLUX_GAME_PATTERN}")"
check "and pgrep's own command line is not" "1" "$(status bash -c "echo 'pgrep -f ${FLUX_GAME_PATTERN}' | grep -q -E '${FLUX_GAME_PATTERN}'")"

# --- Restart budget ----------------------------------------------------------------------------
check "old restarts drop out of the window" "950 990" "$(flux_restarts_in_window 1000 100 800 950 990)"
check "a crash counts" "0" "$(status flux_restart_counts 'the server ended on its own (exit 139)')"
check "a game update does not count" "1" "$(status flux_restart_counts 'planned: game update 1 -> 2')"
check "a panel restart does not count" "1" "$(status flux_restart_counts 'requested: from the panel')"
check "prune keeps the newest" "c d" "$(flux_files_to_prune 2 a b c d | tr '\n' ' ' | sed 's/ $//')"
check "marker notbefore" "123" "$(printf 'x\nnotbefore=123\n' >"${tmp}/m"; flux_marker_not_before "${tmp}/m")"
check "marker without notbefore" "0" "$(printf 'x\n' >"${tmp}/m"; flux_marker_not_before "${tmp}/m")"

# --- Steam: the depot cache and a refused manifest ---------------------------------------------
denial="[2026-12-19 02:04:52] CDepotDownloadMgr::BYldRequestDepotManifest(App: 2857200, Depot: 2857201, Manifest: 992661325890226997, branch: ): Failed to get manifest request code, 'Access Denied'"
check "a refused manifest of the app is seen" "0" "$(status flux_manifest_denied 2857200 <<<"${denial}")"
check "one of another app is not" "1" "$(status flux_manifest_denied 228980 <<<"${denial}")"
check "a failure without the refusal is not" "1" "$(status flux_manifest_denied 2857200 <<<"[x] AppID 2857200 update canceled : Failed downloading 1 manifests (No connection)")"
check "an empty log is not" "1" "$(status flux_manifest_denied 2857200 </dev/null)"
mkdir -p "${tmp}/steam/depotcache"
echo m >"${tmp}/steam/depotcache/2857201_1.manifest"
check "the depot cache is linked to the install volume" "0" "$(status flux_link_depotcache "${tmp}/steam/depotcache" "${tmp}/srv/flux-depotcache")"
check "as a link" "${tmp}/srv/flux-depotcache" "$(readlink "${tmp}/steam/depotcache")"
check "keeping the manifests it held" "m" "$(cat "${tmp}/srv/flux-depotcache/2857201_1.manifest")"
check "linking again changes nothing" "0" "$(status flux_link_depotcache "${tmp}/steam/depotcache" "${tmp}/srv/flux-depotcache")"
rm -rf "${tmp}/steam"
check "a new container's missing cache is linked too" "0" "$(status flux_link_depotcache "${tmp}/steam/depotcache" "${tmp}/srv/flux-depotcache")"
check "and finds the manifests on the volume" "m" "$(cat "${tmp}/steam/depotcache/2857201_1.manifest")"
check "the size of a missing file is 0" "0" "$(flux_file_size "${tmp}/none")"
check "the size of a file" "2" "$(flux_file_size "${tmp}/srv/flux-depotcache/2857201_1.manifest")"

# --- Log noise and passwords -------------------------------------------------------------------
check "EOS attribute dumps are noise" "0" "$(status flux_noise <<<"LogOnlineSession: EOS: EOS_SessionModification_AddAttribute() named (GamePort) with value (7777)")"
check "static mesh housekeeping is noise" "0" "$(status flux_noise <<<"LogStaticMesh: Loading a staticmesh component that is flag with override vertex color buffer")"
check "pak mounting is noise" "0" "$(status flux_noise <<<"LogPakFile: Display: Mounting pak file ../../../AbioticFactor/Content/Paks/pakchunk0-WindowsServer.pak.")"
check "blank lines are noise" "0" "$(status flux_noise <<<"   ")"
check "a session line is not noise" "1" "$(status flux_noise <<<"LogAbiotic: Warning: Session short code: LXDSR")"
check "an autosave is not noise" "1" "$(status flux_noise <<<"LogSaveWorld: Display: Finished autosaving")"
check "passwords are redacted" 'LogInit: Command Line:  -log -ServerPassword=*** -SteamServerName=X -AdminPassword=***' "$(echo 'LogInit: Command Line:  -log -ServerPassword=hunter2 -SteamServerName=X -AdminPassword="a"' | flux_redact)"

# --- Steam builds ------------------------------------------------------------------------------
printf '"AppState"\n{\n\t"appid"\t\t"2857200"\n\t"buildid"\t\t"24343458"\n}\n' >"${tmp}/manifest.acf"
check "installed build" "24343458" "$(flux_installed_build "${tmp}/manifest.acf")"
check "public build from app_info" "24400000" "$(printf '%s\n' '"2857200"' '{' '"depots"' '{' '"branches"' '{' '"public"' '{' '"buildid"		"24400000"' '}' | flux_public_build)"

# --- fluxabiotic.py ----------------------------------------------------------------------------
data="${tmp}/data"
server="${tmp}/server"
mkdir -p "${server}/steamapps"
cp "${tmp}/manifest.acf" "${server}/steamapps/appmanifest_2857200.acf"
abiotic() { # VAR=value... command args: fluxabiotic.py with exactly these variables
  local vars=()
  while [[ "${1:-}" == *=* ]]; do vars+=("$1"); shift; done
  env -i PATH="${PATH}" HOME="${tmp}" FLUX_DATA_DIR="${data}" FLUX_SERVER_DIR="${server}" \
    FLUX_RESTART_MARKER="${tmp}/restart-marker" "${vars[@]}" python3 scripts/fluxabiotic.py "$@"
}
jget() { python3 -c 'import json,sys
d=json.load(sys.stdin)
for k in sys.argv[1].split("."):
    d=d[int(k)] if isinstance(d,list) else d[k]
print(d if not isinstance(d,(dict,list)) else json.dumps(d))' "$1"; }
sbx() { sed -n "s/^$1=//p" "${data}/SaveGames/Server/Sandbox/${2:-Cascade}.ini"; }
saved="${server}/AbioticFactor/Saved"

abiotic apply >"${tmp}/apply.out"
check "apply links the game's SaveGames to the data volume" "${data}/SaveGames" "$(readlink "${saved}/SaveGames")"
check "and makes NO world folder (the game calls one without a save corrupt)" "1" "$(status test -d "${data}/SaveGames/Server/Worlds/Cascade")"
check "and an Admin.ini without the game's placeholders" "0" "$(status test -f "${data}/SaveGames/Server/Admin.ini")"
check "the default launch line" "-log -newconsole -useperfthreads -PORT=7777 -QUERYPORT=27015 -MaxServerPlayers=6 -SteamServerName=Abiotic Factor Server -WorldSaveName=Cascade" "$(abiotic args | tr '\n' ' ' | sed 's/ $//')"
check "the state records the ports" "7777 27015" "$(jget gamePort <"${data}/flux/state.json") $(jget queryPort <"${data}/flux/state.json")"

P=(ABIOTIC_GAME_PORT=31000 ABIOTIC_QUERY_PORT=31001)
abiotic "${P[@]}" ABIOTIC_SERVER_NAME="Lab One" ABIOTIC_MAX_PLAYERS=12 ABIOTIC_PASSWORD=pw1 ABIOTIC_ADMIN_PASSWORD=adm ABIOTIC_WORLD=Lab ABIOTIC_PLATFORM=pc apply >/dev/null
check "env sets the launch line" "-log -newconsole -useperfthreads -PORT=31000 -QUERYPORT=31001 -MaxServerPlayers=12 -SteamServerName=Lab One -WorldSaveName=Lab -ServerPassword=pw1 -AdminPassword=adm -PlatformLimited=PC" "$(abiotic "${P[@]}" args | tr '\n' ' ' | sed 's/ $//')"
check "a name with spaces and symbols is ONE argument, unquoted (Wine quotes it)" "-SteamServerName=Ünï & Co; it's" "$(abiotic "${P[@]}" set-settings '{"serverName":"Ünï & Co; it'"'"'s"}' >/dev/null; abiotic "${P[@]}" args | grep SteamServerName)"
abiotic "${P[@]}" set-settings '{"serverName": "Panel Name", "maxPlayers": 8}' >/dev/null
abiotic "${P[@]}" ABIOTIC_SERVER_NAME="Lab One" ABIOTIC_MAX_PLAYERS=12 apply >/dev/null
check "a changed env value applies once (it differs from the last one applied)" "Panel Name 8" "$(abiotic settings | jget settings.serverName) $(abiotic settings | jget settings.maxPlayers)"
abiotic "${P[@]}" ABIOTIC_SERVER_NAME="Lab Two" ABIOTIC_MAX_PLAYERS=12 apply >/dev/null
check "a changed env value applies" "Lab Two 8" "$(abiotic settings | jget settings.serverName) $(abiotic settings | jget settings.maxPlayers)"
check "an empty env value leaves the setting" "Lab Two" "$(abiotic "${P[@]}" ABIOTIC_SERVER_NAME= apply >/dev/null; abiotic settings | jget settings.serverName)"
check "ports that clash are refused" "2" "$(status abiotic ABIOTIC_GAME_PORT=31000 ABIOTIC_QUERY_PORT=31000 apply)"
check "a port below 1024 is refused" "2" "$(status abiotic ABIOTIC_GAME_PORT=80 apply)"
check "the refusal names the variable" "1" "$(abiotic ABIOTIC_GAME_PORT=80 apply | grep -c 'ERROR ABIOTIC_GAME_PORT=80')"
check "a word is not a port" "2" "$(status abiotic ABIOTIC_QUERY_PORT=abc apply)"
check "args refuses what apply refuses" "2" "$(status abiotic ABIOTIC_GAME_PORT=80 args)"
abiotic "${P[@]}" apply >/dev/null

# Settings, validated.
check "players above 24 are refused" "1" "$(status abiotic set-settings '{"maxPlayers": 25}')"
check "and says which" "must be from 1 to 24" "$(abiotic set-settings '{"maxPlayers": 25}' | jget fields.maxPlayers)"
check "24 is the game's maximum and accepted" "0" "$(status abiotic set-settings '{"maxPlayers": 24}')"
check "players above 6 are not capped" "24" "$(abiotic settings | jget settings.maxPlayers)"
check "an unknown key is refused" "1" "$(status abiotic set-settings '{"Foo": 1}')"
check "ports are not the panel's" "1" "$(status abiotic set-settings '{"gamePort": 1234}')"
check "a quote in the name is refused" "1" "$(status abiotic set-settings '{"serverName": "a\"b"}')"
check "a space in a password is refused" "1" "$(status abiotic set-settings '{"password": "a b"}')"
check "a bad world name is refused" "1" "$(status abiotic set-settings '{"world": "../x"}')"
check "a bad platform is refused" "1" "$(status abiotic set-settings '{"platformLimited": "Switch"}')"
check "Crossplay means no limit" "0" "$(abiotic set-settings '{"platformLimited": "Crossplay"}' >/dev/null; abiotic args | grep -c PlatformLimited)"
check "PS5 crossplay limit" "Playstation" "$(abiotic set-settings '{"platformLimited": "playstation"}' >/dev/null; abiotic settings | jget settings.platformLimited)"
check "an empty platform removes the limit" "0" "$(abiotic set-settings '{"platformLimited": ""}' >/dev/null; abiotic args | grep -c PlatformLimited)"
check "extra args are appended, -NOSTEAM never" "-FooBar -Baz=1" "$(abiotic ABIOTIC_EXTRA_ARGS='-FooBar -NOSTEAM -Baz=1' args | tail -2 | tr '\n' ' ' | sed 's/ $//')"
check "perf threads can be turned off" "0" "$(abiotic ABIOTIC_PERF_THREADS=false args | grep -c useperfthreads)"
check "settings lists the rules" "24" "$(abiotic settings | jget rules.launch.maxPlayers.max)"

# Sandbox options.
check "no sandbox file by default" "1" "$(status test -e "${data}/SaveGames/Server/Sandbox/Cascade.ini")"
check "and no -SandboxIniPath" "0" "$(abiotic args | grep -c SandboxIniPath)"
abiotic set-settings '{"world": "Cascade"}' >/dev/null
abiotic set-sandbox '{"GameDifficulty": 2, "EnemySpawnRate": "1.5", "HardcoreMode": "true"}' >/dev/null
check "a sandbox int" "2" "$(sbx GameDifficulty)"
check "a sandbox float" "1.5" "$(sbx EnemySpawnRate)"
check "a sandbox bool as the game spells it" "True" "$(sbx HardcoreMode)"
check "the section header" "[SandboxSettings]" "$(head -1 "${data}/SaveGames/Server/Sandbox/Cascade.ini")"
check "the game is pointed at the file, relative to its Saved folder" "-SandboxIniPath=SaveGames/Server/Sandbox/Cascade.ini" "$(abiotic args | grep SandboxIniPath)"
check "the world folder was not made for it" "1" "$(status test -e "${data}/SaveGames/Server/Worlds/Cascade")"
check "an out-of-range option is refused" "1" "$(status abiotic set-sandbox '{"GameDifficulty": 4}')"
check "an unknown option is refused" "1" "$(status abiotic set-sandbox '{"Nope": 1}')"
check "and a refusal changes nothing" "2" "$(abiotic set-sandbox '{"GameDifficulty": 3, "Nope": 1}' >/dev/null; sbx GameDifficulty)"
abiotic set-sandbox '{"EnemySpawnRate": null}' >/dev/null
check "null removes an option (the game's default)" "" "$(sbx EnemySpawnRate)"
check "the others stay" "2" "$(sbx GameDifficulty)"
abiotic "${P[@]}" ABIOTIC_SANDBOX_JSON='{"DayNightCycleState": 1, "Nope": 3, "WeatherFrequency": 9}' apply >"${tmp}/env.out"
check "env sandbox is applied" "1" "$(sbx DayNightCycleState)"
check "an unknown env option warns" "1" "$(grep -c 'ABIOTIC_SANDBOX_JSON: Nope' "${tmp}/env.out")"
check "an out-of-range env option warns" "1" "$(grep -c 'WeatherFrequency must be from 1 to 5' "${tmp}/env.out")"
abiotic set-sandbox '{"DayNightCycleState": 2}' >/dev/null
abiotic "${P[@]}" ABIOTIC_SANDBOX_JSON='{"DayNightCycleState": 1, "Nope": 3, "WeatherFrequency": 9}' apply >/dev/null
check "an unchanged env does not undo the panel" "2" "$(sbx DayNightCycleState)"
check "a broken env sandbox is a warning, not a stop" "1" "$(abiotic "${P[@]}" ABIOTIC_SANDBOX_JSON='not json' apply | grep -c 'is not a JSON object')"
abiotic set-settings '{"world":"Other"}' >/dev/null; abiotic "${P[@]}" apply >/dev/null
check "the sandbox is per world" "1" "$(status test -e "${data}/SaveGames/Server/Sandbox/Other.ini")"
abiotic set-settings '{"world": "Cascade"}' >/dev/null
abiotic "${P[@]}" apply >/dev/null

# Admins.
check "admins start empty" "[]" "$(abiotic admins | jget admins)"
abiotic set-admins '{"admins": [{"id": "https://steamcommunity.com/profiles/76561198000000001/", "name": "Bob"}, "76561198000000002"]}' >/dev/null
check "moderators are written one per line, a profile link read" "2" "$(grep -c '^Moderator=7656119' "${data}/SaveGames/Server/Admin.ini")"
check "names come back from the comment above" "Bob" "$(abiotic admins | jget admins.0.name)"
check "a bad id is refused" "1" "$(status abiotic set-admins '{"admins": ["123"]}')"
abiotic "${P[@]}" ABIOTIC_ADMINS="76561198000000003, 76561198000000001" apply >/dev/null
check "ABIOTIC_ADMINS adds, without duplicates" "3" "$(grep -c '^Moderator=7656119' "${data}/SaveGames/Server/Admin.ini")"
check "and says which come from env" "76561198000000003" "$(abiotic ABIOTIC_ADMINS=76561198000000003 admins | jget fromEnv.0)"
printf '[Moderators]\nModerator=ExampleID1\n\n[BannedPlayers]\nBannedPlayer=ExampleBanID1\n' >"${data}/SaveGames/Server/Admin.ini"
abiotic "${P[@]}" apply >/dev/null
check "the game's placeholder Admin.ini is replaced" "0" "$(grep -c ExampleID "${data}/SaveGames/Server/Admin.ini")"
check "and keeps its sections" "2" "$(grep -c '^\[' "${data}/SaveGames/Server/Admin.ini")"

# Worlds.
mkworld() { # name
  mkdir -p "${data}/SaveGames/Server/Worlds/$1"
  printf 'save of %s\n' "$1" >"${data}/SaveGames/Server/Worlds/$1/WorldSave_Facility.sav"
  printf 'meta\n' >"${data}/SaveGames/Server/Worlds/$1/WorldSave_MetaData.sav"
}
mkworld Cascade
mkworld Old
mkdir -p "${data}/SaveGames/Server/Worlds/Hollow"
echo "[SandboxSettings]" >"${data}/SaveGames/Server/Worlds/Hollow/SandboxSettings.ini"
abiotic "${P[@]}" apply >"${tmp}/quar.out"
check "a world folder with no save is moved aside" "1" "$(status test -e "${data}/SaveGames/Server/Worlds/Hollow")"
check "not deleted" "1" "$(find "${data}/flux/unsaved-worlds" -name 'SandboxSettings.ini' | wc -l)"
check "and logged" "1" "$(grep -c 'world folder Hollow has no save' "${tmp}/quar.out")"
check "a world with a save stays" "0" "$(status test -f "${data}/SaveGames/Server/Worlds/Cascade/WorldSave_Facility.sav")"
check "worlds lists them" "Cascade,Old" "$(abiotic worlds | python3 -c 'import json,sys;print(",".join(w["name"] for w in json.load(sys.stdin)["worlds"]))')"
check "with whether a save is there" "True" "$(abiotic worlds | jget worlds.1.hasSave)"
check "the active world" "Cascade" "$(abiotic worlds | jget active)"
check "a bad world name is refused" "1" "$(status abiotic use-world 'a b')"
abiotic use-world Old >/dev/null
check "use-world moves the setting" "Old" "$(abiotic settings | jget settings.world)"
check "the active world cannot be deleted" "1" "$(status abiotic delete-world Old)"
abiotic use-world Cascade >/dev/null
check "another can" "0" "$(status abiotic delete-world Old)"
check "and is gone" "1" "$(status test -d "${data}/SaveGames/Server/Worlds/Old")"
check "after a backup" "1" "$(grep -c 'before deleting world Old' "${data}/flux/backups/index.json")"
mkworld Old
abiotic set-settings '{"world":"Old"}' >/dev/null
abiotic set-sandbox '{"GameDifficulty": 2}' >/dev/null
abiotic use-world Cascade >/dev/null
abiotic delete-world Old >/dev/null 2>&1
check "its sandbox file goes with it" "1" "$(status test -e "${data}/SaveGames/Server/Sandbox/Old.ini")"

# Import and export.
abiotic export-world Cascade "${tmp}/out/cascade.zip" >/dev/null
check "export makes a zip of the folder" "Cascade/WorldSave_Facility.sav" "$(python3 -c 'import zipfile,sys;print(sorted(zipfile.ZipFile(sys.argv[1]).namelist())[0])' "${tmp}/out/cascade.zip")"
cp "${tmp}/out/cascade.zip" "${tmp}/up.zip"
check "import into a name with a world is refused" "1" "$(status abiotic import-world "${tmp}/up.zip" Cascade)"
check "a world folder imports under a new name" "True" "$(abiotic import-world "${tmp}/up.zip" Moved | jget hasSave)"
check "with its files" "WorldSave_Facility.sav" "$(basename "${data}"/SaveGames/Server/Worlds/Moved/*Facility.sav)"
check "the upload is removed" "1" "$(status test -e "${tmp}/up.zip")"
python3 -c 'import zipfile,sys
with zipfile.ZipFile(sys.argv[1],"w") as z: z.writestr("readme.txt","hi")' "${tmp}/junk.zip"
check "a zip with no world is refused" "1" "$(status abiotic import-world "${tmp}/junk.zip" Junk)"
check "and leaves nothing" "1" "$(status test -e "${data}/SaveGames/Server/Worlds/Junk")"
python3 -c 'import zipfile,sys
with zipfile.ZipFile(sys.argv[1],"w") as z: z.writestr("../../evil/WorldSave_X.sav","x")' "${tmp}/evil.zip"
check "a path out of the folder is refused" "1" "$(status abiotic import-world "${tmp}/evil.zip" Evil)"

# The stop waits for a quiet moment.
abiotic state running
touch "${data}/SaveGames/Server/Worlds/Cascade/WorldSave_Facility.sav"
check "a world file written just now is not quiet" "1" "$(status abiotic saved-quiet)"
touch -d '10 seconds ago' "${data}/SaveGames/Server/Worlds/Cascade/"*
check "files left alone are quiet" "0" "$(status abiotic saved-quiet)"

# State, status and restart.
abiotic state starting
check "starting moves the generation" "1" "$(abiotic status | jget generation)"
abiotic state running
check "running is running" "running" "$(abiotic status | jget state)"
check "no query answer means unknown players, not zero" "None" "$(abiotic status | jget playerCount)"
check "status has the build" "24343458" "$(abiotic status | jget build)"
check "and the ports the server was given" "31000 31001" "$(abiotic status | jget ports.game) $(abiotic status | jget ports.query)"
check "restart leaves a marker" "True" "$(abiotic restart | jget restarting)"
check "the marker waits for the world to settle" "1" "$(grep -c '^notbefore=[1-9]' "${tmp}/restart-marker")"
rm -f "${tmp}/restart-marker"
abiotic state stopped
check "restart refuses a stopped server" "1" "$(status abiotic restart)"

# Backups and restore.
abiotic state running
rm -rf "${data}/flux/backups"
abiotic backup "test" force >/dev/null
check "a backup is made" "1" "$(abiotic backups | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["backups"]))')"
check "a second within the hour is skipped" "1" "$(abiotic backup "again" >/dev/null; abiotic backups | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["backups"]))')"
name="$(abiotic backups | jget backups.0.name)"
check "the backup lists its worlds" "Cascade" "$(abiotic backups | jget backups.0.worlds.0)"
check "and holds no copy of the game's own Backups" "0" "$(mkdir -p "${data}/SaveGames/Server/Backups/Cascade/1"; echo x >"${data}/SaveGames/Server/Backups/Cascade/1/f"; abiotic backup "again" force >/dev/null; tar -tzf "${data}/flux/backups/$(abiotic backups | jget backups.0.name)" | grep -c Backups)"
rm -rf "${data}/SaveGames/Server/Worlds/Cascade"
check "restore of a running server asks for a restart" "True" "$(abiotic restore "${name}" | jget restarting)"
rm -f "${tmp}/restart-marker"
sleep 1
abiotic do-restore >/dev/null
check "do-restore brings the world back" "0" "$(status test -f "${data}/SaveGames/Server/Worlds/Cascade/WorldSave_Facility.sav")"
check "after a safety backup" "1" "$(grep -c 'before restoring' "${data}/flux/backups/index.json")"
check "restore refuses a name that is not a backup" "1" "$(status abiotic restore ../../etc/passwd)"

# Update bookkeeping.
abiotic update-target 24400000
abiotic update-check >/dev/null
check "a target not reached is remembered" "0" "$(status abiotic update-skip 24400000)"
check "another build is not skipped" "1" "$(status abiotic update-skip 24500000)"

# A real Game folder the game made before the link existed is moved onto the volume.
rm -f "${saved}/SaveGames"
mkdir -p "${saved}/SaveGames/Server/Worlds/FromGame"
echo s >"${saved}/SaveGames/Server/Worlds/FromGame/WorldSave_Facility.sav"
abiotic "${P[@]}" apply >"${tmp}/mig.out"
check "a real SaveGames folder is replaced by the link" "${data}/SaveGames" "$(readlink "${saved}/SaveGames")"
check "and what the game had made is kept" "0" "$(status test -f "${data}/SaveGames/Server/Worlds/FromGame/WorldSave_Facility.sav")"

# A2S parsing (replies as the server sends them).
check "A2S_INFO parses" "Lab|0|6|False" "$(python3 -c '
import sys; sys.path.insert(0, "scripts"); import fluxabiotic
body = b"\x49\x11" + b"Lab\x00\x00AbioticFactor\x00Abiotic Factor\x00" + b"\x00\x00" + bytes([0, 6, 0]) + b"dw\x00\x00" + b"1.0.0.6\x00"
d = fluxabiotic.parse_info(body); print("%s|%d|%d|%s" % (d["name"], d["players"], d["maxPlayers"], d["password"]))')"
check "A2S_PLAYER parses" "Ana:120" "$(python3 -c '
import sys, struct; sys.path.insert(0, "scripts"); import fluxabiotic
body = b"\x44\x01" + b"\x00Ana\x00" + struct.pack("<lf", 0, 120.5)
print(",".join("%s:%d" % (p["name"], p["seconds"]) for p in fluxabiotic.parse_players(body)))')"

# --- the join password, bans, a refused import, the restore's answer, the world guard -----------
g="${tmp}/gdata"; gs="${tmp}/gserver"
mkdir -p "${gs}/steamapps"
cp "${tmp}/manifest.acf" "${gs}/steamapps/appmanifest_2857200.acf"
ga() { abiotic FLUX_DATA_DIR="${g}" FLUX_SERVER_DIR="${gs}" "$@"; }
gworld() { mkdir -p "${g}/SaveGames/Server/Worlds/$1"; echo save >"${g}/SaveGames/Server/Worlds/$1/WorldSave_Facility.sav"; }
ga apply >/dev/null
ga set-settings '{"password":"crewpass"}' >/dev/null
check "join-password is the one the server uses" "crewpass" "$(ga join-password | jget joinPassword)"
ga set-admins '{"admins":[{"id":"76561198000000001","name":"Ann"}]}' >/dev/null
check "set-banned writes the list" "76561198000000002" "$(ga set-banned '{"banned":["76561198000000002"]}' | jget banned.0)"
check "and keeps the moderators" "76561198000000001" "$(ga admins | jget admins.0.id)"
check "unban is an empty list" "0" "$(ga set-banned '{"banned":[]}' | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["banned"]))')"
check "a bad SteamID is refused" "1" "$(status ga set-banned '{"banned":["nope"]}')"
mkdir -p "${g}/flux/uploads"
echo notazip >"${g}/flux/uploads/1-bad.zip"
check "a refused import is refused" "1" "$(status ga import-world "${g}/flux/uploads/1-bad.zip" Imp)"
check "and its upload is not kept" "1" "$(status test -e "${g}/flux/uploads/1-bad.zip")"
ga set-settings '{"world":"Guard"}' >/dev/null
gworld Guard
check "a world with a save starts" "0" "$(status ga world-guard)"
check "and is remembered" "1" "$(grep -c Guard "${g}/flux/worlds-seen.json")"
ga backup first force >/dev/null
rm -rf "${g}/SaveGames/Server/Worlds/Guard"
check "a world this server had, now missing, waits for the sync" "3" "$(status ga world-guard)"
check "and says so" "1" "$(ga world-guard | grep -c 'Waiting for it to sync')"
check "after the grace a backup puts it back" "0" "$(status ga FLUX_WORLD_SYNC_GRACE_SECONDS=0 world-guard)"
check "and the save is there again" "0" "$(status test -f "${g}/SaveGames/Server/Worlds/Guard/WorldSave_Facility.sav")"
ga use-world Fresh >/dev/null
check "a new world asked for on purpose is let through" "0" "$(status ga world-guard)"
ga use-world Guard >/dev/null
check "a world never seen, with no backup, is a first start" "0" "$(status ga world-guard)"
rm -rf "${g}/SaveGames/Server/Worlds/Guard" "${g}/flux/backups"
ga use-world Guard >/dev/null
gworld Guard
ga world-guard >/dev/null
rm -rf "${g}/SaveGames/Server/Worlds/Guard"
check "missing, seen, no backup: it does not start (and says what to do)" "3" "$(status ga FLUX_WORLD_SYNC_GRACE_SECONDS=0 world-guard)"
check "a restore that fails is recorded" "0" "$(
  gworld Guard; ga backup second force >/dev/null; b="$(basename "$(find "${g}/flux/backups" -name '*-abiotic.tar.gz' | head -1)")"
  [ -z "${b}" ] && { echo 1; exit; }
  echo broken >"${g}/flux/backups/${b}"; ga restore "${b}" >/dev/null; ga do-restore >/dev/null 2>&1
  [ "$(ga status | jget lastRestore.ok)" = "False" ] && echo 0 || echo 1)"

# --- flux.log: local, rotated, migrated; the start-up banner -------------------------------------
lt="$(mktemp -d)"
rule='====================================================================='
want="$(printf '%s\n %s server image by FluxCloud - https://runonflux.com\n Host this and 30+ other games in one click: https://runonflux.com/games\n%s' "${rule}" "Test Game" "${rule}")"
banner_out="$(FLUX_LOG="${lt}/logs/flux.log" flux_banner "Test Game")"
check "the banner is exactly the FluxCloud text" "${want}" "${banner_out}"
check "the banner is ASCII only" "0" "$(printf '%s' "${banner_out}" | LC_ALL=C grep -c -P '[^\x00-\x7F]')"
check "the banner goes to flux.log too" "${want}" "$(cat "${lt}/logs/flux.log")"
# shellcheck source=scripts/flux-lib.sh
check "flux.log lives in flux-logs on the install volume by default" "/x/flux-logs/flux.log" "$(unset FLUX_LOG FLUX_LOG_DIR; FLUX_SERVER_DIR=/x; source scripts/flux-lib.sh; echo "${FLUX_LOG}")"
check "an empty FLUX_LOG writes no file" "" "$(FLUX_LOG="" flux_log hello >/dev/null; ls "${lt}/none" 2>/dev/null)"
for i in $(seq 1 40); do FLUX_LOG="${lt}/logs/flux.log" FLUX_LOG_MAX_BYTES=500 flux_log "line number ${i} padding padding padding" >/dev/null; done
check "flux.log rotates to one .1" "1" "$([ -s "${lt}/logs/flux.log.1" ] && echo 1 || echo 0)"
check "and the live file stays under the cap" "1" "$([ "$(stat -c %s "${lt}/logs/flux.log")" -le 600 ] && echo 1 || echo 0)"
check "no second rotated copy" "1" "$(status test -e "${lt}/logs/flux.log.2")"
printf 'old 1\nold 2\n' >"${lt}/old.log"
printf 'new 1\n' >"${lt}/mig.log"
FLUX_LOG="${lt}/mig.log" flux_log_migrate "${lt}/old.log" "${lt}/absent.log"
check "an old flux.log is appended to the new one" "new 1 old 1 old 2" "$(tr '\n' ' ' <"${lt}/mig.log" | sed 's/ $//')"
check "and deleted from the data volume" "1" "$(status test -e "${lt}/old.log")"
check "migrating with nothing to migrate is harmless" "0" "$(FLUX_LOG="${lt}/mig.log" status flux_log_migrate "${lt}/old.log")"
rm -rf "${lt}"

printf '\n%d passed, %d failed\n' "${pass}" "${fail}"
[ "${fail}" = "0" ]
