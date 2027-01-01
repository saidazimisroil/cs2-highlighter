# CS2 Highlights

Turns a CS2 `.dem` file into a 16:9 highlight video of one player: it finds their best rounds
(multi-kills, won clutches, wallbangs, noscopes…), has CS2 record them from that player's view,
and joins the clips with a title card, labels and crossfades.

A demo has no video in it, so the footage is recorded by CS2 itself: HLAE opens the game, the
demo jumps from one highlight to the next while HLAE records each one, then the game closes.
You don't touch the game, but the PC is busy while it records — start a render and leave it.

## One-time setup

Needs Windows with CS2 installed (Steam), plus:

0. **Python 3.12+** (python.org, tick "Add to PATH") and **FFmpeg** on PATH — easiest:
   `winget install Gyan.FFmpeg`, then open a new terminal and check `ffmpeg -version`.
1. **PostgreSQL 17+** — CS Demo Manager needs it. Install from postgresql.org with
   *PostgreSQL Server* and *Command Line Tools*; keep port 5432 and remember the password.
2. **CS Demo Manager** (cs-demo-manager.com). On first launch, connect it to PostgreSQL.
3. In CS Demo Manager: **Settings → Video** → install **HLAE**. (This app passes the FFmpeg
   from your PATH to CS Demo Manager automatically.)
4. In CS Demo Manager, record one short test video from any demo by hand. This confirms CS2 +
   HLAE work with the current CS2 update before you queue a long render.
5. Make sure the `csdm` command is found: the app's header shows a green **CS Demo Manager** chip
   when it is. If it's red, add the CS Demo Manager install folder to `PATH`, or set
   `CSDM_PATH` to the full path of `csdm.exe`.

## Run

Double-click **`run.bat`**. The first run creates `.venv` and installs the Python packages, then
opens http://127.0.0.1:8765.

1. **Demos** (sidebar): paste the path of a `.dem`, or drop one on the page to upload a copy. CS2
   match demos are usually in `...\Counter-Strike Global Offensive\game\csgo\`. A downloaded archive
   works the same way, with no need to extract it first: FACEIT's `.dem.zst`, and `.dem.gz` /
   `.dem.bz2` from other sites. The app unpacks its own copy and leaves the archive alone. Each demo
   shows its map, final score, source (FACEIT / xPlay / Valve MM), date and size; the bin icon removes
   it from the list (the app's own copy is deleted, a demo added by path keeps its file).
2. Open a demo and pick the player (rows show their kills–deaths).
3. Pick a tab: *Best rounds* (best are pre-picked), *Knife kills*, *Missed shots*, *Deaths* (each
   death from the player's view, then replayed from the killer's; CS2 starts twice for this one,
   since the demo can only play forward in one run) or *Utility*.
   - *Best rounds* and *Knife kills* also list the **knife round** that FACEIT and xPlay matches
     start with, if the player got a kill in it. It isn't counted in the score, K–D or round numbers.
   - *Missed shots*: pick the guns in the chip row (snipers are pre-picked when the player used
     one). A burst — a spray, a double tap — counts as one miss when none of its bullets hit, and
     misses a few seconds apart share a clip.
   - *Utility*: one clip per grenade the player threw, to see how well it was thrown. The clip
     starts in the player's view (the line-up); when the grenade leaves the hand, a camera follows
     it until it goes off, then backs away to show what it did. Each clip's label says what came of
     it: how many enemies a flash blinded and for how long (or that it blinded nobody, teammates
     or the player), the damage of an HE or a fire, a molotov that was put out early or didn't
     burn. Clips the numbers call wasted are marked in the list. Pick the kinds of grenade in the
     chip row. Grenades thrown while another one is still in the air are recorded in a second CS2
     run. The follow camera needs the default `hlae` recording mode; it has no map data, so it
     flies along the grenade's own path to stay out of walls.
4. Untick/tick clips, set the options in **Settings** (kept between visits), then **Render video**.
   Besides timing, kill feed and quality, Settings can turn on **X-ray** (every player's outline
   through walls), **Names over heads**, and **Who's talking**, which shows the name of each
   player on voice chat at the left of the screen while you hear them.
   The video opens with a **hook**: the best kill of the picked clips, from 1.5 s before it, slowing
   down just before the shot (with a deep, slowed sound) and ending just after it. Then comes a short
   title card and the clips. Click **⚡ Hook** on another ticked clip to open with that one instead,
   or set **Opening hook** to Off in Settings. The hook is cut from footage that's recorded anyway,
   so it doesn't make CS2 record for longer.
5. **Videos** (sidebar) shows the render's progress and log, and every finished video in
   `data\output\`, with a player, a download link and a Delete button.
6. **Storage** (sidebar) shows how much disk space the app uses. Every render leaves its raw CS2
   recordings and clip pieces in `data\renders\`, about 1 GB per video, and a finished video no
   longer needs them: **Clean up** deletes them. It keeps the files of renders that are still
   running, and of failed ones, so that Retry doesn't have to record again. Open the list to
   delete a single render's files.

Recording speed: HLAE records frame by frame, so the video is smooth even on integrated
graphics, it just takes longer than real time. 720p is the default for that reason.

## Command line

```
.venv\Scripts\python -m app.highlights "C:\path\match.dem"                    # list players
.venv\Scripts\python -m app.highlights "C:\path\match.dem" --player NAME      # list highlights
.venv\Scripts\python -m pytest tests                                          # unit tests
```

## How highlights are scored

Per round, for the chosen player: 1 point per kill; +0.3 headshot, +0.8 wallbang, +0.6 through
smoke, +0.8 while flashed, +0.8 airborne, +1.0 noscope, +1.5 knife/zeus; +2 / +4 / +7 for a
3K / 4K / ace; +2 / +4 / +6 / +9 for a won 1v2 / 1v3 / 1v4 / 1v5; +1 for two kills within 2 s.
Kills in the knife round don't get the +1.5, since everyone has only a knife there.
Rounds scoring 3+ or with a special kill qualify; the top 8 are pre-selected. Each round is one
uncut clip from before the first kill to after the last, so a slow ace or clutch keeps the
walking in between. Tune the numbers at the top of `app/highlights.py`.

Clips show the full HUD and include player voices (`tv_listen_voice_indices -1`). A demo only
has voices if the server recorded them, so some demos stay silent.

## Recording modes

Set `CS2HL_RENDER_MODE` before `run.bat` to pick how CS2 is driven:

- **`hlae`** (default): the app launches CS2 through HLAE itself, with a generated cfg
  (`game\csgo\cfg\cs2hl\`) that uses HLAE's `mirv_cmd` to jump to each segment and record it.
  The demo only ever jumps forward, so the long jump to the first highlight happens once. Needs
  HLAE (`HLAE_PATH`, or CS Demo Manager's copy in `%USERPROFILE%\.csdm\hlae`) and CS2
  (found through Steam, or `CS2_PATH`). CS Demo Manager itself isn't used.
- **`config`**: one `csdm video --config-file` run. CS Demo Manager reloads the demo from the
  start for every segment, so long demos take much longer.
- **`per-clip`**: one `csdm video` run per segment (slowest; CS2 restarts each time).

## If recording fails

When CS2 crashes, doesn't start or closes early, the app tries again by itself (twice by
default; set `CS2HL_RETRIES` to change it) and keeps the clips already recorded, so only the rest
are recorded again. If it still fails, a **Retry** button appears on the failed render; it also
keeps what was recorded. If CS2 is open when a render starts, the app waits up to 2 minutes for
you to close it. Anti-cheat blocking HLAE isn't retried automatically, because it needs a reboot:
the log warns when the FACEIT or ESEA driver is running.

- **"Loader could not create requested process" / Access denied**: anti-cheat is blocking HLAE.
  For FACEIT, choose *Disable driver* from its tray icon and reboot (turn it back on before
  playing FACEIT).
- **CS2 crashes a few seconds after loading a FACEIT demo**: FACEIT demos start paused, and CS2
  (since the Oct 22, 2026 update) crashes when it then skips back to the demo's start. The
  default `hlae` mode avoids this by unpausing the demo as it loads; the `config` / `per-clip`
  modes don't, so use `hlae` for these demos.
- **The app warns about a demo's version**: CS2 itself crashes loading that demo, even without
  this app. Keep the demo and try after the next CS2 update. Known pairs go in `CRASHING_DEMOS`
  in `app/render.py` (none are listed right now); the warning stops by itself once CS2 updates.
- **CS2 starts with "Error - AfxHookSource2" dialogs** ("Problem in …\addresses.cpp",
  "…\DeathMsg.cpp", "Failed to detour DeathMsg functions"): CS2 updated after your HLAE was
  released, so HLAE can't find what it hooks. The sidebar then shows **HLAE outdated?**: click
  **Update HLAE** to install the newest release from advancedfx's GitHub (CS2 and HLAE must be
  closed). advancedfx usually ships a fix within a few days of a CS2 update. You can also download
  `hlae_*.zip` from https://github.com/advancedfx/advancedfx/releases yourself.
- **CS2 crashes on one demo**: try another. If that one works, CS2 can't play the first demo.
- **CS2 crashes on every demo**: usually a CS2 update broke HLAE (or CS Demo Manager's plugin in
  the `config` / `per-clip` modes). Use **Update HLAE** in the sidebar and try again.
- **Wrong number of video files** (`config` mode): try `CS2HL_RENDER_MODE=per-clip`.
- The generated cfgs are in `game\csgo\cfg\cs2hl\` while recording (`hlae` mode); the config sent
  to CS Demo Manager is saved as `data\renders\<job>\csdm-config.json` (other modes).

## Testing without CS2

`scripts\fake_csdm.bat` stands in for `csdm.exe` and writes test-pattern clips, to check the
rest of the pipeline: `set CSDM_PATH=%CD%\scripts\fake_csdm.bat` then `run.bat`.

## Layout

```
app/parser.py      demo → players, rounds (with alive rosters), deaths   (demoparser2)
app/highlights.py  scoring, clutch detection, clip segments              (pure functions)
app/camera.py      the camera that follows a grenade in utility mode     (pure functions)
app/render.py      recording modes; CS Demo Manager config + `csdm video` runner
app/hlae.py        `hlae` mode: cfg generation + launching CS2 through HLAE
app/compile.py     FFmpeg title card, labels, crossfades
app/jobs.py        one background worker (CS2 can only run once)
app/storage.py     folder sizes and deleting renders' working files      (Storage page)
app/main.py        FastAPI API + serves app/static
```
