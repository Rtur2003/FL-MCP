---
name: transcribe
description: "Turn a recording into notes for FL Studio: the drum grid, the chords, the bass line or a hummed melody of a loop, its swing and accents, and a whole project cut out of a drum loop."
when_to_use: "Use when the user wants to know what a loop or a song plays, asks for a drum pattern, chords, a bassline or a melody from audio, hums or sings an idea, wants the groove or swing of a record, audio turned into MIDI, or a loop rebuilt so that it can be changed."
---

# Read notes out of audio

`fl_audio(action="transcribe", path=<loop or stem>, ops=<what>)` listens to a recording and answers
with what it plays, in the form the other tools take. With `fmt="mid"` it writes a MIDI file too.
Everything runs on this computer.

| `ops` | Answer |
| :--- | :--- |
| `drums` | `patterns`: one step grid per drum (kick, snare, hat, open, cymbal, tom) as `fl_steps grid=` takes it, bars that repeat told once, and `order` (`A*3 B A*4`) |
| `groove` | How it was played without the notes: `swing_pct`, `offsets_ms` and `accents` of the 16 steps, `late_ms` of each drum, `tightness_ms` |
| `chords` | `chords`: names and beats as `fl_notes chords=` takes them, with the key |
| `bass` | One bass line as `fl_notes notes=` rows, `grid=1/16` or `grid=off` |
| `hum` | One hummed or sung voice, the same way |

## Work in this order

1. Take a whole song apart first: `fl_audio(action="separate", path=<song>)`. The drums of
   `drums.wav`, the line of `bass.wav` and the chords of `other.wav` come out much better than
   from the mix.
2. Transcribe the stem. `bpm_confidence` says how sure the tempo is; under 0.5 give `bpm`.
   `starts_at_s` is where the first bar starts in the file.
3. Write the result with `fl_steps` or `fl_notes`, or build a project from the loop (below).
4. Render it and compare it with the recording by ear. A transcription is a first draft.

## What to expect

- Kick and hat are right in about five of six hits, snares in about two of three, open hats and
  toms in less than half and crash cymbals seldom, so listen to them. `late_ms` comes out too
  small where two drums hit together.
- Clean chords have the right triad most of the time, those of a full mix less often. Sevenths and
  ninths are a guess: play them.
- A plucked or decaying bass is read well. A held pad has no clear start, so its lines need a look.
- A melody can be hummed right here: `path="mic 8" ops="hum"` records the microphone for eight
  seconds and reads it. Tell the user when to start before you call it, and give `bpm` when they
  hum to a click. The user has to allow it once with `FL_MCP_MIC=1` in the server's environment;
  the take stays in `~/.fl-mcp/recordings`.
- A hum has to be one voice, without music behind it. `grid=1/8` pulls it onto the grid;
  `grid=off` keeps the timing for a melody that is meant to breathe.

## Take over a feel

To play your own drums with the feel of the loop, put `swing_pct` into `fl_steps swing=` or
`fl_notes transform="swing=62"` and the accents into the grid, or take both at once with
`transform="groove=<audio>"`. `groove=<audio>@0.7` takes 70 % of them.

## Turn a loop into a project

`fl_produce(action="score", plan=<loop.wav>, bpm=<tempo>)` reads the drums of a loop, cuts one clean
hit of each out of it, and writes a project in which every hit is a note on a channel of its own.
Then the beat can be changed: another kick, half the hats, a fill. `template` may be left out. The
cut samples stay in `~/.fl-mcp/samples/cut/<loop>`. It works for loops of drums alone; take the
drums out of a song first (`action="separate"`). Compare the render with the loop, by ear and with
`transcribe`: rare hits that always sound together with others are the weak spot. A loop from a
pack stays under the licence of that pack, also in pieces.
