# Architecture

FL-MCP controls the FL Studio on the same computer. Nothing here is hosted; the only optional network traffic is the licence service (see COMMERCE.md).

```
MCP client (any model)         Claude Code plugin: skills generated from the same guides
   |  stdio, JSON-RPC            MCP resources + prompts: fl://guide/<topic>, make_beat, ...
   v
fl_mcp.server --- produce / mixing / chain / music / flp / library / audio / selftest
   |             (pure Python, no FL needed)         |                    |
   |  JSON framed in MIDI CC messages                |  files             |  keys, mouse, pixels
   v                                                 v                    v
virtual MIDI port                               .flp, .mid, .wav      desktop backend
(loopMIDI on Windows, IAC on macOS,             FL command line       (opt-in, FL windows only)
 Midi Through on Linux)                         (Windows, Wine)
   |                                                 |                    |
   v                                                 v                    v
device_FLMCP.py (controller script, embedded Python)         FL Studio
   |  documented FL scripting API only
   v
FL Studio
```

The scripting API is the main door. Because it is limited, there are more (the **capability ladder**, see `CAPABILITIES.md`): the **piano roll script** (`FL MCP.pyscript`), FL's own **UI driven from inside FL** (`ui.navigateBrowser`, key presses), **files** (a `.flp` written for FL to open, a MIDI file, FL's command-line render), and, only when switched on, the **desktop** (screenshots, keys, mouse).

## The link

| Part | Decision |
|---|---|
| Transport | 7-bit MIDI CC messages, no SysEx, so there is no buffer limit to hit. Requests on MIDI channel 15, answers on 16, so one loopback port serves both directions. |
| Frame | `BEGIN(id)`, `DATA(byte)...`, `SUM_A`, `SUM_B` (Fletcher-style checksum modulo 127). A bad checksum is answered with `bad frame` and the server retries with the same id. |
| Exactly once | The script caches its last answer by `(frame id, checksum)`, so a retried request is answered from the cache instead of running twice. |
| Several clients | Every AI client starts a server process of its own. A request holds a lock on `~/.fl-mcp/midi-<port>.lock` from its first byte to its answer (`locks.py`), and a second file is the queue, so a busy client cannot pass one that waits. The locked file also hands on the last frame id and the end of the echo pause. A process that ends lets go by itself; one that holds the port for 20 s is named in the error. |
| Size | A request is at most 16384 bytes. Batches (`produce`, `fl_call`) are cut below 12000 bytes. |
| Long payloads | A MIDI frame costs about 0.08 ms per byte in each direction, so anything over 96 bytes travels as a file in the script's folder (`flmcp_in.json`, `flmcp_out.json`) and the frame carries only its length and CRC-32. The frame still orders and acknowledges every request. The server uses a folder only if it holds `device_FLMCP.py` (or equals `FL_MCP_BOX`); a file that is missing or does not match is answered with `again`, which sends the same answer over MIDI. `FL_MCP_BOX=0` keeps everything on MIDI. |
| Pacing | FL reads its own answer back from the loopback port. A request that arrives while it does is dropped, so the server waits 3 ms plus 0.12 ms per answer byte sent over MIDI (60 ms at most) before the next one. |
| Handshake | The first call is a `ping`; the server refuses a script older than the version it needs, or one with another `PROTO`, and says which side to update. A later script with the same `PROTO` serves an older server. |
| Contract | Frames, commands, their fields and the tool schemas are frozen in `src/fl_mcp/data/contract.json` and versioned; `tests/test_contract.py` compares them with the code (see [CONTRACT.md](CONTRACT.md)). |

## The controller script

`src/fl_mcp/fl/device_FLMCP.py` runs inside FL on FL's embedded Python, so it avoids newer syntax. It understands 25 commands; `src/fl_mcp/data/contract.json` lists them with the fields each one reads. Dynamic insert/slot bounds query `mixer.getTrackCount()` (supporting up to 500 inserts) and 10–25 FX slots per track.

- **Allowlist.** `call` reaches the allowlisted FL API modules `transport mixer channels patterns playlist plugins ui general arrangement` (`link` exposes curated `device.{findEventID,linkToLastTweaked,getLinkedParamName,forwardMIDICC}` and `plugins.getPadInfo`); arguments named like `midi.NAME` resolve to constants. There is no `exec`, `eval`, file or network access.
- **Rounding.** Floats in an answer are rounded to four places to keep frames short. A `call` with `"x": 1` returns them to nine, for a caller that will write a value back: FL holds a fader in steps of 1/16000 and a plugin parameter finer than four places, so a rounded reading written back is not a restore. Rollback does not depend on this: the journal lives in the script and keeps exact values.
- **Real units.** FL stores volume and EQ as 0-1 values with a non-linear mapping. The script solves for the stored value whose read-back in dB or Hz equals the target (bisection against `getTrackVolume(i, 1)`, `getEqGain(..., 1)`, `getEqFrequency(..., 1)`), so "-8 dB" means -8 dB.
- **Plugins by name and in the plugin's own units.** `param` finds a parameter by name, then solves against the text the plugin itself shows (`plugins.getParamValueString`): 17 samples bracket the wanted value, bisection finishes, the stored value is restored if nothing reaches it, and the answer reports the text FL really shows. Units understood: dB, Hz/kHz, ms/s, %, ratios, steps. Presets: names via `plugins.getName(..., midi.FPN_Preset, ...)`, stepping via `nextPreset`/`prevPreset`.
- **Interface.** `ui` shows, hides and focuses windows, presses an allowlisted set of keys, and walks FL's browser (`navigateBrowser`, `toggleBrowserNode`, `getFocusedNodeCaption`) with a step limit and loop detection. `probe` reports which optional API functions this FL build has; `diag` returns the script's last errors from a small ring buffer.
- **Undo.** A `batch` is one undo step (`general.saveUndo`), so a whole production can be undone with one Ctrl+Z.
- **Journal.** Every request that edits is logged with FL's undo position before and after it, 64 rows at most. `undo` with `mark` adds a checkpoint row and `to` steps `general.undoUp` back to a row. FL's history does not hold names, colours, mutes, arm state, a channel's mixer target, step grids or the bands of a mixer track's own EQ, so `set`, `steps`, `grid` and `eq` record the value they overwrite and the value they leave: a rollback writes the first back and a redo the second. FL's history holds 100 levels and drops the oldest entry for each new one; the journal counts the entries added (its own undo points and FL's ring index) and moves its positions with them, and it drops rows FL no longer holds.
- **Change feed.** FL calls the script when something changes (`OnRefresh` with area flags, `OnDirtyMixerTrack`, `OnDirtyChannel`, `OnProjectLoad`). A report that arrives shortly after a request that wrote is the script's own doing: 0.6 s for an ordinary write, 1.5 s for one that went through FL's windows or browser, 3 s after a project load, and for as long as the host says while it loads a plugin or drives the screen (`changes` with `hold`, 30 s at most). Everything else is an edit made by hand: it raises an epoch and is kept by area and index. `status` carries the epoch (`ce`), `changes` with `since` returns what a reader has not seen, and the tempo, which FL reports through no callback, is compared on each call. One drag is one epoch, unless a reader has been told that epoch: the next report then opens a new one, so the end of a drag still reaches a client that looked in the middle of it. The tempo has no callback and is compared before every write and on every read, but not while the song plays (automation moves it). The host's hold is a deadline of its own, apart from the script's windows.
- **Measurement.** `peaks` reads `mixer.getTrackPeaks` (FL's meter scale) and the master's linear peak; the host samples them over time and converts to dBFS (`mixing.py`).

## What FL's API cannot do, and what is done instead

| Missing in the API | Route used |
|---|---|
| Create channels, patterns, playlist clips | A written `.flp` built on a template (`flp.py`), including cloned **sampler channels** that point at real files; the user (or `fl_desk macro=open`) opens it |
| Edit playlist clips and automation points of the open project | FL saves, `clips.py` edits the file, FL loads it again (`roundtrip.py`, see below) |
| Load a plugin or sample | FL's own browser driven from inside FL (`uiload.py`: select the target track, focus the browser, go to the top, walk to the first item named like the query, select it, then read the plugin inventory before and after; the next same-named item is tried when nothing appeared); the desktop tier as the fallback |
| Write notes to a pattern | Drums: the step sequencer. Melody and chords: the piano roll script reads `~/.fl-mcp/inbox.json`; `fl_desk macro=script` runs it with FL's "run last script" shortcut and checks `state.json` for the queued serial. Everything: a MIDI file |
| Render or export audio | FL's command line (`FL64.exe /R /E<fmt> project.flp`, `render.py`), or File > Export through the desktop tier for the project that is open (`desk.export`) |
| Measure the mix | `audio.py` on the rendered file (BS.1770 loudness, true peak, spectrum, stereo); mixer peak meters during playback for levels |
| Know what is installed | `library.py` reads FL's plugin database and walks the sample folders, then measures samples (duration, decay, brightness, low end) |
| Anything on screen | `desk.py` with a Windows (user32/GDI), macOS (CoreGraphics, System Events, Vision) or Linux (X11 through xdotool) backend |

## FL Studio under Wine

The server is a Linux program and FL Studio a Windows one, so `wine.py` stands between them.

- **Prefix.** `prefixes()` lists `WINEPREFIX`, `~/.wine`, Lutris, Bottles and `~/Games`; the one with FL Studio is used, and of several the one an FL process runs in (`/proc/<pid>/environ`). `FL_MCP_WINEPREFIX` allows no other.
- **File names.** `for_fl` gives the name FL knows a file by, `from_fl` the file behind such a name. Both read the drive links in `dosdevices`, longest match first, and ask `winepath` only when no link helps, because that starts Wine. A file no drive leads to is refused. Every name written into a project, the piano roll script or a command line goes through `for_fl`; every name read from a project, FL's plugin database or the bridge goes through `from_fl`. On Windows and macOS both return what they were given.
- **Registry.** Wine keeps it as text (`user.reg`). The user data folder and the MIDI settings are read from there; nothing is written.
- **Starting FL.** `command()` uses the Wine a prefix belongs to (`bottle.yml`, Lutris' `*.yml`), since another version would convert the prefix. A render runs in a session of its own under `xvfb-run` when that is there, and is ended with everything it started. Wine passes only the last byte of an exit code on, so FL's crash code 0x0EEDFADE arrives as 0xDE.

## Production pipeline

1. `music.compose(genre, key, bpm, length, mood, energy, seed, roles)` returns a `Plan`: sections, patterns (parts of events `t, d, p, v`), a playlist of clips, markers and mix targets per role. It is deterministic for a seed. Genre profiles live in `music/genres.py`, rhythm in `music/groove.py` (a small groove DSL with swing as MPC percent), harmony and scales in `music/theory.py`, assembly in `music/compose.py`.
2. `produce.save_plan` stores the plan as JSON under `~/.fl-mcp/plans`. The model never receives the notes, only a summary, so a song costs a few hundred tokens.
3. Delivery:
   - `apply_live`: tempo, named and colored patterns, drum steps through the sequencer, section markers, per-role pan and EQ. One undo step.
   - `export_midi`: a Standard MIDI File with every part and section markers.
   - `export_flp`: `flp.py` patches the template (see below).
   - `queue`: one part to the piano roll through the inbox file.
4. `mixing.balance` plays the project, measures peaks per track and moves faders until each role is near its target; it reports faders that hit their limit instead of hiding it.
5. `atlas.py` searches the installed plugins by what they do: it reads FL's plugin database (`.nfo` files), keeps the list in `cache/plugins.json` with the state of every folder it came from, and describes each plugin from `data/atlas.json`, its own category, its folder, the tables of `knobs.py` or its name. `chain.py` compares the plugins on a track with what its role wants (`data/plugins.json`: kinds, order, recipes) and, with `apply`, sets starting values by *meaning*: `plugins_kb.match_intents` finds the threshold, ratio, attack, release, ceiling, wet and so on of any plugin by name words and by the unit in its value text, so it works on plugins it has never seen. `knobs.py` makes the values land, here and in `fl_param`: it reads what a parameter shows at 17 positions and, where the texts do not lie on a line or a logarithm between their neighbours, at more, keeps the raw texts per plugin and parameter, interpolates them backwards and corrects against the text that comes back. A sweep is one request that also puts the knob back; the value is read again after it, and every other parameter is compared with a reading from before. A plugin that answers one request late is recognised by reading its first position twice.
6. `band.py` makes a plan a project of its own, without a template: drums from `library.pick_kit`, melodic parts from `voices.py`, risers, impacts and 808s from `oneshot.py`; then levels, EQ, sends, ducking and markers. `voices.py` chooses among FL Studio's own presets by `data/voices.json`, which `scripts/measure_voices.py` wrote from what a hidden FL played: the nouns of the genre's sound list choose the kind of instrument, the adjectives and the measures rank it, the seed picks among the best three. Only instruments of the smaller editions are in it, because FL opens a plugin that an edition lacks as an empty channel once the project was saved. With a recorded voice `vocal.py` comes first: it reads the take with `hum.py`, folds the tempo into the genre's range, composes with each progression the genre has and keeps the plan whose chords hold most of what is sung, and places the take as an audio clip.
7. `fl_audio` closes the loop: `render.py` or `desk.export` produces audio, `audio.report` measures it and turns the numbers into plain advice against the genre's loudness target. `mastering.py` automates the last step: it finds the limiter on the master, picks its dB gain (or threshold) parameter by meaning, and moves it by the loudness error, measuring after each change.

### Anti-monotony

The engine varies on purpose: fills at phrase ends, drop-outs before drops, snare and hat rolls, per-section density, humanization that changes by section, melodies that vary on repeats, and no pitch repeated more than four times in a row. Chords and arpeggios are keyed to their unit so repeats differ.

## The `.flp` module

`src/fl_mcp/flp.py` reads a project as a list of events (`id`, payload) and writes it back. Events it does not understand are kept byte for byte, so a file from a newer FL version round-trips unchanged; truncated or corrupt files are refused with a reason.

Patch operations: set tempo, replace a pattern's notes and name, clone a pattern from a seed (the template's named pattern with a note) or write it from nothing when there is none, append or replace playlist clips, add instrument channels from `.fst` plugin presets (`FST_FORMAT = 48`) or `.sf2` SoundFonts (via `patch_soundfont_blob` on SoundFont Player event `213`), open Zipped Loop Packages (`.zip`), read/write `.fsc` scores (`FSC_FORMAT = 16`), manage arrangement `end` time markers (`148`/`205`), support 0..500 dynamic mixer inserts, and validate structure/routing/notes/markers offline via `verify()`. Playlist records are 32 bytes up to FL 20, 60 bytes from FL 21, 80 bytes in FL 2025, and 88 bytes in FL 2026+; when the length fits multiple formats, the project version decides. Output is a new file; the template is never changed.

Risk, stated plainly: FL does not publish this format, and FL Studio itself is the only complete judge of a file. The module is verified against real FL 20.8.4 and FL 2025 `.flp`/`.fst` files and an independent parser, but a project written for a newer FL version should be opened and checked once by a person.

### Editing the open project

`clips.py` edits the playlist and the automation clips of a parsed project and nothing else: it changes the records it was asked to change, keeps every other byte, and `untouched()` proves that afterwards from the bytes of both files (only playlists, point lists, and the events of new automation channels and their links may differ).

`roundtrip.py` does that to the project FL has open. The order is the safety:

1. One FL window, whose title names the project, not recording, not in read-only or draft mode. The plan is tried on the file first, so a plan that cannot work never makes FL save.
2. FL saves, and the file must change on disk and parse within 30 s. A dialog in the way, or another project with the same name, ends here.
3. That file goes to `backups/` (written beside, hashed, moved into place; the last 30 of a project are kept).
4. The edit is made in memory, checked with `untouched()`, written beside the project, read back, and swapped in with one `os.replace`, unless somebody else wrote the project meanwhile.
5. FL Studio is started with the project. It hands the file to the window that is open and ends; the change feed must then report a project load under the right title.
6. FL saves again, and `clips.state()` of that file must equal the edited one. If FL dropped something, the project from before the edit goes back and is loaded.

When FL cannot be given the file at all, the saved project is put back. When FL does not report the load, the answer says `loaded: false` with the undo call instead of guessing.

## Finishing a saved project

A project on disk can be mixed, mastered and delivered while FL is closed or busy with another song. All of it rests on `render.py`, which renders copies in a hidden FL Studio, one job at a time (a lock file, so two servers wait for each other too).

- **When a render is done.** FL writes the header of a WAV last, so a file is whole when its header says so or when FL has ended. A pause proves nothing: on a busy computer FL wrote nothing for more than 30 s in the middle of a song. The length is then compared with `Flp.song_seconds()`, which follows the tempo map, the time signatures and the end marker, and a short file is rendered once more.
- **`finish.py`** makes loops: a file is cut at the bar line, to the sample, and what still rings after it is mixed into the start, where it sounds when the loop comes round. It also masters: it puts a Fruity Limiter and, toward a reference, an EQ of up to seven bands on the master of a copy, renders, measures with `audio.py`, corrects and renders again.
- **`automix.py`** renders all stems at once, moves each fader by the distance of its stem's peak from the role's target (moved by how far that peak stands over the stem's loudness, against what is usual for the role: `CREST` in `music/genres.py`), takes EQ cuts from `masking.py`, tries them on the stems first, and drops them when the masking index gains next to nothing. It renders again, three times at most, until the levels fit.
- **`deliver.py`** puts mix, stems, loop, MIDI (`Flp.song_notes()`), the project with its samples, chapters, measurements and checksums into one folder.
- **`graft.py`** takes a channel or an insert's effects, with their plugin state, out of another project or a `.fst`.
- **`audition.py`** plays two notes through each candidate preset in one hidden start of FL and keeps what it measured. With more candidates than one call plays, those go first that fit by the measures `voices.py` ships of FL's own presets. A preset that takes FL down is found by halving the batch; one that renders for ever has a minute, and is left out.
- **`breed.py`** makes a preset toward a recording. The states of an instrument's presets are blocks of one length, so the same four bytes are the same knob: children take their knobs from two parents, `audition.py` plays them, and the nearest are the next parents.
- **`versions.py`** finds the earlier versions of a project and says with `flpdiff.py` what changed after each.

`jobs.py` runs such work in a thread under a key made of the call. The call waits for it, reports progress over MCP when the client asked for it, and answers with `running` before the client's own time limit; the same call later finds the work, or its result. Work that a client cancelled and nobody asks for within 120 s is stopped, with its FL.

## Reading a recording

`transcribe.py` reads drums with a small network: for each 5.8 ms it sees the level of 40 bands at ten frames around it, and says how sure it is of a hit of each of six drums (89 kB, numpy only; `scripts/train_drums.py` trains it). `tempo_of()` takes the tempo on which beats, eighths and sixteenths of those hits agree. Bars that differ from an earlier one in less than a fifth of their hits are told as the same pattern. Chords are found by the cheapest path through chord templates over beat-long chroma, with the bass read on its own. `rebuild.py` cuts the cleanest hit of each drum out of the loop and writes a score. `abtest.py` lines two renders up by cross-correlation, removes the difference in loudness, and measures what is left. `qc.py` looks for clicks, mains hum, a noise floor, a cut end and the cliff of a lossy encoder; `picture.py` draws the wave, the spectrum over time and the loudness as a PNG without an imaging library; `clip.py` cuts the loudest ten seconds out as an MP3.

## Audio analysis

`audio.py` follows ITU-R BS.1770-4 and EBU Tech 3342: K-weighting (the two standard biquads, computed for any sample rate from the standard's analogue prototype and verified against its 48 kHz coefficients), 400 ms momentary blocks every 100 ms (75 % overlap) and 3 s short-term blocks every second, absolute (-70 LUFS) and relative (-10 LU) gating, loudness range from the 10th to the 95th percentile with a -20 LU relative gate, and true peak on a 4x oversampled signal. Spectrum bands, stereo correlation, mid/side level, low-end side level, mono compatibility, DC and clipping are measured on the same file. `advise` turns the numbers into sentences a model can act on. numpy, scipy and soundfile are an optional extra; without them `fl_audio` says so.

`masking.py` answers which stem hides which. Each stem's spectrum (85 ms frames, half overlapped, at most 800 per file, picked at random from equal slices with a fixed seed) goes through the outer and middle ear and a bank of auditory filters whose lower side widens with the level of the whole mix. `_beside()` is the partial loudness of a sound beside a masker, `_alone()` its loudness by itself; the difference is what is hidden. The mix is judged at 83 dB SPL whatever the level of the files, each ear hears its own channel, and frames more than 20 dB under a stem's own level do not count for it. `_regions()` groups the bands around each peak of the lost loudness into a collision of about an octave. `_plan()` takes the collisions worst first, tries a cut in either stem where its power does the hiding, and keeps the one that lowers the index more. The index is 1 minus the geometric mean of what is heard of each stem, so the stem that is hidden most counts most. The cuts are applied inside the model, so the answer states the result to expect; the filter curve is the one Fruity Parametric EQ 2 has.

`sections.py` compares a mix with a reference part by part. `_profile()` reads the level in half-octave bands, the K-weighted loudness and the mid and side power every 50 ms. `_split()` divides the song into level stretches at half-second steps by optimal partitioning: each further section has to explain more of the change than it costs, and lasts at least 6 s. `_place()` then moves each boundary to the best 50 ms step. Silence of a second or more is cut out first, and a last stretch that only dies away is left out. `_names()` goes by energy: the division into two levels gives verse and chorus, and short parts far under both are intro, outro or break. Sections of one kind are measured together as one piece of audio with the functions of `audio.py`. Band differences are taken against the middle band, so one band too many does not make the others look weak. The loudest section is the anchor: its loudness move is the limiter, and the others get a `level` move relative to it.

`hum.py` turns one voice into notes in two passes over the same 12 ms frames. `_pitch()` finds the cheapest path through the difference function of YIN at every 20 cents, plus the pitch map of Basic Pitch when that model is there; a jump costs more than it can gain in a few frames, which removes octave errors. `_cut()` then finds the cheapest staircase through that line: a new note has a price, an onset the model hears or a dip in level lowers it, and distance from the note counts up to 1.5 semitones, so slides are cheap. An onset inside a vibrato is ignored unless the level dips with it. The first note is beat 0, moved by the circular mean of what all notes say about the grid.

`separate.py` runs the separation model on 343,980 samples at a time with a quarter of overlap and triangular fades, as Demucs does, and writes each finished stretch to disk, so memory does not grow with the song. One job runs at a time in a thread; a call waits 45 s for it and otherwise answers with the progress. `rest_db` is the level of what the four stems together miss of the mix.

## The desktop tier

`desk.py` holds the policy and the macros; `desk_win.py` and `desk_mac.py` hold the operating-system calls behind a `Backend` interface, so the policy is tested against a fake desktop.

- **Three non-intrusive modes (`stealth`, `polite`, `foreground`)**:
  - `stealth` never steals window focus or moves the cursor: screenshots rely strictly on background `PrintWindow(..., PW_RENDERFULLCONTENT)` with DWM frame cropping, and piano-roll script hotkeys use `AttachThreadInput` + `PostMessageW` to FL's focused window (`GUITHREADINFO.hwndFocus`).
  - `polite` (default for `fl-mcp desktop on`) tries background capture and `PostMessageW` first, waits until `GetLastInputInfo` reports the user has been idle (>= 1.5 s) before bringing FL forward when a UI dialog demands focus, and calls `restore_window` to return focus to the user's previous window afterwards.
  - `foreground` permits immediate focus changes and fallback cursor operations.
- **Hidden-desktop CLI rendering & cursor-less popups**: On Windows, `render.hidden_popen` spawns `FL64.exe /R` inside a private `CreateDesktopW` desktop (`FLMCP_Render_<pid>_<tid>`) with `SW_HIDE`, `CREATE_NO_WINDOW`, and `BELOW_NORMAL_PRIORITY_CLASS`, copying isolated projects via `always_copy=True` so parallel offline renders never surface windows or collide with open FL. `popupkeys.py` confirms/dismisses `TQuickPopupMenuWindow` via `PostMessageW` (`VK_RETURN`/`VK_ESCAPE`, then client coordinates / `WM_CANCELMODE`) and only touches physical cursor fallback in `foreground` mode (restoring cursor position afterwards).
- Key combos are parsed to a small grammar (`mod+shift+r`); window-closing and system keys are blocked. A mouse in the top-left corner raises a failsafe.
- A screenshot captures FL's main window in the background or the union of FL's visible windows in the foreground, shrunk to at most 1568 px wide; later clicks are given in that picture's coordinates and scaled back. A click before any screenshot is refused. So is one after FL's main window moved or changed size, and one that is not on a window of FL.
- Fixed-width ctypes structures (`INPUT` = 40 B, `LASTINPUTINFO` = 8 B, `GUITHREADINFO` = 72 B on 64-bit) keep struct sizes portable across OSes. The Windows backend requests per-monitor DPI awareness so coordinates stay exact.
- Off by default: `fl-mcp desktop on|stealth|polite|foreground` writes `desktop.on` (or `FL_MCP_DESKTOP=stealth|polite|foreground|1|0`); `fl_desk` is not registered while off. A server that is already running reads the switch at every call. See `docs/FL_STUDIO_NOTES.md` for verified binary/Win32 format notes.

## Guides, prompts and the plugin

The knowledge a model needs lives in 19 markdown playbooks in `src/fl_mcp/data/guides`, each with a title, a one-line description and a line that says when to use it. `guides.py` fills their tables from the live data (genre profiles, loudness targets, instruments), ranks them against a question (`find`), and serves them four ways: the tool call `fl_api module=guide` for clients that only know tools, MCP resources, MCP prompts, and the plugin's skills. `scripts/build_plugin.py` wraps the same files as the skills of the Claude Code plugin (`plugin/`), writes the manifest from the package version, and `--check` (run by a test) fails if a committed file differs. Another test checks that every `fl_*` tool, every `argument=` and every `action=` or `kind=` value a guide mentions exists, so a guide cannot describe a tool that is gone.

## Draft mode

`draft.py` keeps a queue in `draft.json` under the data folder, so every client of one machine sees the same staged edits. While draft mode is on, a tool that would write raises `Staged` before it reaches the bridge and the call is queued with its arguments; reads, playback and measurements run as usual. `fl_transport action=apply` sets a checkpoint, replays the queue through the same tool functions and stops at the first failure, leaving the rest queued. Screen input (`fl_desk`) cannot be staged and is refused while draft mode is on. The Studio window reads and edits the same queue. The file is shared by every server process and the Studio window, so each read-modify-write holds a lock file (`draft.lock`), and `apply` first claims the queue: a second `apply` is refused until the first ends, and a claim older than five minutes is taken for a crash. Discarding the queue also stops an `apply` that is running, after the call it is at. An entry keeps the name of the project it was staged for, and `apply` leaves it staged while another one is open, unless `value=1`: a later version of the project (`Song_2` after `Song`) counts as the same one, and with nothing to run the call is refused with the names of both projects. A call that fails in any way stops the run and stays staged with the ones after it.

## The notebook

`notebook.py` keeps one markdown file per project under `context/` in the data folder: `project-<name>.md` with a plan (`- [ ]` and `- [x]` lines) and dated notes, and `studio.md` for what holds in every project. The name comes from the title of FL's window, because the API does not name the file; a project that was never saved has none. Where windows cannot be read (macOS) it is the title in the project info. A name with other characters than letters, digits and single spaces gets a short hash in the file name, so that `Beat in F` and `Beat in F#` do not meet. FL's *Save new version* counts the name up (`Song_2`, `Song_3`), so a version without a notebook reads the one of the version before it and copies it with the first write; numbers from 60 up are taken for a tempo, and names counted from `_1` for different songs. `fl_status` carries one short line when there is a notebook, and `fl_transport action=note` reads and writes it. All lines of a call are taken in or none, under a lock file, and what a person wrote around the lists stays as it is. A file that is not UTF-8 is shown but not written. Ticking takes the beginning of a step, planning only its whole text, so a new step is never mistaken for an old one. A ticked step also sets a mark in the undo journal, unless draft mode is on.

## Tool arguments

`_tool()` in `server.py` registers each tool with an argument model that refuses a name the tool does not have. The MCP SDK ignores unknown arguments, which turned a mistyped parameter into a different call with no sign of it. The refusal names the unknown parameter, the nearest real one when there is one, and the full list. The published schema is the flat one built before that (`additionalProperties` is not sent), so the size budget of the tool list is unchanged. Names that start with an underscore pass, for clients that add their own bookkeeping.

## Listening

`listen.py` records what plays while the project runs, and the microphone when `FL_MCP_MIC` allows it. On Windows 10 (2004) and later `tap.py` opens the process loopback of WASAPI through ctypes, which hears FL Studio and nothing else; elsewhere, or when `FL_MCP_LISTEN_DEVICE` names one, it is the loopback of an output device through the optional `soundcard` package. It then measures the samples with the functions a render is measured with (`audio.py`). It is a different route from a render: nothing is written by FL, and what is heard has the volume the system gives FL Studio. The capture is kept as `listen/last.wav` so `compare` and `masking` can take it.

The Studio's live view reads the same loopback without an end (`live.py`). `Feed` holds the recorder in a thread of its own and `Meter` takes in a tenth of a second at a time: BS.1770 filters whose state carries over, a histogram of the 0.4 s windows for the integrated loudness's gate, and 31 third-octave filters, the ones up to 4 kHz at a quarter of the rate. `GET /api/live` sends each reading as a server-sent event. Every read extends a lease of 3 s, and the device is let go when the lease runs out, so a page that vanishes needs no sign-off.

The mixer strips move by `Tracks` in the same module, which asks the controller script for the left and right value of up to 24 tracks over the bridge (`GET /api/meters`, server-sent events like the live view). One thread serves every open page and ends three seconds after the last one. It gives up on an answer after half a second a try and leaves the port free for three times as long as a request took, so it takes about a quarter of the bridge at most. These requests are not written to the traffic log unless they fail.

`apart()` hears mixer tracks one at a time. It does not use FL's solo: taking a solo off unmutes every track, whatever was muted before, and a solo keeps the target of a route at level 0 audible, so a track that only keys a compressor would bring the compressed track along. It mutes every other insert in use with plain API calls, keeps the track's buses and its sources (routes that carry audio, followed both ways), starts each capture from the same song position and writes all mutes back in a `finally`. An insert counts as in use when the mixer list holds it or a channel plays into it. `collisions()` compares band levels across the captures: a band counts for a track when it is within 12 dB of that track's strongest band, and two tracks collide in it when they are within 9 dB of each other.

With `cut`, `plan_cuts()` turns each track's worst collision into one move on the mixer's own three-band EQ (low shelf, peak, high shelf; 2 to 4 dB by how close the two tracks are), an EQ band that already holds a gain (`_held()`) or a low shelf on a track whose weight is in the low end is passed over and the track's next collision is looked at, the moves go out as one batch, and the cut tracks are heard again: `measured_db` is the change of the band between the two captures. A bus and a track that feeds it are never compared: heard alone, each is the same signal. When the second capture fails, the answer still names the cuts (`not_measured`) and how to take them back.

## Sidechain

`sidechain.py` sets what FL's scripting API has no call for: the sidechain input of a Fruity Limiter. The limiter keeps the input number in its state, FL lists a preset file written to the user's preset folder at once, and the script can step a plugin to a preset. So `key()` finds the limiter on the ducked track (or has `uiload.py` load one), makes the route at level 0 when the source is not routed there yet, takes the input number from the source's place among the tracks routed in, writes `FL-MCP sidechain <n>.fst` (FL's own default state with the input set), reads the 18 parameters, steps to the preset, waits until the preset has arrived and writes the parameters back. Arrival is read from the plugin, not from the preset's name: each of these presets stores its own value in Noise release time, a parameter the put-back then restores. FL applies a stepped preset after the request that stepped it, so the put-back is a later request. The preset file copies the version text and wrapper block of FL's stock limiter presets byte for byte; `docs/FL_STUDIO_NOTES.md` section 7 says what a file without them does.

`depth()` measures the result. It reads the source's peak, the target's peak and the song position in one request about twenty-five times a second while the bars play, mutes the source with a plain API call, jumps back to where it started and reads again. A muted track keys nothing, so the second pass is the target without the duck. Readings of the two passes are paired by song position; the dip is the median difference where the source was within 6 dB of its loudest reading.

## The Studio's web server

The Studio window, its JSON interface and the HTTP MCP endpoint are one server on `127.0.0.1` (`service_daemon.py`; `dashboard.py` holds a smaller one on the standard library). A browser lets the page of any website send requests there too, so `localonly.py` looks at each request first: the `Host` must be this computer (another name means a domain was pointed at 127.0.0.1), and an `Origin` must be the server's own. Programs send no `Origin` and are answered. The rule covers `/mcp` and `/sse` too, in place of the MCP library's own check. Names in `FL_MCP_ALLOWED_HOSTS` are answered as well, for a proxy or a tunnel in front of the server. A server started with `--host 0.0.0.0` also answers to any IP address and to this computer's name; it has no password, so do that only on a network you trust.

## Self-test and setup

`fl-mcp selftest` runs `selftest.py` against the FL that is running: link and script version, status, every list, a small write and put-back of one mixer volume and the tempo, a rollback, the change feed (the writes of the checks before it must not come back as edits made by hand), the mixer's fader and EQ curves on an unused insert, the scale of the track meter while something plays, a plugin parameter solved to its own displayed text and restored, presets, windows, the browser, draft mode, the playbooks, a third of a second recorded from the output device, and what the audio, render and desktop layers have. The result is a JSON report. `fl-mcp setup` installs the scripts, checks the MIDI port and prints the client text from `clients.py`.

## Testing

| Layer | How |
|---|---|
| FL script | Runs for real against a fake FL built on the official stubs (`tests/fakefl.py`). |
| API contract | An AST test checks every FL call in the script against the stubs' signatures; mutation-tested. |
| Link | Frame, checksum, retry and de-duplication tests, including dropped frames. |
| MCP surface | In-memory client against the server: schemas stay flat, descriptions short, results plain JSON. |
| Music | Properties (no overlapping one-shots, notes in key, section structure, seeds reproduce), MIDI files re-read with mido. |
| `.flp` | Byte-exact round trip, every truncation fails cleanly, real files and an independent parser when available. |
| Clip and automation edits | Every edit on generated projects with a byte proof that nothing else moved; the round trip against a fake FL that saves and loads real files, and that fails at each step in turn. |
| Credits | Random sequences of grants, holds, settlements and expiries must keep the books balanced; mutations of the ledger are caught. |
| Plugins | Parameter lookup, real-unit solving (including failures that restore the value), presets, the interface and browser ops, against a fake with several plugin families. |
| Sounds | Library scan, role ranking and kit selection on generated audio; generated `.flp` sampler channels re-read by an independent parser (when available) and checked against a real FL 20.8.4 file. |
| Audio | Known tones give known LUFS at several sample rates; gating, loudness range, true peak between samples, spectrum, stereo, clipping; render with a fake FL process. |
| Desktop | Key grammar and blocked keys, foreground checks before every step, failsafe, click scaling, macros against a fake desktop, PNG encoding, Windows structure sizes. |
| Self-test | Run against the FL fake: every check ends ok or skipped with a reason; writes are put back, also when one fails. |
| Guides and plugin | Committed plugin equals generated plugin; front matter limits; every tool and argument in a guide exists; `claude plugin validate --strict` when the CLI is present. |
| Bundle | The unpacked `.mcpb` is started over stdio and lists its tools. |

## Extending

- **A genre:** add a profile in `music/genres.py`; the genre tests iterate over all profiles.
- **An FL operation:** add it to `device_FLMCP.py`, register it in `_OPS`, raise `VERSION`, and raise `SCRIPT_VERSION` in `bridge.py` so old installs are detected.
- **A metered operation:** add its price to the service config and wrap the work in `_spend("name")` in `server.py`.
