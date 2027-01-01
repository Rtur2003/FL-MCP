# FL-MCP

MCP server for **FL Studio**. Any MCP client that can start a local server (Claude, Codex CLI, Gemini CLI, Cursor, VS Code, local models) can inspect and control the FL Studio running on your computer: drive every plugin by name and in real units, produce a whole song fast, mix and master it by measurement, and do the things FL's scripting API cannot.

![FL-MCP writes a drum pattern, names and colours mixer tracks, plays, then rolls everything back in FL Studio 2025](docs/assets/fl-mcp-rollback-demo.gif)

> **Free, and built by one person.** FL-MCP is MIT licensed and every release is checked against a running FL Studio. If it saves you time, [sponsor the work](https://github.com/sponsors/Rtur2003), one time or monthly.

- **Local.** The server runs on your machine and talks to FL Studio through a virtual MIDI port. No cloud is involved in controlling FL.
- **14 tools, about 4k tokens** for the whole list (a test holds the line). Flat schemas (no `$ref`/`anyOf`/`title`) and plain JSON results, so small and strict models can use them. An opt-in 15th tool, `fl_desk`, adds screen and keyboard control.
- **A song finished while FL is closed.** Mix a saved project to role targets, master it to a loudness, cut a loop without a seam, or write the whole delivery (master, stems, MP3, MIDI, measurements): `fl_audio` renders in a hidden FL Studio, measures, corrects and renders again. Your project is never changed.
- **It listens.** Drums, chords, bass and groove of a recording come back as notes; a drum loop becomes a project you can edit; presets are chosen by how they sound, not by their name.
- **Beyond the API.** Where FL's scripting API stops (load a plugin, write notes, export audio, create channels), a ladder of other routes takes over: FL's own UI driven from inside FL, generated `.flp` projects, FL's command-line render, and the desktop. See `docs/CAPABILITIES.md`.
- **Playbooks for every client.** 19 playbooks (drums, bass, arrangement, sound design, vocals, reference matching, mixing, mastering, delivery, review, careful editing and more) tell a model which calls to make, in what order, and which numbers to check. One source, four readers: the tool call `fl_api module=guide`, MCP resources, MCP prompts and Claude Code skills. A test fails when a playbook names a tool, action or parameter that does not exist.
- **Look before it happens.** `fl_transport action=draft value=1` stages every edit instead of applying it. You read the queue, drop what you do not want, then `apply` runs the rest under one checkpoint.
- **Knows what you changed by hand.** FL Studio tells the controller script what changed, and the script tells its own edits from yours. `fl_status` returns `changed` once per client, so a model stops working from a picture of the project that is no longer true.
- **Hears what plays.** `fl_mix action=listen` records the output for a few seconds while the project plays and returns loudness, crest, stereo width and a seven-band spectrum, with no render (the `listen` extra). Give it tracks and it hears each one alone and names the bands two of them crowd.
- **Checks its own moves.** A change to the mix comes back with what it measured, not what it meant: a cut reports how many dB the band fell, a sidechain how far the track ducks, a fader pass where each peak landed.
- **Safe link to FL:** a small controller script inside FL answers framed MIDI CC messages. No `exec`/`eval`, no network, no SysEx. Only allowlisted FL API modules are reachable.
- **Fast.** A MIDI frame orders each request and a file in the script's folder carries anything long, so a read returns in 12 to 16 ms whether the answer is 200 bytes or 6 kB (measured on FL Studio 25.2.5; `docs/FL_STUDIO_NOTES.md`).
- **Reads projects without FL.** `fl_produce action=audit` checks a `.flp` for missing samples, empty patterns, unrouted channels and an empty playlist; `action=diff` compares two versions of a project. 239 real projects audit in 4 seconds.
- **Goes on tomorrow.** `fl_transport action=note` keeps a plan and notes with the project. A new chat, or another model in another client, sees the next open step in its first `fl_status`, and you can read, write and tick in the Studio window.
- **Reversible.** Every edit is journaled. `fl_transport action=checkpoint` marks a point and `rollback` returns to it, restoring the names, colours, mutes, step sequencer grids and mixer EQ bands that FL's own undo leaves behind.
- **Audio, not only notes.** `fl_audio action=chop` slices a loop by transients or grid, re-orders it, and stutters, gates, tape-stops, stretches, pumps and sweeps it, then hands the slices back as notes on sampler channels. A project built that way matches the engine sample for sample in an FL Studio render.
- Windows, macOS, and Linux with FL Studio under Wine; FL Studio 2024+ (scripting API 33+). Python 3.10-3.12 (`python-rtmidi` has no wheels for 3.13+; the commands below have `uv` fetch 3.12).

> **Status.** Verified live against **FL Studio 2025 (`Producer Edition v25.2.5 [build 5319]`, API 40)** on Windows 11 (`fl-mcp selftest --deep`: 26/26 checks passing), as well as against a stateful fake FL built on the official API stubs, real FL Studio project files (`.flp`), and the ITU-R BS.1770 reference loudness filter. After setup run `fl-mcp selftest`: it checks every layer against your FL, puts back what it touched, and saves a report you can send with an issue.

## Setup

**Quickest setup** (needs [uv](https://docs.astral.sh/uv/): `winget install astral-sh.uv` on Windows, `brew install uv` on macOS):

```bash
uv tool install --python 3.12 "fl-mcp[audio] @ https://github.com/Rtur2003/FL-MCP/archive/main.zip"
fl-mcp onboard --install-midi
```

Close FL Studio first. If the terminal does not know `fl-mcp`, run `uv tool update-shell` and open a new one. Add `--desktop` to turn the opt-in screen and keyboard control on as well.

To update later: `uv tool upgrade --reinstall fl-mcp`, then `fl-mcp install` and restart FL Studio once.

`fl-mcp onboard` installs the FL Studio controller & piano roll scripts (FL 20–26+), ensures the virtual MIDI port (`loopMIDI` on Windows / CoreMIDI IAC on macOS / ALSA Midi Through on Linux), pairs FL Studio's F10 MIDI settings automatically in Registry on Windows (when FL is closed), starts the persistent background Studio + HTTP MCP daemon, and registers detected AI clients across **12 clients** (`claude-desktop`, `claude-code`, `cursor`, `vscode`, `windsurf`, `gemini`, `antigravity`, `codex`, `cline`, `roo-code`, `zed`, `opencode`). Use `fl-mcp config <client|all> --write --transport http` or Studio's **One-Click Auto-Setup** button for individual control.

**Manual setup steps:**

**1. Install:**

```bash
uv tool install --python 3.12 "fl-mcp[audio] @ https://github.com/Rtur2003/FL-MCP/archive/main.zip"
fl-mcp setup --write
```

`fl-mcp setup` copies the controller script and the piano roll script into `Documents/Image-Line/FL Studio/Settings` (on Linux, the one in the Wine prefix), checks the MIDI port, and prints (or with `--write`, writes) the registration for `--client <client|all>` (default `claude-desktop`). (`fl-mcp install` does only the copying; `--fl-dir` points at a user data folder elsewhere.) The `audio` extra adds numpy, scipy and soundfile for loudness analysis; leave it out for a smaller install. The `listen` extra (`fl-mcp[audio,listen]`) adds `soundcard`, which lets `fl_mix action=listen` record the output device on Windows and Linux.

**2. Loopback MIDI port**

- Windows: install [loopMIDI](https://www.tobias-erichsen.de/software/loopmidi.html) and create a port named `FL MCP`.
- macOS: Audio MIDI Setup > MIDI Studio > enable the **IAC Driver** (found automatically).
- Linux: ALSA's **Midi Through** port (found automatically). If it is missing, `sudo modprobe snd-seq-dummy`.

**3. FL Studio:** `Options > MIDI Settings`

- Input: select `FL MCP` (the IAC bus on macOS, `Midi Through Port-0` on Linux), enable it, controller type **FL MCP**, port number `N`.
- Output: select the same port, enable it, port number the **same `N`**.
- Restart FL Studio (or reselect the controller type to reload the script).

**4. Check:** `fl-mcp doctor` (each layer in one line), then `fl-mcp selftest` (every feature, with a report; `--deep` also loads a plugin through FL's browser and undoes it, and plays the project for some seconds).

**5. Add to your client:** `fl-mcp config <client|all> [--write]` prints or writes the config for `claude-desktop`, `claude-code`, `cursor`, `vscode`, `windsurf`, `gemini`, `antigravity`, `codex`, `cline`, `roo-code`, `zed`, and `opencode` (`--source auto|git|local`, `--transport http|stdio`). Or use `fl-mcp onboard` to auto-configure scripts, virtual MIDI, FL F10 bindings, daemon, and detected clients together. For example:

```bash
claude mcp add --scope user fl-studio -- uvx --python 3.12 --from "fl-mcp[audio] @ https://github.com/Rtur2003/FL-MCP/archive/main.zip" fl-mcp
```

**6. Sounds and scripts (optional):** `fl-mcp vault download` fetches two SoundFonts, drum one-shots, reverb impulses, single-cycle waveforms and two small AI models, and puts 24 scores and five piano roll scripts into FL Studio's folders. Most of the download is one SoundFont of 148 MB; `--target samples|irs|waveforms|soundfonts|models|midi|fl-files` takes one part. The model that takes songs apart into stems (304 MB) comes only with `--target stems`. It prints the licence of the sample sources: read it before you release music with them.

Claude Desktop can instead install the `.mcpb` extension (`python packaging/build_mcpb.py` builds it); full release bundles (wheel, sdist, `.mcpb`, Claude Code plugin zip, standalone FL scripts bundle, `SHA256SUMS.txt`) are built via `python packaging/build_release.py` or automatically when a `v*` tag is pushed. Files released after 0.6.0 are signed by the workflow that built them; [docs/VERIFY.md](docs/VERIFY.md) shows how to check a download.


### Studio desktop app, background service & live traffic inspector

```bash
fl-mcp app                # launch FL-MCP Studio Desktop App (or run `fl-mcp-studio`)
fl-mcp app --native       # open zero-dependency native tkinter desktop control panel
fl-mcp app --install-shortcut   # create Start Menu / macOS .app / Linux .desktop launcher
fl-mcp service start      # detached daemon: Studio UI + http://127.0.0.1:8765/mcp + SSE
fl-mcp service status     # inspect running daemon PID, endpoints, autostart & log path
fl-mcp service autostart enable   # optional login autostart (Registry / launchd / systemd)
fl-mcp traffic --follow   # stream live MIDI TX/RX frames and MCP calls in terminal
fl-mcp templates          # list auto-discovered .flp project templates
fl-mcp uninstall          # list what setup, onboard and service put here; --yes removes it
```

`fl-mcp app` (and the GUI entrypoint `fl-mcp-studio`) launches the **FL-MCP Studio Desktop Application** in a chromeless OS window (Edge/Chrome `--app=` or `pywebview`, with a built-in `tkinter` fallback via `--native`) across Windows, macOS, and Linux (`x86_64` and `arm64`). It provides interactive DAW transport controls, Mixer & Channel Rack mute/solo buttons, live chord progression queuing/preview, 1-click song plan composition, 1-click FL script installation, 1-click AI client registration (HTTP & Stdio), and real-time MIDI CC / MCP traffic inspection (`~/.fl-mcp/traffic.jsonl`). The **Session** tab opens first: the journal of the server's edits with a roll back button on each entry, the staged edits of draft mode with apply, drop and discard, the log of what was edited by hand in FL, and a reader for the playbooks. The **Mixer** tab has a sidechain form (key, remove, measure the dip) and a mix check that lists what to fix, worst first, with a button for the safe fixes. The **Audio** tab hears the output or each track alone, cuts the band two tracks crowd, and lists the release gates of the last analysed file. Standalone native desktop app bundles are built via `python packaging/build_app.py`.

### Claude Code plugin

```
/plugin marketplace add Rtur2003/FL-MCP
/plugin install fl-studio@fl-mcp
```

The plugin starts the server and adds 19 skills, one per playbook (**setup**, **produce**, **compose**, **sample**, **transcribe**, **mix**, **plugins**, **automation**, **drums**, **bass**, **arrange**, **sound**, **vocal**, **reference**, **master**, **deliver**, **review**, **safe**, **handoff**), and four subagents: `producer`, `mix-engineer`, `mastering-engineer` and a read-only `project-reviewer`. See `plugin/README.md`.

## Tools

| Tool | What it does |
| --- | --- |
| `fl_produce` | **Fast production.** Builds a genre-aware song plan, expands existing loops into sections (`arrange` keeping user melodies intact), exports MIDI, or writes full `.flp`/`.zip` projects (`flp`, `inspect` for `.flp/.zip/.fsc/.fst`); `audit` and `diff` read `.flp` files without FL, and `diff` finds and restores earlier versions of a project; `score` builds a project from notes or from a drum loop; `edit` moves, cuts, mutes and places playlist clips and edits automation points of the open project |
| `fl_mix` | `listen` measures loudness, stereo and spectrum of what plays, without a render; `doctor` finds issues; `fix` applies 1-call pan/HPF/mud EQ/clip protection; `meter` & `balance` drive faders; `bus` routes sends; `sidechain` keys a track's Fruity Limiter from another track (`targets='1->5'`); `chain` sets compressors/limiters/reverbs/delays by meaning |
| `fl_audio` | **Audio & DSP.** BS.1770 loudness, active RMS, spectrum, stereo, faults (clicks, hum, noise, a cut end) & advice; `render` (`wav/mp3/ogg/flac`, `mid`, `zip`; `ops=loop` without a seam, `ops="pack ..."` for a delivery); `master` the open project or, with `project=`, a saved one (`ops=mix` mixes it first); `transcribe` (BPM, key, melody; `ops=` `drums`, `chords`, `bass`, `groove` or `hum`); `separate` (a song into drums, bass, other and vocals); `masking` (which stem hides which in the ear's critical bands, with EQ cuts; or vocal vs backing); `compare` with a reference, also verse with verse and chorus with chorus (`sections`), or `ops=ab` for before and after at equal loudness; `arc` (what changes from section to section); `chop` (slice, re-order, stutter, gate, tape-stop, stretch and pump a sample, or make a one-shot from nothing; `fl://guide/sample`). `ops=picture` adds an image, `ops=hear` ten seconds of sound |
| `fl_param` | **Any plugin**: filter by name or semantic category (`find="cat:Filter"`), solve real units (`real="-18 dB"`), batch `settings=`, read/load presets & `view="io"` routing; `settings="mutate=0.1"`, `keep=`, `back=` and `blend=` make new sounds from the one it has |
| `fl_list` | channels, mixer tracks (up to 500 inserts), patterns, playlist tracks or every plugin in the project |
| `fl_library` | indexes sample packs, `.sf2` & `.fst`; multi-role CSV `find` (`kick,snare,hat`), acoustic closeness `similar`, words about the sound (`"kick: short dark"`), presets played in a hidden FL and ranked by ear, genre drum kits, and installed plugins by what they do (`tape saturation`) |
| `fl_ui` | drives FL UI without mouse (`TQuickPopupMenuWindow` on Windows / JXA `Add` menu on macOS): focus windows, press keys, walk browser, `load` plugins/samples |
| `fl_status` | FL version, tempo, state; `changed` lists what was edited by hand since this client last looked; `include="summary,probe,log,memory"` returns 1-call project summary + 3-layer context/memory + cached API probe + traffic telemetry |
| `fl_transport` | play, pause, stop, record, loop mode, metronome, tempo, position (bar), save, `undo`/`redo` by steps, `history` of the server's edits, `checkpoint` and `rollback`; `draft` stages edits, `apply` runs them, `discard` drops them; `note` keeps the project's plan and notes |
| `fl_set` | name, color, volume, pan, mute, solo, stereo width (`stereo`, 1 wide to -1 mono), disk record arm (`arm`), routing (`fx`, `send`/`level`), select across channel/mixer/pattern/playlist |
| `fl_steps` | step sequencer: `on`/`off`/`clear` or velocity `grid` (`z.x.\|o...*4` tiling) with `swing`; warns if pattern length exceeds grid |
| `fl_notes` | queue/apply piano roll notes, chord progressions (`Am7@0:4` or `bar\|beat` `Dm7@2\|1:n/8`), `transform=` DSL (`humanize`, `swing`, `transpose`, `snap`, `legato`, `ramp`, `ratchet`, `arp`, `strum`, `rhythm`, `bass`, `voicelead`, `groove` ...), `delete`, `clear`, `preview`, `_BAKED` pyscript fallback |
| `fl_call` | raw FL scripting API, batched (`modules`: transport mixer channels patterns playlist plugins ui general arrangement) |
| `fl_api` | API reference for `fl_call`: signatures and `midi` constants (`api.json` through v45+); works without FL. `module="live"` compares it with the names the running FL build has; `module="guide"` lists the playbooks or returns the one that fits `query` |
| `fl_desk` | *opt-in* (`fl-mcp desktop stealth\|polite\|foreground\|on`). Non-intrusive screen capture (`PrintWindow`), background `PostMessage` keys, clicks, and macros that run the piano roll script, export audio, open and save projects |

Try: *"Make a 128 BPM techno track in F# minor, then mix and master it."*

## Fast production

`fl_produce` composes with a seeded engine (the same seed gives the same song) in 37 genres: house, tech house, techno, melodic techno, trance, psytrance, big room, future bass, UK garage, jersey club, hardstyle, eurodance, disco, drum and bass, jungle, dubstep, trap, oriental trap (hicaz), drill, phonk, grime, boom bap, lo-fi, trip hop, R&B, soul, pop, hyperpop, Turkish pop, rock, synthwave, reggaeton, dancehall, afrobeats, amapiano, cinematic and ambient. A plan has sections (intro, build, drop, break...), patterns for kick, snare, clap, hats, percussion, bass, chords, pad, arp, lead and fx, a playlist, markers, and mix targets per role (peak level, pan, EQ, send levels, sound hints). Fills, drop-outs, rolls and varying humanization keep it from sounding like a loop.

| Action | Result |
| --- | --- |
| `make` | plan + deliver: drums go into Channel Rack channels (matched by name: kick, hat, bass, lead...) as named patterns, with tempo, markers, EQ and pan; plus a `.mid` with every part, written to `~/.fl-mcp/out/` |
| `plan`, `show`, `genres` | build and read plans without touching FL |
| `apply`, `midi` | deliver or export a stored plan again |
| `queue` | send one melodic part to the piano roll (see below) |
| `inspect` | read a template `.flp`: channels, roles it can fill, patterns, playlist, automation; or a `.mid` / score `.json`: range, velocity, timing and texture per part, and what is still schematic (a MIDI file is also saved as a score) |
| `score` | build a project from a note-level score `.json` (`plan=`): sections, mixer levels, a tempo map and automation (fades, pan, filter, tempo); `fl://guide/compose` documents the format and `fl://example/score` is a complete one. A drum loop as `plan=` becomes a project whose hits are notes |
| `flp` | write a whole song as a project: every pattern and the playlist, a sound for each part (a kit of your samples, FL Studio's own instruments chosen by measurement, a tuned 808, risers and impacts), levels, EQ, one reverb and one echo, ducking under the kick, section markers. With `template=` it builds on your project, and `sounds=auto` adds only what is missing |
| `edit` | list and edit the playlist clips and automation clips of the open project: FL saves it, the file is backed up and edited, FL loads it again and saves it once more to prove the edit stayed; `plan=restore` goes back |

**Templates.** Without one the song starts from an empty project. Pass `template="auto"` (or a template name like `"4x4"`) to build on auto-discovered FL Studio templates, `inspect` with `template="list"` to list them, or pass any `.flp` path you saved (at least one named pattern with a note and one playlist clip). The template is never modified; the result is a new file. Channel names match roles automatically (`Kick`, `808 Bass`, `Lead Synth`...); `channels="kick=0,bass=3"` overrides. Open the result with `fl_desk macro=open` (desktop control on) or by hand.

### Chop and treat audio

```text
fl_audio action=chop path=break.wav ops="slice transient"            # slice table: beat, length, peak, low/mid/high
fl_audio action=chop path=break.wav bpm=170 ops="slice transient high; order 0 0 2 1 0 2 2x4 3r step=1/8 repeat=2; export"
fl_audio action=chop path=vox.wav ops="slice grid=1/8; order 0 0^12 0^7 _ 0^5 0^7 0^12/2 _ repeat=2; pump depth=10; throw at=7 time=1/8d"
```

24 operations: `slice` (transients, grid or count), `order` (per step: reverse, roll, pitch, gate, gain, rest, swing), `shuffle`, `stutter`, `gate`, `tapestop`, `halftime`, `reverse`, `pitch`, `stretch`, `pump`, `sweep`, `swell` (reverse reverb), `throw` (delay throw), `crush`, `lofi`, `granular`, `dropout`, `fade`, `gain`, `normalize`, `repeat`, `trim` and `export`. Positions are in beats, so a recipe moves between loops and tempos. `export` writes a score `.json` with one sampler channel per step; `fl_produce action=score` turns it into a project whose hits are notes. The source file is never changed. `fl://guide/sample` has the argument table and recipes for boom bap, lo-fi, trap, drill, house, jungle, future bass and glitch.

### Piano roll notes

FL's API cannot write notes directly. `fl_notes` and `fl_produce action=queue` write them to `~/.fl-mcp/inbox.json` **and** embed a `_BAKED` fallback inside `FL MCP.pyscript` (handling sealed FL 25.2.5+ builds), select the channel, and focus the piano roll. Apply them with `fl_desk macro=script` (with WinRT OCR first-run popup arming on Windows) or run **Tools > Scripting > FL MCP** once — it **applies immediately (no Accept dialog)** and writes `state.json` back. `fl_notes(read=true)` verifies arrival (`applied: true`) and returns score stats. Notes support `[midi_note, start_beat, length_beats, velocity]`, `bar|beat` chord timing (`Dm7@2|1:n/8`), and `transform=` (`humanize`, `swing`, `transpose`, `snap`, `legato`, `ramp`, `ratchet`).

## Desktop control (opt-in)

```bash
fl-mcp desktop on         # same as `polite`; or name `stealth`, `polite` or `foreground`. `off` undoes it, `test` captures FL. Restart the AI client
```

`fl_desk` gives the model eyes and hands for what no API covers without interrupting your workflow: `stealth` strictly uses background `PrintWindow` capture and `PostMessage` keystrokes (never steals focus or moves the cursor); `polite` (default) tries background paths first, waits until you are idle before temporary focus if needed, and restores your previous window afterwards; `foreground` switches directly to FL. Input goes to FL windows only, dangerous keys (`alt+f4`, `ctrl+alt+del`, `cmd+q`) are blocked, and moving the mouse to `(0, 0)` triggers an immediate failsafe. Windows uses user32/GDI/dwmapi; macOS uses CoreGraphics, System Events, `screencapture` and Vision, and needs the Accessibility and Screen Recording permissions; Linux needs an X11 session with `xdotool` and `xprop` (ImageMagick for pictures, `tesseract` to read menus), and there keys reach FL only while it is in front. `fl_desk action=status` lists what is missing under `problems`.

## Playbooks, prompts and resources

A playbook is a short procedure for one job: the calls to make, their order, the numbers to check and the mistakes to avoid. There are 19:

| Playbook | Use it when |
| --- | --- |
| `setup`, `plugins`, `automation` | connecting FL, driving a plugin in real units, writing automation |
| `produce`, `compose`, `arrange` | making a track from a plan, writing a note-level score, turning a loop into a song |
| `drums`, `bass`, `sound`, `sample`, `transcribe` | programming a groove, writing an 808 or bassline, designing a sound, chopping audio, reading notes out of audio |
| `vocal`, `mix`, `reference`, `master`, `deliver` | seating a vocal, balancing, matching a reference track, mastering to a target, exporting files |
| `review`, `safe`, `handoff` | judging a project without changing it, editing someone's project carefully, going on in a new chat |

Every client reaches them, whatever it supports:

- **A tool call**: `fl_api module=guide` lists them with one line each, and `fl_api module=guide query="kick and 808 fight"` returns the one that fits. This works in clients that only know tools.
- **Resources**: `fl://guide/<name>`, beside `fl://live/traffic`, `fl://live/studio`, `fl://info/paths` and `fl://example/score`.
- **Prompts**: `make_beat`, `drum_groove`, `bassline`, `arrange_song`, `design_sound`, `seat_vocal`, `match_reference`, `mix_check`, `master`, `deliver`, `review_project`, `careful_edit`, `continue_project`, `load_plugin` and `fix_connection` carry the task and the playbook, so clients that show prompts as slash commands get one-step workflows.
- **Claude Code skills**: generated from the same files (`python scripts/build_plugin.py`; a test fails if they drift).

## Working on a real project

```text
fl_transport action=draft value=1         # from now on edits are staged, FL is not touched
fl_set kind=mixer index=3 volume=0.6      # -> staged as edit 1
fl_steps channel=0 on=[0,4,8,12]          # -> staged as edit 2
fl_transport action=draft                 # read the queue
fl_transport action=apply                 # one checkpoint, then both edits; stops at the first failure
fl_mix action=listen seconds=6 bar=9      # LUFS, crest, stereo and spectrum of what plays
fl_transport action=rollback              # back to the checkpoint if it sounds worse
```

`fl_status` adds `changed` when you edited something in FL yourself, for example `{"mixer": [7]}`, so the model reads those tracks again before it writes. Edits the server made are not reported back to it, plugin loads and screen input included. The Studio window's Session tab shows the same three things for a person: the journal, the staged edits and the hand edits.

A parameter name a tool does not have is refused, not ignored: `fl_param ... set="Ratio=4:1"` answers `fl_param has no parameter 'set'. Did you mean settings?` with the full list, so a model corrects itself in one step. Several clients can stage into the same queue; only one of them applies it at a time.

`fl_mix action=listen` records what FL Studio plays through the operating system. On Windows 10 (2004) and later it hears FL Studio alone; before that, on Linux (a monitor source) and on macOS (a virtual device named in `FL_MCP_LISTEN_DEVICE`) it hears the whole output device. It raises the capture to the peak FL Studio reads on its own master (`raised_db`), so loudness and peaks are what leaves FL whatever the system's volume (the same four bars read -18.0 LUFS with FL at 15 % and at 50 % of the system's volume). Where the whole device is recorded, anything else that plays is in the capture (`device` in the answer says which it was), so render for a release number. FL Studio must play through a Windows audio device: an ASIO driver that owns its device cannot be heard this way, and the tool says so instead of returning numbers. The Studio window's Audio tab has a Listen button that does the same for a person. With `targets="1,2,5"` it hears those mixer tracks one at a time (every other insert muted for the capture, all mutes put back) and names the pairs that crowd one band, with the track to cut; with `apply=true` it makes that cut on the mixer's own EQ, hears the track again and reports how far the band moved. The Audio tab shows the same as a table.

`fl_mix action=sidechain targets="1->5" apply=true` makes track 5 duck when track 1 plays. It routes track 1 to track 5 at level 0, loads a Fruity Limiter on track 5 when there is none, sets the limiter's sidechain input and, with `apply`, starting values (-24 dB, 4:1, 1 ms, 150 ms). FL's scripting API has no call for the input, so the server writes a small preset file named `FL-MCP sidechain <n>` into FL's user preset folder and steps the limiter to it; the limiter's own settings are read first and written back. `targets="0->5"` removes the input. The Studio window's Mixer tab has the same as a form. `fl_mix action=meter targets="1->5"` then says how far track 5 really dips: it plays the bars twice, once with track 1 muted, and compares FL's meter at the same positions.

## Limits

FL's scripting API cannot create channels or plugins, load samples, place playlist clips, edit automation clips, or render audio; this server does not fake those. The `.flp` writer, the save, edit and load round trip of `fl_produce action=edit`, FL's own UI, the command-line render and the desktop tier cover them; each reports plainly when it cannot. `docs/CAPABILITIES.md` lists what is possible, by which route, and how sure we are. `docs/RESEARCH.md` records what other FL, Ableton and DaVinci Resolve MCPs do and how paid MCP access is built. `docs/COMPARISON.md` sets FL-MCP beside the other public FL Studio MCP servers, feature by feature, including what they do that this one does not.

## Listings

- **MCP Registry**: `io.github.Rtur2003/fl-mcp` in the [official registry](https://registry.modelcontextprotocol.io/v0/servers?search=io.github.Rtur2003/fl-mcp). Each tagged release is listed by the release workflow.
- **Glama**: [glama.ai/mcp/servers/@Rtur2003/FL-MCP](https://glama.ai/mcp/servers/@Rtur2003/FL-MCP) shows the tools and a quality score.

[![FL-MCP on Glama](https://glama.ai/mcp/servers/@Rtur2003/FL-MCP/badges/score.svg)](https://glama.ai/mcp/servers/@Rtur2003/FL-MCP)

## Support the project

FL-MCP is free and MIT licensed. If it saves you time:

- [Sponsor the author on GitHub](https://github.com/sponsors/Rtur2003), one time or monthly. It keeps the project maintained and every release verified against FL Studio.
- Star the repository and tell another producer. That is how a tool like this gets found.
- [Open an issue](https://github.com/Rtur2003/FL-MCP/issues) with the output of `fl-mcp doctor` when something fails. A reproducible report is worth as much as money.

## Licence and credits

This repository builds an **unmetered** server: nothing needs a licence. A commercial build can bake in a licence service address; then `fl_produce` (new plans, `.flp` projects) and `fl_mix balance` use credits, everything else stays free and offline. `fl-mcp login`, `fl-mcp logout` and `fl-mcp account` manage the licence. See `docs/COMMERCE.md`.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `FL_MCP_PORT` | `FL MCP` | MIDI port name (substring match; `IAC` is tried on macOS, `Midi Through` on Linux) |
| `FL_MCP_TIMEOUT` | `2.5` | seconds to wait per attempt (two attempts) |
| `FL_MCP_DIR` | `~/.fl-mcp` | folder for plans, output, the library index and the piano roll exchange (set it before `fl-mcp install`) |
| `FL_MCP_SAMPLES` | unset | extra sample folders for `fl_library` (path-separated) |
| `FL_MCP_FL_DIR` | auto | FL Studio install folder(s) (for the command-line render) |
| `FL_MCP_FL_USER_DIR` | auto | FL Studio user data folder (`Settings/`, if moved outside Documents/Registry) |
| `FL_MCP_WINEPREFIX` | auto | Linux: the Wine prefix with FL Studio (the folder that holds `drive_c`) |
| `FL_MCP_WINE` | auto | Linux: the `wine` program for that prefix, when Bottles or Lutris keep theirs elsewhere |
| `FL_MCP_PROJECTS` | unset | extra folders where finished projects and exports are looked for |
| `FL_MCP_DESKTOP` | unset | `stealth`, `polite`, `foreground`, `1` (`polite`), or `0` (overrides `fl-mcp desktop`) |
| `FL_MCP_FL_PROCESS` | unset | extra process name(s) that count as FL Studio for `fl_desk` |
| `FL_MCP_DEBUG` | unset | log to stderr |
| `FL_MCP_TRAFFIC` | `1` | record MIDI TX/RX and MCP traffic to `~/.fl-mcp/traffic.jsonl` (`0` disables) |
| `FL_MCP_BOX` | auto | `0` keeps every payload on MIDI; a folder path makes the bridge and the FL script exchange long payloads there instead of in the script's folder |
| `FL_MCP_TEMPLATES` | unset | extra `.flp` template folders for `template="auto"` (path-separated) |
| `FL_MCP_PROFILE` | `full` | tool profile (`full`, `compact`, `produce`, `mix`, `read-only`) or `--profile` |
| `FL_MCP_LISTEN_DEVICE` | FL Studio alone, else the system's default output | the output device `fl_mix action=listen` records instead (needed on macOS: a virtual device such as BlackHole) |
| `FL_MCP_MIC` | off | `1` lets `fl_audio action=transcribe path="mic 8"` record the default microphone for that many seconds (60 at most), a name picks another one; without it no microphone is ever opened |
| `FL_MCP_ALLOWED_DIRS` | unset | folders the tools may read and write (path-separated); FL-MCP's own folder and FL Studio's are always allowed |
| `FL_MCP_RENDER_PRIORITY` | `below` | priority of a hidden render: `idle`, `below` (below normal) or `normal` |
| `FL_MCP_RENDER_TIMEOUT` | `900` | seconds a hidden render may stand still before it is given up |
| `FL_MCP_ALLOWED_HOSTS` | unset | more names under which the service may be reached (comma-separated), for a proxy or tunnel in front of it or a server started with `--host 0.0.0.0` |
| `FL_MCP_READONLY` | unset | `1` blocks all mutating bridge/project/note operations safely, for the tools and for the Studio window's buttons |
| `FL_MCP_SERVICE` | unset | licence service address (https); unset means unmetered |
| `FL_MCP_LICENSE` | unset | licence key to sign in with automatically, for a build with a licence service |

## Troubleshooting

Run `fl-mcp doctor`, then `fl-mcp selftest`. Typical causes of *No answer from FL Studio*: the port is not enabled for both input and output with the same port number, controller type is not `FL MCP`, the script was installed after FL started, or a modal dialog is open in FL. `FL MCP script is outdated`: run `fl-mcp install` again and restart FL. The FL script log is in `View > Script output`; `fl_status log=true` shows the script's own error list. The `setup` guide has a symptom-to-fix table.

## How it works

The server sends each request as JSON framed in 7-bit MIDI CC messages (channel 15 to FL, channel 16 back) with a checksum and automatic retry; the controller script de-duplicates retried requests, so nothing runs twice. The same port carries both directions, so a loopback port is enough. Several clients may use FL Studio at the same time: their requests take turns. A payload over 96 bytes is written to a file in the script's folder and the frame carries its length and CRC-32; if FL cannot write there, or a file does not match its frame, the payload goes over MIDI. `docs/ARCHITECTURE.md` has the details.

![Bridge latency in FL-MCP 0.5.0: 12 to 16 ms a read with file payloads, 50 to 504 ms over MIDI alone](docs/assets/fl-mcp-bridge-speed.png)

## Development

```bash
uv venv --python 3.12 && uv pip install -e ".[dev]"
.venv/bin/pytest && .venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python scripts/gen_api_index.py    # refresh src/fl_mcp/api.json from the API stubs
.venv/bin/python scripts/build_plugin.py     # regenerate plugin/ after editing a guide
.venv/bin/python -m fl_mcp.contract          # what a change does to the frozen tool and bridge contract
.venv/bin/python packaging/build_release.py  # build wheel, sdist, .mcpb, plugin & scripts bundles into dist/
.venv/bin/python scripts/build_docs.py --out site  # build the documentation site from README, docs/, the guides and the contract
claude plugin validate plugin --strict       # when the claude CLI is installed
```

[docs/CONTRACT.md](docs/CONTRACT.md) says which parts are frozen and what each version step means; [docs/MIGRATION.md](docs/MIGRATION.md) what to do when moving from one release to the next.

MIT licensed. The API index holds only function signatures and constants generated from [fl-studio-api-stubs](https://github.com/MaddyGuthridge/FL-Studio-API-Stubs). See `NOTICE` for how the `.flp` format knowledge was gathered.
