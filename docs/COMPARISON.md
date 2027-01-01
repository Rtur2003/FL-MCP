# FL-MCP beside the other FL Studio MCP servers

Surveyed on 2026-12-23 from each project's README, tool documentation, source and repository
metadata; geezoria 2.0.0, origami 0.1.50 and rosasynthesiz read again on 2026-12-24. Nothing here comes from running the other servers, so a "no" means "not documented",
and a project may have moved on since. Corrections are welcome as issues.

## The field

| Project | Stars | Licence | How it reaches FL Studio | Tools |
| :--- | ---: | :--- | :--- | ---: |
| [karl-andres/fl-studio-mcp](https://github.com/karl-andres/fl-studio-mcp) | 382 | MIT | MIDI controller script, piano roll script triggered by keystroke | 52 to 61 |
| [rosasynthesiz/flstudio-mcp](https://github.com/rosasynthesiz/flstudio-mcp) | 225 | MIT | MIDI CC bridge on two loopMIDI ports, piano roll script | 96 |
| [veenastudio/flstudio-mcp](https://github.com/veenastudio/flstudio-mcp) | 108 | none stated | MIDI controller script | ? |
| [ohhalim/flstudio-mcp](https://github.com/ohhalim/flstudio-mcp) | 56 | none stated | MIDI controller script, last pushed 2025-07 | ? |
| [calvinw/fl-studio-mcp](https://github.com/calvinw/fl-studio-mcp) | 56 | MIT | Piano roll script and a JSON file, keystroke | 4 |
| [geezoria/FLStudioMCP](https://github.com/geezoria/FLStudioMCP) | 27 | MIT | File transport with a MIDI wake-up, piano roll script | 291 (15 in compact mode) |
| [synopsys0/postfader-fl-studio-mcp](https://github.com/synopsys0/postfader-fl-studio-mcp) | 15 | Apache-2.0 | MIDI bridge | 85 |
| [Tayhirro/fl-native-bridge](https://github.com/Tayhirro/fl-native-bridge) | 72 | MIT | File queue polled by a controller script, plus a prebuilt native module that calls FL's engine at addresses fixed for one FL build | about 171 |
| [404kidwiz/fl-studio-mcp](https://github.com/404kidwiz/fl-studio-mcp) | 10 | MIT | MIDI controller script | 166 |
| [Zierax/fl-studio-mcp](https://github.com/Zierax/fl-studio-mcp) | 10 | MIT | MIDI controller script | 164 |
| [origami-research/fl-studio-agent](https://github.com/origami-research/fl-studio-agent) | 11 | MIT | MIDI plus a native bridge plugin, FL Studio 2026 | not counted |
| [KindaMAD-hav/fl-studio-mcp-KindaMAD](https://github.com/KindaMAD-hav/fl-studio-mcp-KindaMAD) | 4 | MIT | Fork of karl-andres: controller script that runs code sent to it, window screenshots, clicks and keys | 72 |
| [ALX-CODE/SyncFL-MCP](https://github.com/ALX-CODE/SyncFL-MCP) | 2 | MIT | Native MIDI bridge, Windows | 157 |
| [CryptoJones/FL-Studio-MCP-Server](https://github.com/CryptoJones/FL-Studio-MCP-Server) | 1 | Apache-2.0 | PyFLP offline, Flapi, piano roll scripts | 8 offline |
| [cyberneticangel/PatternPilot](https://github.com/cyberneticangel/PatternPilot) | 0 | AGPL-3.0 | File mailbox, writes are opt-in, piano roll edits are staged then applied | 9 |
| **FL-MCP** (this project) | 15 | MIT | MIDI CC bridge on one port with files for long payloads, piano roll script, `.flp` writer, FL command-line render, opt-in desktop control | 15 |

The matrix below covers the projects surveyed first; the newer ones are described under it.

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
| A whole song from a genre as a project: notes, a sound for each part, a first mix | y | n | p | n | n | n | n | n |
| A song written around a recorded voice: tempo, key, chords, place | y | n | p | n | n | n | n | n |
| Playlist clips | y | p | y | p | y | y | n | p |
| Automation written into the project | y | n | y | p | y | y | n | n |
| Tempo map | y | ? | p | ? | ? | ? | n | n |
| Headless render | y | n | y | y | y | y | n | n |
| LUFS and true peak | y | ? | y | y | y | ? | n | n |
| Closed-loop mastering to a target | y | ? | p | p | p | ? | n | n |
| Mix diagnosis and gain staging | y | y | y | y | p | ? | n | n |
| A finished recording taken apart into stems | y | n | y | ? | ? | y | ? | n |
| Mix compared with a reference track, band by band | y | ? | y | ? | ? | y | ? | ? |
| A clip of the sound handed to a model that hears | y | n | y | ? | ? | y | ? | n |
| Sample search by sound | y | n | y | n | n | y | n | n |
| MIDI import and export | y | p | y | p | ? | ? | n | n |
| Audio to MIDI, BPM, key | y | y | y | y | y | ? | n | n |
| Drums and chords of a recording as notes | y | y | y | n | n | p | n | n |
| A melody hummed into the microphone | y | n | y | n | n | n | n | n |
| Bass line of a recording as notes | y | p | y | n | n | p | n | n |
| Groove of a recording put on other notes | y | n | y | n | n | y | n | n |
| A drum loop rebuilt as a project of notes | y | n | y | n | n | p | n | n |
| Presets chosen by how they sound | y | n | n | n | n | y | n | n |
| A sound designed toward a recording | y | n | y | n | n | n | n | n |
| Sounds and effect chains taken out of other projects | y | n | y | n | n | n | n | n |
| One-shots synthesized, no sample needed | y | n | y | n | n | n | n | n |
| Patch mutated, kept, blended and taken back | y | n | y | n | n | n | n | n |
| Mix or master a saved project while FL is closed | y | n | n | n | n | n | n | n |
| Loop render without a seam | y | n | n | n | n | n | n | n |
| Delivery pack: master, stems, MIDI, measurements | y | n | y | p | n | n | n | n |
| Two renders compared at equal loudness, lined up to the sample | y | n | n | n | n | n | n | n |
| Clicks, hum, noise floor and MP3 leftovers named | y | n | n | n | n | n | n | n |
| Picture of a sound for models that see | y | n | ? | n | n | n | n | n |
| FL Studio heard alone, without other programs | y | n | y | n | ? | y | n | n |
| Earlier versions of a project listed and restored | y | n | y | n | n | p | n | n |
| Tools kept to named folders | y | n | y | n | ? | n | n | n |
| Chop engine: slice, re-order, stutter, gate, tape stop, stretch, with slices returned as notes | y | n | n | n | p | n | n | n |
| Note-level score with a detail report against a reference | y | n | n | n | n | n | n | n |
| Desktop control as a fallback | y | p | n | n | n | ? | p | n |
| Checkpoint and rollback of the agent's edits | y | y | y | ? | ? | y | n | n |
| Staged edits: look at a change before it reaches FL | y | ? | ? | ? | ? | y | ? | ? |
| Loudness and spectrum of what plays, without a render | y | ? | y | ? | ? | y | ? | ? |
| Diff and audit of `.flp` files without FL | y | ? | y | ? | ? | ? | ? | ? |
| Check the API reference against the running FL build | y | n | n | n | n | n | n | n |
| Web dashboard with live traffic | y | n | n | n | n | n | n | n |
| HTTP service for several clients | y | y | n | n | n | n | n | n |
| One-command setup for AI clients | y (12) | p | y (5) | p | y | y (8) | p | n |
| Automated tests | y | y | y | y | y | ? | n | y |

geezoria compiles a project from parts the model hands over, sounds included, and writes parts
to the key and chords of an open project, which is the "partly" in the rows about whole songs. SyncFL documents WAV inspection and editing, which is why its chop row reads "partly". origami
turns a single melody of a recording into notes and chops a kit out of it, which is the "partly"
in its rows. KindaMAD, not in the matrix, draws spectrograms and hears FL alone as well.

### The newer projects

- **Tayhirro/fl-native-bridge** goes further into the open project than any script can: it adds
  channels from a file path, moves, trims, splits and deletes playlist clips, edits automation
  points, and adds or switches arrangements. It does so by calling FL's engine from a prebuilt
  native module at addresses hard-coded for FL Studio 26.1.7 build 5654 and gated by a hash of
  the engine, so it works on that one build (FL Studio is at 26.2.3 since 2026-12-21). Every
  write is read back, and a write that timed out is never replayed.
- **KindaMAD-hav/fl-studio-mcp-KindaMAD** adds `fl_exec`, which runs any Python the model sends
  inside FL Studio, an API introspection tool, screenshots, clicks and keys, and tools that
  record FL's output and describe it.
- **cyberneticangel/PatternPilot** is the most cautious: nine tools, writes off until enabled,
  and piano roll edits staged for the user to apply.
- **404kidwiz** and **Zierax** list 160+ tools each over a controller script; 404kidwiz documents
  stem separation with Demucs, a plugin database and popup dismissal.
- **geezoria** grew the most since December 10: note reading from audio, patches taken out of old
  projects, transactions and versions for `.flp` files, a delivery pack and a fitter for EQ and
  limiter. Many rows of the matrix are documented there and here, and nowhere else.

## Where FL-MCP is ahead

- **Projects as files.** The `.flp` writer creates channels, Samplers, SoundFonts, `.fst`
  presets, patterns, playlist clips, markers, a tempo map, time signatures, mixer levels, sends
  and event automation without FL Studio open, then verifies the event stream.
- **Measured against FL Studio itself.** Song mode, the fader curve, note velocity, automation
  ids and ranges, and the chop round trip were established by rendering projects in FL Studio
  2025 and measuring the audio. `docs/FL_STUDIO_NOTES.md` lists each result.
- **A song from one sentence, ready to open.** `fl_produce action=flp genre=<g>` writes notes, a
  sound for every part and a first mix for 37 genres, without a template and without FL. The
  instruments come from a table of 1,069 of FL's own presets that a hidden FL Studio has played,
  so a part gets a sound that is in tune, holds as long as its notes and is loud enough. The
  other READMEs describe parts of this at most.
- **A song finished while FL is closed.** `fl_audio action=master project=<file.flp>` renders in a
  hidden FL Studio, mixes a copy to role targets track by track, masters it, measures the result
  and renders again until it is right. geezoria's `converge_mix` and `fit_eq2_master` do this on
  the open project, live, one pass of playback for each try.
- **Presets auditioned by the real plugin.** Every candidate is played once by the plugin itself,
  measured and remembered, also third-party ones and your own `.fst` files. origami searches an
  index of about 10,500 stock sounds that it ships.
- **A preset bred toward a recording.** `query="kepler: design"` crosses the presets of an
  instrument and lets the instrument itself play every child, while FL is closed, and leaves a
  `.fst` file. geezoria's `design_to_target` turns the knobs of the plugin that is open.
- **Nothing is claimed that was not measured.** The transcriber's hit rates, the separation
  scores, the error of the masking prediction and the numbers of a mix stand in the playbooks and
  in `docs/CAPABILITIES.md`, with what they were measured on.
- **Audio work beyond notes.** One `chop` call slices, re-patterns and treats a sample, and the
  slices come back as notes on sampler channels.
- **A closed mastering loop.** Render, measure BS.1770 loudness and true peak, move one control,
  measure again, until the target is met.
- **A small tool list.** 15 tools in about 4k tokens of schema, with every argument in it. The
  largest rival lists 291, or 15 routers in about 7k tokens whose actions are looked up first.
- **A fast bridge without leaving MIDI behind.** A MIDI frame orders the work and a file in the
  script's folder carries anything long. Measured on FL Studio 25.2.5: every read, from a ping
  to a 6.4 kB answer, returns in 12 to 16 ms, and requests are no longer capped at 16 kB. Where
  FL cannot write files the bridge falls back to MIDI alone. `docs/FL_STUDIO_NOTES.md` has the
  table.
- **Rollback that finishes the job.** FL's undo history brings levels and notes back but leaves
  names, colours, mutes, step sequencer grids and mixer EQ bands as they were. The journal
  records what each edit overwrote and writes those back too, counting only the values it had
  to change.
- **Moves that report what they measured.** Hearing tracks one at a time finds the band two of
  them crowd; `apply=true` cuts it on the mixer's EQ and hears the track again, so the answer is
  "2.5 dB lower at 2 to 6 kHz", not "cut requested". A sidechain is followed by
  `fl_mix action=meter targets='1->5'`, which plays the bars with and without the trigger and
  gives the duck in dB.
- **An allowlist instead of `exec`.** The script runs named FL API functions from nine modules
  and nothing else, so a prompt injection cannot make FL Studio run arbitrary Python.
- **Many clients at once.** A background HTTP service serialises access to the one MIDI port,
  with a dashboard that shows every MIDI and MCP call.
- **It knows what you did by hand.** The controller script listens to FL's own change reports
  and tells its edits from yours: an ordinary write is reported back within 50 ms, a plugin
  load within about a second, and the script allows for both. `fl_status` then says which mixer
  tracks and channels changed since the client last looked. (origami's script also listens to
  FL's dirty callbacks; the other scripts searched do not use `OnDirtyMixerTrack`.)
- **Staged edits for the whole project.** Draft mode queues every tool that writes, not only
  piano roll notes, shows each call as text, and applies the queue under one checkpoint.
- **A sidechain that is finished, not only routed.** FL's API has no call that chooses a
  plugin's sidechain input. `fl_mix action=sidechain targets='1->5'` makes the route, sets the
  input of the Fruity Limiter on the ducked track through a preset file and keeps the
  limiter's settings; the result was read on FL's own meter (a hat peaked 7.4 dB lower while
  the kick played, 7.3 dB on the master's linear peak).
- **Playbooks a tool-only client can read.** 19 procedures reach any client through
  `fl_api module=guide`, and a test fails when one names a tool, action or parameter that does
  not exist.

## What the others do that FL-MCP does not

Each of these is a real gap, listed so nobody has to find it out the hard way.

- **Every track measured at once** (geezoria `mixer_listen`, `audio_capture_live`; origami
  `fl.meters`). FL-MCP reads mixer peaks for all tracks in one pass, but loudness and
  spectrum come from the output device: it hears tracks one after the other, muting the rest
  (`fl_mix action=listen targets='1,2,5'`), 17.6 s for four tracks at 3 s each. Eight tracks is
  its limit for one call. A saved project is measured whole: one hidden render gives every
  mixer track as a file, and `fl_audio action=stems` reads them all.
- **A native bridge** (origami's plugin for FL Studio 2026; fl-native-bridge's engine calls for
  one FL 26.1.7 build): channels from a file path, playlist clips moved, trimmed and split,
  automation points edited and arrangements switched, all in the open project. FL-MCP writes
  channels into a new `.flp`, and loads plugins into the open project through FL's browser. It
  edits clips and automation points of the open project by saving, editing the file and loading
  it again (`fl_produce action=edit`): that is tied to no build, but takes seconds, stops
  playback and starts FL's undo history again, which a native bridge does not.
- **Calibrated third-party plugins** (SyncFL: 50 profiles, 4,872 named controls for FabFilter,
  Auto-Tune, Soundtoys, Serum). FL-MCP ships no profiles: it reads a parameter's scale from
  the plugin's own value texts the first time it is set, so a control the plugin calls
  "Param 12", or one without a value text, stays without a meaning.
- **A sound designed toward a target on the plugin that is open** (geezoria `design_to_target`).
  FL-MCP breeds a preset file in a hidden FL instead, for instruments whose presets have one
  layout; on an open plugin it mutates, with the ear of the user.
- **Effects loaded by one API call** (`ui.launchAudioEditor`, geezoria). FL-MCP goes through FL's
  browser.
- **FL alone on macOS without a driver** (geezoria, macOS 14.2 and later). FL-MCP hears FL alone
  on Windows only.
- **Sound effects searched online** (origami). FL-MCP does not go online for sounds.
- **Linux through Wine on a real computer** (giang17's fork, used by its author with FL Studio 2026
  on Wine 11). FL-MCP has the paths, MIDI, render and X11 control for it, covered by tests on a
  pretend system only.

## Reading the numbers

Tool count is not capability. A server with 200 tools spends tens of thousands of tokens on its
schema before the first call, and geezoria ships a 15-tool compact mode for that reason. FL-MCP
puts actions behind 15 tools and keeps the detail in guides that are read on demand.

Star counts measure age and reach, not correctness. The oldest projects are the most starred.
