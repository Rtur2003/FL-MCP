# FL-MCP beside the other FL Studio MCP servers

Surveyed on 2026-12-07 from each project's README, tool documentation and repository metadata.
Nothing here comes from running the other servers, so a "no" means "not documented", and a
project may have moved on since. Corrections are welcome as issues.

## The field

| Project | Stars | Licence | How it reaches FL Studio | Tools |
| :--- | ---: | :--- | :--- | ---: |
| [karl-andres/fl-studio-mcp](https://github.com/karl-andres/fl-studio-mcp) | 325 | MIT | MIDI controller script, piano roll script triggered by keystroke | 52 to 61 |
| [rosasynthesiz/flstudio-mcp](https://github.com/rosasynthesiz/flstudio-mcp) | 183 | MIT | MIDI CC bridge on two loopMIDI ports, piano roll script | 96 |
| [veenastudio/flstudio-mcp](https://github.com/veenastudio/flstudio-mcp) | 108 | none stated | MIDI controller script | ? |
| [calvinw/fl-studio-mcp](https://github.com/calvinw/fl-studio-mcp) | 54 | ? | Piano roll script and a JSON file, keystroke | 4 |
| [geezoria/FLStudioMCP](https://github.com/geezoria/FLStudioMCP) | 16 | MIT | File transport with a MIDI wake-up, piano roll script | 213 (16 in compact mode) |
| [synopsys0/postfader-fl-studio-mcp](https://github.com/synopsys0/postfader-fl-studio-mcp) | 16 | Apache-2.0 | MIDI bridge | 85 |
| [origami-research/fl-studio-agent](https://github.com/origami-research/fl-studio-agent) | 5 | MIT | MIDI plus a native bridge plugin, FL Studio 2026 | not counted |
| [ALX-CODE/SyncFL-MCP](https://github.com/ALX-CODE/SyncFL-MCP) | 2 | MIT | Native MIDI bridge, Windows | 157 |
| [CryptoJones/FL-Studio-MCP-Server](https://github.com/CryptoJones/FL-Studio-MCP-Server) | 1 | Apache-2.0 | PyFLP offline, Flapi, piano roll scripts | 8 offline |
| **FL-MCP** (this project) | 4 | MIT | MIDI CC bridge on one port, piano roll script, `.flp` writer, FL command-line render, opt-in desktop control | 15 |

## Feature by feature

y = documented, p = partly, n = not documented, ? = not checked.
FL = FL-MCP, Ro = rosasynthesiz, Ge = geezoria, Po = PostFader, Sy = SyncFL, Or = origami,
Ka = karl-andres, CJ = CryptoJones.

| Capability | FL | Ro | Ge | Po | Sy | Or | Ka | CJ |
| :--- | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| Transport and tempo | y | y | y | y | y | ? | y | p |
| Read channels, mixer, patterns, playlist | y | y | y | y | y | y | p | n |
| Set volume, pan, mute, solo, names, colours | y | y | y | y | y | y | y | n |
| Mixer routing and sends | y | y | y | y | y | y | p | n |
| Step sequencer | y | y | y | y | y | ? | y | n |
| Piano roll notes | y | y | y | y | y | y | y | n |
| Chord and scale helpers | y | p | y | y | ? | ? | p | n |
| Any plugin parameter by name in real units | y | p | y | y | y | ? | p | n |
| Presets | y | y | y | y | y | y | p | n |
| Write `.flp` projects offline | y | n | p | n | p | n | n | p |
| Playlist clips | y | p | y | p | y | y | n | p |
| Automation written into the project | y | n | y | p | y | y | n | n |
| Tempo map | y | ? | p | ? | ? | ? | n | n |
| Headless render | y | n | y | y | y | y | n | n |
| LUFS and true peak | y | ? | y | y | y | ? | n | n |
| Closed-loop mastering to a target | y | ? | p | p | p | ? | n | n |
| Mix diagnosis and gain staging | y | y | y | y | p | ? | n | n |
| Sample search by sound | y | n | n | n | n | y | n | n |
| MIDI import and export | y | p | y | p | ? | ? | n | n |
| Audio to MIDI, BPM, key | y | y | y | y | y | ? | n | n |
| Chop engine: slice, re-order, stutter, gate, tape stop, stretch, with slices returned as notes | y | n | n | n | p | n | n | n |
| Note-level score with a detail report against a reference | y | n | n | n | n | n | n | n |
| Desktop control as a fallback | y | p | n | n | n | ? | p | n |
| Web dashboard with live traffic | y | n | n | n | n | n | n | n |
| HTTP service for several clients | y | y | n | n | n | n | n | n |
| One-command setup for AI clients | y (12) | p | y (5) | p | y | y (8) | p | n |
| Automated tests | y | y | y | y | y | ? | n | y |

SyncFL documents WAV inspection and editing, which is why its chop row reads "partly".

## Where FL-MCP is ahead

- **Projects as files.** The `.flp` writer creates channels, Samplers, SoundFonts, `.fst`
  presets, patterns, playlist clips, markers, a tempo map, time signatures, mixer levels, sends
  and event automation without FL Studio open, then verifies the event stream.
- **Measured against FL Studio itself.** Song mode, the fader curve, note velocity, automation
  ids and ranges, and the chop round trip were established by rendering projects in FL Studio
  2025 and measuring the audio. `docs/FL_STUDIO_NOTES.md` lists each result.
- **Audio work beyond notes.** One `chop` call slices, re-patterns and treats a sample, and the
  slices come back as notes on sampler channels.
- **A closed mastering loop.** Render, measure BS.1770 loudness and true peak, move one control,
  measure again, until the target is met.
- **A small tool list.** 15 tools in about 4k tokens of schema, where the largest rival lists
  213. Small and local models can hold the whole list.
- **Many clients at once.** A background HTTP service serialises access to the one MIDI port,
  with a dashboard that shows every MIDI and MCP call.

## What the others do that FL-MCP does not

Each of these is a real gap, listed so nobody has to find it out the hard way.

- **Live measurement while FL plays** (geezoria `mixer_listen`, `audio_capture_live`; origami
  `fl.meters`): loudness and masking read from loopback audio. FL-MCP measures renders and reads
  mixer peaks, not a live loudness stream.
- **Checkpoints and rollback** (geezoria `fl_history`, `fl_rollback`; rosasynthesiz
  `fl_rollback_last_change`; origami `fl.draft`): an undo journal for the agent's own edits.
  FL-MCP writes new files instead of changing the source and leaves undo to FL.
- **A native bridge plugin** (origami): adds channels and loads presets and samples live, inside
  FL Studio 2026. FL-MCP reaches the same result through FL's browser, the `.flp` writer or the
  desktop tier.
- **Calibrated third-party plugins** (SyncFL: 50 profiles, 4,872 named controls for FabFilter,
  Auto-Tune, Soundtoys, Serum). FL-MCP converts units for FL's own plugins and addresses
  third-party parameters by name without a calibration table.
- **Stem separation** (origami `fl.separate`) and **humming to MIDI** (geezoria `voice`).
- **Sidechain and send wiring in one call** (geezoria `mixer_setup_sidechain`). FL-MCP sets
  routes and sends; the sidechain input of a plugin still needs the desktop tier.
- **Project diff and audit** (geezoria `project_diff_flp`, `project_audit_flp`).
- **A plugin atlas** (PostFader `atlas_search`, `atlas_recommend`) and resumable production runs.
- **Linux through Wine** (giang17's fork).
- **Distribution.** Several rivals are in the official MCP registry and on Glama. FL-MCP is on
  GitHub only at the time of writing.

## Reading the numbers

Tool count is not capability. A server with 200 tools spends tens of thousands of tokens on its
schema before the first call, and geezoria ships a 16-tool compact mode for that reason. FL-MCP
puts actions behind 15 tools and keeps the detail in guides that are read on demand.

Star counts measure age and reach, not correctness. The oldest projects are the most starred.
