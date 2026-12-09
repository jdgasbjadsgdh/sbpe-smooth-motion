# Smooth Motion for Windows SBPE

BarSteak's Smooth Motion as a plugin for Windows SBPE 1.7.0. It works on any
server, official play included.

StarBreak moves the world in steps. When the game draws a frame between two
steps, that frame normally shows the last step again, so motion stutters. With
this plugin, each object in that frame is drawn where it was at that moment.

With VSync unticked it can also draw extra frames, up to 300 frames/s by
default (`fps_max`), inside the time the game would otherwise spend asleep.

Only what is drawn changes. The plugin sends nothing, and it never adds,
removes or delays a step, so the game's messages to the server keep their own
timing (see [Draw-only](#draw-only)).

The plugin needs Windows SBPE 1.7.0 with its bundled 32-bit PyPy 3.6, and the
StarBreak Windows client. It works alongside other SBPE plugins and the
BarSteak client library.

## Install

Put **`smooth_motion.py`** into your SBPE folder's `plugins` folder (the
folder that holds SBPE's `config.ini` and `remote.log`). The name must be
exactly `smooth_motion.py`: SBPE silently skips `smooth_motion (1).py`,
`smooth-motion.py` or `smooth_motion.py.txt`. SBPE 1.7.0 loads it within a few
seconds, even while the game runs.

Check that it loaded: the top of the screen says **`Smooth Motion 1.3 loaded:
it starts when you are in a world`** for 15 s, and `remote.log` has
`loaded plugin_smooth_motion` and `Smooth Motion 1.3 ready`. In a world, that
line says what it does each time that changes:

| Line at the top of the screen | Meaning |
| --- | --- |
| `Smooth Motion on (between, up to 300 fps)` | Working, with extra frames. |
| `Smooth Motion on (between; VSync is on, so no extra frames)` | Working on the game's own frames (a display over 60 Hz). Untick VSync for more frames. |
| `Smooth Motion on (between; no extra frames: VSync is off, but frames wait for the display …)` | The graphics driver forces VSync (NVIDIA/AMD control panel): set it to "use the application setting" for StarBreak. |
| `Smooth Motion: nothing to smooth, every frame is already a step (VSync on?)…` | VSync on a 60 Hz display: nothing to do. Untick VSync in Graphics. |
| `Smooth Motion on (between; no extra frames: …)` | A different game build: smoothing works, extra frames don't. |
| `Smooth Motion stopped after an error (see remote.log)` | Send `remote.log`. |

On a BarSteak server with the BarSteak client there is no line in a world:
BarSteak's built-in Smooth Motion does it instead (Graphics menu, "BarSteak
Smooth Motion"), and `remote.log` says so. Since 1.3 the plugin waits only when
the BarSteak module's frame pacing is really in the game (its jumps at
`Stage::Run` and `WorldClient::doTimePasses`); with `fps_cap=1` or refused
hooks the module does not smooth, so the plugin does and shows its line. Anywhere
else, no line at all means SBPE did not load the file: check its name and folder.

To update, replace the file. To uninstall, delete it. The game is then exactly
as shipped from the next frame on.

## When it helps

It only helps when the game draws frames between steps:

- **VSync unticked.** The stock loop then draws about 156–167 frames/s at
  about 78–83 steps/s (it depends on how Windows wakes the game from its
  sleep), so every other frame repeats the last step.
- **A display of 120 Hz or more with VSync on.** At 144 Hz it draws about
  144 frames/s at about 72 steps/s.

With VSync on a 60 Hz display (the game's default), every frame is a step.
The plugin notices this, waits, changes nothing and says so on screen:
`nothing to smooth … Untick VSync in Graphics to use it`.

## Extra frames (fps_max)

With VSync unticked, the game spends most of each step asleep: about 10 ms of
every 12. While smoothing is on, the plugin draws extra frames in that time,
up to `fps_max` frames/s in all (the game's own frames count too). The default
is **300**; any value from 0 to 300 works, and `0` turns extra frames off.

- An extra frame is only a draw. No input is read, nothing is updated, stepped
  or sent, and other plugins get no `beforeUpdate`/`afterUpdate` for it (their
  `onPresent` overlays still draw).
- The game wakes when its own sleep would have ended. The plugin starts a
  Windows timer for the same milliseconds at the moment the game would have
  slept, and only starts an extra frame that will be done 1 ms before then.
- If a frame runs long anyway, extra frames pause for 2 s, longer each time it
  happens again (up to 60 s). `remote.log` says so.
- No extra frames with VSync on (the game's swap interval, read from its
  `SDL2.dll` as the Mac plugin does), when more than 1 in 10 recent Presents
  wait for the display (VSync forced by the graphics driver), while the plugin
  waits (60 Hz VSync, a BarSteak session), or in `mode = off`. Up to 1.3's
  first build, any one Present of 1.5 ms in the last 60 counted as VSync on,
  so a stray slow frame stopped extra frames with VSync unticked.
- `remote.log` has a line with frames/s, extra frames/s and steps/s 10 s after
  smoothing starts, then every `log_every` s.
- The camera and animations get the time since the frame before, so they move
  evenly. Over each stretch, the times add up to the game's own.

## Modes

| `mode` | What is drawn |
| --- | --- |
| `between` (default) | Each object between its last two step positions. Even motion, one step (about 13–14 ms) behind what the game knows. |
| `ahead` | Each object along its last step's motion. No delay, but it overshoots for one frame when something stops or turns. |
| `off` | The game as shipped. |

In every mode these objects are drawn where they are, as the game has them:

- new objects;
- objects that the game moved since the newest step, for example a position
  the server corrected;
- objects that jumped more than `snap` px in one step (doors, respawns,
  warps).

The camera, names and bars follow the drawn positions, because the game draws
them from the same positions.

## Settings

All optional. Add a `[plugin_smooth_motion]` section to SBPE's `config.ini`.
Saving `config.ini` applies the change within half a second.

```ini
[plugin_smooth_motion]
mode = between
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `mode` | `between` | `between`, `ahead` or `off`. An unknown value logs a warning and uses `between`. |
| `snap` | `64` | A step longer than this many pixels is drawn as is (no smoothing). |
| `fps_max` | `300` | Most frames/s with extra frames, `0` to `300`. `0`: no extra frames. A value outside 0–300 logs a warning and is clamped. |
| `defer_to_barsteak` | `yes` | In a BarSteak session where the BarSteak client module's frame pacing is in the game, wait and let the module's own Smooth Motion (Graphics menu) do it. A module without its frame pacing does not smooth, so the plugin does. |
| `barsteak_servers` | `193.122.239.245` | Hosts treated as BarSteak, comma-separated. Localhost always is. |
| `show_status` | `no` | Show `smooth between  300 fps  83 steps/s  0.21 ms` at the top right. |
| `status_y`, `status_size` | `44`, `14` | Position and size of that line. |
| `notice_seconds`, `notice_y` | `15`, `112` | How long the line at the top of the screen (loaded, on, waiting and why) stays after each change, and where. `0`: never shown. |
| `log_every` | `60` | Seconds between the frames/s (and extra), steps/s and cost lines in `remote.log`. `0` turns them off. |
| `enabled` | `yes` | SBPE's own switch. `no` unloads the plugin. |

## How it works

**Where the frames are.** The disassembly of `mvmmoclient.exe` shows this:

- `Stage::Run` (0x465080) runs `XDL_DoEvents`, `Stage::doUpdate`, then
  `Stage::doDraw`.
- `Stage::doDraw` (0x465050) is exactly `XDL_Clear`, the stage's draw, then
  `XDL_Present`. These are the only call sites of Clear and Present.
- `WorldClient::doTimePasses` (0x4e09c0) works out `elapsed = NowMS - lastUpdate`:
  - If `elapsed` is 9 ms or less, it sleeps `10 - elapsed` ms and does not
    step. The frame drawn after that is a frame between steps.
  - Otherwise it sets `lastUpdate = NowMS` and steps the world, in 40 ms
    pieces. Each piece sends a `TimePasses` message to the server.

**The draw window.** SBPE runs plugin callbacks around these calls:
`afterUpdate` comes right before `XDL_Clear`, and `onPresent` right before
`XDL_Present`. The plugin wraps SBPE's `runCallbacks` on the manager instance:

1. After every plugin's `afterUpdate`, it moves the moving objects to their
   drawn positions.
2. The game draws.
3. After every plugin's `onPresent`, it puts the positions back.

So other plugins' update logic never sees a drawn position, and their overlays
line up with what was drawn.

**Restoring.** A position is put back only if it still holds the drawn value.
An object that the game moved in the meantime keeps its new position.

**Positions.** On each step (`lastUpdate` changed), the plugin reads the id,
x and y of every object in three places: the server's subworld, the other
players' subworlds and your own. It reads them from the game's memory with
one `ffi.unpack` per object list. An object counts as moving if it has the
same address and id as at the step before, and moved by `snap` or less.

**Timing.**

- `lastUpdate` is in whole milliseconds of `NowMS`. The plugin calibrates its
  own clock against it, using the smallest difference it sees.
- With VSync on, a frame reaches the screen some time after it is drawn, and
  that time differs between a step's frame and a frame between steps.
- The plugin learns both times and places each object at the moment its frame
  will be on screen, not the moment it is drawn. Without this, motion at
  144 Hz looks uneven.

**When it waits.**

- **Every frame is a step.** It looks at the last 32 steps. It starts smoothing
  when 8 of them had a frame in between, and stops below 3.
- **A BarSteak session.** If `barsteak_client.dll` is loaded and you are on
  localhost or a `barsteak_servers` host, the module smooths and this plugin
  waits.

**Extra frames.** `WorldClient::doTimePasses` calls `usleep(us)` at 0x4e0b2e;
it is the game's only `usleep` call, and MinGW's `usleep` is
`Sleep((us + 999) / 1000)`. `Stage::Run` calls `Stage::doDraw` at 0x4650ae, its
only call. The plugin points these two `call` instructions at its own
functions, after checking every byte around them and at both targets against
this build. If anything differs, it leaves them alone and logs
`no extra frames`.

- In place of the sleep: start a Windows timer for the same ms, draw extra
  frames (each through the game's own `Stage::doDraw`) while one fits, then
  wait for the timer. Extra frames are paced on a high-resolution timer
  (Windows 10 1803 and later), else on 1 ms sleeps and yields.
- In place of the draw: the game's own `Stage::doDraw` with the shared-out
  time.
- Removing the plugin, `enabled = no` or `fps_max = 0` puts both calls back.
  A reloaded copy takes them over from the old one.

**Self-healing.** Stock SBPE 1.7.0 never calls `onUnload` when a plugin file is
removed or reloaded. The wrapper therefore checks on every frame that its
plugin is still loaded. If it is not, it puts positions back and unwraps
itself. A reloaded copy first releases the old copy's wrapper.

## Draw-only

The plugin writes object positions only inside the draw window, and puts them
back before the next frame's input and step.

The game sends a `TimePasses` message on every step, so step timing is traffic
timing. The plugin sends nothing and never adds, removes or delays a step:

- Extra frames run only inside the game's own sleep, and the game wakes when
  that sleep would have ended. In the simulation, every step happens at the
  same moment, with the same elapsed time, as without the plugin.
- Extra frames read no input and update nothing, so they cannot send
  (`WorldClient::updateInput` sends from the event and update calls, which
  extra frames do not make).

The one effect it does have: with VSync off, its Python time per frame makes
each frame slightly longer, as any SBPE plugin's callbacks do. The game then
steps a fraction of a millisecond later, with a correspondingly longer
`elapsed`. Extra frames do not add to this, because they end 1 ms before the
game's sleep would.

## Measurements (offline)

**All of these are offline. No Windows machine or VM was available.** They
come from a simulation of the stock loop. It uses SBPE's real cffi structures,
SBPE 1.7.0's real plugin manager, and the doTimePasses rule above. Each frame
is measured at the moment it reaches the screen.

**Smoothing alone** (no extra frames; `python3 -m unittest tests.test_sim`).
Timer model: every sleep ends 1 ms late.

| | VSync off: stock | VSync off: plugin | 144 Hz: stock | 144 Hz: plugin |
| --- | --- | --- | --- | --- |
| frames/s | 156.2 | 156.2 | 143.9 | 143.9 |
| steps/s (TimePasses) | 78.1 | 78.1 (same) | 72.0 | 72.0 (same) |
| frames repeating the last position | 50 % | 0 % | 50 % | 0 % |
| largest error from steady motion | 2.72 px | 0.46 px | 1.79 px | 0.47 px |
| speed per frame (× true speed) | 0 – 7.6 | 0.91 – 1.59 | 0 – 2.0 | 0.77 – 1.10 |

At 60 Hz VSync, the plugin's output is identical to stock.

**Extra frames.** From `python3 tests/frames_table.py`: 3000 runs of the
game's loop, with and without the plugin. Timer model: Windows wakes on 1 ms
ticks, so `Sleep(ms)` and a timer of `ms` end on the same tick. Present takes
0.1 ms with VSync off. "draw" is the game's own draw time per frame; the
plugin's Python time comes on top.

| | stock frames/s | plugin frames/s | steps/s | steps vs stock | frame gap p1–p99 | frames repeating |
| --- | --- | --- | --- | --- | --- | --- |
| VSync off, draw 1.5 ms, fps_max 300 | 166.7 | **300.1** | 83.3 | identical | 1.8–6.0 ms | 0 % |
| VSync off, draw 1.5 ms, fps_max 240 | 166.7 | 240.0 | 83.3 | identical | 1.8–10.2 ms | 0 % |
| VSync off, draw 1.5 ms, fps_max 200 | 166.7 | 200.0 | 83.3 | identical | 1.8–10.2 ms | 0 % |
| VSync off, draw 3 ms, fps_max 300 | 153.9 | 230.8 | 76.9 | identical | 3.3–6.3 ms | 0 % |
| VSync off, draw 4.5 ms, fps_max 300 | 133.4 | 133.4 (none fit) | 66.7 | identical | 4.8–10.2 ms | 0 % |
| VSync off, fps_max 0 | 166.7 | 166.7 | 83.3 | identical | 1.8–10.2 ms | 0 % |
| VSync 144 Hz | 144.0 | 144.0 (no extra) | 72.0 | identical | 6.9 ms | 0 % |
| VSync 60 Hz | 60.0 | 60.0 (no extra) | 60.0 | identical | 16.7 ms | 0 % |

With 2 % of draws taking 9 ms out of the blue (`test_frames.py`), 4 of about
2200 extra frames ran late in 3000 runs. Each paused extra frames. Steps that
came late: 73 of 1500, against 74 of 1500 without the plugin.

**Python cost per frame.** Measured with `python3 tests/bench.py`. This was on
**CPython 3.15 + cffi on an arm64 Mac**, not the game's 32-bit PyPy 3.6.
PyPy's JIT should make these loops faster, but that is unmeasured. About a
third of the objects were moving.

| objects (moving) | step frame mean / p99 | frame between (and extra frame) mean / p99 |
| --- | --- | --- |
| 144 (75) | 0.10 / 0.11 ms | 0.04 / 0.06 ms |
| 344 (145) | 0.22 / 0.24 ms | 0.08 / 0.11 ms |
| 1044 (341) | 0.57 / 0.61 ms | 0.18 / 0.25 ms |
| 3044 (948) | 1.66 / 1.75 ms | 0.50 / 0.68 ms |

Re-measured for 1.1; three runs agree within 3 %. The 1.0 table showed 3–6
times these, from a single run before the rounding was inlined. What made that
gap was not pinned down.

In the game, the cost is in `remote.log` every `log_every` seconds
(`ms Python per frame`), and in the status line.

## Limits

- **Extra frames need VSync unticked.** With VSync on, the display sets the
  frame rate and the plugin draws none.
- **The wake-up moment is inferred, not measured.** That a Windows timer of
  `ms` ends on the same tick as `Sleep(ms)` comes from how Windows runs both
  on its timer tick. If it were ever later, a step could come up to 1 ms late.
  Set `fps_max = 0` to rule this out.
- **More CPU and GPU.** At 300 frames/s the game draws about twice as often.
  Each extra frame costs the game's draw plus the plugin's per-frame cost.
- **Only this build.** Extra frames need the exact `mvmmoclient.exe` code they
  were made for. With any other build the plugin still smooths, without extra
  frames.
- **Lower caps space frames less evenly.** At 300 frames on screen are at
  most about 6 ms apart; at 200 or 240 some steps get no extra frame.
- **Nothing to smooth at 60 Hz VSync.** Every frame is a step there.
- **`between` adds one step of delay** to what you see (about 13–14 ms). Use
  `ahead` if you would rather have no delay and accept overshoot on stops.
- **Your own character** is smoothed like everything else. An object the game
  moved outside a step (a server correction) is drawn as is for that frame.
- **Cost grows with the number of objects.** Each step reads every object, and
  each frame writes every moving one. See the cost table above.
- **32-bit SBPE 1.7.0 only.** The offsets come from SBPE's own cdefs, and
  `tests/test_native.py` checks them against the BarSteak module's.

## Tests

These are for development and are not needed in the game. They need Python 3
and `cffi`. Point `SM_SBPE_DIR`, `SM_SBPE_ZIP` and `SM_WINDOWS_EXE` at your SBPE
folder, the SBPE 1.7.0 zip and the game's `mvmmoclient.exe`; a suite that needs
one of them is skipped without it.

```bash
python3 -m unittest discover -s tests
```

| Suite | What it covers |
| --- | --- |
| `test_logic.py` | Smoothing on fake memory: both modes, restore, objects moved/replaced/added/removed, snap, stalls, idle detection, the clock, rounding, BarSteak hosts, Python 3.6 syntax |
| `test_plugin.py` | Loads the plugin through SBPE's real manager, both the BarSteak-patched one and the stock 1.7.0 one. Covers: no change to any byte outside the draw window, what other plugins see, step and send counts against stock, 60 Hz/144 Hz/VSync off, modes, BarSteak deferral, reload/disable/unwrap, error isolation, status line |
| `test_native.py` | 32-bit structure offsets compiled with MinGW, checked against the BarSteak module. The doTimePasses and Stage::Run/doDraw facts above, in the real `mvmmoclient.exe`: the bytes the plugin checks, the two calls, calling conventions, and the x86 adapters disassembled. `SM_SLOW=1` adds whole-file checks: no draw function sends, only updates write positions, and the two calls are the only ones |
| `test_sim.py` | The smoothness table above |
| `test_frames.py` | Extra frames over SBPE's real manager: every step and send identical to stock at fps_max 300/240/200, 300 fps, VSync detection, draw time shared out and given back, late frames and pausing, other plugins' callbacks, draw-only, BarSteak deferral, unload, errors |
| `test_native_win.py` | The Windows side over emulated 32-bit memory holding `mvmmoclient.exe`'s own bytes: what is written where, the adapters, refusing another build or changed code, giving the calls back, the timers |
| `test_notice.py` | The line at the top of the screen for every state, through the stock 1.7.0 manager; which file names SBPE loads |
| `frames_table.py` | The extra-frame table above (not a test) |
| `bench.py` | The cost table above (not a test) |

**Not yet tested live on Windows.** Nothing here ran in the game: all numbers
are from the simulation and from a Mac. Check the line at the top of the screen
and `remote.log` after installing. If
something misbehaves, delete `plugins/smooth_motion.py`.
