---
name: compose
description: "Write a note-level score for FL Studio and build it into a project: every note with velocity and timing, sections, mixer levels, tempo changes and automation, checked against a reference score or an imported MIDI file."
when_to_use: "Use when the user gives sheet music, a MIDI file or a reference piece, asks for a detailed or realistic arrangement, wants automation, fades or tempo changes written into a project, or a generated plan is too coarse."
---

# Write a detailed score

`fl_produce(action="score", template=<.flp>, plan=<score.json>)` builds a project from a score
you write: every note, its velocity and timing, the form, the mixer balance, tempo changes and
automation. Use it when `make` is too coarse, when the user gives sheet music, a MIDI file or a
reference piece, or when an existing idea has to become a finished arrangement.

## Work from a reference, then measure your own score

1. Read `fl://example/score`. It is a complete 16-bar piece and uses every field below.
2. Study a real piece: `fl_produce(action="inspect", template="<file.mid>")` reads a MIDI file,
   saves it as a score `.json` you can edit (the `score` path in the answer) and reports each
   part. `inspect` on a score `.json` reports the same for a score you wrote.
3. Write the score. Hold it against the reference part by part.
4. Inspect your own `.json`. `detail` lists what is still schematic. Fix each line, or keep it
   on purpose: a four-on-the-floor kick belongs on the grid.
5. Build with `action="score"`, then `fl_audio(action="render", project=<the .flp>)` and
   `fl_audio(action="analyze")`. A score is finished when the render measures right.

What `inspect` reports per part:

| Field | Meaning | A schematic part looks like |
| --- | --- | --- |
| `range` | lowest and highest MIDI note | chords and bass sharing one octave |
| `velocity` | min, mean, max | min = max |
| `velocity_spread` | standard deviation of velocity | under 4: no accents, no ghost notes |
| `off_grid` | share of notes more than 1/96 beat off the 1/16 grid | 0 on every part |
| `polyphony` | most notes sounding at once | above 1 on a bass or lead line |
| `bars` | bars in which the part plays | every part in every bar |

Where reference scores come from:

- After `fl-mcp vault download`: `~/.fl-mcp/assets/midi/*.mid` and `~/.fl-mcp/assets/scores/*.fsc`.
  They are starting grids, and `inspect` shows it: flat velocity, everything quantized.
- Public-domain and CC0 sheet music with MIDI or MusicXML: OpenScore (CC0), the Mutopia Project
  (public domain and Creative Commons editions), IMSLP (check the status of the edition), the
  music21 corpus. Export MIDI and inspect it. A composition can be in the public domain while one
  edition or recording of it is not: read the licence before a file is redistributed.
- The user's own `.mid` exports and `.flp` projects (`inspect` reads `.flp` too).
- A melody the user hums: `fl_audio(action="transcribe", path=<recording>, ops="hum", fmt="mid")`
  writes the `.mid` for `inspect`.

## Score fields

Times are in `time_unit`: `"seconds"` (default) or `"beats"`.

| Field | Value |
| --- | --- |
| `tempo` | BPM at the start |
| `tempo_map` | `[[time, bpm], ...]`, a step at each point; `automation` of `tempo` takes its place between its own first and last point |
| `time_signatures` | `[[time, numerator, denominator], ...]` |
| `sections` | `[[time, name], ...]`: one pattern, one playlist clip and one marker per section; notes before the first one go into a section `Main` |
| `channels` | list of parts, see below |
| `audio` | `[{"wav", "start", "length", "offset_s", "insert", "gain_db", "pan", "name", "track"}]`: files in the playlist, see below |
| `inserts` | `{"<insert>": {"name", "gain_db", "pan", "stereo", "sends", "eq", "comp"}}`, see below |
| `automation` | `[{"target", "points": [[time, value], ...], "curve"}]`, see below |
| `chords` | `[[t0, t1, "Am7"], ...]` in seconds: pedal and let-ring boundaries, melody audit |
| `resolve_harmony` | `true`, only with seconds: a solver moves clashing notes, joins repeats closer than 0.38 s and lengthens short ones |
| `hall` | Fruity Reeverb 2 on a send: `insert`, `size`, `decay_s`, `predelay_ms`, `damping_hz`, `wet`, `lowcut_hz`, `highcut_hz` |

A channel: `id`, `name`, `kind` (`sf2`, `wav` or `sampler`), the sound (`sf2` or `wav`: a path
from `fl_library`), `insert`, `level_db` (relative to the channel default), `pan`, and
`events`: `[[start, length, midi_note, velocity], ...]`. With `time_unit` in seconds a channel
can also take `mode` (instrument physics such as `pedal_keys` or `mono_wind`), `pre_ms`, `lo`,
`hi` and `audit_mel`. `"enabled": false` switches a channel off in the Channel Rack, `color` is `"#rrggbb"`.
A field that nothing reads is listed under `ignored` in the answer.

The notes stay as they are written unless a channel has a `mode` or the score has
`resolve_harmony`. The answer then lists under `harmony_audit.changed` what the solver did to each
channel. Leave it out for a score that is meant to have fast repeats or close dissonance.

An `audio` entry places a recording, a stem or a loop as an audio clip. Only `wav` is needed:
`start` is 0 and `length` is the rest of the file. `offset_s` (seconds) starts inside the file.
The file plays at its own speed whatever the tempo is, so a loop must already have the song's
tempo. Files on the same `insert` share a playlist track; give `track` when they overlap.
A score can hold only `audio`, for example to mix stems.

## Mixer

`sends` is `{"<target insert>": level}`: 1 is 0 dB, 0.8 is -4.7 dB, 0.5 is -12.7 dB. `hall.insert` is the
insert that holds the reverb; send to it, and its dry signal is off.

```json
"inserts": {"3": {"name": "Vocal", "sends": {"9": 0.6},
  "eq": [{"hz": 90, "type": "high_pass", "slope": 24}, {"hz": 300, "db": -3, "octaves": 1.5},
         {"hz": 10000, "db": 2, "type": "high_shelf"}],
  "comp": {"threshold_db": -20, "ratio": 3, "attack_ms": 10, "release_ms": 120, "gain_db": 2}}},
"hall": {"insert": 9, "decay_s": 2.2, "predelay_ms": 25, "lowcut_hz": 180, "highcut_hz": 8000}
```

An EQ has up to seven bands. `type` is `peak` (default), `low_shelf`, `high_shelf`, `low_pass` or
`high_pass`; `octaves` is the width of a peak at half its gain (0.1 to 5, default 1); `slope` is 12,
24, 36 or 48 dB per octave for a pass filter. The compressor needs `threshold_db` and `ratio`; `knee` is
`hard`, `medium`, `vintage` or `soft`. The EQ comes before the compressor.

## Automation

A linear segment is written as one event every 1/32 note; `"curve": "hold"` writes only the
points. The lanes go to a pattern named "Automation" with its own playlist clip.

| Target | Value |
| --- | --- |
| `insert:<n>:vol`, `master:vol` | dB (0 = unity, up to +5.6) |
| `insert:<n>:pan`, `master:pan` | -1 (left) to 1 (right) |
| `insert:<n>:stereo`, `master:stereo` | -1 (merged) to 1 (separated) |
| `channel:<id>:vol` | 0 to 1, the channel volume knob (default 0.78) |
| `channel:<id>:pan` | -1 to 1 |
| `channel:<id>:cutoff`, `channel:<id>:res` | 0 to 1, the channel's own filter |
| `tempo` | BPM |
| `raw:<id>` | a REC event id and raw integer values, for anything not named here |

Mixer level, pan, channel volume, pan and cutoff, and tempo were measured on FL Studio renders:
a 0 to -40 dB fade over four bars measures -10 dB per bar. Plugin parameters and automation
clip channels are not written; set plugin parameters live with `fl_param`.

## What a detailed score specifies

- **Form.** Sections with different instrumentation and density. Intro without sub-bass, the
  full low end only where the drop is, an outro that thins every two bars.
- **Harmony.** Voice-lead: move each chord tone to the nearest tone of the next chord. Keep
  intervals wider than a fifth below C3 (MIDI 48). Put 7ths and 9ths above C4 (MIDI 60).
- **Bass.** One note at a time under C3, no overlaps, an approach note into the next root.
- **Drums.** Accents and ghost notes (velocity 30-45 against 95-115), a backbeat a few
  milliseconds late where the genre leans back, a fill or a drop-out at each section change.
- **Timing.** Swing as an offset on every second 1/16, rolled chords (10-20 ms between
  voices), leads slightly behind the beat. Kicks and sub-bass stay on the grid.
- **Dynamics.** Velocity follows the phrase: rise to the peak note, fall at the end.
- **Mix.** `inserts` with a level for each part (kick and bass -9 to -6 dBFS peak, harmony
  -14 to -11, percussion -18 to -13), bass and kick centred, width on the harmony.
- **Movement.** Automation at the section changes: a fade in, a level dip that makes room for
  the lead, a pan drift, a ritardando at the end.
