# FL Studio Internals & Automation Notes

Empirical format and Win32 behavior notes verified on FL Studio 2024 / 2025 during FL-MCP v0.3.0 development.

## 1. Non-Intrusive Win32 Automation

- **Hidden Desktop Command-Line Rendering (`render.hidden_popen`)**:
  - `FL64.exe /R /E<fmt> /F"<src_dir>" /O"<out_dir>"` renders all `.flp` files in `<src_dir>` into `<out_dir>`.
  - Copying the target `.flp` into an isolated temporary folder (`always_copy=True`) avoids re-rendering sibling projects and prevents lock/state collisions.
  - Launching the child process inside a private Win32 desktop (`CreateDesktopW("FLMCP_Render_<pid>_<tid>", ...)` assigned to `STARTUPINFOW.lpDesktop`, plus `STARTF_USESHOWWINDOW`, `wShowWindow = SW_HIDE`, and `CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS`) keeps splash screens and progress dialogs completely off the user's visible desktop.
- **Background Capture & Keystrokes (`desk_win.py`)**:
  - Window thumbnails use `PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)` with DWM frame cropping and all-black detection, allowing inspection without unminimizing or focusing FL in `stealth`/`polite` modes.
  - Key combos sent without focus attach to the target window's GUI thread (`GetWindowThreadProcessId` + `GUITHREADINFO.hwndFocus` + `AttachThreadInput`), update modifier states via `SetKeyboardState`, and post `WM_KEYDOWN` / `WM_KEYUP` (or `WM_SYSKEYDOWN`/`WM_SYSKEYUP` for Alt combinations) with `PostMessageW`.
  - `GetLastInputInfo` tracks seconds since the user's last mouse or keyboard activity so `polite` mode waits (idle threshold 1.2 s) before requesting focus and restores the user's previous foreground window afterwards.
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
- **Ranges.** Mixer level 0..16000 (12800 = 0 dB), mixer pan and separation -6400..6400, channel volume 0..12800 (default 10000), channel pan 0..12800 (6400 = centre), channel cutoff and resonance 0..256.
- **Volume curve.** Mixer faders and channel volume share `gain = (11^x - 1) / 10` with `x = raw / 12800`. Requested -6, -12, -24 and +3 dB measured -6.0, -12.0, -24.0 and +3.0 dB.
- **`REC_MainVol` (`0x40000000`) in pattern event data does nothing.** Automate insert 0.
- **Event automation is stepped.** A ramp needs dense events: one every 1/32 note gives a 0 to -40 dB fade that measures -10 dB per bar.
- **A pattern without notes plays its events** from a playlist clip in song mode, past the clip's length.
- **An event on the end tick adds a bar** to the rendered song.
- **Note velocity is a gain on the same curve.** A Sampler note plays at `gain = (11^(v/100) - 1) / 10` against velocity 100: 127 measured +6.03 dB, 112 +2.71, 80 -4.72, 64 -8.78, 48 -13.31, 32 -18.76, 16 -26.6 dB. `flp.velocity_gain_db` and `flp.velocity_for_db` convert both ways.
- **A Sampler at its defaults plays a file 8.19 dB down** at velocity 100: -5.18 dB from the default channel volume (10000 of 12800) and a constant -3.01 dB.
- **A note's length does not stop a Sampler one-shot.** A half-beat note on a two-second sample rendered the full two seconds at full level.
- **Chopped audio survives the round trip.** `fl_audio action=chop` with `export`, built with `build_from_score` on `Templates/Minimal/Basic` and rendered: 12 sampler channels, 14 notes, zero samples of lag, waveform correlation 1.0000 and a -68 dB residual against the engine's own output.
- **Open:** projects built on the bundled `FL-MCP_*.flp` templates render one silent bar, with or without event 9. Templates saved by FL Studio (`Templates/Minimal/Basic`) render correctly.
