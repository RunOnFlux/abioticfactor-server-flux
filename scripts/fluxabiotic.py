#!/usr/bin/env python3
"""Every decision about the Abiotic Factor server's files and launch line, and the hub's commands.

    fluxabiotic.py apply             link the game's SaveGames folder to the data volume, settle the
                                     launch settings (environment + panel), Admin.ini, the world's
                                     SandboxSettings.ini, a pending new world; "# " notes on stdout
                                     (the entrypoint logs them); exit 2 when the environment holds
                                     something the server cannot use (needs-fix)
    fluxabiotic.py args              the server's arguments, one per line (the entrypoint reads them)
    fluxabiotic.py state <state> [msg]   record what the supervisor is doing (flux/state.json)

    flux-abiotic status              state, players (A2S), world, build (one JSON document)
    flux-abiotic settings            launch settings + sandbox options as the panel edits them
    flux-abiotic set-settings '<json>'   {"serverName": "...", "maxPlayers": 12, "world": "Cascade", ...}
    flux-abiotic set-sandbox '<json>'    {"GameDifficulty": 2, "EnemySpawnRate": 1.5, ...} (the active world)
    flux-abiotic worlds              the worlds in SaveGames/Server/Worlds
    flux-abiotic use-world <name>    play that world from the next start (made if it does not exist)
    flux-abiotic delete-world <name> delete a world that is not the active one
    flux-abiotic import-world <zip> <name>   a world folder brought from a PC save, into a NEW name
    flux-abiotic export-world <name> <out>   one world as a .zip (what import-world takes back)
    flux-abiotic admins              the SteamID64s in Admin.ini [Moderators]
    flux-abiotic set-admins '<json>'     {"admins": [{"id": "7656...", "name": "Bob"}, ...]}
    flux-abiotic restart             stop and start the server again (applies the above)
    flux-abiotic backups             the backups in flux/backups (name, size, date, why, worlds)
    flux-abiotic restore <backup>    restore one on the next start (the server is restarted now)

    fluxabiotic.py backup <why> [force]  a backup (the supervisor)
    fluxabiotic.py do-restore        apply a pending restore (the supervisor, before a start)
    fluxabiotic.py note <key> [value]    a field of flux/state.json (nextRestart, updateWaiting)
    fluxabiotic.py update-target <b> / update-check / update-skip <b>   game-update bookkeeping
    fluxabiotic.py players           the A2S player count, or nothing when the server is silent
    fluxabiotic.py saved-quiet       exit 0 when no world file changed in the last 2 seconds

Measured on build 24343458 (game 1.4.0): the server cannot be told to save. A SIGINT/SIGTERM/taskkill
ends it at once without a save; it autosaves every 5 minutes ("LogSaveWorld: Finished autosaving") and
keeps its own rolling backups in SaveGames/Server/Backups. The supervisor therefore waits for a
moment when no world file is being written before it ends the server (saved-quiet).

ENVIRONMENT APPLIES WHEN IT CHANGES. A deploy's ABIOTIC_* value is written into flux/settings.json on
the first start, and again whenever it is DIFFERENT from the value last applied
(flux/env-applied.json): a redeploy with a new name renames the server, while a name changed in the
panel afterwards is not undone by the same old env on every restart. The ports are the exception:
they are taken from the environment on every start, because the server must bind exactly the ports
Flux publishes.
"""

import json
import os
import re
import shutil
import socket
import struct
import sys
import tarfile
import tempfile
import time
import zipfile

SERVER_DIR = os.environ.get("FLUX_SERVER_DIR", "/mnt/abiotic/server")
DATA_DIR = os.environ.get("FLUX_DATA_DIR", "/mnt/abiotic/data")
SAVEGAMES = os.environ.get("FLUX_SAVEGAMES", os.path.join(DATA_DIR, "SaveGames"))
GAME_SAVED = os.environ.get("FLUX_GAME_SAVED", os.path.join(SERVER_DIR, "AbioticFactor", "Saved"))
SERVER_SAVES = os.path.join(SAVEGAMES, "Server")
WORLDS_DIR = os.path.join(SERVER_SAVES, "Worlds")
ADMIN_FILE = os.path.join(SERVER_SAVES, "Admin.ini")
# Our sandbox options, one file per world, handed to the game with -SandboxIniPath (relative to the
# game's Saved folder, which is where SaveGames is linked). NOT written into the world's own folder:
# a world folder with no WorldSave_*.sav in it is "corrupt" to the game (measured: "Dedicated Server
# will shut down in 5 minutes due to world save corruption"), and a new world has no folder yet.
SANDBOX_DIR = os.path.join(SERVER_SAVES, "Sandbox")
SANDBOX_REL = "SaveGames/Server/Sandbox"
STATE_DIR = os.environ.get("FLUX_STATE_DIR", os.path.join(DATA_DIR, "flux"))
STATE_FILE = os.path.join(STATE_DIR, "state.json")
SETTINGS_FILE = os.path.join(STATE_DIR, "settings.json")
ENV_APPLIED_FILE = os.path.join(STATE_DIR, "env-applied.json")
BACKUP_DIR = os.environ.get("FLUX_BACKUP_DIR", os.path.join(STATE_DIR, "backups"))
BACKUP_INDEX = os.path.join(BACKUP_DIR, "index.json")
RESTORE_FILE = os.path.join(STATE_DIR, "restore-pending.json")
LAST_RESTORE_FILE = os.path.join(STATE_DIR, "last-restore.json")
WORLDS_SEEN = os.path.join(STATE_DIR, "worlds-seen.json")
# On the install volume (local, never synced): a counter on the synced one would count for both nodes.
WORLD_MISSING = os.path.join(SERVER_DIR, "flux-world-missing.json")
WORLD_SYNC_GRACE = int(os.environ.get("FLUX_WORLD_SYNC_GRACE_SECONDS", "300"))
UPDATE_TARGET_FILE = os.path.join(STATE_DIR, "update-target.json")
UPDATE_FAILED_FILE = os.path.join(STATE_DIR, "update-failed.json")
UPDATE_FAILED_SKIP = 6 * 3600
RESTART_MARKER = os.environ.get("FLUX_RESTART_MARKER", "/tmp/flux-restart-requested")
STEAM_APP = os.environ.get("FLUX_STEAM_APP", "2857200")
BACKUP_NAME_RE = re.compile(r"^\d{8}-\d{6}-abiotic\.tar\.gz$")
IMPORT_MAX_BYTES = int(os.environ.get("FLUX_IMPORT_MAX_BYTES", str(1024 * 1024 * 1024)))
SETTLE_SECONDS = 5

DEFAULT_GAME_PORT = 7777
DEFAULT_QUERY_PORT = 27015
WORLD_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
STEAM_ID_RE = re.compile(r"^7656119\d{10}$")

# The launch settings: key -> (rule, environment variable, default).
SETTINGS_DEFAULTS = {
    "serverName": "Abiotic Factor Server",
    "password": "",
    "adminPassword": "",
    "maxPlayers": 6,
    "world": "Cascade",
    "platformLimited": "",
}
SETTINGS_RULES = {
    "serverName": ("text", 100),
    "password": ("secret", 64),
    "adminPassword": ("secret", 64),
    "maxPlayers": ("int", (1, 24)),
    "world": ("world", None),
    "platformLimited": ("platform", None),
}
ENV_KEYS = {
    "ABIOTIC_SERVER_NAME": "serverName",
    "ABIOTIC_PASSWORD": "password",
    "ABIOTIC_ADMIN_PASSWORD": "adminPassword",
    "ABIOTIC_MAX_PLAYERS": "maxPlayers",
    "ABIOTIC_WORLD": "world",
    "ABIOTIC_PLATFORM": "platformLimited",
}

# SandboxSettings.ini ([SandboxSettings]), from the official wiki's "Technical - Sandbox Options"
# (game 1.4.0). (kind, (min, max) | choices). Only these keys are written; the game's own defaults
# apply to every key left out.
BOOL = ("bool", None)
SANDBOX_RULES = {
    "GameDifficulty": ("int", (1, 3)),
    "HardcoreMode": BOOL,
    "LootRespawnEnabled": BOOL,
    "PowerSocketsOffAtNight": BOOL,
    "DayNightCycleState": ("int", (0, 2)),
    "DayNightCycleSpeedMultiplier": ("float", (0.1, 3.0)),
    "WeatherFrequency": ("int", (1, 5)),
    "SinkRefillRate": ("float", (0.0, 10.0)),
    "FoodSpoilSpeedMultiplier": ("float", (0.0, 2.0)),
    "RefrigerationEffectivenessMultiplier": ("float", (0.0, 2.0)),
    "StorageByTag": BOOL,
    "StructuralSupportLimit": ("int", (0, 100)),
    "BridgeSupports": ("int", (0, 2)),
    "HomeWorlds": BOOL,
    "InvisibleRadiation": BOOL,
    "TaintedSinkWater": BOOL,
    "RadiationDealsDamage": BOOL,
    "EnemySpawnRate": ("float", (0.5, 3.0)),
    "EnemyHealthMultiplier": ("float", (0.75, 3.0)),
    "EnemyPlayerDamageMultiplier": ("float", (0.25, 3.0)),
    "EnemyDeployableDamageMultiplier": ("float", (0.0, 5.0)),
    "DetectionSpeedMultiplier": ("float", (0.1, 3.0)),
    "EnemyAccuracy": ("int", (0, 4)),
    "ApocalypticAbilities": BOOL,
    "MaximizeEnemySpawns": BOOL,
    "DamageToAlliesMultiplier": ("float", (0.0, 3.0)),
    "HungerSpeedMultiplier": ("float", (0.0, 2.0)),
    "ThirstSpeedMultiplier": ("float", (0.0, 2.0)),
    "FatigueSpeedMultiplier": ("float", (0.0, 2.0)),
    "ContinenceSpeedMultiplier": ("float", (0.0, 2.0)),
    "BonusPerkPoints": ("int", (-100, 100)),
    "PlayerXPGainMultiplier": ("float", (0.0, 3.0)),
    "ItemStackSizeMultiplier": ("float", (1.0, 30.0)),
    "ItemWeightMultiplier": ("float", (0.0, 5.0)),
    "ItemDurabilityMultiplier": ("float", (0.1, 10.0)),
    "DurabilityLossOnDeathMultiplier": ("float", (0.0, 1.0)),
    "ShowDeathMessages": BOOL,
    "AllowRecipeSharing": BOOL,
    "AllowPagers": BOOL,
    "AllowTransmog": BOOL,
    "DisableResearchMinigame": BOOL,
    "DeathPenalties": ("int", (0, 5)),
    "FirstTimeStartingWeapon": ("int", (0, 6)),
    "HostAccessPlayerCorpses": BOOL,
    "AllowCharacterReset": BOOL,
    "BaseInventorySize": ("int", (1, 100)),
    "PlayerFurnitureDestruction": BOOL,
    "AllowIronMode": BOOL,
}


# ------------------------------------------------------------------------------------------------
# Files
# ------------------------------------------------------------------------------------------------

def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data, indent=2):
    """Written beside and renamed, so a cut-off write never leaves half a file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".flux-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent, ensure_ascii=False)
        f.write("\n")
    os.chmod(tmp, 0o666)
    os.replace(tmp, path)


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".flux-")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.chmod(tmp, 0o666)
    os.replace(tmp, path)


def out(data):
    print(json.dumps(data, ensure_ascii=False))


def fail(message, code=1):
    out({"ok": False, "error": message})
    sys.exit(code)


def env_set(name):
    """A variable counts only with a value: the marketplace writes every declared parameter, the
    ones left blank as NAME=, and a blank one must not wipe what the panel set."""
    return str(os.environ.get(name, "")).strip() != ""


def truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def clean_text(value, limit):
    """One line of printable text."""
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(value)).strip()[:limit]


# ------------------------------------------------------------------------------------------------
# Values
# ------------------------------------------------------------------------------------------------

def coerce(rule, value):
    """(value, None) in the type the file holds, or (None, why)."""
    kind, arg = rule
    if kind == "text":
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            return None, "must be text"
        text = clean_text(value, arg)
        if '"' in text or "\\" in text:
            return None, 'cannot contain " or \\'
        return text, None
    if kind == "secret":
        # Reaches the server on its command line: no spaces, quotes or backslashes.
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            return None, "must be text"
        text = str(value).strip()
        if len(text) > arg:
            return None, f"is longer than {arg} characters"
        if re.search(r'[\s"\\\x00-\x1f\x7f]', text):
            return None, 'cannot contain spaces, quotes or \\'
        return text, None
    if kind == "world":
        text = str(value).strip()
        if not WORLD_RE.match(text):
            return None, "must be 1-40 letters, digits, - or _"
        return text, None
    if kind == "bool":
        if isinstance(value, bool):
            return value, None
        if str(value).strip().lower() in ("true", "1", "yes", "on"):
            return True, None
        if str(value).strip().lower() in ("false", "0", "no", "off"):
            return False, None
        return None, "must be true or false"
    if kind == "int":
        try:
            n = int(str(value).strip())
        except ValueError:
            return None, "must be a whole number"
        lo, hi = arg
        if not lo <= n <= hi:
            return None, f"must be from {lo} to {hi}"
        return n, None
    if kind == "float":
        try:
            n = float(str(value).strip())
        except ValueError:
            return None, "must be a number"
        lo, hi = arg
        if not lo <= n <= hi:
            return None, f"must be from {lo} to {hi}"
        return n, None
    if kind == "platform":
        # -PlatformLimited=PC|Playstation|Xbox keeps crossplay OFF; no argument = crossplay on.
        aliases = {"": "", "all": "", "any": "", "crossplay": "", "none": "", "off": "", "pc": "PC", "steam": "PC",
                   "playstation": "Playstation", "ps5": "Playstation", "xbox": "Xbox"}
        value = aliases.get(str(value).strip().lower())
        if value is None:
            return None, "must be Crossplay, PC, Playstation or Xbox"
        return value, None
    if kind == "choice":
        for choice in arg:
            if str(value).strip().lower() == choice.lower():
                return choice, None
        return None, f"must be one of {', '.join(c or '(empty)' for c in arg)}"
    return None, "unknown rule"


def steam_id(value):
    """A SteamID64 from what was typed or pasted (a profile link too), or None."""
    value = str(value).strip()
    m = re.search(r"(?:^|/profiles/)(7656119\d{10})/?$", value)
    return m.group(1) if m else None


def fmt_value(kind, value):
    if kind == "bool":
        return "True" if value else "False"
    if kind == "float":
        return repr(float(value))
    return str(value)


# ------------------------------------------------------------------------------------------------
# Settings (flux/settings.json: the launch line)
# ------------------------------------------------------------------------------------------------

def load_settings():
    data = read_json(SETTINGS_FILE)
    existed = isinstance(data, dict)
    settings = dict(SETTINGS_DEFAULTS)
    if existed:
        for key in SETTINGS_DEFAULTS:
            if key in data:
                settings[key] = data[key]
    return settings, existed


def env_ports(notes):
    """(game, query) from the environment, or None (with a note) when they cannot be used."""
    ports = []
    for name, default in (("ABIOTIC_GAME_PORT", DEFAULT_GAME_PORT), ("ABIOTIC_QUERY_PORT", DEFAULT_QUERY_PORT)):
        raw = os.environ.get(name, "").strip() or str(default)
        try:
            n = int(raw)
        except ValueError:
            notes.append(f"ERROR {name}={raw!r} is not a port")
            return None
        if not 1024 <= n <= 65535:
            notes.append(f"ERROR {name}={n} is not a port from 1024 to 65535")
            return None
        ports.append(n)
    if ports[0] == ports[1]:
        notes.append(f"ERROR the game and query ports must differ: {ports[0]}")
        return None
    return ports[0], ports[1]


def current_ports():
    settings = read_json(STATE_FILE, {}) or {}
    return settings.get("gamePort") or DEFAULT_GAME_PORT, settings.get("queryPort") or DEFAULT_QUERY_PORT


def apply_env(settings, notes, created):
    """Each ABIOTIC_* value that is set, written when the file is new or the value differs from the
    one last applied (see the module's notes)."""
    applied = read_json(ENV_APPLIED_FILE, {})
    applied = applied if isinstance(applied, dict) else {}
    changed = False
    for name, key in ENV_KEYS.items():
        if not env_set(name):
            continue
        raw = os.environ[name]
        if not created and applied.get(name) == raw:
            continue
        value, why = coerce(SETTINGS_RULES[key], raw)
        if why:
            notes.append(f"WARN {name}: {key} {why}; kept the current value")
        else:
            settings[key] = value
            shown = ("(set)" if value else "(none)") if key in ("password", "adminPassword") else value
            notes.append(f"{key} = {shown} ({name}{', new file' if created else ', changed'})")
        applied[name] = raw
        changed = True
    if changed:
        write_json(ENV_APPLIED_FILE, applied)


def merge_tree(src, dst):
    """Moves every file under src to the same place under dst, leaving alone any that already
    exists there. Returns how many were moved."""
    moved = 0
    for root, _dirs, files in os.walk(src):
        target = os.path.join(dst, os.path.relpath(root, src))
        os.makedirs(target, exist_ok=True)
        for f in files:
            if not os.path.exists(os.path.join(target, f)):
                shutil.move(os.path.join(root, f), os.path.join(target, f))
                moved += 1
    return moved


def link_savegames(notes):
    """<install>/AbioticFactor/Saved/SaveGames -> the data volume, made at every start. A real
    folder the game made there (an older layout, a first run) is moved onto the volume first."""
    link = os.path.join(GAME_SAVED, "SaveGames")
    os.makedirs(SAVEGAMES, exist_ok=True)
    os.makedirs(GAME_SAVED, exist_ok=True)
    if os.path.islink(link):
        if os.readlink(link) == SAVEGAMES:
            return
        os.remove(link)
    elif os.path.isdir(link):
        moved = merge_tree(link, SAVEGAMES)
        shutil.rmtree(link, ignore_errors=True)
        notes.append(f"{moved} file(s) the game had made in its own SaveGames moved to the data volume")
    os.symlink(SAVEGAMES, link)


def apply_settings(notes):
    settings, existed = load_settings()
    created = not existed
    apply_env(settings, notes, created)
    ports = env_ports(notes)
    if ports is None:
        return None, None
    write_json(SETTINGS_FILE, settings)
    return settings, ports


# ------------------------------------------------------------------------------------------------
# The launch line
# ------------------------------------------------------------------------------------------------

def build_args(settings, ports):
    """The server's arguments, in order, one list item each. A value with spaces needs no quotes:
    Wine quotes the argument itself and the game reads it whole (measured, with spaces, &, ;, ',
    $ and UTF-8 in the name). Only " and \\ are refused (see coerce)."""
    args = ["-log", "-newconsole"]
    if os.environ.get("ABIOTIC_PERF_THREADS", "1").strip().lower() not in ("0", "false", "no", "off"):
        args.append("-useperfthreads")
    args += [f"-PORT={ports[0]}", f"-QUERYPORT={ports[1]}", f"-MaxServerPlayers={settings['maxPlayers']}",
             f"-SteamServerName={settings['serverName']}", f"-WorldSaveName={settings['world']}"]
    if settings.get("password"):
        args.append(f"-ServerPassword={settings['password']}")
    if settings.get("adminPassword"):
        args.append(f"-AdminPassword={settings['adminPassword']}")
    if settings.get("platformLimited"):
        args.append(f"-PlatformLimited={settings['platformLimited']}")
    if os.path.isfile(sandbox_file(settings["world"])):
        args.append(f"-SandboxIniPath={SANDBOX_REL}/{settings['world']}.ini")
    extra = os.environ.get("ABIOTIC_EXTRA_ARGS", "").strip()
    if extra:
        args += [a for a in re.split(r"\s+", extra) if a and not a.lower().startswith("-nosteam")]
    return args


def cmd_args(_args):
    settings, _ = load_settings()
    ports = env_ports([])
    if ports is None:
        sys.exit(2)
    print("\n".join(build_args(settings, ports)))


# ------------------------------------------------------------------------------------------------
# World folders and SandboxSettings.ini
# ------------------------------------------------------------------------------------------------

def world_dir(name):
    return os.path.join(WORLDS_DIR, name)


def sandbox_file(name):
    """Our file for that world (what -SandboxIniPath points at)."""
    return os.path.join(SANDBOX_DIR, f"{name}.ini")


def world_sandbox_file(name):
    """The world's own SandboxSettings.ini (a world brought from a PC save may have one)."""
    return os.path.join(world_dir(name), "SandboxSettings.ini")


def parse_sandbox(path):
    """{key: text} of the [SandboxSettings] section of that file, in file order."""
    values = {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            section = None
            for raw in f:
                line = raw.strip()
                if not line or line.startswith(";") or line.startswith("#"):
                    continue
                if line.startswith("["):
                    section = line.strip("[]")
                    continue
                if section == "SandboxSettings" and "=" in line:
                    k, v = line.split("=", 1)
                    values[k.strip()] = v.strip()
    except OSError:
        pass
    return values


def read_sandbox(name):
    """Our file's options; failing that the world's own file (the panel starts from it)."""
    if os.path.isfile(sandbox_file(name)):
        return parse_sandbox(sandbox_file(name))
    return parse_sandbox(world_sandbox_file(name))


def write_sandbox(name, values):
    lines = ["[SandboxSettings]\n"]
    known = [k for k in SANDBOX_RULES if k in values]
    other = [k for k in values if k not in SANDBOX_RULES]
    for k in known + other:
        lines.append(f"{k}={values[k]}\n")
    write_text(sandbox_file(name), "".join(lines))


def merge_sandbox(values, change):
    """Writes the options in `change` into `values` (text, as the file holds them); returns
    {key: why} for the ones refused. null removes a key (the game's default). Shared by the panel
    and ABIOTIC_SANDBOX_JSON."""
    errors = {}
    for key, value in change.items():
        if key not in SANDBOX_RULES:
            errors[key] = "is not a sandbox option the game knows"
        elif value is None:
            values.pop(key, None)
        else:
            v, why = coerce(SANDBOX_RULES[key], value)
            if why:
                errors[key] = why
            else:
                values[key] = fmt_value(SANDBOX_RULES[key][0], v)
    return errors


def apply_sandbox(settings, notes):
    raw = os.environ.get("ABIOTIC_SANDBOX_JSON", "").strip()
    if not raw:
        return
    applied = read_json(ENV_APPLIED_FILE, {})
    applied = applied if isinstance(applied, dict) else {}
    key = "ABIOTIC_SANDBOX_JSON:" + settings["world"]
    if applied.get(key) == raw:
        return
    try:
        change = json.loads(raw)
        if not isinstance(change, dict):
            raise ValueError("not an object")
    except ValueError as e:
        notes.append(f"WARN ABIOTIC_SANDBOX_JSON is not a JSON object ({e}); ignored")
        applied[key] = raw
        write_json(ENV_APPLIED_FILE, applied)
        return
    values = read_sandbox(settings["world"])
    for k, why in merge_sandbox(values, change).items():
        notes.append(f"WARN ABIOTIC_SANDBOX_JSON: {k} {why}; skipped")
    write_sandbox(settings["world"], values)
    notes.append(f"sandbox options of world {settings['world']} written ({', '.join(sorted(change))})")
    applied[key] = raw
    write_json(ENV_APPLIED_FILE, applied)


def world_summary(name):
    d = world_dir(name)
    info = {"name": name}
    try:
        files = [f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f))]
        saves = [f for f in files if f.startswith("WorldSave_") and f.endswith(".sav")]
        info["saves"] = len(saves)
        info["hasSave"] = bool(saves)
        info["size"] = sum(os.path.getsize(os.path.join(d, f)) for f in files)
        info["modified"] = int(max([os.path.getmtime(os.path.join(d, f)) for f in files] or [os.path.getmtime(d)]))
        info["sandbox"] = os.path.isfile(sandbox_file(name)) or "SandboxSettings.ini" in files
    except OSError:
        info["damaged"] = True
    return info


def list_worlds():
    worlds = []
    if os.path.isdir(WORLDS_DIR):
        for name in sorted(os.listdir(WORLDS_DIR)):
            if os.path.isdir(os.path.join(WORLDS_DIR, name)) and not name.startswith("."):
                worlds.append(world_summary(name))
    return worlds


# ------------------------------------------------------------------------------------------------
# Admin.ini
# ------------------------------------------------------------------------------------------------

ADMIN_TEMPLATE = "[Moderators]\n{moderators}\n[BannedPlayers]\n{banned}"


def read_admin_file():
    """(moderators [{"id","name"}], banned [ids], other_lines) from Admin.ini. A comment line right
    above a Moderator= line is its name."""
    mods, banned = [], []
    section = None
    previous = None
    try:
        with open(ADMIN_FILE, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except OSError:
        return mods, banned
    for raw in lines:
        line = raw.strip()
        if line.startswith(";") or line.startswith("#"):
            previous = line.lstrip(";# ").strip() or None
            continue
        if line.startswith("["):
            section = line.strip("[]")
            previous = None
            continue
        if "=" not in line:
            continue
        k, v = (x.strip() for x in line.split("=", 1))
        sid = steam_id(v)
        if section == "Moderators" and k.lower() == "moderator" and sid and all(m["id"] != sid for m in mods):
            mods.append({"id": sid, "name": previous or ""})
        elif section == "BannedPlayers" and k.lower() == "bannedplayer" and sid and sid not in banned:
            banned.append(sid)
        previous = None
    return mods, banned


def write_admin_file(mods, banned):
    mod_lines = ""
    for m in mods:
        name = clean_text(m.get("name") or "", 64).replace("#", "").replace(";", "")
        if name:
            mod_lines += f"; {name}\n"
        mod_lines += f"Moderator={m['id']}\n"
    ban_lines = "".join(f"BannedPlayer={b}\n" for b in banned)
    write_text(ADMIN_FILE, ADMIN_TEMPLATE.format(moderators=mod_lines, banned=ban_lines))


def apply_admins(notes):
    """ABIOTIC_ADMINS: SteamID64s added on every start, never removed (the deploy's list is the
    owner's standing choice; the panel says which ids come from it). The game writes an Admin.ini
    with ExampleID placeholders when there is none: ours replaces that, so the file never holds them."""
    mods, banned = read_admin_file()
    if not os.path.exists(ADMIN_FILE):
        write_admin_file(mods, banned)
    elif "ExampleID" in open(ADMIN_FILE, encoding="utf-8-sig", errors="replace").read():
        write_admin_file(mods, banned)
    if not env_set("ABIOTIC_ADMINS"):
        return
    added = []
    for item in re.split(r"[\s,;]+", os.environ["ABIOTIC_ADMINS"]):
        if not item:
            continue
        sid = steam_id(item)
        if not sid:
            notes.append(f"WARN ABIOTIC_ADMINS: {item!r} is not a SteamID64")
            continue
        if all(m["id"] != sid for m in mods):
            mods.append({"id": sid, "name": ""})
            added.append(sid)
    if added:
        write_admin_file(mods, banned)
        notes.append(f"moderators added from ABIOTIC_ADMINS: {', '.join(added)}")


# ------------------------------------------------------------------------------------------------
# State
# ------------------------------------------------------------------------------------------------

def load_state():
    data = read_json(STATE_FILE, {})
    return data if isinstance(data, dict) else {}


def cmd_state(args):
    state = load_state()
    new = args[0] if args else "unknown"
    if new == "starting" and state.get("state") != "starting":
        state["generation"] = int(state.get("generation") or 0) + 1
    state["state"] = new
    state["message"] = args[1] if len(args) > 1 else ""
    state["since"] = int(time.time())
    if new == "running":
        state["runningSince"] = int(time.time())
    write_json(STATE_FILE, state)


def cmd_note(args):
    if not args:
        fail("usage: note <key> [value]", 64)
    state = load_state()
    if len(args) > 1 and args[1] != "":
        state[args[0]] = int(args[1]) if args[1].isdigit() else args[1]
    else:
        state.pop(args[0], None)
    write_json(STATE_FILE, state)


# ------------------------------------------------------------------------------------------------
# A2S: who is on, asked of the server itself on its query port
# ------------------------------------------------------------------------------------------------

A2S_INFO = b"\xff\xff\xff\xffTSource Engine Query\x00"
A2S_PLAYER = b"\xff\xff\xff\xffU"


def _cstring(data, at):
    end = data.index(b"\x00", at)
    return data[at:end].decode("utf-8", "replace"), end + 1


def parse_info(body):
    """An A2S_INFO reply without its 4-byte header -> dict. ValueError otherwise."""
    if len(body) < 2 or body[0] != 0x49:
        raise ValueError("not an A2S_INFO reply")
    at = 2
    name, at = _cstring(body, at)
    game_map, at = _cstring(body, at)
    _folder, at = _cstring(body, at)
    game, at = _cstring(body, at)
    at += 2
    players, max_players, bots = body[at], body[at + 1], body[at + 2]
    at += 3
    _server_type, _env, visibility, _vac = body[at:at + 4]
    at += 4
    version, at = _cstring(body, at)
    return {"name": name, "map": game_map, "game": game, "players": players, "maxPlayers": max_players,
            "bots": bots, "password": bool(visibility), "version": version}


def parse_players(body):
    """An A2S_PLAYER reply without its header -> [{"name", "seconds"}]."""
    if len(body) < 2 or body[0] != 0x44:
        raise ValueError("not an A2S_PLAYER reply")
    count = body[1]
    at = 2
    players = []
    for _ in range(count):
        at += 1
        name, at = _cstring(body, at)
        _score, seconds = struct.unpack_from("<lf", body, at)
        at += 8
        if name:
            players.append({"name": name, "seconds": int(seconds)})
    return players


def a2s(port, request, host="127.0.0.1", timeout=2.0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sent = request if request != A2S_PLAYER else request + b"\xff\xff\xff\xff"
        for _ in range(3):
            sock.sendto(sent, (host, port))
            data, _ = sock.recvfrom(4096)
            if data[:4] != b"\xff\xff\xff\xff":
                raise ValueError("split or malformed reply")
            body = data[4:]
            if body[:1] == b"\x41" and len(body) >= 5:
                sent = (request if request != A2S_PLAYER else A2S_PLAYER) + body[1:5]
                continue
            return body
        raise ValueError("challenged too often")
    finally:
        sock.close()


def query_port():
    """The query port the running (or last) server was given: the supervisor records it in the state."""
    try:
        return int(load_state().get("queryPort") or os.environ.get("ABIOTIC_QUERY_PORT") or DEFAULT_QUERY_PORT)
    except (TypeError, ValueError):
        return DEFAULT_QUERY_PORT


def query(port=None):
    """(info, players) from the server, or (None, None) when it does not answer."""
    port = port or query_port()
    try:
        info = parse_info(a2s(port, A2S_INFO))
    except (OSError, ValueError, IndexError, struct.error):
        return None, None
    try:
        players = parse_players(a2s(port, A2S_PLAYER))
    except (OSError, ValueError, IndexError, struct.error):
        players = None
    return info, players


def cmd_players(_args):
    info, _ = query()
    if info is not None:
        print(info["players"])


def cmd_ready(_args):
    """Exit 0 when the server answers A2S_INFO (the supervisor's readiness check)."""
    info, _ = query()
    sys.exit(0 if info is not None else 1)


# ------------------------------------------------------------------------------------------------
# Worlds (the hub's commands)
# ------------------------------------------------------------------------------------------------

def active_world():
    settings, _ = load_settings()
    return settings["world"]


def cmd_worlds(_args):
    pending = None
    out({"worlds": list_worlds(), "active": active_world(), "running": load_state().get("world")
         if load_state().get("state") in ("running", "starting") else None, "pendingNew": pending})


def cmd_use_world(args):
    name = args[0] if args else ""
    if not WORLD_RE.match(name):
        fail("a world name is 1-40 letters, digits, - or _")
    settings, _ = load_settings()
    settings["world"] = name
    write_json(SETTINGS_FILE, settings)
    if not world_has_save(name):
        mark_world_seen(name, new_world=True)  # asked for on purpose: the world guard lets it through
    out({"ok": True, "world": name, "exists": os.path.isdir(world_dir(name)), "restartNeeded": True})


def cmd_delete_world(args):
    name = args[0] if args else ""
    if not WORLD_RE.match(name):
        fail("a world name is 1-40 letters, digits, - or _")
    if name == active_world() or name == load_state().get("world"):
        fail("That is the world the server plays. Switch to another world first.")
    if not os.path.isdir(world_dir(name)):
        fail("There is no such world.")
    for line in make_backup(f"before deleting world {name}", force=True):
        print(line, file=sys.stderr)
    shutil.rmtree(world_dir(name))
    try:
        os.remove(sandbox_file(name))
    except OSError:
        pass
    seen = read_json(WORLDS_SEEN, {})
    if isinstance(seen, dict) and name in seen:
        del seen[name]
        write_json(WORLDS_SEEN, seen, indent=None)
    out({"ok": True, "world": name})


def _safe_members(z):
    """The archive's files, refusing paths that leave the folder and archives that are too big."""
    total = 0
    members = []
    for info in z.infolist():
        name = info.filename.replace("\\", "/")
        if info.is_dir():
            continue
        if name.startswith("/") or ".." in name.split("/"):
            raise ValueError(f"unsafe path in the archive: {name}")
        total += info.file_size
        if total > IMPORT_MAX_BYTES:
            raise ValueError("the archive is too big to be a world")
        members.append((info, name))
    return members


def drop_upload(src):
    """An upload is not kept once it has been tried: it sits on the synced volume (up to 1 GB)."""
    uploads = os.path.realpath(os.path.join(STATE_DIR, "uploads"))
    real = os.path.realpath(src)
    if real.startswith(uploads + os.sep):
        try:
            os.remove(real)
        except OSError:
            pass


def cmd_import_world(args):
    try:
        import_world(args)
    finally:
        if args:
            drop_upload(args[0])


def import_world(args):
    if len(args) < 2:
        fail("usage: import-world <zip> <name>", 64)
    src, name = args[0], args[1]
    if not WORLD_RE.match(name):
        fail("a world name is 1-40 letters, digits, - or _")
    d = world_dir(name)
    if os.path.isdir(d) and os.listdir(d):
        fail("That name already has a world. Pick a new name (or delete that world first).")
    try:
        with zipfile.ZipFile(src) as z:
            members = _safe_members(z)
            saves = [n for _, n in members if re.search(r"(^|/)WorldSave_[^/]+\.sav$", n)]
            if not saves:
                raise ValueError("no world found: the archive must hold a world folder (with WorldSave_*.sav in it)")
            # The folder that holds the WorldSave files, at any depth.
            prefix = saves[0][: saves[0].rindex("/") + 1] if "/" in saves[0] else ""
            os.makedirs(d, exist_ok=True)
            for info, n in members:
                if not n.startswith(prefix):
                    continue
                rel = n[len(prefix):]
                if not rel or "/" in rel:
                    continue
                with z.open(info) as fin, open(os.path.join(d, rel), "wb") as fout:
                    shutil.copyfileobj(fin, fout)
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        shutil.rmtree(d, ignore_errors=True)
        fail(str(e) if isinstance(e, ValueError) else f"the file is not a usable zip: {e}")
    try:
        os.remove(src)
    except OSError:
        pass
    out({"ok": True, **world_summary(name)})


def cmd_export_world(args):
    if len(args) < 2:
        fail("usage: export-world <name> <out.zip>", 64)
    name, dest = args[0], args[1]
    if not WORLD_RE.match(name) or not os.path.isdir(world_dir(name)):
        fail("There is no such world.")
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    with zipfile.ZipFile(dest + ".part", "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(os.listdir(world_dir(name))):
            path = os.path.join(world_dir(name), f)
            if os.path.isfile(path):
                z.write(path, f"{name}/{f}")
    os.replace(dest + ".part", dest)
    os.chmod(dest, 0o666)
    out({"ok": True, "world": name, "file": dest, "size": os.path.getsize(dest)})


def cmd_saved_quiet(_args):
    """Exit 0 when no file of the active world changed in the last 2 seconds (the game is not in the
    middle of writing a save). The supervisor ends the server only at such a moment."""
    name = load_state().get("world") or active_world()
    d = world_dir(name)
    now = time.time()
    try:
        for root, _dirs, files in os.walk(d):
            for f in files:
                if now - os.path.getmtime(os.path.join(root, f)) < 2:
                    sys.exit(1)
    except OSError:
        pass
    sys.exit(0)


# ------------------------------------------------------------------------------------------------
# Settings (the panel's form)
# ------------------------------------------------------------------------------------------------

def rules_json(rules):
    return {k: {"type": kind, **({"choices": arg} if kind == "choice" else {}),
                **({"min": arg[0], "max": arg[1]} if kind in ("int", "float") else {}),
                **({"max": arg} if kind in ("text", "secret") else {})} for k, (kind, arg) in rules.items()}


def cmd_settings(_args):
    settings, existed = load_settings()
    world = settings["world"]
    shown = dict(settings)
    for k in ("password", "adminPassword"):
        shown[k] = settings[k]
    out({"settings": shown, "exists": existed, "defaults": SETTINGS_DEFAULTS,
         "rules": {"launch": rules_json(SETTINGS_RULES), "sandbox": rules_json(SANDBOX_RULES)},
         "sandbox": read_sandbox(world), "sandboxWorld": world,
         "envOwned": sorted(k for k in ENV_KEYS if env_set(k)),
         "ports": dict(zip(("game", "query"), env_ports([]) or (None, None)))})


def cmd_set_settings(args):
    if not args:
        fail("usage: set-settings '<json>'", 64)
    try:
        change = json.loads(args[0])
    except ValueError:
        fail("the settings are not JSON")
    if not isinstance(change, dict):
        fail("the settings must be a JSON object")
    settings, _ = load_settings()
    errors = {}
    for key, value in change.items():
        if key in SETTINGS_RULES:
            v, why = coerce(SETTINGS_RULES[key], value)
            if why:
                errors[key] = why
            else:
                settings[key] = v
        elif key in ("gamePort", "queryPort"):
            errors[key] = "is set by the deployment (the ports Flux publishes), not here"
        else:
            errors[key] = "is not a setting the panel can change"
    if errors:
        out({"ok": False, "error": "Some settings were not accepted.", "fields": errors})
        sys.exit(1)
    write_json(SETTINGS_FILE, settings)
    out({"ok": True, "restartNeeded": True})


def cmd_set_sandbox(args):
    if not args:
        fail("usage: set-sandbox '<json>'", 64)
    try:
        change = json.loads(args[0])
    except ValueError:
        fail("the options are not JSON")
    if not isinstance(change, dict):
        fail("the options must be a JSON object")
    world = active_world()
    values = read_sandbox(world)
    errors = merge_sandbox(values, change)
    if errors:
        out({"ok": False, "error": "Some options were not accepted.", "fields": errors})
        sys.exit(1)
    write_sandbox(world, values)
    out({"ok": True, "world": world, "restartNeeded": True})


# ------------------------------------------------------------------------------------------------
# Admins
# ------------------------------------------------------------------------------------------------

def cmd_admins(_args):
    mods, banned = read_admin_file()
    env_ids = [steam_id(x) for x in re.split(r"[\s,;]+", os.environ.get("ABIOTIC_ADMINS", "")) if steam_id(x)]
    out({"admins": mods, "banned": banned, "fromEnv": env_ids})


def cmd_set_admins(args):
    if not args:
        fail("usage: set-admins '<json>'", 64)
    try:
        data = json.loads(args[0])
    except ValueError:
        fail("the admins are not JSON")
    items = data.get("admins") if isinstance(data, dict) else None
    if not isinstance(items, list):
        fail('expected {"admins": [...]}')
    mods, bad = [], []
    for item in items:
        sid = steam_id(item.get("id") if isinstance(item, dict) else item)
        if not sid:
            bad.append(str(item.get("id") if isinstance(item, dict) else item))
            continue
        if all(m["id"] != sid for m in mods):
            mods.append({"id": sid, "name": clean_text(item.get("name", "") if isinstance(item, dict) else "", 64)})
    if bad:
        fail(f"Not a SteamID64: {', '.join(bad)}")
    _old, banned = read_admin_file()
    write_admin_file(mods, banned)
    out({"ok": True, "admins": mods, "restartNeeded": True})


def cmd_set_banned(args):
    if not args:
        fail("usage: set-banned '<json>'", 64)
    try:
        data = json.loads(args[0])
    except ValueError:
        fail("the banned list is not JSON")
    items = data.get("banned") if isinstance(data, dict) else None
    if not isinstance(items, list):
        fail('expected {"banned": [...]}')
    banned, bad = [], []
    for item in items:
        sid = steam_id(item.get("id") if isinstance(item, dict) else item)
        if not sid:
            bad.append(str(item))
        elif sid not in banned:
            banned.append(sid)
    if bad:
        fail(f"Not a SteamID64: {', '.join(bad)}")
    mods, _old = read_admin_file()
    write_admin_file(mods, banned)
    out({"ok": True, "banned": banned, "restartNeeded": True})


def cmd_join_password(_args):
    """What the panel shows players: the password the server really uses (settings.json), which the
    deployment's environment only seeds."""
    settings, _ = load_settings()
    out({"joinPassword": str(settings["password"] or "")})


# ------------------------------------------------------------------------------------------------
# Status
# ------------------------------------------------------------------------------------------------

def installed_build():
    path = os.path.join(SERVER_DIR, "steamapps", f"appmanifest_{STEAM_APP}.acf")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            m = re.search(r'"buildid"\s+"(\d+)"', f.read())
            return m.group(1) if m else None
    except OSError:
        return None


def cmd_status(_args):
    state = load_state()
    settings, _ = load_settings()
    info, players = (None, None)
    if state.get("state") == "running":
        info, players = query()
    result = {
        "state": state.get("state") or "unknown",
        "message": state.get("message") or "",
        "since": state.get("since"),
        "runningSince": state.get("runningSince"),
        "generation": int(state.get("generation") or 0),
        "world": state.get("world"),
        "configWorld": settings["world"],
        "serverName": settings["serverName"],
        "maxPlayers": settings["maxPlayers"],
        "passworded": bool(settings["password"]),
        "platformLimited": settings["platformLimited"],
        "ports": {"game": state.get("gamePort"), "query": state.get("queryPort")},
        "build": installed_build(),
        "image": os.environ.get("FLUX_IMAGE_VERSION", "dev"),
        "query": info is not None,
        "playerCount": info["players"] if info else None,
        "players": players if players is not None else ([] if info else None),
        "nextRestart": state.get("nextRestart"),
        "updateWaiting": state.get("updateWaiting"),
        "restartPending": os.path.exists(RESTART_MARKER),
        "restorePending": os.path.exists(RESTORE_FILE),
        "lastRestore": read_json(LAST_RESTORE_FILE),
        "lastBackup": (list_backups() or [{}])[0].get("time"),
    }
    out(result)


def cmd_restart(_args):
    state = load_state()
    if state.get("state") not in ("running", "starting", "updating", "restarting"):
        fail("The server is not running.")
    if not os.path.exists(RESTART_MARKER):
        not_before = 0
        if state.get("state") == "running" and state.get("runningSince"):
            not_before = int(state["runningSince"]) + SETTLE_SECONDS
        with open(RESTART_MARKER, "w", encoding="utf-8") as f:
            f.write(f"requested: from the panel\nnotbefore={not_before}\n")
    out({"ok": True, "restarting": True})


# ------------------------------------------------------------------------------------------------
# Backups: Admin.ini and every world (not the game's own Backups folder) as one .tar.gz
# ------------------------------------------------------------------------------------------------

def load_index():
    data = read_json(BACKUP_INDEX, {})
    return data if isinstance(data, dict) else {}


def list_backups():
    index = load_index()
    rows = []
    if os.path.isdir(BACKUP_DIR):
        for name in sorted(os.listdir(BACKUP_DIR), reverse=True):
            if not BACKUP_NAME_RE.match(name):
                continue
            path = os.path.join(BACKUP_DIR, name)
            st = os.stat(path)
            meta = index.get(name, {})
            rows.append({"name": name, "size": st.st_size, "time": int(meta.get("time") or st.st_mtime),
                         "why": meta.get("why") or "", "worlds": meta.get("worlds") or [], "keep": bool(meta.get("keep"))})
    return rows


def prune_backups(keep):
    """The newest `keep` are kept, plus every one marked keep (made before a restore or a delete),
    plus the newest made while the server was up: a crash loop that backs up on every start can
    never rotate the last good world away."""
    rows = list_backups()
    index = load_index()
    kept = 0
    good_seen = False
    for row in rows:
        meta = index.get(row["name"], {})
        if meta.get("keep"):
            continue
        if not good_seen and meta.get("good"):
            good_seen = True
            continue
        kept += 1
        if kept > keep:
            try:
                os.remove(os.path.join(BACKUP_DIR, row["name"]))
            except OSError:
                pass
            index.pop(row["name"], None)
    write_json(BACKUP_INDEX, index)


def make_backup(why, force=False):
    """Returns the notes. Skipped when there is nothing to back up, or the newest is younger
    than FLUX_BACKUP_MIN_AGE_MINUTES (unless forced)."""
    if not os.path.isdir(WORLDS_DIR) or not list_worlds():
        return ["# backup skipped: nothing saved yet"]
    min_age = int(os.environ.get("FLUX_BACKUP_MIN_AGE_MINUTES", "60")) * 60
    rows = list_backups()
    if not force and rows and time.time() - rows[0]["time"] < min_age:
        return [f"# backup skipped: the newest is {int((time.time() - rows[0]['time']) / 60)} min old"]
    os.makedirs(BACKUP_DIR, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-abiotic.tar.gz"
    while os.path.exists(os.path.join(BACKUP_DIR, name)):
        time.sleep(1)
        name = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-abiotic.tar.gz"
    path = os.path.join(BACKUP_DIR, name)
    with tarfile.open(path + ".part", "w:gz") as t:
        for entry in ("Admin.ini", "Worlds", "Sandbox"):
            full = os.path.join(SERVER_SAVES, entry)
            if os.path.exists(full):
                t.add(full, arcname=f"Server/{entry}")
    os.replace(path + ".part", path)
    index = load_index()
    state = load_state()
    index[name] = {"time": int(time.time()), "why": why, "worlds": [w["name"] for w in list_worlds() if w.get("hasSave")],
                   "keep": why.startswith("before"), "good": state.get("state") == "running"}
    write_json(BACKUP_INDEX, index)
    prune_backups(int(os.environ.get("FLUX_BACKUP_KEEP", "10")))
    return [f"# backup {name} ({why}, {os.path.getsize(path) // 1024} KB)"]


def cmd_backup(args):
    why = args[0] if args else "by hand"
    for line in make_backup(why, force=len(args) > 1 and args[1] == "force"):
        print(line)


def cmd_backups(_args):
    out({"backups": list_backups()})


def cmd_restore(args):
    name = os.path.basename(args[0]) if args else ""
    if not BACKUP_NAME_RE.match(name) or not os.path.isfile(os.path.join(BACKUP_DIR, name)):
        fail("No such backup.")
    write_json(RESTORE_FILE, {"name": name, "asked": int(time.time())})
    state = load_state()
    running = state.get("state") in ("running", "starting", "updating")
    if running and not os.path.exists(RESTART_MARKER):
        with open(RESTART_MARKER, "w", encoding="utf-8") as f:
            f.write(f"requested: restore {name}\nnotbefore=0\n")
    out({"ok": True, "restarting": running, "name": name})


def cmd_do_restore(_args):
    pending = read_json(RESTORE_FILE)
    if not isinstance(pending, dict):
        return
    try:
        os.remove(RESTORE_FILE)
    except OSError:
        pass
    name = os.path.basename(str(pending.get("name", "")))
    path = os.path.join(BACKUP_DIR, name)
    if not BACKUP_NAME_RE.match(name) or not os.path.isfile(path):
        print(f"# WARN the backup to restore is gone: {name}")
        write_json(LAST_RESTORE_FILE, {"name": name, "ok": False, "error": "that backup is gone", "time": int(time.time())})
        return
    for line in make_backup(f"before restoring {name}", force=True):
        print(line)
    tmp = tempfile.mkdtemp(dir=DATA_DIR, prefix=".flux-restore-")
    try:
        with tarfile.open(path) as t:
            for member in t.getmembers():
                if member.name.startswith("/") or ".." in member.name.split("/") or not member.name.startswith("Server/"):
                    raise ValueError(f"unsafe path {member.name}")
                if not (member.isfile() or member.isdir()):
                    raise ValueError(f"not a file: {member.name}")
            t.extractall(tmp)  # noqa: S202 - every member checked above
        restored = os.path.join(tmp, "Server")
        if os.path.isdir(os.path.join(restored, "Worlds")):
            shutil.rmtree(WORLDS_DIR, ignore_errors=True)
            os.makedirs(SERVER_SAVES, exist_ok=True)
            shutil.move(os.path.join(restored, "Worlds"), WORLDS_DIR)
        if os.path.isdir(os.path.join(restored, "Sandbox")):
            shutil.rmtree(SANDBOX_DIR, ignore_errors=True)
            shutil.move(os.path.join(restored, "Sandbox"), SANDBOX_DIR)
        if os.path.isfile(os.path.join(restored, "Admin.ini")):
            shutil.copyfile(os.path.join(restored, "Admin.ini"), ADMIN_FILE)
        print(f"# restored {name}")
        write_json(LAST_RESTORE_FILE, {"name": name, "ok": True, "error": None, "time": int(time.time())})
    except (OSError, ValueError, tarfile.TarError) as e:
        print(f"# WARN the restore of {name} failed: {e}")
        write_json(LAST_RESTORE_FILE, {"name": name, "ok": False, "error": str(e)[:200], "time": int(time.time())})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------------------------------------
# The world guard
# ------------------------------------------------------------------------------------------------

def world_has_save(name):
    d = world_dir(name)
    try:
        return any(f.startswith("WorldSave_") and f.endswith(".sav") for f in os.listdir(d))
    except OSError:
        return False


def mark_world_seen(name, new_world=False):
    seen = read_json(WORLDS_SEEN, {})
    seen = seen if isinstance(seen, dict) else {}
    seen[name] = {"newWorld": True} if new_world else {"seen": int(time.time())}
    write_json(WORLDS_SEEN, seen, indent=None)


def restore_one_world(name, backup):
    """Puts back one world from a backup, and nothing else of it."""
    tmp = tempfile.mkdtemp(dir=DATA_DIR, prefix=".flux-world-")
    prefix = f"Server/Worlds/{name}/"
    try:
        with tarfile.open(os.path.join(BACKUP_DIR, backup)) as t:
            members = []
            for member in t.getmembers():
                if not member.name.startswith(prefix):
                    continue
                if member.name.startswith("/") or ".." in member.name.split("/") or not (member.isfile() or member.isdir()):
                    raise ValueError(f"unsafe path {member.name}")
                members.append(member)
            t.extractall(tmp, members=members)  # noqa: S202 - every member checked above
        src = os.path.join(tmp, "Server", "Worlds", name)
        if not os.path.isdir(src):
            raise ValueError("the backup has no such world")
        os.makedirs(WORLDS_DIR, exist_ok=True)
        if os.path.isdir(world_dir(name)):
            aside = os.path.join(STATE_DIR, "unsaved-worlds", f"{name}-{int(time.time())}")
            os.makedirs(os.path.dirname(aside), exist_ok=True)
            shutil.move(world_dir(name), aside)
        shutil.move(src, world_dir(name))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_world_guard(_args):
    """Before every start. Exit 0: start the game (the world is there, was put back from a backup, or
    is new on purpose or for the first time). Exit 3: do not start yet, the reason is the last line.

    Flux runs the app on two nodes with the data volume synced. A node can start on a volume whose
    world has not arrived, and the game then makes a new world without a word, which syncs over
    the real one."""
    name = active_world()
    seen = read_json(WORLDS_SEEN, {})
    entry = (seen.get(name) if isinstance(seen, dict) else None) or {}
    if world_has_save(name):
        mark_world_seen(name)
        try:
            os.remove(WORLD_MISSING)
        except OSError:
            pass
        return
    if entry.get("newWorld"):
        print(f"# {name} is a new world, as the panel asked: the game makes it")
        return
    evidence = []
    if entry.get("seen"):
        evidence.append(f"this server ran it ({time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(entry['seen']))})")
    with_world = [r for r in list_backups() if name in r["worlds"]]
    if with_world:
        evidence.append(f"{len(with_world)} backup(s) have it")
    folder = world_dir(name)
    leftovers = [f for f in (os.listdir(folder) if os.path.isdir(folder) else []) if not f.startswith(".")]
    if leftovers:
        evidence.append(f"its folder has {', '.join(sorted(leftovers)[:4])} but no save")
    if not evidence:
        return  # a first start: the game makes the world
    if WORLD_SYNC_GRACE > 0 and not leftovers:
        missing = read_json(WORLD_MISSING, {})
        missing = missing if isinstance(missing, dict) else {}
        since = missing.get(name)
        if not isinstance(since, (int, float)):
            since = time.time()
            missing[name] = since
            write_json(WORLD_MISSING, missing, indent=None)
        left = int(WORLD_SYNC_GRACE - (time.time() - since))
        if left > 0:
            print(f"The world {name} is missing on this node, but this server had it ({'; '.join(evidence)}). "
                  f"Waiting for it to sync before putting a backup back (about {max(1, (left + 59) // 60)} min).")
            sys.exit(3)
    if with_world:
        try:
            restore_one_world(name, with_world[0]["name"])
        except (OSError, ValueError, tarfile.TarError) as e:
            print(f"The world {name} is missing and the backup {with_world[0]['name']} could not be put back ({e}). "
                  "Restore a backup from the Backups tab, or switch to another world.")
            sys.exit(3)
        print(f"# the world {name} was missing: restored the newest backup that has it, {with_world[0]['name']}")
        return
    print(f"The world {name} is missing on this node and no backup has it ({'; '.join(evidence)}). "
          "Not starting, so the game does not make a new world over it. Switch to another world or a new name in the Worlds tab.")
    sys.exit(3)


# ------------------------------------------------------------------------------------------------
# Game updates that did not install
# ------------------------------------------------------------------------------------------------

def cmd_update_target(args):
    if args:
        write_json(UPDATE_TARGET_FILE, {"build": args[0], "time": int(time.time())})


def cmd_update_check(_args):
    target = read_json(UPDATE_TARGET_FILE)
    if not isinstance(target, dict):
        return
    try:
        os.remove(UPDATE_TARGET_FILE)
    except OSError:
        pass
    build = installed_build()
    if build != str(target.get("build")):
        write_json(UPDATE_FAILED_FILE, {"build": str(target.get("build")), "time": int(time.time())})
        print(f"# WARN the update to build {target.get('build')} did not install (still {build}); not retried for 6 hours")


def cmd_update_skip(args):
    failed = read_json(UPDATE_FAILED_FILE)
    if isinstance(failed, dict) and args and str(failed.get("build")) == args[0] \
            and time.time() - float(failed.get("time") or 0) < UPDATE_FAILED_SKIP:
        sys.exit(0)
    sys.exit(1)


# ------------------------------------------------------------------------------------------------

def quarantine_unsaved_worlds(notes):
    """A world folder with no WorldSave_*.sav in it is "corrupt" to the game, which then shuts down
    after 5 minutes. A folder like that (an empty one, one made by hand, a failed import) is moved
    to flux/unsaved-worlds so the game makes the world afresh."""
    if not os.path.isdir(WORLDS_DIR):
        return
    for name in sorted(os.listdir(WORLDS_DIR)):
        d = world_dir(name)
        if not os.path.isdir(d) or name.startswith("."):
            continue
        if any(f.startswith("WorldSave_") and f.endswith(".sav") for f in os.listdir(d)):
            continue
        dest = os.path.join(STATE_DIR, "unsaved-worlds", f"{name}-{int(time.time())}")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(d, dest)
        notes.append(f"world folder {name} has no save in it (the game would call it corrupt): moved to {dest}")


def cmd_apply(_args):
    notes = []
    os.makedirs(STATE_DIR, exist_ok=True)
    link_savegames(notes)
    os.makedirs(WORLDS_DIR, exist_ok=True)
    settings, ports = apply_settings(notes)
    apply_admins(notes)
    if settings is not None:
        apply_sandbox(settings, notes)
        quarantine_unsaved_worlds(notes)
        notes.append(f"world {settings['world']}, {settings['maxPlayers']} players, ports game {ports[0]} query {ports[1]}")
    for line in notes:
        print(f"# {line}")
    if settings is None:
        sys.exit(2)
    state = load_state()
    state["world"] = settings["world"]
    state["gamePort"], state["queryPort"] = ports
    write_json(STATE_FILE, state)


COMMANDS = {
    "apply": cmd_apply, "args": cmd_args, "state": cmd_state, "note": cmd_note, "status": cmd_status,
    "settings": cmd_settings, "set-settings": cmd_set_settings, "set-sandbox": cmd_set_sandbox,
    "worlds": cmd_worlds, "use-world": cmd_use_world, "delete-world": cmd_delete_world,
    "import-world": cmd_import_world, "export-world": cmd_export_world, "admins": cmd_admins,
    "set-admins": cmd_set_admins, "restart": cmd_restart, "backups": cmd_backups,
    "restore": cmd_restore, "backup": cmd_backup, "do-restore": cmd_do_restore,
    "update-target": cmd_update_target, "update-check": cmd_update_check,
    "update-skip": cmd_update_skip, "players": cmd_players, "ready": cmd_ready,
    "saved-quiet": cmd_saved_quiet, "set-banned": cmd_set_banned, "join-password": cmd_join_password,
    "world-guard": cmd_world_guard,
}


def main(argv):
    if len(argv) < 2 or argv[1] not in COMMANDS:
        print(__doc__, file=sys.stderr)
        return 64
    COMMANDS[argv[1]](argv[2:])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
