# Roadmap

What FL-MCP is for, the rules it is built by, and what each release adds. A box is ticked when
the feature is in `main` with tests and has been run against a real FL Studio.

## Why someone should use it

Each reason is a fact that can be checked, with where to check it.

| Reason | The fact behind it | Where |
| :--- | :--- | :--- |
| It works on the project you have open and can put it back | One call rolls back every edit the assistant made, including names, colours, mutes and step grids that FL's own undo leaves behind | `fl_transport action=checkpoint` / `rollback`, `fl-mcp selftest --deep` |
| You can read an edit before it happens | Draft mode queues the assistant's edits; you apply or discard them from the Studio window or the chat | `fl_transport action=draft` |
| It measures instead of guessing | BS.1770 loudness, 4x true peak, crest, correlation, band shares and masking come from audio, and the mastering loop stops on numbers | `fl_audio`, `docs/FL_STUDIO_NOTES.md` |
| Any model can hold it | 14 tools and one opt-in, about 4k tokens of schema; the detail lives in playbooks read on demand | `tests/test_server.py` holds the limit |
| It cannot run code somebody slipped into a prompt | The script inside FL runs named API functions from an allowlist. No `exec`, no network, no SysEx | `docs/ARCHITECTURE.md` |
| It survives FL Studio updates | No native hooks or build-specific addresses. `fl_api module=live` reports what the running FL exposes against the documented API | `fl_api` |
| It is fast enough to stay out of the way | 12 to 16 ms a read on FL Studio 25.2.5, measured, with no lost requests in 400 calls | `docs/FL_STUDIO_NOTES.md` section 6 |
| It knows the craft, not only the API | Playbooks for drums, bass, arrangement, vocals, mixing, mastering, references and delivery, checked against the tool list by a test | `fl_api module=guide` |
| One setup, every client | Claude, Cursor, Codex, Gemini CLI, VS Code and seven more are configured by one command; a local HTTP service lets several run at once | `fl-mcp onboard`, `fl-mcp service` |

Who gets the most from it:

- **Producers who want speed.** A genre-aware sketch, drums in the Channel Rack and a mixed
  starting point in minutes, in the project they already have open.
- **Mix engineers who want numbers.** A doctor that ranks problems, targets per role, and a
  render-measure-correct loop that reports before and after.
- **People learning FL Studio.** The assistant explains what it changes, and everything it
  changes can be taken back.
- **Developers building agents.** A small, flat, typed tool list, a documented protocol, a fake
  FL for tests and a self-test that runs against the real one.

## What the bridge owes an AI

These are the rules new work is judged by.

1. **A small surface with deep playbooks.** The tool list stays under 16 tools and 16,250 characters.
   Knowledge goes into playbooks that any client can read through a tool call, so a model that
   never sees MCP resources or prompts still gets them.
2. **Reads are cheap, writes are safe.** A read should cost one round trip and few tokens: FL
   tells the bridge what changed, so the model re-reads only that. A write is journaled, can be
   staged for review, and can be rolled back.
3. **The model learns what the person did.** Edits made by hand in FL while the model was
   working are reported with the next status, by area and index.
4. **Every answer says what happened.** Results are plain JSON with the values after the write.
   Errors name the next step. A request that ran is never silently replayed.
5. **Units a person would say.** `-6 dB`, `2.5 kHz`, `120 ms`, `4:1`, bars and beats.
6. **The same contract for every client.** stdio, the HTTP service and the Claude plugin expose
   the same tools, playbooks and prompts.
7. **Nothing leaves the machine.** No cloud dependency and no outbound telemetry.

## What the Studio window is for

It is a control room for the assistant, not a second DAW. One screen answers three questions:
is it connected, what did the assistant change, and can I take it back.

- **Session**: the journal as a timeline with a rollback button per entry, the edits waiting in
  draft mode with Apply and Discard, and what was changed by hand in FL since the assistant
  last looked.
- **Traffic**: every MCP call and MIDI frame with latency, for when something is slow or wrong.
- **Mixer, Piano Roll, Audio**: the state the assistant sees, with numbers in tabular type.
- **Setup**: doctor, clients, paths and the service.

Rules: graphite surfaces and hairline borders from the token table in `CLAUDE.md`, numbers in
JetBrains Mono with tabular figures, one accent colour for the active signal, every control
reachable by keyboard with a visible focus ring, no decoration that carries no information.

## Releases

### 0.6.0: playbooks and a two-way bridge

- [x] **Playbooks over MCP.** Ten new playbooks beside the seven guides: `drums`, `bass`,
      `arrange`, `sound`, `vocal`, `reference`, `master`, `deliver`, `review`, `safe`. One
      source feeds four readers: `fl_api module=guide` (any tool-only client), MCP resources,
      MCP prompts, and the Claude plugin's skills. A test fails when a playbook names a tool,
      action or parameter that does not exist.
- [x] **Three more plugin agents**: `producer`, `mastering-engineer` and a read-only
      `project-reviewer`, beside `mix-engineer`.
- [x] **A change feed from FL.** The controller script listens to FL's refresh events and keeps
      what changed, by area and index, split into edits the bridge made and edits made by hand.
      `fl_status` reports the hand-made ones since the last look.
- [x] **Draft mode.** `fl_transport action=draft` queues every edit to the open project instead
      of applying it. `apply` runs the queue under one checkpoint, `discard` drops it. The
      Studio window shows the queue.
- [x] **Project diff and audit.** Compare two `.flp` files, or check one for missing samples,
      empty patterns, unrouted channels and an empty playlist, without opening FL.
- [x] **A Session tab in the Studio window**: timeline, draft queue, hand-made changes.
- [x] **Listening while FL plays**: loudness, crest, stereo and spectrum of the output device in
      a few seconds, without a render (`fl_mix action=listen`, the `listen` extra).
- [x] **Tracks heard one at a time**: `fl_mix action=listen targets='1,2,5'` captures each track
      alone and names the bands two tracks crowd, with the one to cut.
- [x] **Collisions cut and measured**: with `apply=true` the same call cuts the crowded band on
      the mixer's EQ, hears the track again and reports how many dB the band fell. A band that
      already holds a move is left alone, and a rollback takes the cut back.
- [x] **Reference matching that returns moves**: `fl_audio action=compare` lists what to do
      about each difference in the order to do it, tone first and loudness last.
- [x] **A fixer that keeps what was set by hand**: `fl_mix action=fix` writes only where nothing
      was set, lists what it left alone, and reads a peak again after pulling its fader down.
- [x] **The duck, measured**: `fl_mix action=meter targets='1->5'` plays the bars twice, once
      with the trigger muted, and reads the difference on FL's meter.
- [x] **Peaks in dBFS, faders and EQ by FL's own laws**: FL's track meter answers on a display
      scale and its master shows a write a tick late. Both were measured on FL Studio 25.2.5
      (`docs/FL_STUDIO_NOTES.md`), so a peak is a true level, a fader move reads as the same
      move, and a level or an EQ band on the master lands where it was asked.
- [x] **Sidechain in one call**: `fl_mix action=sidechain targets='1->5'` keys the Fruity
      Limiter on track 5 from track 1. The API has no call for the input, so a preset file
      carries it; the limiter's settings are read before and written back after.

### 0.7.0: ears, hands and runs

- [x] A live loudness and spectrum view in the Studio, and the level of each mixer track. FL's
  API gives no spectrum per track; `fl_mix action=listen targets=...` measures one.
- [x] A masking matrix on rendered stems, at critical-band resolution (0.6.0 compares seven bands
  of live captures).
- [x] Stem separation and humming to MIDI through ONNX models in the vault.
- [x] Reference matching per section: the moves for the chorus apart from the moves for the verse.
- [x] **True peaks for short hits, and levels that are FL's own**: FL's track meter reads one
      or two hits up to 5 dB low. `fl_mix action=listen` now reads FL's linear peak on the
      master while it records and raises the capture to it, so a track heard alone comes back
      at its real peak and loudness no longer follows the system's volume.
- [x] A self-test that measures FL's meter scale, fader law and EQ laws on the installed
  build and says when they differ from the ones 0.6.0 was calibrated on (FL Studio 25.2.5).
- [x] Playlist clips and automation points edited in the open project by a save, edit, reload round
  trip, verified after each step.
- [x] Calibration tables for third-party plugins learned from the plugin's own value strings, so
  `Threshold=-18 dB` works on plugins FL-MCP has never seen.
- [x] A plugin atlas: search installed plugins by what they do.
- [x] Linux through Wine, and desktop control on macOS at the level Windows has. Both ran against a
  pretend system only; a run on a real Linux computer and a real Mac is open.
- [x] A notebook per project, with a plan that another session or another model picks up (each
  finished step sets a checkpoint) and notes that follow the project's name, not the chat.
- [x] Roles that hand work to each other (producer, mixer, mastering) through the same notebook.

### Next: a second look

- [x] Mix, master, loop and deliver a saved project while FL is closed, measured on the result.
- [x] Drums, chords, bass and groove read from a recording, and a drum loop turned into a project.
- [x] Presets ranked by what a hidden FL plays, samples by words about their sound, sounds and
  effect chains taken out of old projects, one-shots made from nothing.
- [x] Arpeggios, strums, bass lines, voice leading and a borrowed groove as moves on notes, and a
  short notation for scores.
- [x] FL Studio heard alone on Windows, without the other programs on the device.
- [x] Before and after compared at equal loudness; clicks, hum and cut ends named; a picture for
  models that see.
- [x] Earlier versions of a project listed, compared and restored; tools kept to named folders.
- [x] Long calls that say how far they are and can be picked up again.
- [x] Thirty-seven genres.
- [x] A whole song of a genre as a project that plays at once: instruments chosen by how 1,070
  presets were heard, levels, EQ, sends, ducking and markers; and a song written around a
  recorded voice.
- [x] A preset bred toward a recording, played by the instrument itself at every step.
- [x] A melody hummed into the microphone, when the user allows it.
- [ ] The microphone tried on a real one: so far only a pretend device was in front of it.
- [ ] An effect loaded by name in one API call (`ui.launchAudioEditor`): needs a run on a live FL.
- [ ] The unit of a step's shift, on which FL's own swing scale rests, measured on a live FL.
- [ ] A run of the new parts on FL Studio 2026.

### 1.0.0: a contract

- [x] The bridge protocol and the tool schema frozen under semantic versioning, with migration
  notes (in 0.7.0; the promise starts at 1.0.0).
- [x] A documentation site (in 0.7.0).
- The self-test extended to every promise in this file (`--render` covers the renders and the
  master; the notebook, separation and transcription are still open).

## What it will not do

- Run arbitrary Python inside FL Studio. An allowlist is slower to extend and cannot be talked
  into anything.
- Call FL's engine at addresses fixed for one build. It works until the next update.
- Depend on a cloud service, or send telemetry off the machine.
- Grow past 16 tools. A new capability becomes an action or a playbook.

## Ideas taken from elsewhere

| From | The idea | Here |
| :--- | :--- | :--- |
| Database savepoints | Mark a point, return to it | `checkpoint` and `rollback` (0.5.0) |
| Git's staging area, Terraform plan and apply | Look at a change before it happens | Draft mode |
| HTTP `ETag` and LSP `didChange` | The side that owns the state says what changed, so the reader does not ask for everything again | The change feed |
| LSP diagnostics | Problems are ranked and attached to a place | `fl_mix action=doctor`, project audit |
| CI gates | A build passes or fails on numbers | Mastering gates on true peak, crest, correlation and mono loss |
| Agent skills with progressive disclosure | A one-line index always in context, the body on demand | Playbooks through `fl_api module=guide` |
| Unix pipes | Small verbs composed in a string | The chop recipe (`slice grid=1/8; order 0 3 2r`) |
