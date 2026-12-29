---
name: bass
description: "Write basslines and 808s that agree with the kick: note range, root movement, slides, tuning, mono low end, level and sidechain routing."
when_to_use: "Use when the user wants a bassline, an 808 pattern, slides or glides, a sub that hits harder, or says the low end is weak, muddy or fights the kick."
---

# 808s and basslines

One element owns everything under 100 Hz, it is mono, and it agrees with the kick. Get those three right before choosing a sound.

## Before writing

1. `fl_status include="summary,memory"`: tempo, key if the notes hold one, and the channels.
2. No key yet and there is audio to go by: `fl_audio action=transcribe path=<loop.wav>` returns the tempo and the key.
3. Read where the kick lands: `fl_steps channel=<kick>`. Step `s` is beat `s / 4`, so `on: [0, 6, 10]` means beats 0, 1.5 and 2.5.
4. `fl_transport action=checkpoint`.

## Rules for the notes

- Stay between MIDI 24 and 47 (C1 to B2) for a sub or an 808. MIDI 60 is C4; FL labels it C5.
- Start on the root of the key and of each chord. Fifths and octaves are safe; a third in the sub range sounds muddy.
- Below MIDI 48 keep two sounding notes more than a fifth apart, or play one at a time.
- A bass note starts with a kick or just after one. In house and techno it ends before the next kick; in trap it holds and the kick cuts through by level.
- Velocity is not flat: accents 105-120, the rest 85-100.

## Writing them

`fl_notes channel=<bass> replace=true notes=[[33,0,1.5,112],[33,1.5,0.5,96],[36,2.5,1,104],[31,3.5,0.5,98]]` writes one bar in A minor. Each note is `[midi, start beat, length in beats, velocity]`; a bar of 4/4 is 4 beats.

- Keep it in key: `transform="snap:A minor"` moves every note to the scale.
- Glides: a fifth element marks a slide note, `[45,3,1,100,{"slide":true}]`. Put it over the end of the note it bends; an octave up is the classic 808 move. `{"porta":true}` glides from the note before.
- From chords: `fl_notes channel=<bass> chords="Am7@0:4, Fmaj7@4:4" transform="bass=octave"` writes the line under them (`root`, `octave`, `fifth` or `walk`, with `:1/8` for the note length).
- From a recording: `fl_audio action=transcribe path=<bass.wav> ops=bass` returns the notes for `notes=`.
- Tighten or loosen: `transform="legato"` closes gaps, `transform="humanize:8"` varies velocity.

Notes are queued; they arrive when the user runs Tools > Scripting > FL MCP in the piano roll, or with `apply=true` when `fl_desk` is on. Check with `fl_notes read=true`.

## The sound

- A sub that translates: 3x Osc with a sine, a little saw an octave up, low-pass near 800 Hz. Presets first: `fl_param target=channel index=<i> view=presets`, then `preset="<name>"`.
- An 808 sample: tune it. `fl_library action=info path=<file>` measures the sample; the channel's root note must match the pitch of the sample or every note is off key.
- Small speakers cannot play 50 Hz. A light Fruity Fast Dist or Fruity WaveShaper on the bass track adds harmonics they can.
- No chorus, no wide unison and no stereo reverb on the sub.

## Kick against bass

- Level: `fl_mix action=balance targets="<kick track>=-8,<bass track>=-9"`. Together they should peak near -5 dBFS on the master.
- Space: a high-pass at 30 Hz on the bass, and a small cut on the bass where the kick thumps (often 50-70 Hz).
- Ducking: `fl_mix action=sidechain targets="<kick track>-><bass track>" apply=true` keys the bass track's Fruity Limiter from the kick: it makes the route at level 0, loads the limiter when the track has none and sets starting values (-24 dB, 4:1, 1 ms, 150 ms). Set the depth after with `fl_param` (`Comp threshold`, `Comp ratio`, `Comp release time`) and measure the dip with `fl_mix action=meter targets="<kick track>-><bass track>"` (2 to 5 dB is a tuck, 6 to 12 dB is a pump). `targets="0-><bass track>"` takes the sidechain away.

## Checks before you say it is done

`fl_transport action=play`, `fl_mix action=meter seconds=4`, then `fl_mix action=listen seconds=4` (or after a render `fl_audio action=analyze`): `stereo.low_side_db` at or under -14 means the low end is centred, `bands_db.sub` and `bands_db.bass` should lead the spectrum without the advice calling it boomy.
