---
name: sound
description: "Pick an instrument by role, start from a preset, shape oscillators, filters and envelopes in real units, add movement with formulas and weight with saturation."
when_to_use: "Use when the user wants a specific sound made or changed: a pad, pluck, lead, reese, sub or keys, a preset that fits, or a sound that is warmer, brighter, wider or moving."
---

# Choose or design a sound

Decide the role first, pick the instrument for that role, start from a preset, then change two or three things. Designing from an empty patch is the slow way.

## The route

1. Name the role and its range: sub (under 100 Hz, mono), bass, chords, pad, pluck, lead, arp, effect.
2. See what is already there: `fl_list kind=plugins`. An instrument is a channel (`c`); an effect sits on a mixer slot (`m`).
3. Nothing fits: load one, `fl_ui action=load query="<plugin or sample name>"` (it becomes a new channel). The plugins guide lists stock instruments by role.
4. Presets: `fl_param target=channel index=<i> view=presets`, `preset="<name>"`, or `preset="+1"` to step.
   By sound instead of by name: `fl_library action=find role=preset query="bell: dark, short"` plays the presets with `bell` in their name, plugin or folder in a hidden FL Studio and ranks what it heard. `action=similar role=preset path=<audio file> query="pad"` finds the ones that sound like a file. The first question about many presets takes minutes; what was heard once is kept.
   None is near enough: `action=similar role=preset path=<one clean note> query="kepler: design"` makes a new one (next section).
5. Shape it by family, not by scrolling: `fl_param target=channel index=<i> find="cat:Filter"`. The families are `Osc`, `Filter`, `Env`, `Mod`, `Drive`, `Space`, `Comp` and `Level`.
6. Set values in the plugin's own units: `fl_param target=channel index=<i> settings="Cutoff=1.2 kHz, Resonance=0.3"`. A bare number is the 0-1 position.
7. Listen: `fl_notes channel=<i> preview=true notes=[[60,0,1,100]]` plays it live without writing anything.

## Design a preset toward a recording

`fl_library action=similar role=preset path=<audio file> query="<instrument>: design"` breeds a new preset. A hidden FL Studio plays presets of the instrument, the knobs of the nearest ones are crossed, the children are played, and the nearest go on, for five rounds. It takes about five minutes and writes an ordinary `.fst` into `~/.fl-mcp/presets`, with a recording of it; `nearest_stock` is the best preset that was there before, so you can say what was won.

- The recording starts with one clean note; `fl_audio action=separate` and an editor help to get one out of a song.
- It works with instruments whose presets all have one layout: Kepler, Kepler Exo, SimSynth, Fruity DX10, 3x Osc, Sawer, Sakura, PoiZone, Wasp and FL Slayer. Sytrus, Harmor, Harmless and Ogun cannot be crossed: use `similar` and `mutate`.
- Choose the instrument by the kind of sound: FM bells and keys Fruity DX10, plucked and bowed strings Sakura, analog bass and leads SimSynth or Sawer. More words narrow the parents (`"sawer bass: design"`), at least eight presets have to be left.
- Load it with `{"kind": "preset", "preset": "<path>"}` in a score, `sounds="lead=<path>"` in a genre project, or by dragging the file onto a channel.

## Take a sound from another project

A sound tuned by ear in an old song comes with its whole plugin state. In a score (`fl_produce action=score`), a channel with `"kind": "preset", "preset": "C:/songs/old.flp#Lead"` is the channel called Lead of that project, and an insert with `"fx": ["C:/songs/old.flp#Vocals"]` has the effects of its insert Vocals. A `.fst` file works in both places. `fl_produce action=inspect template=<old.flp>` lists the names.

## Recipes

| Sound | Start from | Change |
| --- | --- | --- |
| Sub bass | 3x Osc, one sine | low-pass near 800 Hz, no detune, mono |
| Reese or growl | 3x Osc, two saws | detune a few cents, low-pass 300-600 Hz, light drive |
| Pluck | Sytrus or Sakura preset | amplitude decay 150-400 ms, no sustain, filter envelope down |
| Pad | Harmor or Sytrus preset | attack 300 ms or more, long release, chorus, high-pass at 150 Hz |
| Lead | Sytrus, Harmor or Toxic Biohazard preset | filter envelope, a little glide, delay on a send |
| Keys | FL Keys | velocity curve, release; no reverb on the insert |
| 808 | a tuned sample in the Sampler | root note matched to the sample, the bass playbook for the notes |

## Sounds on disk

- `fl_library action=find role=<role> query="<words>"` ranks samples by name and by how they sound.
- By sound, not by name: `role=snare query=": short bright noisy"` for samples, `role=preset query="bass: dark, short"` for presets, which a hidden FL Studio plays.
- `fl_library action=similar path=<file>` finds samples close to one you like: the same length, decay and brightness.
- Nothing fits: `fl_audio action=chop ops="make 808 note=F1 decay=1.5"` makes a drum, an 808, a riser or an impact from nothing, in tune (sample guide).
- `fl_library action=info path=<file>` measures a file before it goes in.
- Single-cycle waveforms for 3x Osc, Sytrus and Harmor come with `fl-mcp vault download --target waveforms` and live in `~/.fl-mcp/assets/waveforms/` (`AKWF_*.wav`). The API cannot drop a file onto an oscillator: give the user the path, or do it with `fl_desk`.

## Movement

A sound that does not change tires the ear. Fruity Formula Controller turns a formula into a control signal, with `a`, `b` and `c` as knobs from 0 to 1 and `SongTime` in beats. The user links its output to a parameter by hand (right-click, Link to controller).

| Use | Formula |
| --- | --- |
| Tempo-synced LFO, one cycle per beat | `0.5 + Sin(SongTime * Pi * 2) * 0.5 * a` |
| Pumping, once per beat | `1 - (1 - Frac(SongTime)) ^ (2 + a * 6) * b` |
| Eight-step sequence from a ramp | `Int(a * 8) / 7` |
| Crossfade between two sources | `a * (1 - c) + b * c` |
| Filter cutoff that feels even | `(a ^ 2.4) * (c - b) + b` |

## Saturation

Fruity WaveShaper for weight on a bass: a straight line up to about 0.45, a gentle curve from there, a soft knee near the top, oversampling on and centring on. For drums that poke out: a straight line to about 0.75 and flat above it shaves the peaks without the pumping of a limiter.

## Checks before you say it is done

`fl_param target=channel index=<i> view=info` (the preset and plugin that are really loaded), a preview or `fl_transport action=play`, and `fl_mix action=meter` so the new sound is not the loudest thing in the project. Say which preset it started from and what was changed.
