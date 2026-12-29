---
name: setup
description: "Install, connect and troubleshoot the FL Studio MCP server: the virtual MIDI port, the controller script, fl-mcp setup, doctor and selftest, and what failures mean."
when_to_use: "Use when the user is installing the FL Studio MCP, a tool says 'No answer from FL Studio' or times out, the piano roll script does nothing, or credits or desktop control need configuring."
---

# Set up and fix the FL Studio link

The server talks to FL Studio through a virtual MIDI port called `FL MCP`. Three things must hold: the port exists, FL's controller script is installed and assigned to it, and the server finds the port. `fl-mcp onboard` automates every layer on one command.

## Fastest onboarding (`fl-mcp onboard`)

Run `fl-mcp onboard --install-midi --desktop` (or click **One-Click Auto-Setup** in `fl-mcp-studio`):
1. Ensures the virtual MIDI port (`FL MCP`): checks/configures `loopMIDI` on Windows (and installs via `winget` when `--install-midi` is passed, restarting detached if the port isn't live yet), checks the CoreMIDI IAC Driver on macOS, or ALSA's Midi Through port on Linux.
2. Installs the controller script (`device_FLMCP.py`) and piano roll script (`FL MCP.pyscript`) into FL Studio's user data folder (resolving FL 20–26+ numerically so FL 26 > FL 25).
3. On Windows, **if FL Studio is closed**, writes the F10 MIDI Input/Output & `'FL MCP'` Controller Type bindings into `HKCU\Software\Image-Line\FL Studio <N>` automatically. (If FL is open, close it once and re-run `onboard` so FL does not overwrite settings on exit.)
4. Starts the persistent background Studio + HTTP MCP daemon (`http://127.0.0.1:8765/mcp`) and registers detected AI clients (`claude-desktop`, `claude-code`, `cursor`, `vscode`, `windsurf`, `gemini`, `antigravity`, `codex`, `cline`, `roo-code`, `zed`, `opencode`).

## Manual / per-client steps

- `fl-mcp setup --write --client <client>` (or `fl-mcp setup --auto` for full onboarding).
- `fl-mcp config <client|all> --source <auto|git|local> --transport <stdio|http> --write` (`--status` shows all 12 clients).
- `fl-mcp doctor` checks every layer including FL Registry F10 bindings (`loopMIDI` / CoreMIDI IAC / ALSA Midi Through), and names the program or permission that is missing.
- `fl-mcp selftest` (`--deep` also loads a plugin and undoes it, and plays the project for some seconds to check the meter scale; `--render` writes a small song, renders it in a hidden FL Studio and masters it, with no FL open).
- Tool profiles & safety: `fl-mcp serve --profile <full|compact|produce|mix|read-only>` (`FL_MCP_PROFILE`) or `FL_MCP_READONLY=1` for strict read-only inspection. `FL_MCP_ALLOWED_DIRS` limits the folders (safe guide). Hidden renders run below normal priority: `FL_MCP_RENDER_PRIORITY=normal` makes them faster on a busy computer, `FL_MCP_RENDER_TIMEOUT=<seconds>` changes how long one may stand still (900). To update: `uv tool upgrade --reinstall fl-mcp` (without `--reinstall` an older uv finds nothing new), then `fl-mcp install` and restart FL Studio. The audio tools need the `audio` extra: `uv tool install --python 3.12 "fl-mcp[audio] @ https://github.com/Rtur2003/FL-MCP/archive/main.zip"`.

Live monitoring & Studio tools:
- `fl-mcp app` (or `fl-mcp-studio`): launches FL-MCP Studio as a native desktop app window (`--native` tkinter fallback, `--install-shortcut` Start Menu / `.app` / `.desktop`).
- `fl-mcp service start`: persistent Studio UI + `/mcp` + `/sse` endpoints + telemetry poller (`service stop|status|autostart enable`).
- `fl-mcp dashboard`: opens Studio UI (`--browser` opens a browser tab).
- `fl-mcp traffic --follow`: streams live MIDI & MCP traffic.
- `fl-mcp templates`: lists auto-discovered `.flp` project templates on disk.
- `fl-mcp vault download [--target samples|irs|waveforms|soundfonts|models|midi|fl-files]`: optional sounds, two small AI models, 24 scores and five piano roll scripts (about 180 MB in all; `fl-files` downloads nothing). It prints the licence of the sample sources.

## macOS

- MIDI: Audio MIDI Setup > MIDI Studio > **IAC Driver** > "Device is online". Pick its bus in FL's MIDI settings.
- `fl_desk` needs two permissions in System Settings > Privacy & Security, both for the app that runs the server (Claude, or the terminal): **Accessibility** to click and type, **Screen Recording** to see FL's windows. Start that app again afterwards. Without them macOS reports no error, so the tool checks first and says which one is missing.
- There is no command-line render: `fl_audio action=render` exports the open project through `fl_desk`.

## Linux: FL Studio under Wine

1. **MIDI**: the server and FL meet on ALSA's **Midi Through** port. If the doctor misses it: `sudo modprobe snd-seq-dummy`, and to keep it, `echo snd-seq-dummy | sudo tee /etc/modules-load.d/fl-mcp.conf`. The VirMIDI ports of `snd-virmidi` do not link two programs.
2. **Prefix**: `fl-mcp install` puts the scripts into the Wine prefix that holds FL Studio. It looks at `WINEPREFIX`, `~/.wine`, Lutris, Bottles and `~/Games`; with several, the one FL runs in now. `FL_MCP_WINEPREFIX=<folder with drive_c>` allows no other. Bottles and Lutris bring their own Wine; if it is not found, set `FL_MCP_WINE` to that version's `wine` program.
3. **FL Studio**: Options > MIDI Settings. Input: `Midi Through Port-0`, enabled, controller type `FL MCP`. Output: the same port with the same port number. This step stays by hand; the doctor reads the result from the prefix.
4. **Files** go by their Windows names inside FL (`Z:\home\me\kick.wav`); the server translates both ways. A bottle without the `Z:` drive sees only what lies under its `drive_c`.
5. **Render**: close FL first. With `xvfb-run` installed it runs on a screen nobody sees.
6. **`fl_desk`** needs an X11 session (Wayland lets no program see or steer another's window) with `xdotool` and `xprop`. ImageMagick adds pictures, `tesseract` starts the piano roll script from its menu, `xprintidle` tells polite mode whether you are at the keyboard. Keys reach FL only while it is in front, so `stealth` can look but not type.

## When something does not work

Call `fl_status include="summary,probe,log,memory"` first (or read `fl://info/paths` / `fl://live/studio`):

| Symptom | Cause | Fix |
| --- | --- | --- |
| "No answer from FL Studio" | FL closed, port not assigned, F10 mismatch | Run `fl-mcp doctor`; close FL and run `fl-mcp onboard` on Windows (or check the IAC Driver on macOS, Midi Through on Linux) |
| selftest: "script in FL is vN" | old script copy | Run `fl-mcp install` and restart FL |
| `fl_notes` queued, nothing in piano roll | piano roll script never armed in this FL session | Run **Tools > Scripting > FL MCP** once (applies immediately — no Accept dialog; afterwards `mod+alt+y` or `fl_desk macro=script` arms/repeats automatically, with WinRT OCR & `_BAKED` script fallback) |
| `fl_param` answers `off` or a wrong scale after a plugin update | its scale was read from the old version | `fl_param view=learn param=<name>` reads it again |
| `fl_param` has no unit text | plugin omits formatted strings | Set 0–1 `value`, filter with `find="cat:Filter"`, or inspect via `fl_desk` |
| `fl_audio render`: "FL Studio is open" | Rendering the open project needs `fl_desk` unless `.flp` path given | Pass `project=<file.flp>` on Windows for hidden-desktop render, or use `fl_desk`; under Wine close FL first |
| `fl_desk`: "Windows blocked the input" | FL runs as Administrator | Run AI client/Studio normally alongside non-admin FL |
| `fl_desk`: "macOS does not let this app click or type yet" | the permission belongs to another app, or the app was not started again | Switch on the app that runs the server, then start it again |
| "FL Studio cannot see <file>" (Linux) | no Wine drive leads to the file | Put it under `drive_c`, or add a drive in `winecfg` |

## What the API cannot do

FL's scripting API cannot create plugins, write arbitrary piano roll notes directly, or render audio files. FL-MCP covers these through `_BAKED`/pyscript queue + WinRT OCR arming (`fl_notes`), FL browser + macOS JXA menu automation (`fl_ui`), offline `.flp`/`.zip`/`.fsc` engine (`fl_produce`), CLI hidden-desktop rendering (`fl_audio render`), and opt-in stealth/polite screen control (`fl_desk`).
