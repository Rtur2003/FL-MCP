# What it can do, and by which route

Routes, from most to least certain. The server tries them in this order and says which one it used.

1. **API**: FL's documented scripting API, through the controller script.
2. **UI**: FL's own interface driven from inside FL (windows, keys, the browser) through the same script. Works on what the FL build exposes (`fl_status probe=true`).
3. **File**: a `.flp`, `.mid` or audio file written or read on disk.
4. **Command line**: FL started with `/R /E<fmt> /F<folder> /O<folder>` inside a hidden Win32 desktop (`CreateDesktopW` + `SW_HIDE`, `always_copy=True`) to render a saved `.flp` in parallel without stealing focus or interrupting an open FL window.
5. **Desktop**: screenshots, keys and mouse (`stealth`, `polite`, `foreground`). Off until `fl-mcp desktop on` (defaults to `polite`).

Confidence: **verified** = tested against real FL files or a reference implementation; **tested** = tested against the fake FL built on the official stubs; **unseen** = depends on live FL behaviour no test here can show (the first `fl-mcp selftest` on a real machine settles it).

| Area | Route | Confidence | Notes |
| --- | --- | --- | --- |
| Transport: play, stop, record, loop, metronome, tempo, position; save, undo | API | tested | `undo`/`redo` take a step count; a produced song is one undo step; `checkpoint` and `rollback` take back the server's edits, including names, colours, mutes and step grids (live on FL 25.2.5) |
| Read project state, channels, mixer, patterns, playlist tracks, **every plugin** | API | tested | Paged; default and empty items skipped |
| Name, color, volume, pan, mute, solo of channels, mixer tracks, patterns, playlist tracks | API | tested | Volume and pan in real units |
| Mixer routing: insert assignment, sends and send levels | API | tested | |
| **Any plugin, stock or third party**: find a parameter by name, set it in the plugin's own units, set many at once | API | verified (FL 2025) | Solves against the plugin's displayed text; plugins that report no text fall back to 0-1 values |
| Presets: list names, load by name, step | API | verified (FL 2025) | Depends on the plugin reporting presets to the API |
| Plugin chains by role: check order, set compressor/limiter/reverb/delay values by meaning | API | verified (FL 2025) | Works on plugins already loaded |
| Drum patterns in the Channel Rack | API | verified (FL 2025) | Step sequencer: steps, velocity, pitch |
| Melodies, chords, bass lines | File + UI | verified (FL 2025) | Dialogless piano roll script in `Settings/Piano roll scripts` (`inbox.json` + `_BAKED` fallback for sealed FL builds); supports `bar\|beat` timing, `transform=` DSL (`humanize`, `swing`, `transpose`, `snap`, `legato`, `ramp`, `ratchet`), content-digest idempotency, and WinRT OCR auto-arming |
| Whole song as notes | File | verified | Standard MIDI File + `.fsc` score read/write (`FSC_FORMAT = 16`), a track per part, section markers |
| Whole song / expand existing loop | File | verified | `.flp` & `.zip` authoring/arrangement (`flp`, `arrange`): channels, samplers, `.fst` presets, `.sf2` SoundFonts, contrasting multi-section expansion keeping user patterns untouched, playlist clips (`FL 20..26+` 32/60/80/88-byte records), up to 500 inserts, `end` markers, and `verify()` offline checks |
| Open or save a project | Desktop | verified (FL 2025) | `fl_desk macro=open` / `save` (waits for idle and restores focus in `polite` mode) |
| Create a channel, load a plugin or sample | UI, then Desktop | verified (FL 2025) | `fl_ui action=load` confirms `TQuickPopupMenuWindow` via `PostMessageW`/client coords on Windows without moving the cursor, or JXA `Add` menu automation on macOS; `fl-mcp selftest --deep` tests it on your FL |
| Place playlist clips | File | verified | In a written `.flp` (auto-updates arrangement `end` marker) |
| Window state, key presses, browser walking | UI | verified (FL 2025) | Uses `ui.navigateBrowser` and friends (`probe` confirms 13/13 on FL 2025 API 40) |
| Render or export audio, MIDI, ZIP | Command line, Desktop | verified (FL 2025) | `FL64.exe /R /E<fmt>` / `/M` (MIDI) / `/Z` (Zipped Loop Package) in an isolated hidden Win32 desktop when `project=` is given on Windows, or `fl_desk macro=export` in `polite`/`foreground` for the open project |
| Loudness, transcription & vocal masking | File | verified / tested | BS.1770-4 / EBU 3342 loudness + active-region RMS; `transcribe` (BPM, Krumhansl key, F0 melody); `masking` (STFT vocal vs bed collision + EQ cuts) |
| Spectrum, stereo width, correlation, mono loss, low-end width | File | tested | 7 bands; correlation and mid/side from the channels |
| Compare with a reference track | File | tested | `fl_audio action=compare`: loudness, width, crest factor and band differences, and `moves`: what to do about each in the order to do it, loudness last |
| Master to a loudness target | API + Desktop | verified (FL 2025) | `fl_audio master`: export, measure, move the limiter's gain by the error, repeat (3 adjustments at most) |
| Level balance, auto-fix & bus routing | API | verified (FL 2025) | `fl_mix balance` (roles from the plan or the channel names; reads each peak again after the faders move), `fix` (role pan, kick/bass/snare centred, mud cuts on the mixer EQ, clip gain, an unnamed insert named after its one channel; leaves pans and EQ bands set by hand and lists them in `kept`), `bus` (send routing + levels); chunked >64-track peak metering. Peaks are dBFS: FL's meter scale is converted by the law measured on 25.2.5, and the master is FL's linear peak |
| Problem finding: clipping, headroom, routing, pan, missing plugins | API | verified (FL 2025) | `fl_mix doctor`, worst first, with `next`: the listen call for the loudest tracks |
| Find sounds & similar samples | File | verified (FL 2025) | `fl_library`: multi-role CSV search, weighted Euclidean audio similarity (`similar`), genre drum kits, presets/SoundFonts |
| See the screen, click, type | Desktop | verified (Windows 11) / tested (macOS) | `stealth` (`PrintWindow` + `PostMessage`, zero focus steal), `polite` (background first, idle gate + restore window), and `foreground`; opt-in |
| Automation: mixer level, pan and stereo, channel volume, pan and filter, tempo | File | verified (FL 2025 render) | `automation` in a score: event automation in its own pattern and playlist clip, linear or hold; `inspect` reads it back. Faders and channel volume use FL's measured curve, so a requested dB is the rendered dB |
| Chop and treat audio: slice by transients or grid, re-order, roll, pitch, gate, stutter, tape stop, half-time, stretch, pump, sweep, reverse reverb, delay throw, crush, lo-fi, granular | File | verified (FL 2025 render) | `fl_audio action=chop` with a recipe; positions in beats; `export` returns the slices as sampler channels with notes in a score. A project built from that score renders in FL identical to the engine's audio (correlation 1.0000, residual -68 dB). `fl://guide/sample` |
| Reference scores | File | tested | `inspect` on a `.mid` or a score `.json`: range, velocity, timing and texture per part, and what is still schematic; `fl://example/score` is a complete score |
| Know what was edited by hand in FL | API | verified (FL 2025) | The change feed: FL's own change reports, with the server's edits taken out; `fl_status` returns `changed` (mixer tracks and channels by index, other areas by name) once per client |
| Look at edits before they reach FL | Host | verified (FL 2025) | Draft mode: `fl_transport action=draft value=1` queues every writing call, `apply` runs the queue under one checkpoint, `discard` drops it |
| Hear what plays: loudness, crest, stereo, spectrum | OS loopback | verified (Windows 11) | `fl_mix action=listen` with the `listen` extra. The whole output device at the system's volume; not an ASIO device; macOS needs a virtual device |
| Hear mixer tracks one at a time and find the bands two of them crowd | OS loopback | verified (FL 2025, Windows 11) | `fl_mix action=listen targets='1,2,5'`: per track loudness, peak and seven bands, and collisions with the track to cut; `apply=true` makes the cut on the mixer's own EQ and measures it. Up to 8 tracks, a minute in all; mutes are put back |
| Diff and audit of `.flp` files | File | verified (239 real projects) | `fl_produce action=audit` (missing samples, empty patterns, unrouted channels, empty playlist) and `action=diff` (tempo, channels, patterns, playlist, mixer), without FL |
| Sidechain a Fruity Limiter from another mixer track | API and a preset file | verified (FL 2025, on FL's meter) | `fl_mix action=sidechain targets='1->5'`: route at level 0, the limiter's sidechain input, and with `apply=true` starting values; `targets='0->5'` takes the input away. The limiter's own settings are kept |
| Measure how far a track ducks | API | verified (FL 2025) | `fl_mix action=meter targets='1->5'`: the same bars twice, the second time with the trigger muted, compared on FL's peak meter by song position. Good to a dB or two; against the master's linear peak it read 7.7 for 7.3 dB and 22.8 for 22.8 dB |
| Recording by MIDI, the sidechain source of other plugins, automation clip channels, plugin parameters automated in a file | not done | | Plugin parameters are set live (`fl_param`); the rest is possible through the desktop tier case by case |

## How a professional works, and where this follows it

| Practice | What the server does |
| --- | --- |
| Choose tempo and key to the genre | Each genre has tempo ranges and default scales (house 120-128, techno 125-140, trap 130-160, boom bap 84-96, lo-fi 68-84...). Minor, major and the hicaz scale (oriental trap) are supported. |
| Arrange in sections | Intro, build, drop, break, outro with intensity curves and role lists per section. |
| Drums as one-shots, from one kit | Drum parts are one-shots with short gates; hat, clap and percussion get their own groove (swing, ghost notes, rolls). `fl_library kit` picks all drum samples from one pack. |
| 808 bass | Glides are written as slide notes in a `.flp`; mono bass lines are cleaned so notes never overlap. |
| Gain staging | Role peak targets that vary by genre (base values: kick -8 dBFS, bass -9, snare -10, clap -12, hats -20), master kept under -3 dBFS before the limiter; `fl_mix balance` moves faders until they are met. |
| EQ and compression by role | High-pass per role, small cuts and lifts, compressor starting points per role (`data/plugins.json`), set in real units on the plugins the track has. |
| Sends | Reverb and delay on shared send tracks; send levels per role are part of the plan. |
| Check with meters | LUFS against the genre's release loudness, true peak under -1 dBTP, crest factor, stereo and mono compatibility, spectrum against a reference. |
| Variation | Fills, drop-outs, rolls, humanization and melody variation (see ARCHITECTURE.md). |

Sidechain ducking depth is part of the plan as advice. A plugin's sidechain *source* is chosen in the plugin's own window, which the API cannot reach. For Fruity Limiter the server sets it anyway: the limiter keeps the input number in its state, so `fl_mix action=sidechain` loads a preset file that carries the number and writes the limiter's settings back. Other compressors still need their own window or the desktop tier.
