# FL Studio Internals & Automation Notes

Empirical format and Win32 behavior notes verified on FL Studio 2024 / 2025 during FL-MCP v0.3.0 development.

## 1. Non-Intrusive Win32 Automation

- **Hidden Desktop Command-Line Rendering (`render.hidden_popen`)**:
  - `FL64.exe /R /E<fmt> /F"<src_dir>" /O"<out_dir>"` renders all `.flp` files in `<src_dir>` into `<out_dir>`.
  - `"/F<src_dir>" "/O<out_dir>"`, each argument quoted as a whole as Wine passes them on, is read the same way: with spaces in both folders the two forms gave the same WAV and exit code 0.
  - Copying the target `.flp` into an isolated temporary folder (`always_copy=True`) avoids re-rendering sibling projects and prevents lock/state collisions.
  - Launching the child process inside a private Win32 desktop (`CreateDesktopW("FLMCP_Render_<pid>_<tid>", ...)` assigned to `STARTUPINFOW.lpDesktop`, plus `STARTF_USESHOWWINDOW`, `wShowWindow = SW_HIDE`, and `CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS`) keeps splash screens and progress dialogs completely off the user's visible desktop.
- **Background Capture & Keystrokes (`desk_win.py`)**:
  - Window thumbnails use `PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)` with DWM frame cropping and all-black detection, allowing inspection without unminimizing or focusing FL in `stealth`/`polite` modes.
  - Key combos sent without focus attach to the target window's GUI thread (`GetWindowThreadProcessId` + `GUITHREADINFO.hwndFocus` + `AttachThreadInput`), update modifier states via `SetKeyboardState`, and post `WM_KEYDOWN` / `WM_KEYUP` (or `WM_SYSKEYDOWN`/`WM_SYSKEYUP` for Alt combinations) with `PostMessageW`.
  - `GetLastInputInfo` tracks seconds since the user's last mouse or keyboard activity so `polite` mode waits (idle threshold 1.5 s) before requesting focus and restores the user's previous foreground window afterwards.
- **Context Menu Confirmation (`popupkeys.py`)**:
  - Browser item loading opens `TQuickPopupMenuWindow`. Confirming Item 1 tries `PostMessageW(VK_RETURN)` followed by client-coordinate `WM_MOUSEMOVE` / `WM_LBUTTONDOWN` / `WM_LBUTTONUP`; dismissing tries `VK_ESCAPE` followed by `WM_CANCELMODE`.
  - Physical cursor fallback (`SetCursorPos` + `mouse_event`, saving and restoring `GetCursorPos`) is disabled by default (`allow_cursor_fallback=False`) and only enabled in `foreground` mode.

## 2. Piano Roll Script Delivery (`FL MCP.pyscript`)

- `FL MCP.pyscript` avoids showing a parameter dialog by reading queued notes directly from `~/.fl-mcp/inbox.json` and writing an acknowledgement with the processed `serial` and timestamp to `~/.fl-mcp/state.json`.
- Once invoked once via **Tools > Scripting > FL MCP**, FL Studio repeats the last run piano roll script via its shortcut (`Ctrl+Alt+Y` on Windows, `Cmd+Alt+Y` on macOS), which `fl_desk macro=script` delivers via `PostMessageW` first and confirms via `state.json`.

## 3. Binary `.fst` Presets & SoundFont Player (`flp.py`)

- **`.fst` Preset Format (`FST_FORMAT = 48`)**:
  - Shares the `FLhd` / `FLdt` container and TLV event encoding with `.flp` files, with header format field `48`.
  - Key channel/plugin events: `201` (`PLUGIN_NAME`, UTF-16LE), `212` (52-byte plugin flags), `203` (`CHAN_NAME`, UTF-16LE), `128` (`CHAN_COLOR`), and `213` (`PLUGIN_PARAMS` state blob).
  - `read_fst()` extracts these fields and decodes the `.sf2` path when present; `Flp.add_plugin_from_fst()` converts preset events into a valid Channel Rack slot without needing FL open.
- **SoundFont Player Event `213` Payload**:
  - Stores a 56-byte fixed header prefix followed by a ULEB128-encoded byte length and UTF-8 `.sf2` path, followed by trailing plugin state bytes.
  - `read_soundfont_blob_path()` and `patch_soundfont_blob()` replace the `.sf2` path length-prefixed cleanly while preserving both prefix and tail bytes verbatim.

## 4. Arrangement Markers & Offline Checks (`Flp.verify`)

- **Arrangement Time Markers**:
  - Encoded after the playlist event (`233`) using `148` (`TIME_MARKER_POS`, uint32 `(flags << 24) | ticks`, where `flags == 0` for normal markers), marker metadata bytes (`33`, `34`), and `205` (`TIME_MARKER_NAME`).
  - Updating or adding the `"end"` marker prevents truncated FL renders when generated arrangements extend beyond the template's original end marker.
- **`Flp.verify()`**:
  - Computes bars, duration from tempo/PPQ/clips, channel count, loaded plugins (`.fst`/`.sf2`), pattern counts, empty patterns, and warns on empty playlists, zero-note patterns, truncated `"end"` markers, or all channels routed strictly to Master (`insert 0`).

## 5. Measured on FL Studio 2025 renders (v0.4.0)

Each line comes from writing a `.flp`, rendering it with `FL64.exe /R` and measuring the audio.

- **Song mode is event 9.** `1` plays the playlist, `0` plays the selected pattern, and `/R` follows it: a project saved in pattern mode renders one pattern however full its playlist is. `Flp.set_playlist` writes `1`.
- **Pattern event data (223) is `<IIi`**: tick, REC id, int32 value. A float32 value renders as noise.
- **REC ids in a file are the scripting API's ids.** Channel: `(channel iid << 16) | param`, with 0 volume, 1 pan, 2 filter cutoff, 3 resonance. Mixer: `((0x7000 + insert * 0x40 + slot) << 16) | param`, with `0x1FC0` level, `0x1FC1` pan and `0x1FC2` stereo separation on slot 0. Tempo: `0x40000005`, BPM * 1000.
- **Ranges.** Mixer level 0..16000 (12800 = 0 dB), mixer pan -6400..6400, mixer separation -64..64 (64 = mono, 0 = unchanged, -64 = side doubled), channel volume 0..12800 (default 10000), channel pan 0..12800 (6400 = centre), channel cutoff and resonance 0..256.
- **Volume curve.** Mixer faders and channel volume share `gain = (11^x - 1) / 10` with `x = raw / 12800`. Requested -6, -12, -24 and +3 dB measured -6.0, -12.0, -24.0 and +3.0 dB.
- **`REC_MainVol` (`0x40000000`) in pattern event data does nothing.** Automate insert 0.
- **Event automation is stepped.** A ramp needs dense events: one every 1/32 note gives a 0 to -40 dB fade that measures -10 dB per bar.
- **A pattern without notes plays its events** from a playlist clip in song mode, past the clip's length.
- **An event on the end tick adds a bar** to the rendered song.
- **Note velocity is a gain on the same curve.** A Sampler note plays at `gain = (11^(v/100) - 1) / 10` against velocity 100: 127 measured +6.03 dB, 112 +2.71, 80 -4.72, 64 -8.78, 48 -13.31, 32 -18.76, 16 -26.6 dB. `flp.velocity_gain_db` and `flp.velocity_for_db` convert both ways.
- **A Sampler at its defaults plays a file 8.19 dB down** at velocity 100: -5.18 dB from the default channel volume (10000 of 12800) and a constant -3.01 dB.
- **A note's length does not stop a Sampler one-shot.** A half-beat note on a two-second sample rendered the full two seconds at full level.
- **Chopped audio survives the round trip.** `fl_audio action=chop` with `export`, built with `build_from_score` on `Templates/Minimal/Basic` and rendered: 12 sampler channels, 14 notes, zero samples of lag, waveform correlation 1.0000 and a -68 dB residual against the engine's own output.
- **The first arrangement is number 0.** FL opens arrangement 0 (`99`, uint16; its name is `241`). A project whose only arrangement is numbered 1 renders one silent bar. 101 of 101 projects saved by FL use 0.
- **Sampler parameters (`215`, 168 bytes) that are all zero make the channel silent.** `flp.SAMPLER_DEFAULTS` and `flp.AUDIO_CLIP_DEFAULTS` hold what FL writes.
- **Separation is not clamped.** Raw -512 plays the side 9 times as loud. 161 projects shipped with FL stay in -64..64.
- **Playlist records**: 32 bytes up to FL 20, 60 in FL 21 to 24, 80 from 24.2.99.
  - Offset 18 holds the clip's flags (uint16), `0x40` on a clip that plays. **`0x2000` mutes it**: of ten values rendered on one tone, `0x2040` and `0x3040` were silent, and `0`, `0x440`, `0x840`, `0x1040`, `0x4040` and `0x8040` played at the same level. Demo songs shipped with FL hold both muted values.
  - An audio clip also plays through its channel. With the channel's volume at a tenth, its cutoff down and its envelope on, a tone came out at -74.6 dB instead of -9.0, and with the channel off it was silent. `flp._NEW_CHANNEL` holds what FL writes into a new channel.
  - Offset 24 holds two floats. For an audio clip they are the first and last millisecond of the file that plays, -1/-1 for the whole file; a pattern clip has eight `FF` bytes.
  - Offset 32 is the clip's number. Offset 52 is the clip's gain as a float, 1.0 = 0 dB. **A gain of 0 is silence**, and it is what a zero-filled record says.
- **An audio clip ends at its last millisecond, not at its length in ticks.** With the tempo going from 120 to 60 BPM after four beats, a clip of six beats needs a span of 4000 ms; written with 3000 ms, it stopped a second early.
- **A muted playlist track is byte 12 of its track data (`238`) at 0.** `Templates` and demo projects can carry one: clips placed there do not play.
- **A channel keeps its name and colour only with bit `0x10` in byte 16 of `212`.** FL writes `0x50` there. In a file with 52 zero bytes it showed the channel under its sample's name and in grey; `0x40` alone did not help.
- **A project needs its insert blocks for names, routes and effects.** FL writes 127 of them before `225`: `236`, the slots (`98` ten times), `235`, `165`, `166`, `154`, `147`, for the master, 125 inserts and the current one. The master's `147` is 0; with -1 FL says that the project has no master audio output target. A `203` or `204` name for an insert stands before its `236`.
- **The last insert block is the "Current" track.** FL 24.2.99 and newer write the inserts a project has, often 16, so 18 blocks with the master and the current track; event `103` before the first block holds that number (128 of 128 projects). The block has no route to the master (FL 25 writes `235` = 0 for it, FL 24.2.99 no `235` at all), and its levels are in `225` as insert 501. A channel that a file routes to this block still sounds in a render, at the level it has on an insert of its own. New inserts go in front of the block, and `103` counts them: parts on the inserts 17 to 20 of a project that had 16 were heard in a render of FL 25.2.5.
- **FL lists missing samples and plugins in a window of the class `TMissingPluginsForm`, "Problems loading the project",** and waits for it, also with `/R`. The progress of a render is the window `TWAVRenderForm`: closing that one ends the render, with a file that is cut and exit code 0.
- **A `203` after the arrangements, outside an insert block, renames the last channel.** The old starter templates ended with one.
- **An effect on a mixer insert** is the events 201 (name), 212 (insert, slot, 2, 0, 0x140 as int32, then the window), 155, 128, 41 (FL 21 and newer) and 213 (state), written before the `98` that closes its slot. A template without the effect takes it.
- **A send needs its route.** `235` in the source insert's block has one byte per target insert, 1 = open; it can be shorter than the insert count, and the master has none. The level (`0x2000 + target` in `225`) has no effect without it.
- **Fruity Parametric EQ 2, state version 8** (354 bytes, `<88i` + 2): index 1-7 gain in 0.01 dB, 8-14 frequency `65536 * log2(hz / 20) / log2(1000)`, 15-21 width, 22-28 type, 29-35 slope.
  - A peak's width at half its gain is `0.1 + 4.9 * raw / 65536` octaves, at any gain (within 0.03 dB of the textbook peaking filter up to two octaves).
  - Types: 0 off, 1 low pass, 2 band pass, 3 high pass, 4 notch, 5 low shelf, 6 peak, 7 high shelf. Slopes of a pass filter: 0, -1, -2, -3 are 12, 24, 36, 48 dB per octave with -3 dB at the corner; 1, 2, 3 are gentler at the corner (-6, -9, -12 dB). Its width is resonance: 36000 is flat, 0 is a peak of 17 dB. FL shows an error for a slope above 3.
- **Fruity Compressor, state version 3** (`<9i`): 3, threshold * 10, ratio * 10, gain * 10, attack ms * 10, release ms, knee (hard, medium, vintage, soft), 1, 0. Threshold -20 and ratio 4 take 10.3 dB off a -6.2 dBFS tone.
- **Fruity Reeverb 2** (`<16i` + 2, or `<14i` + 2 in old projects): 1 low cut Hz, 2 high cut * 100 Hz, 3 pre-delay, 4 size, 5 diffusion, 6 decay * 0.1 s, 7 high damping * 100 Hz, 8 bass %, 9 crossover Hz, 10 stereo (-64 wide, 64 mono), 11 dry, 12 early reflections, 13 wet (128 = 100 % for these three), 14 modulation speed, 15 modulation. A pre-delay unit is 2.604 ms (500 / 192), or 1/192 beat when the first of the two last bytes is 1.
- **A command line render does not read the export settings.** With `Split mixer tracks`, `Tail`, `Trim PDC silence` and `Enable insert effects` changed under `HKCU\Software\Image-Line\FL Studio 25\General\Render (master)`, or in a key `Render` beside it, nine renders of one project in FL 25.2.5 were the same, byte for byte, with `/F<folder>` and with a single project. It writes 32-bit float at 48 kHz and lets the sound at the end ring out.
- **`/F<folder>` renders every project of the folder in one start**, by name, each to a file of its own, and FL exits after the last one. A channel that is switched off (event `0`) stays silent in it, and without bit 4 in the second number of `236` the effects of an insert are off. Stems that are made this way add up to the mix: after the 96 samples of delay that a limiter on the master had caused, -127 dB were left. The six stems of a piano piece with compressors, a room and a hall add up to its mix within 0.1 dB, with a rest 19 dB below it.
- **FL exits with code 0 when a command line render is whole.** Until then the file can rest: a WAV has only its 76-byte head for a while, a FLAC stayed empty for 14 s.
- **FL's message boxes are windows of the class `TMsgForm`.** While one is open the main form (`TFruityLoopsMainForm`) is disabled, on a hidden desktop too, and `WM_CLOSE` closes the box.
- **Copies of FL that start at the same moment can crash** within a second with exit code 250477278 (`0x0EEDFADE`, an unhandled Delphi exception): 1 of 16 renders, four at a time. The same project renders on the next start.

## 6. Measured on the live bridge (v0.5.0)

FL Studio Producer Edition 25.2.5 build 5319, scripting API 40, Windows 11, one loopMIDI port.

- **FL reads its own answer back.** On a loopback port the script's reply returns to FL as input. A request that arrives while FL is still reading that echo is dropped without an error: back to back, a ping was lost every tenth call and a status every fourth, and each loss cost the 2.5 s timeout. A pause after every answer, 0.12 ms per CC with a 3 ms floor and a 60 ms cap, removes it: 400 status calls in a row, none lost.
- **A controller script has no `__file__`.** `os`, `sys`, `zlib` and `open()` work. The script's folder is the working directory when the script loads and the last entry of `sys.path`.
- **Files beat CCs for anything long.** A 7-bit CC stream carries about 10 kB a second. With the answer written to a file in the script's folder and a short frame naming its length and CRC-32:

  | Request | Answer | MIDI only | With files |
  | :--- | ---: | ---: | ---: |
  | `status` | 247 B | 50 ms | 13 ms |
  | `list` channels | 323 B | 67 ms | 16 ms |
  | `list` mixer, 50 rows | 686 B | 108 ms | 16 ms |
  | `summary` | 848 B | 121 ms | 13 ms |
  | `api`, every module | 6452 B | 504 ms | 14 ms |

  Medians of 40 calls back to back. A 300-step `batch` sent as a file ran in 23 ms.
- **Undo history.** `general.getUndoHistoryCount()` minus `getUndoHistoryLast()` is the current position. `undoUp()` steps back one entry and restores the state, `undoDown()` steps forward, and a change made after stepping back drops what was ahead. `saveUndo` adds an entry, and so does a level set through `mixer.setTrackVolume`.
- **Undo does not cover everything.** Stepping back over `mixer.setTrackName` restores nothing: the level came back to 0.8, the name stayed. The journal keeps the old name, colour, mute, arm and target mixer track and writes them back.
- **The browser's context menu opens with nothing highlighted.** Return alone closes it without choosing, so a plugin "loaded" that way never arrives. Home then Return picks the first entry. The menu stays on screen until the plugin is ready, 1.3 s for a stock effect.
- **Step sequencer grids are outside the undo history too**, and so are colours, mutes and a channel's mixer target. Reading a grid must not call `saveUndo`: it adds an entry for nothing.
- **Colours are `0xRRGGBB`.** `0xFF0000` is red and `0x0000FF` blue on a channel, a mixer track, a pattern and a playlist track. A getter returns the same value with the top byte set (`-14408671` is `0xFF242421`).
- **A colour cannot be cleared.** An untouched mixer track reads `0x242421`; setting that value back makes it a coloured track, which FL draws with a darker strip. An empty name does clear a name: the track shows its default label again.
- **Under full CPU load the picture holds.** With every core busy on another job, 200 `status` calls in a row took a median of 20 ms with files (list mixer 28 ms, `api` 20 ms) and none was lost; over MIDI alone `status` took 73 ms and the 6.4 kB `api` answer more than a second.
- **The pause uses `perf_counter`.** Before Python 3.13 `time.monotonic()` moves in 15.6 ms steps on Windows, longer than most of the pauses it would have to time.
- **The undo history holds 100 levels** (the default in General settings). Once full, `getUndoHistoryCount` stays at 100 and each new entry drops the oldest, so every earlier position moves down by one. `getUndoHistoryPos` is not a length: it is a ring index that goes up by one per entry and wraps (92, then 3 after ten more entries). A new entry made after stepping back cuts the entries ahead of it, and the first one after a step back can count as two.
- **Writing a channel's mixer target logs an undo entry of its own**, also when a script does it to restore a value. Names, colours, mutes and step bits do not.
- **FL answers no window messages while it loads a plugin.** The browser's context menu stays on screen for that time (1.3 s for a stock effect) and `SendMessageTimeout` to it times out 50 ms after Return is taken.
- **A browser step takes about 60 ms** (`ui.navigateBrowser`): 80 items is 4.8 s, more than the bridge's default timeout.
- **A plugin load is several undo entries.** Loading Fruity Balance through the browser moved the history by 6; stepping back 3 removed the plugin.
- **Fruity Limiter exposes 18 parameters and its sidechain input is not one of them.**

## 7. Measured for 0.6.0: change reports, presets, listening

Same machine and build as section 6.

- **FL tells a controller script what changed.** `OnDirtyMixerTrack(index)` and `OnDirtyChannel(index, flag)` name the item; `OnRefresh(flags)` names areas. Over a session of edits the flags seen were bits 0, 1, 2, 4, 5, 6, 8, 10, 12, 14 and 15. Reads and three seconds of playback produced no report.
- **The script's own write comes back too, a moment later.** A level, name or step write was reported 31 to 47 ms after it. A browser step was reported 659 and 723 ms later, and during a plugin load through the browser (6 to 7.5 s) the last report came 1088 ms after the last request. Nothing in the report says who made the change, so the only test is time.
- **A project that has just opened reports names and channels** although nobody touched them.
- **A hand edit is two reports.** One mouse-wheel step on fader 7 gave `OnDirtyMixerTrack(7)` and a mixer refresh, 0.8 to 0.792.
- **There is no callback for the tempo.** The script compares it on each request. FL logs a tempo change in its undo history by itself, whether it comes from `mixer.setCurrentTempo` or from a `REC_Tempo` event, so a rollback brings it back.
- **`plugins.getName(..., FPN_Preset, GPN_GetCurrentPreset)` is one tick late.** Inside the call that stepped the preset it still returns the old name; the next request, 18 ms later, gets the new one. Several steps in one call work (five took 167 ms).
- **A plugin that was just loaded names no preset.** Its first `nextPreset` lands on the first preset and its first `prevPreset` on the last; both wrap from then on.
- **No stock Fruity Limiter preset sets the sidechain input.** The 13 presets are 265 bytes each. With all 18 parameters equal, "Ducking music behind voice" and "Default" gave the same peak on the track (-25.0 dBFS) with a kick routed to it at level 0.
- **Fruity Limiter keeps its sidechain input in its state.** In a project the limiter's state (event 213) is 169 bytes: a layout number 7, two banks of the 18 parameters as int32, then the int32s 50, a view value, `0x01010101`, 0 and the sidechain input, and one zero byte. The stock presets are 161 bytes with layout 5 and end before the input. Two limiters that differed only in a SIDECHAIN box turned by hand differed in bytes 152 and 164; on the meter only byte 164 mattered. With a hat on the kick's steps and the compressor at about -36 dB and 9:1: no input gave -10.3 dB with the kick playing or muted, input 1 gave -20.4 dB playing and -7.3 dB muted.
- **Sidechain inputs are numbered by source track.** Input 1 is the lowest-numbered track routed into the limiter's track, whatever was linked first. A real send counts like a route at level 0. An input number with no route behind it behaves as none.
- **FL lists a new preset file at once and applies a stepped preset after the request.** A `.fst` written to `Presets/Plugin presets/Effects/Fruity Limiter` in the user data folder is in the plugin's preset list with no restart. `nextPreset` returns in under 40 ms and the state arrives afterwards: values written back in the same request were overwritten, values written in the next request held (largest difference 0.0, at once and after a second) and the sidechain input stayed.
- **A malformed preset file takes the plugin away.** A file without the version event (199) made FL replace the limiter with an empty Fruity Wrapper (4240 parameters, no presets) and keep the file open. A file whose version text was FL's own (`25.2.5`) over the stock wrapper block left the slot without a valid plugin. A file with only a name and a state loaded with no effect. After stepping through such files the limiter stopped naming its current preset. The stock presets say `7.0.2` and carry a 52-byte wrapper block (event 212); a file with both, unchanged, loads safely.
- **Several limiter parameters are ten-thousandths in the state**: attack 0.1115 is 1115, release 0.6666 is 6666, noise release 0.4187 is 4187. A preset that stores 4301 there reads back as 0.4301, which is how the server knows its preset has arrived.
- **Comp ratio shows two forms**: `1:4.0` at 0, `1:1.0` in the middle, `20.0:1` at 1. A reader that takes the number after `1:` sees 4 at 0 and again near 0.78.
- **A write of 18 parameters uses 19 undo levels**, so six of them fill the 100-level history, and a checkpoint older than that can no longer be reached.
- **A muted mixer track keys nothing, but its meter still moves.** With track 1 muted, `getTrackPeaks(1)` read the kick as before (-8.2 dBFS) and the limiter it keyed on track 3 stopped ducking (-22.1 dBFS where it had read -29.6 dBFS). `isTrackMuted` read in the same request as `muteTrack` still returned the old state.
- **`mixer.getTrackPeaks` answers on the meter's scale, not as an amplitude.** An 808 kick on insert 1, alone, fader swept from +5 to -36 dB, each level read for 2.2 s every 5 ms, left and right apart:

  | fader dB | `getTrackPeaks` L / R | `getLastPeakVol` L / R |
  | ---: | :--- | :--- |
  | +5.0 | 0.8826 / 0.9048 | 0.6361 / 0.6932 |
  | 0.0 | 0.7368 / 0.7584 | 0.3586 / 0.3908 |
  | -6.0 | 0.5672 / 0.5875 | 0.1788 / 0.1948 |
  | -12.0 | 0.4122 / 0.4304 | 0.0894 / 0.0975 |
  | -18.0 | 0.2778 / 0.2945 | 0.0449 / 0.0490 |
  | -24.0 | 0.1752 / 0.1864 | 0.0225 / 0.0246 |
  | -36.0 | 0.0562 / 0.0607 | 0.0057 / 0.0062 |

  `getLastPeakVol` (what leaves the master) is linear: it halves with every 6.02 dB on the fader, as a loopback capture of the sound did (-3.0, -6.0, -12.0 and -18.0 dB). `getTrackPeaks` follows `amplitude = (e^(k*v) - 1) / (e^k - 1)` with `k = 3.74`, so 1.0 is 0 dBFS on both; over the 30 readings the largest error is 0.09 dB. Read as an amplitude, the kick at -8.2 dBFS shows as -2.4 dB and a 12 dB fader move as 4.9 dB. Mode 2 is the larger of left (0) and right (1). The master's own `getTrackPeaks` equalled the track's with nothing else playing.
- **The track meter reads a short hit low.** Against `getLastPeakVol`, each alone on its insert: the kick agreed to 0.1 dB, a hat read 1.2 to 1.5 dB low, a clap 1.6 to 2.4 dB, a snare 1.9 to 2.9 dB. The meter's value changes about every 25 to 30 ms; `getLastPeakVol` falls much faster and is nearer the sample peak.
- **How low the track meter reads depends on how many hits it sees, not on how often it is read.** Kick, clap, hat and snare playing together, read for 6 s at intervals of 40, 20, 10 and 0 ms (124 to 396 readings), three starts each: every drum within 0.1 dB of its true peak. Read for 2 s (one bar), the same four intervals gave a clap up to 2.4 dB low and a snare up to 4.4 dB low. One drum alone for 1 s and 2 s, four starts each: the clap 0.9 to 1.6 dB low, the hat 0.0 to 2.9 dB, the snare 0.0 to 5.1 dB.
- **`getLastPeakVol` is the sample peak, also for one hit.** In those same 24 windows of one drum alone, the master's linear peak read 0.00 dB from the true peak every time (about 100 readings a second). Against a loopback capture of each of the four drums alone, twice: the capture's sample peak minus the master's linear peak was -10.46 dB in all eight, which is the 30 % the system's volume for FL Studio was set to.
- **A capture raised to the master's linear peak does not follow the system's volume.** `fl_mix action=listen` on the same four bars with FL Studio at 15 % and at 50 % of the system's volume: raised by 16.5 and 6.0 dB, -18.0 LUFS and a peak of -3.5 dBFS both times; the four drums alone -8.2, -9.9, -20.2 and -9.7 dBFS both times, the levels the master's own peak had.
- **A mixer mute shows 20 to 70 ms after the write, and FL judges the next write against what it still shows.** After `muteTrack(2, 1)`, `isTrackMuted(2)` first returned 1 after 20, 39 and 68 ms in three tries (requests 10 ms apart). `muteTrack(2, 1)` then `muteTrack(2, 0)`, in one request or in two requests one after the other, left the track muted; with 20 ms or more between them the second write held, but through the script's `set` op 50 ms was still too short. Channel mutes, playlist track mutes and `soloTrack` read back in the same request. The script therefore remembers a mute it wrote, answers with it, and writes it again from `OnIdle` if FL shows something else 150 ms later.
- **The mixer fader law is `gain = (11^(v / 0.8) - 1) / 10`.** 50 positions of an insert's fader from 0.02 to 1.0 and 7 of the master's agreed with `getTrackVolume(i, 1)` to 0.0001 dB: 0.8 is 0 dB, 0.5 is -9.18 dB, 1.0 is +5.59 dB and 0 is `-inf`.
- **Stereo separation counts from wide to mono.** A kick panned hard left, on the master's meter: at `setTrackStereoSep(1, 0)` left -5.9 dB and right silent, at `1` both -12.0 dB (mono), at `-1` left -2.5 and right -12.0 dB (the side signal doubled), at `-0.5` -4.0 and -18.0 dB. The raw value in a project file runs the same way.
- **The track meter and the linear peak each show the highest level since their own last update.** Read 50 times a second on the master, both changed about every 80 ms, at different moments, so two readings of one request can belong to different hits. A meter value that rose is never above the highest `getLastPeakVol` within 0.1 s of it; over 4 to 12 seconds one comes within 0.02 dB of it. A meter value that falls does so at its own speed and can be 4 dB above what is left of the sound.
- **The master's fader, pan, stereo separation and EQ read back late.** `setTrackVolume(0, 0.5)` then `getTrackVolume(0)` in one request returned the old 0.8, and `0.5` in the next request; the same for `getTrackVolume(0, 1)`, the pan, the separation and `getEqGain(0, band)`, and after an undo the next request still read the value from before it. An insert reads back in the same request. A search that sets the master's fader and reads the dB back therefore sees one level at every step and ends at 0 or at 1: asked for -6 dB the fader went to 0, and a band asked for -3 dB at 2500 Hz went to -18 dB at 16 kHz.
- **The mixer EQ's laws.** Gain is a straight line, `(v - 0.5) * 36` dB, 18 dB either side. Frequency is `10 + 159.9 * (101^v - 1)` Hz for all three bands: 10 Hz at 0, 1457.08 Hz at 0.5, 16 kHz at 1; 21 positions agreed to 0.006 %. The bands start at 90.28, 1500.31 and 8000.39 Hz, width 0.267. Written by the law, 2500 Hz read back as 2500.09 and 110 Hz as 110.004.
- **A mixer fader moves in steps of 1/16000.** A master written at 0.7124375 and one written at 0.7124 read -2.5443 and -2.5462 dB: neighbouring steps, 0.002 dB apart. A reading rounded to four places is coarser than a step, so about one position in three comes back a step off when a reading is written back.
- **A value read through the bridge is rounded to four places.** Writing a normalised reading back is therefore not a restore: the master's middle EQ band, read as 0.5058 and written back, moved from 1500.31 Hz to 1500.66 Hz. A rollback writes the exact value the journal kept, and FL's own undo keeps levels exactly (a master at -2.5462 dB read -2.5462 dB after `fl-mcp selftest --deep`).
- **The measured duck agrees with the master's linear peak.** A hat on the kick's steps, the kick keying the hat's limiter but taken off the master: the hat's loudest hit on the master (`getLastPeakVol`) fell by 7.3 dB and by 22.8 dB with a deeper setting, where `fl_mix action=meter targets='1->3'` returned 7.7 and 22.8. With hats also between the kicks the loudest hit fell by 0.0 and 6.5 dB, as `between_db` said.
- **The song position moves in steps of about 18 ticks** at 130 BPM and 96 PPQ (one audio buffer), and the same positions come round again on the next pass of a looped pattern, so two passes can be compared reading by reading.
- **A new project's inserts look unused.** The template routes each channel to its own insert and leaves the insert named `Insert N`, at 0.8, centred, with no plugin: nothing but the channel's own target says it is in use. The mixer list therefore also asks every channel where it plays.
- **Undo does not take back a move on a mixer track's own EQ.** `setEqGain` and `setEqFrequency` add no undo level (the history hint stayed at `2/100`), and `undoUp` after a `saveUndo` left the gain where it was. The journal keeps the band's old values and writes them back. The peak band's default width is 0.267; a cut of 3.6 dB at 3.5 kHz lowered a clap's 2 to 6 kHz band by 2.5 dB.
- **Taking a solo off unmutes every mixer track.** With track 4 muted, `soloTrack(1)` and `soloTrack(1)` again left track 4 unmuted. A solo also keeps the tracks the soloed one is routed to: with a route from track 1 to track 3 at level 0, soloing track 1 muted tracks 2, 4 and 5 and left track 3 playing. Soloing a second track takes the first solo off.
- **Loopback audio is the device, not FL.** With FL Studio's volume in the Windows mixer at 3 %, a project measured -44 LUFS. Two takes of the same four bars that read the same on FL's own meters differed by 19.5 LU in the capture: anything else that plays on the device is in it. Use a capture for balance, width and dynamics, not for absolute loudness. Four seconds were heard in 5.7 s.
- **COM is per thread.** `soundcard` initialises COM on import for that thread only; a tool call that runs in another thread must call `CoInitializeEx` itself, after that first import.
- **A mixer insert's name is written only when it has one, just before that insert's block.** An insert is the events from `236` (flags) to `147` (output); a name (`204`) comes right before the `236` it belongs to: `... 147, 42, 204, 236 ...`. In 100 projects all 584 names sat there, 4 of them before the first block (a named Master). Counting names gives the wrong insert as soon as one before it is unnamed.
- **A headless render does not answer the bridge.** During a 14.1 s `FL64.exe /R /Ewav` render with no other FL running, none of 4 pings on the bridge port was answered, so a request can not reach a project that is being rendered.
- **A wheel message is not enough to turn a plugin control.** `WM_MOUSEWHEEL` posted to a plugin editor with the control's position changed nothing; the same wheel step with the real pointer over the control did. FL takes the control under the pointer.
- **The left and right values of a track meter are on the same scale as the two together.** `mixer.getTrackPeaks(track, 0)` and `(track, 1)`, turned into dBFS with K = 3.74, came within 0.1 dB of `getLastPeakVol(0)` and `(1)` on the master: -5.8 and -15.1 dBFS on both for an 808 kick on a track panned to -0.6. Mode 2 is the louder of the two.
- **No API call names the open file.** `ui.getProgTitle()` answers `FL Studio 2025`, whatever is open. The file's name is only in the title of FL's window (`Song.flp - FL Studio 2025`, the same after an edit). `general.getProjectTitle()` answers what the user typed in the project info (F11), else an empty text.
- **FL saves an untitled project by itself**, about every ten minutes while it has changes, as `Projects/Backup/untitled (autosaved at 22h44).flp`. Those copies read like any project.
- **The Backup folder holds 100 files for all projects together.** With 100 in it, the autosave of a small test project deleted the oldest, five weeks old and of another song. An FL that is open for a test for more than ten minutes costs the user one old backup, and so does every save over a file.
- **Reading projects offline is fast.** 239 real `.flp` files (saved by FL 20, 24 and 25) were audited in 4.0 s with no error; the largest answer was 4095 characters.

## 8. Measured for the save, edit and load round trip

FL Studio 25.2.5. The layouts were read from 77 projects Image-Line ships (FL 10 to 25.2) and over 100 backups FL wrote; the sound comes from `FL64.exe /R` renders.

### Giving a project to an FL that is open

- **Starting `FL64.exe other.flp` while FL runs hands the file to the open window.** Its title showed the new project after 1.7 to 3.6 s in five tries, and the process that was started ended by itself after 1.2 to 4.0 s. No key, click or focus is needed.
- **The same path is read from disk again**, also when that project is the one that is open. A file cut in half under the open project's name brought FL's error box (`TMsgForm`, "Error"); after it was closed FL showed no project ("FL Studio 2025"). The next project loaded normally.
- **Only the window's title names the file**: `song.flp - FL Studio 2025`. `ui.getProgTitle()` returns `FL Studio 2025` with a named project open (read on a live FL 25.2.5).
- **FL's own backup folder holds 100 files.** With 100 in `Projects/Backup`, one autosave of another project removed the oldest. A save over an existing project puts a copy there too (`song (overwritten at 9h12).flp`), and an edit saves twice, so many edits push older copies out. The backups of `fl_produce action=edit` are kept apart from it, in `~/.fl-mcp/backups`.
- **FL on a hidden desktop answers over MIDI** as it does on the user's: about 3 to 12 s after its start, a dozen starts on FL 25.2.5 with controller script 11. The whole round trip ran there: save, edit, load, second save, restore, and an edit refused because the project had changed in between. Three earlier tries of 30 to 120 s got no answer; why is not known.

### Playlist clips

- **Offset 24 says which part of the content plays**, two values: ticks as int32 for a pattern, beats as float32 for an automation clip, milliseconds as float32 for audio. -1 and -1 is all of it. In every cut pattern or automation clip the end minus the start is the clip's length.
- **A whole pattern clip (-1, -1) plays the whole pattern however short the clip is.** A shorter clip needs its part written.
- **Clip numbers (offset 32) are unique in a project and stay over saves, not over loads.** FL numbers the clips anew when it loads a project: from 1 after a start, and on from its last number after that (1 to 4 became 5 to 10 with the first load and 11 to 14 with the next). Records keep the order FL gave them; they are not sorted by time. Offset 14 is the group.
- **`100` (uint16) is the arrangement that is shown**, the one an edit should change.

### Automation clips

- **An automation clip is a channel of type 5.** Event `234` holds its points from byte 21, their number at byte 17, 24 bytes each: beats since the point before (float64), value 0 to 1 (float64), tension -1 to 1 (float32), then the curve in the low byte with the sign of the tension in the top byte.
- **Curve and tension belong to the point a segment leads up to.** The 13 curves in order: single, double, hold, stairs, smooth stairs, pulse, wave, single 2, double 2, half sine, smooth, single 3, double 3. A hold keeps the value of the point before until its own beat. Each was rendered with tension -0.5, 0 and 0.5.
- **Min and Max are the first two int32 of `219`**, in 1/12800 of the knob. The value of a point runs between them.
- **Event `227` (`<HHIIII`) links the clip to a target**: 0, the clip's channel, 0, the REC id, 8, 0x1D5. The links stand after `226`, before the first channel, sorted by channel.
- **REC ids of plugins.** `0x8000 + i` in the low word is parameter `i`, `0x1F01` a slot's mix level; the slot is the low 6 bits of the high word. Mixer ids start at `0x2000` in projects up to FL 24.1 and at `0x7000` from 24.2.99.
- **Units.** For a mixer level the knob's 0.8 is 0 dB and 1.0 is +5.59 dB, on the fader's curve; plateaus measured within 0.01 dB of it. Tempo is `10 + 512 * knob` BPM. Pan runs from -1 to 1, stereo separation the other way round (0 wide, 1 mono).
- **An automation clip that ended and event automation in a pattern fight over one target** when both play: the level jumped between the two.

## 9. Measured for renders of saved projects, presets and swing

FL Studio 25.2.5, hidden command-line renders, unless a line says otherwise.

### The command line

- **`/M` and `/Z` do not write MIDI or a package beside `/R`.** `FL64.exe /R /M` and `/R /Z` wrote a WAV; `/M` without `/R` ended at once and wrote nothing.
- **The folder of `/O` has to exist.** FL does not make it, and writes nothing.
- **`/F` takes its subfolders too**: a project in `in\sub\` is rendered to `out\sub\`.
- **The WAV is 24-bit PCM at 48 kHz.** Its header states a length of zero until FL closes the file, which tells a finished file from one that FL is still writing. Samples of 44.1 kHz end at about 20.5 kHz in it.
- **FL can stop for more than 30 s in the middle of a render** on a busy computer, and can leave in the middle with exit code 0. The second start wrote the whole song.
- **A missing sample is looked for by its name** in the project's folder and everything under it, also when the path in the project no longer exists. When it is nowhere, a window "Problems loading the project" waits for an answer, and the channel is silent.
- **FL Keys loads its samples while the song already plays.** A render is faster than real time, so its first 5 to 14 s were silent in 33 of 34 renders and 47 s in one; Sytrus, Kepler, SimSynth, Fruity DX10, 3x Osc, Harmor, Sawer, PoiZone, Sakura, Ogun and Patcher sounded from the first note. With 60 s of empty bars before the song, which are cut off again, FL Keys is there from the first beat.
- **A switched-off channel still loads its SoundFont.** With an empty bank path on such a channel the render was the same.

### Projects

- **What FL changes in every save**: between two saves of one project without an edit only events `212` and `237` differed; the plugin state (`213`) was the same byte for byte. A difference in `213` is an edit.
- **The Sampler settings (`215`) only grew.** Projects of older versions hold 112, 125, 156, 157 or 158 bytes, each the beginning of the 168 that FL 25 writes, so the defaults of today, cut to that length, reset a channel in an old project. Channels FL made differ from the defaults only in bytes 8, 62 and 156 to 157.

- **`135` is the root note of a Sampler channel, `132` its cut group**: a file with root 29 plays as it is on MIDI note 29 and an octave higher on 41. `132` holds the cut group in the low half and the group that cuts it in the high half; with the same number in both, a new note ends the last one.
- **A Sampler takes 8.2 dB off a file** at the default channel level and velocity 100: a file that peaks at -1 dBFS came out at -9.2, at velocity 90 at -11.5.
- **Many presets of FL's own instruments sound an octave away from the note**: of 1,069 in the table, 420 came out one or two octaves lower, 101 one or two octaves higher, and 107 had no clear pitch.

### Clipping and limiting

- **Fruity Soft Clipper** holds two int32: the threshold and the post gain, 100 and 128 (0 dB) in a new one. With t = threshold / 128, a sample x over t becomes t + (1 - t)(1 - e^(-(x - t) / (1 - t))), and what is under t is left alone. Eight thresholds from 0 to 100, measured with a rising sine, agreed within 0.001.
- **The saturation of Fruity Limiter (SAT, parameter 1) has the same curve**, with t = (3^(raw / 1000) - 1) / 2 as for its ceiling. It works after the limiting, so a ceiling over 0 dB is no overload when it is on: raw 600 (-6.6 dB) and a ceiling of +1 dB gave a highest sample of -1.56 dBFS.
- **It wins loudness.** Two mixes with 12 and 15 dB of gain into the limiter came out 0.6 to 1.2 LU louder with SAT at -6.6 dB than without it, with true peaks that were as high or up to 0.5 dB lower.
- **What is mostly hiss takes loudness from a master.** A limiter holds the samples, not what is between them. In a break where a lead with half of its energy over 14 kHz (the Sytrus preset Digivolt) played nearly alone, the true peaks went 2.0 dB over the ceiling; in six songs without such a sound they went 0.2 to 0.9 dB over it. `fl_audio action=master ops=mix` names such a track.

### Listening

- **Windows can record one program.** The process loopback of WASAPI (Windows 10, version 2004) heard FL's process and its children, and nothing of a second program that played at the same time. An ASIO driver goes past it.

### Not measured

- **The unit of a step's shift.** The swing of `fl_steps` in percent moves every second sixteenth by the share that percent means in the piano roll. The number that the step sequencer takes was read from the API's documentation, not from a live FL.
