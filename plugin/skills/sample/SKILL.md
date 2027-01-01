---
name: sample
description: "Cut, re-order and treat audio the way producers do in FL Studio: slice a loop by transients or grid, re-pattern it, stutter, gate, tape-stop, time-stretch, pitch, pump, sweep and throw delays, then place the slices in a project as notes."
when_to_use: "Use when the user wants a sample flipped or chopped, a drum break re-patterned, vocal chops, a stutter, glitch, tape stop, half-time, reverse or sidechain pump effect, a riser or transition into a drop, or a loop fitted to another tempo or key."
---

# Chop and treat audio

A track made in FL Studio is more than notes. Loops are cut and re-ordered, a slice is repeated
into a roll, a bar is gated, slowed like a stopping tape, or thrown into a delay.
`fl_audio(action="chop", path=<audio>, ops=<recipe>, bpm=<tempo>)` does that work on a file in
one call. It writes a new WAV under `~/.fl-mcp/exports/chops` and never changes the source.

## Work in this order

1. Find the sound: `fl_library action=find` or `similar`, a stem from
   `fl_audio(action="render", split_mixer=true)`, one stem of a finished song from
   `action="separate"`, or a file the user names.
2. Read it before cutting: `ops="slice transient"` returns the slice table and the tempo.
   `bpm_source` says where the tempo came from: `given`, `file name` ("Break_92bpm.wav"),
   `loop length` (the file is a whole number of bars) or `estimated`. Pass `bpm` when you know it; every position depends on it.
3. Write the recipe. Operations run in the order written, separated by `;` or new lines.
4. Put the result in the project (see "Into FL Studio").
5. Render and measure: `fl_audio(action="render")`, then `analyze`. A chop that sounded right
   alone can mask the kick or push the true peak.

## Make a one-shot from nothing

`fl_audio(action="chop", ops="make 808 note=F1 decay=1.5")` needs no `path`: it synthesizes the
sound and writes a WAV under `~/.fl-mcp/samples/made`. Use it when no sample fits, when a drum has
to be in tune with the song, or for a riser that is exactly as long as the build-up. Nothing in it
comes from a sample pack, so there is no licence to check.

| Kind | Settings besides `seed` |
| :--- | :--- |
| `kick`, `808` | `note` or `hz`, `decay` (s), `punch`, `click`, `drive` (for an 808: 0 a clean sub, 0.6 with the overtones that a phone plays) |
| `snare`, `tom` | `note` or `hz`, `decay`, `punch`, `tone`, `drive` |
| `clap` | `decay`, `tone`, `hands` (1 to 8), `drive` |
| `hat`, `open`, `cymbal`, `rim`, `shaker` | `decay`, `tone` (0 dark to 1 bright), some `hz` and `drive` |
| `riser`, `downlifter` | `seconds`, or `beats` with `bpm`; `tone` |
| `impact` | `note` or `hz`, `decay`, `tone`, `drive` |

`shape` in the answer lists every setting with the value it had: change one and call again.
`root` is the MIDI note of the sound, so a channel that plays that note plays it as it is. Another
`seed` is another hit of the same drum: two or three of them make a hat line that does not sound
like a machine.

## The slice table

`slices.rows` holds one row per slice: `i` (the number an order uses), `beat` (where it starts),
`ms` (its length), `peak_db` and `band`. `band` is `low` (kick, sub), `mid` (snare body, vocal,
chord) or `high` (hat, cymbal, noise). Use it to tell the kick from the hat before re-ordering a
break.

| Slice mode | Recipe | Use |
| :--- | :--- | :--- |
| Transients | `slice transient` (`sens=low`, `medium`, `high`) | Drum breaks and anything played by hand. `high` also cuts ghost notes. |
| Grid | `slice grid=1/8` | Loops that sit on the grid, vocals, chords. `1/16` for hats and glitch. |
| Count | `slice n=8` | Equal parts when the tempo is unknown. |

Cuts move to the nearest zero crossing in transient mode, and every slice gets a 2 ms fade in and
8 ms fade out (`fade_in`, `fade_out`), so a cut never clicks.

## Write an order

`order` plays slices one step after another. A step is a slice number with optional modifiers:

| Step | Plays |
| :--- | :--- |
| `3` | slice 3 |
| `3r` | slice 3 reversed |
| `3x4` | the first quarter of slice 3, four times (a roll inside one step) |
| `3^-5` | slice 3 five semitones down, tape style: lower is also longer |
| `3/2` | the first half of the step, then silence (a gated, staccato hit) |
| `3@-6` | slice 3 at -6 dB (a ghost note) |
| `_` | a rest |

Modifiers combine: `3rx2^7@-3`. `step=1/8` sets the step length; it defaults to the slice grid.
With transient slices and no `step`, slices play back to back at their own length. `swing=58`
delays every second step (50 is straight, 66 is a triplet feel). `ring=1` lets a slice ring over
the next step instead of being cut at it. `repeat=4` plays the phrase four times.
`shuffle seed=3 keep=0,4` writes a random order for you and keeps the named slices in place.

Repetition is the craft. Keep slices 0 and 4 (the downbeats) where they are, change the last
step or two of a phrase, and repeat: A A A B.

## Operations

Positions (`at`) and lengths (`len`) are in beats from the start; a negative `at` counts from the
end (`at=-1` is the last beat). Note values are written `1/4` (one beat), `1/8`, `1/16`, `1/8t`
(triplet), `1/8d` (dotted). Without `at` and `len` an operation covers the whole file.

| Operation | What it does | Arguments (default) |
| :--- | :--- | :--- |
| `stutter` | Repeats one cell: the beat-repeat before a drop. | `at`, `grid` (1/16), `n` (4), `decay` (1: gain per repeat), `pitch` (0: semitones added per repeat) |
| `gate` | Opens and closes on a step pattern: the trance gate. | `pattern` (`x` open, `.` closed), `grid` (1/16), `depth` (1), `attack` (3 ms), `release` (8 ms) |
| `tapestop` | Slows to a stop like a tape or turntable. | `at`, `len` (1), `curve` (2: higher holds speed longer) |
| `halftime` | Plays the range at half speed, an octave down. | `at`, `len`, `rate` (0.5) |
| `reverse` | Reverses the range. | `at`, `len` |
| `pitch` | Transposes. | `st` semitones, `mode` (`stretch`: length kept; `resample`: tape speed, tempo follows) |
| `stretch` | Fits another tempo. | `to` (bpm) or `rate`, `mode` (`stretch`: pitch kept; `resample`: pitch follows) |
| `pump` | Ducks on every beat: sidechain without a kick. | `depth` (6 dB), `grid` (1/4), `attack` (2), `hold` (10), `release` (150 ms) |
| `sweep` | Moves a filter across the range. | `hp` or `lp`, `from`, `to` (Hz), `q` (0.707) |
| `swell` | Reverse reverb rising into a hit. | `at` (the hit), `len` (2), `decay` (1.5 s), `gain` (-6 dB) |
| `throw` | Echoes one word or hit only. | `at`, `len` (1), `time` (1/8d), `n` (4), `fb` (0.45), `lp` (4000 Hz), `gain` (-3 dB) |
| `crush` | Fewer bits, lower sample rate. | `bits` (8), `rate` (1: hold every n samples), `mix` (1) |
| `lofi` | Tape wow, saturation, low-pass and vinyl dust. | `wow` (0.5 Hz), `depth` (10 cents), `drive` (1.5), `lp` (7000 Hz), `crackle` (-36 dB), `seed` |
| `granular` | Rebuilds the sound from short grains. | `grain` (60 ms), `spacing` (0.5: half speed; negative runs backwards), `rand` (0), `seed` |
| `dropout` | Silence for the range: the gap before a drop. | `at`, `len` (1) |
| `fade` | Fades the ends. | `in`, `out` (beats) |
| `gain`, `normalize` | Level. | `db`; `peak` (-1 dBFS) |
| `repeat`, `trim` | Loops the file n times; keeps only a range. | `n`; `at`, `len` |

Typical values: sidechain depth 6 to 12 dB with 150 to 200 ms release in house, 2 to 5 dB in
lo-fi and trap. A tape stop takes a quarter beat to one beat. A build-up high-pass climbs from
30 Hz to between 300 and 900 Hz over 4 to 8 bars. A delay throw is a dotted eighth or a quarter
with 3 to 5 repeats.

## Recipes

Each recipe assumes a two-bar loop. Read the slice table first and replace the slice numbers
with the ones the table shows for that loop.

Boom bap flip, 85 to 95 BPM. Kick and snare slices stay on the beats, the rest moves:

```recipe
slice transient medium
order 0 3 1 3 0 5 2r 7 step=1/8 swing=58 repeat=2
crush bits=12 rate=2
lofi wow=0 crackle=-42 lp=9000 drive=1.2
```

Lo-fi, 70 to 85 BPM. Slow the tape, drop slices, wear it down:

```recipe
stretch to=80 mode=resample
slice grid=1/8
order 0 1 _ 3 4 5 _ 7 8 9 _ 11 12 13 14/2 15r
lofi wow=0.5 depth=12 lp=7000 crackle=-35
pump depth=3 release=150
```

Trap vocal chop, 140 BPM. Pitched steps, a 1/32 roll and a tape stop into the drop:

```recipe
slice grid=1/8
order 0 0^3 2 _ 4^-2 4 6x2 7r 8 8^3 10 _ 12^-2 12 14 15
stutter at=6 grid=1/32 n=8 decay=0.92
tapestop at=-0.5 len=0.5
```

UK drill, 140 to 144 BPM. Short stabs, a two-hit stutter and a gate at the bar end:

```recipe
slice grid=1/16
order 0 _ _ 3 _ _ 6 _ 8/2 _ 10 _ _ 13 14 _ step=1/16 repeat=2
stutter at=7.5 grid=1/16 n=2
gate pattern=x.x. grid=1/16 at=7 len=0.5
```

House, 124 BPM. One bar repeated with a changed last beat, pumped, swept and dropped out:

```recipe
slice grid=1/16
order 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14x2 15r repeat=8
pump depth=8 release=180
sweep hp from=30 to=900 at=16 len=16
dropout at=-1 len=1
```

Jungle and drum and bass, 160 to 174 BPM. Speed the break up, re-pattern it, roll the snare:

```recipe
stretch to=170 mode=resample
slice transient high
order 0 0 2 1 0 2 2x4 3r step=1/8 repeat=2
reverse at=7 len=1
```

Future bass vocal chops, 150 to 160 BPM. One slice played as a melody, pumped, with a throw:

```recipe
slice grid=1/8
order 0 0^12 0^7 _ 0^5 0^7 0^12/2 _ repeat=2
pump depth=10 release=200
throw at=7 len=1 time=1/8d n=3
```

Hyperpop and glitch, 150 to 170 BPM. Grains, a rising 1/32 stutter, a crushed bar and a gate:

```recipe
granular grain=40 spacing=1 rand=0.5
stutter at=3 grid=1/32 n=8 pitch=1
crush bits=6 rate=6 at=4 len=2
pitch st=7
gate pattern=x.xx.x.. grid=1/16
```

A transition into a drop, on any loop:

```recipe
sweep hp from=30 to=600 at=0 len=6
swell at=7 len=2
stutter at=6 grid=1/16 n=4 decay=0.85
tapestop at=-1 len=1
```

## Into FL Studio

Two ways, both through `fl_produce(action="score")`:

- Editable: put `export` after `order` (`slice grid=1/8; order 0 0 3 2r; export`). The answer's
  `score` is a score `.json` with one sampler channel per distinct step and a note wherever the
  order plays it. Build it with `fl_produce(action="score", template=<.flp>, plan=<that file>)`,
  or copy its channels into a larger score. Every hit is then a note the user can move in FL.
  Operations written after `export` are in the `audio` file only.
- Baked: use the `audio` file as one `wav` channel with a single note at beat 0.

Measured on FL Studio 2025 renders: a project built from an exported score matches the chop
engine's audio sample for sample (correlation 1.0000, residual -68 dB), 8.2 dB lower. That
offset is the Sampler's default channel volume (-5.2 dB) plus a constant -3.0 dB that FL applies
to a sampler note at velocity 100.

Two Sampler facts follow from the same renders:

- A note's length does not stop a one-shot: the sample plays to its end. Slices are exported
  already cut to their step, so nothing overlaps.
- Velocity is a gain on the fader curve, `gain = (11^(v/100) - 1) / 10`. Against velocity 100:
  127 is +6.0 dB, 112 is +2.7, 80 is -4.7, 64 is -8.8, 48 is -13.3, 32 is -18.8 dB.

## Live in the open project

The same moves exist as FL plugins: Gross Beat (time and volume gating), Fruity Slicer and
Slicex (slicing a loaded sample), Fruity Granulizer, Fruity Love Philter and Fruity Peak
Controller (sidechain). `fl_param` reads and sets their parameters by name once they are loaded.
Use them when the user wants the effect to stay adjustable in the project. Use `chop` when a
file must be prepared before it is loaded, or when the result has to be exact and repeatable.

## Limits

- `chop` works on one file of up to ten minutes. It does not take a mix apart:
  `fl_audio(action="separate", path=<song>)` writes `drums.wav`, `bass.wav`, `other.wav` and
  `vocals.wav` first. Their edges carry a little of the other stems, so cut on hits.
- Tempo detection is only as good as the file. A loop that is not a whole number of bars reports
  `estimated`: check it and pass `bpm`.
- `pitch` and `stretch` in `stretch` mode use Rubber Band through `pedalboard`; without it a
  simpler overlap-add method is used, which is rougher on sustained notes.
- Sampling someone else's recording needs a licence from its owner. The engine does not check.
