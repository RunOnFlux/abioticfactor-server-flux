# CLAUDE.md

Guidance for Claude Code in this repository.

## What this is

A **Docker image repo**, not an application: the Abiotic Factor dedicated server for Flux,
`runonflux/abioticfactor-server-flux`. The server is **Windows-only** (Steam app 2857200, anonymous), so
it runs under Wine 10.0 staging-tkg with fsync (pinned by checksum), **without a display**, like
`~/work/sotf-server-flux` (the shape this repo copies), `~/work/enshrouded-server-flux` and
`~/work/vrising-server-flux`.

**PID 1 is `flux-entrypoint.sh`, never the game.** The game is a child, so a stop reaches us first.

## Commands

```bash
./tests/test-flux.sh                                   # unit tests (flux-lib.sh, fluxabiotic.py)
docker build --build-arg FLUX_IMAGE_VERSION=1.0.0 -t abioticfactor-server-flux:local .
./tests/test-image.sh abioticfactor-server-flux:local  # the scripts INSIDE the image, stand-in steamcmd + server
docker run --rm -v "$PWD:/m" -w /m koalaman/shellcheck:stable -x scripts/*.sh tests/*.sh tests/image/*.sh .github/ci/*.sh
```

A change to what the image does bumps `VERSION` and adds a line under "Versions" in the README.
A real-game test needs the install volume (3 GB): see README "Measured" for the lab used.

## The files

- `scripts/flux-entrypoint.sh`: per generation SteamCMD (Windows build), backup, `flux-abiotic apply`, Wine
  prefix, server; watcher (A2S ready, Steam build follow, daily restart), backupper, log capper.
- `scripts/fluxabiotic.py`: every rule about the server's files and the hub's commands.
- `scripts/flux-lib.sh`: helpers; sourcing it must stay side-effect free.
- `tests/image/in-container.sh`: stand-in server (a Python script named like the exe).

## Things that will bite you (all measured on build 24343458, game 1.4.0)

- **The server cannot be told to save.** SIGINT, SIGTERM, `wineserver -k` and `taskkill` all end it at once
  with no save (log: tier0 "Illegal termination of worker thread"); there is no console and no RCON
  (the "Remote console through HTTPS is explicitly disabled" log line is the whole feature). It autosaves
  every 5 minutes ("LogSaveWorld: Finished autosaving") and keeps rolling backups in `SaveGames/Server/Backups`.
  A stop therefore loses at most 5 minutes; it first waits (max `FLUX_QUIET_WAIT`) for an autosave in
  progress to finish (`flux-abiotic saved-quiet`: no world file changed in 2 s). Do not promise "saves on stop".
- **A world folder without a `WorldSave_*.sav` is "corrupt"** to the game, which then shuts down after 5
  minutes. Never create `Worlds/<name>` or put a `SandboxSettings.ini` in it before the world exists; `apply`
  moves such a folder to `flux/unsaved-worlds/`. Sandbox options go in our own `SaveGames/Server/Sandbox/<world>.ini`,
  given with `-SandboxIniPath=SaveGames/Server/Sandbox/<world>.ini` (relative to `AbioticFactor/Saved`; works
  for a world that does not exist yet).
- **`Saved/SaveGames` is a symlink to the data volume**, made at every start; the game writes through it
  (verified through an autosave). A real folder there is merged onto the volume first.
- **No Xvfb.** The server boots, serves A2S and autosaves with no display; Xvfb only added 146 MB and 41 threads.
- **The Wine must have fsync or esync.** Without either (upstream Wine 10.0) the idle server costs 40 % more
  CPU, wineserver 2.6x, context switches +70 %. TKG 10.16+ and WineHQ 11 are ntsync-only (`/dev/ntsync` is
  not available on Flux). The proof fsync is on: `futex_waitv` calls from the game (strace) and the
  `/dev/shm/wine-*-fsync` file; CI also greps `wine --version` for `Fsync`.
- **Arguments need no quoting**: a name with spaces, `&`, `;`, `'`, `$`, `%` or UTF-8 reaches the game whole
  as one argv item. Only `"` and `\` are refused.
- **A2S answers on the query port only** (direct reply, no challenge needed for INFO; the password flag byte
  is always 0, so `passworded` comes from our settings). Readiness = A2S answering (about 8 s on 3 cores).
- **SteamCMD "Missing configuration"** on the first `app_update` of a fresh SteamCMD: retried at once, without validate.
- **Steam refuses an anonymous login the manifest of any build but the public one**, and SteamCMD needs the installed
  build's manifest to update from it. So SteamCMD's `depotcache` is a link to `$FLUX_SERVER_DIR/flux-steam/depotcache` (it
  lives as long as the install it describes). An update that still ends `state is 0x6` is retried once as a new install
  over the files (the `appmanifest` kept as `.pre-fresh`, put back if it does not finish), as in icarus-server-flux.
  `validate` does not help: it starts from the same manifest.
- **Ports bind exactly as asked** (7777 and 27015 on game 1.4.0; the "7777 binds 7779" report of the AUR
  package did not reproduce). Public ports must avoid FluxOS's banned list (16100-16299 etc.).
- **Empty env = unset.** Flux stops a container with Docker's default 10 seconds.
- **`flux.log` is local** (`$FLUX_SERVER_DIR/flux-logs/flux.log`, 5 MB then one `.1`), never on the synced data volume.
  `flux_banner` prints the FluxCloud banner at container start and every generation; its text is tested.
- **Passwords are on the command line** (that is how the game takes them): `flux_redact` hides them in the
  container log and flux.log; the game's own log on the install volume has them.
- **The scheduled CI run publishes only with something to apply** (`.github/ci/needs-rebuild.sh`).
