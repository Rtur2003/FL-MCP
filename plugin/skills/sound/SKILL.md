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
5. Shape it by family, not by scrolling: `fl_param target=channel index=<i> find="cat:Filter"`. The families are `Osc`, `Filter`, `Env`, `Mod`, `Drive`, `Space`, `Comp` and `Level`.
6. Set values in the plugin's own units: `fl_param target=channel index=<i> settings="Cutoff=1.2 kHz, Resonance=0.3"`. A bare number is the 0-1 position.
7. Listen: `fl_notes channel=<i> preview=true notes=[[60,0,1,100]]` plays it live without writing anything.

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
- `fl_library action=similar path=<file>` finds samples close to one you like: the same length, decay and brightness.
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
