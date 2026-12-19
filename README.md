# abioticfactor-server-flux

Abiotic Factor dedicated server for Flux: `runonflux/abioticfactor-server-flux`.

Deep Field Games ships the dedicated server for Windows only (Steam app 2857200, anonymous download), so
the image runs it under Wine 10.0 staging-tkg with fsync (the Wine of our V Rising, Enshrouded and Sons of
the Forest images), **with no virtual display**: the server does not need one. Base
`steamcmd/steamcmd:ubuntu-24`. PID 1 is a bash supervisor (`flux-entrypoint.sh`); `flux-abiotic`
(`fluxabiotic.py`) holds every decision about the game's files and is the hub's CLI.

- SteamCMD update of the Windows build on every start (anonymous), retried when a fresh SteamCMD says "Missing configuration".
  SteamCMD's depot cache is kept on the install volume (`flux-steam/depotcache`): it holds the installed build's manifest,
  which an update starts from and which Steam refuses an anonymous login once a newer build is public. An update that
  still ends `state is 0x6` is done once as a new install over the installed files.
- The launch line, `Admin.ini` and the world's sandbox options written from the environment and the hub's panel.
- **The server cannot be told to save** (see "The stop"): it autosaves every 5 minutes; a stop waits for an autosave in progress and ends it in about 3 s.
- Crash restart in place (5 in an hour, then exit 42), game-update following, optional daily restart.
- Backups of the worlds (start, every 6 h, before a restore / a delete), restore, worlds (list, switch, delete,
  import a PC save, export), A2S status and players, a JSON status for the hub.
- **Settings the environment cannot fix are not a crash**: state `needs-fix`, nothing restarts.

## Volumes

| Path | What | Flux mount |
|---|---|---|
| `/mnt/abiotic/server` | game install (2.8 GB), Wine prefix (`flux-wine`, 0.5 GB), game logs, `flux-logs/flux.log` (our supervisor log, 5 MB then one `.1`) | `ml:` (local, never synced) |
| `/mnt/abiotic/data` | `SaveGames/` (the game's `Server/Worlds`, `Server/Admin.ini`, `Server/Backups`, our `Server/Sandbox`), `flux/` (state, settings, backups) | `g:` primary |

The game keeps its saves in `<install>/AbioticFactor/Saved/SaveGames`; at every start that folder is made a
symlink to `/mnt/abiotic/data/SaveGames` (the game writes through it, verified through an autosave).

## Ports (UDP)

Game 7777, query 27015 (Steam A2S). Change with `ABIOTIC_GAME_PORT`, `ABIOTIC_QUERY_PORT` (1024-65535, different).
The server binds exactly the ports it is given (checked with `ss -lunp`; the "7777 binds 7779" report of the
AUR package did not reproduce on game 1.4.0).

## Environment

Empty = unset. A value is written to `flux/settings.json` when the file is new or the value changed since the
last start, so the hub's panel edits survive restarts.

| Variable | Sets | Default |
|---|---|---|
| `ABIOTIC_SERVER_NAME` | `-SteamServerName` (<= 100 chars, no `"` or `\`) | `Abiotic Factor Server` |
| `ABIOTIC_PASSWORD` | `-ServerPassword` (<= 64, no spaces) | none |
| `ABIOTIC_ADMIN_PASSWORD` | `-AdminPassword` (a player entering it in game becomes admin) | none |
| `ABIOTIC_MAX_PLAYERS` | `-MaxServerPlayers` 1-24 (never capped by the plan; the game warns players above 6) | 6 |
| `ABIOTIC_WORLD` | `-WorldSaveName` (letters, digits, `-`, `_`) | `Cascade` |
| `ABIOTIC_PLATFORM` | Crossplay (default), `PC`, `Playstation` or `Xbox` -> `-PlatformLimited` | Crossplay |
| `ABIOTIC_ADMINS` | `Admin.ini` `[Moderators]`: SteamID64s, comma separated, added on every start | none |
| `ABIOTIC_SANDBOX_JSON` | sandbox options of the active world, one JSON object, validated like the panel (the wiki's list) | none |
| `ABIOTIC_EXTRA_ARGS` | more launch arguments (`-NOSTEAM` is dropped) | none |
| `ABIOTIC_PERF_THREADS` | `0` drops `-useperfthreads` (on by default, as the wiki recommends) | on |
| `ABIOTIC_RESTART_TIME` | daily restart `HH:MM` (TZ, UTC if unset) | none |
| `SKIP_UPDATE` | do not run SteamCMD (an install must exist) | off |
| `FLUX_STOP_GRACE` / `FLUX_RESTART_GRACE` | seconds a stop / a planned restart may take | 8 / 60 |
| `FLUX_BACKUP_HOURS`, `FLUX_BACKUP_KEEP` | backup cadence and count | 6, 10 |
| `FLUX_RESTART_MAX_ATTEMPTS`, `FLUX_RESTART_WINDOW` | crash budget | 5 per 3600 s |

Passwords are command-line arguments (that is how the game takes them). They are hidden in the container
output and `flux.log`; the game's own log on the install volume has them.

## The stop

Docker (and FluxOS) give a container 10 s. Measured on game 1.4.0 (build 24343458): **nothing can make the
server save on demand.** SIGINT, SIGTERM, `wineserver -k` and `taskkill` either end it at once with no save
or do nothing; there is no console and no RCON (the log line "Remote console through HTTPS is explicitly
disabled" is all of that feature). What it does: an **autosave every 5 minutes** (`LogSaveWorld: Finished
autosaving`, first one 5 min after the start) and its own rolling backups in `SaveGames/Server/Backups`
(it also restores them by itself when a save is corrupt).

So a stop (or a crash, or a node loss) costs at most the last 5 minutes of play. The supervisor waits, at
most 4 s, for a moment when no world file changed in the last 2 s (an autosave in progress), then sends
SIGINT (Wine turns it into an ExitProcess; the process is gone after about 2.2 s) and kills after 4 s.
Measured `docker stop` after an autosave: 2.9 s, exit 0, and the next start loaded the world
("World save Integrity State: Playable"). A planned restart (panel, daily, game update) is the same.

## For the hub

`flux-abiotic status` (state, generation, world, ports, build, players via A2S, pending restart/restore),
`settings` / `set-settings '<json>'` / `set-sandbox '<json>'`, `worlds`, `use-world`, `delete-world`,
`import-world <zip> <name>` (a PC save's world folder, zipped, into a new name), `export-world`,
`admins` / `set-admins` / `set-banned`, `join-password`, `players`, `backups`, `backup`, `restore <name>`, `restart`. States: `updating`,
`starting`, `running`, `restarting`, `needs-fix` (message names the variable), `crashed`, `stopped`.
The game log is `/mnt/abiotic/server/flux-logs/current.log`; the container's stdout carries it too (without
the per-actor and EOS noise). Ready = the server answers A2S_INFO on the query port.

### Two traps of the game, handled here

- A **world folder without a `WorldSave_*.sav`** is "corrupt" to the game ("Dedicated Server will shut down in
  5 minutes due to world save corruption"). The image never creates `Worlds/<name>` and never puts
  `SandboxSettings.ini` in a world that does not exist yet; such a folder is moved to `flux/unsaved-worlds/`.
- Sandbox options are given with `-SandboxIniPath=SaveGames/Server/Sandbox/<world>.ini` (relative to the game's
  `Saved` folder; verified in the log: "Key GameDifficulty sandbox option modified value: 3", for a world
  that does not exist yet). Whether it overrides a sandbox file already inside an existing world was not tested.

## Measured

Lab: WSL2 host, Linux 6.6.87, 20 cores, 15 GB RAM, Docker 28.3.2; container `--cpus=3 --memory=12g`
(the planned tier size); game build 24343458 (1.4.0.28206); **no player was connected (no game client was
available)**, readiness is A2S answering on the query port. Each row: a fresh container, the Wine prefix
already made, 60 s after A2S answers, then 120 s sampled from `/proc` (CPU of the game process and of
wineserver in cores, kernel share of all Wine processes, context switches of all their threads, RSS, threads).
Wines are Kron4ek builds unpacked next to each other; the lab scripts are in
`~/work/game-drafts/abioticfactor/lab/` (not part of the image).

| # | Variant | total cores | game | wineserver | kernel share | ctx switches/s | RSS MB | threads | ready s |
|---|---|---|---|---|---|---|---|---|---|
| A1 | **TKG 10.0 staging, fsync, no display (the image)** | 0.118 | 0.096 | 0.021 | 43 % | 1243 | 1138 | 48 | 7.5 |
| A1b | same, repeat | 0.122 | 0.100 | 0.021 | 42 % | 1239 | 1129 | 48 | 7.7 |
| A2 | same + Xvfb | 0.121 | 0.100 | 0.020 | 42 % | 1189 | 1284 | 89 | 7.5 |
| A3 | same, esync only (`WINEFSYNC=0`) | 0.116 | 0.093 | 0.022 | 45 % | 1236 | 1139 | 48 | 7.5 |
| A4 | same, no sync (`WINEFSYNC=0 WINEESYNC=0`) | 0.165 | 0.109 | 0.056 | 60 % | 2132 | 1139 | 48 | 7.6 |
| A5 | upstream Wine 10.0 (vanilla build) | 0.168 | 0.111 | 0.056 | 59 % | 2130 | 1136 | 48 | 7.7 |
| A5b | same, repeat | 0.168 | 0.112 | 0.056 | 59 % | 2123 | 1131 | 48 | 8.4 |
| A6 | Wine 10.0 staging (no TKG patches) | 0.119 | 0.097 | 0.022 | 45 % | 1231 | 1132 | 48 | 8.4 |
| B1 | A1 without `-useperfthreads` | 0.117 | 0.093 | 0.024 | 43 % | 1126 | 1120 | 45 | 8.0 |
| B2 | A1 + `-NoAsyncLoadingThread` | 0.123 | 0.101 | 0.022 | 43 % | 1237 | 1127 | 48 | 7.6 |
| B3 | A1 without `-log -newconsole` | 0.118 | 0.098 | 0.020 | 42 % | 1192 | 1127 | 47 | 7.8 |
| C1 | A1 + Engine.ini `NetServerMaxTickRate=30` | 0.122 | 0.100 | 0.022 | 44 % | 1240 | 1130 | 48 | 7.9 |
| C2 | A1 + Engine.ini `t.MaxFPS=30` | 0.121 | 0.099 | 0.022 | 43 % | 1239 | 1130 | 48 | 10.0 |
| E1 | A1 loading an existing world save | 0.121 | 0.099 | 0.022 | 42 % | 1239 | 1130 | 48 | 7.8 |

What it says:

- **A sync primitive is what matters.** Without fsync or esync (A4, A5) the idle server costs **+40 % CPU**,
  wineserver **2.6x** (0.056 vs 0.021 cores), context switches **+70 %** and 60 % of its CPU in the kernel
  (43 % with sync). `strace -c` over 8 s: wineserver `read` calls 3,171 with fsync vs 9,487 without (3x the
  requests), and the game does 2,151 `futex_waitv` calls with fsync, none without. This is the same
  mechanism that overloaded Enshrouded with players; here the server is empty, so the absolute gap is small.
- **fsync vs esync: no difference at idle** (0.118 vs 0.116). fsync stays because it needs no file
  descriptors and is what the other images run; esync is the fallback when `futex_waitv` is missing. Wine 10.0
  staging without TKG patches (A6) has esync and measures the same.
- **Xvfb: dropped.** It boots, serves A2S and autosaves without one. With Xvfb: +146 MB RSS, +41 threads, no CPU gain.
- **Flags: nothing to gain at idle.** `-useperfthreads` off, `-NoAsyncLoadingThread`, no `-log -newconsole`,
  `NetServerMaxTickRate=30` and `t.MaxFPS=30` are all within noise of A1 (0.117-0.123). An empty server barely ticks
  (the frame counter in the game log advances by about 20 frames in the 5 minutes between two autosaves), so a
  tick cap cannot show a gain here and would only cost gameplay later; **no Engine.ini is shipped and no gameplay default is changed.** `-useperfthreads` stays
  on, as the wiki recommends (it only changes the thread count at idle, 48 vs 45).
- **Stable over time:** 12 minutes (L1): 0.119-0.125 cores throughout, RSS 1135 MB then 1042 MB after the first
  autosave, flat afterwards; no spike at the autosave at 30 s resolution.
- **CPU limit does not matter at idle:** boot to A2S ready 8.4 s on 1 core, 6.9 s on 2, 7.6 s on 8.
- **Times, in the real image on the lab host (3 cores):** cold first start (SteamCMD download 2.8 GB, Wine
  prefix, boot) 94 s; start with everything installed and a world 14 s (SteamCMD check included); `docker stop`
  1.96-2.91 s, exit 0. Image 1.36 GB.

**Not measured:** anything with players. The game streams levels in and out by player presence (its strings
include "Server no players in level, requesting level unload"), so RAM and CPU should grow with players; that
could not be measured. Tier sizes in the marketplace spec are extrapolated from the idle numbers and the
third-party figures (6 players: 8 GB, 12: 16 GB, 24: 32 GB by supercraft.host, written for generic hosts),
so they are the first thing to check with a real group.

## Versions

- 1.1.2 (2026-12-19): a stop during the Steam download is a stop (state "stopped", exit 0), not a crash (exit 42).
- 1.1.1 (2026-12-19): game updates install again. SteamCMD's depotcache is on the install volume
  (`flux-steam/depotcache`), so a new container still has the installed build's manifest. An install whose update ends
  `state is 0x6` (Steam refuses an old build's manifest to an anonymous login) is updated once as a new install over its
  files; its `appmanifest` is kept as `.pre-fresh` and put back if that does not finish, a stop included.
- 1.1.0 (2026-10-27): the world guard (a world this server had that is missing is waited for 5 minutes, `FLUX_WORLD_SYNC_GRACE_SECONDS`, then put back from the newest backup that has it, or the start waits: the game no longer makes a new world over it on a half-synced volume); `join-password` (the password the server really uses, for the hub's connect card); `set-banned` (the banned list); `lastRestore` in `status` (a restore that failed says so); an import removes its upload on every path.
- 1.0.0 (2026-10-24): first release.
