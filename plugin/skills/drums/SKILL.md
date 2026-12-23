---
name: drums
description: "Write drum patterns in FL Studio's step sequencer and piano roll: velocity grids per genre, swing, ghost notes, fills, hi-hat rolls and triplets."
when_to_use: "Use when the user wants a drum pattern, a groove, a fill, a hi-hat roll, more bounce or swing, or says the drums sound stiff or mechanical."
---

# Program drums and grooves

Hits with a fixed pitch go in the step sequencer. Rolls, triplets and anything pitched go in the piano roll. Write one bar that works, then vary it.

## Before writing

1. `fl_status include="summary"`: tempo, the current pattern and the channels by name.
2. `fl_list kind=channels`: find the kick, snare, clap, hat and percussion channels. If there are none, `fl_library action=kit genre=<g>` picks a kit that fits together; load each file with `fl_ui action=load query="<file name>"` (it becomes a new channel).
3. `fl_transport action=checkpoint`, so the whole groove can be taken back with `action=rollback`.

## The step grid

`fl_steps channel=<i> grid="<string>" swing=<ticks>` replaces that channel's steps in the current pattern, or in `pattern=<n>`.

- 16 characters are one bar of 16th notes. `.` is silence; `1`-`9` then `a`-`z` rise in velocity and `z` is full. `|` and spaces are ignored, so bars can be set apart: `"z...z...|z...z..."`.
- `*N` at the end tiles the string: `"z...z...z...z...*4"` fills four bars.
- `swing` delays every second 16th by that many ticks, 0-48. 12-20 is a light shuffle, 24-32 a heavy one.
- The answer holds `on`, a `view` strip per bar and a `warning` when the pattern is longer than the string. `bad` above 0 means FL did not keep a step: read it back.

Single steps: `fl_steps channel=<i> on=[0,4,8,12] velocity=100`, `off=[...]`, `clear=true`. With no change asked, the call only reads.

## Starting grids, one bar

| Style | Kick | Snare or clap | Closed hat |
| --- | --- | --- | --- |
| house, techno, trance | `z...z...z...z...` | `....z.......z...` | `..q...q...q...q.` |
| pop, synthwave | `z.......z.......` | `....z.......z...` | `q.k.q.k.q.k.q.k.` |
| trap, dubstep (half time) | `z.....z...z.....` | `........z.......` | `q.q.q.q.q.q.q.q.` |
| boom bap, lofi | `z......z..z.....` | `....z.......z...` | `q.h.q.h.q.h.q.h.` with `swing=20` |
| drum and bass | `z.........z.....` | `....z.......z...` | `qhqhqhqhqhqhqhqh` |
| reggaeton | `z...z...z...z...` | `...z..z....z..z.` | `q.q.q.q.q.q.q.q.` |

An open hat on the off-beats (`..z...z...z...z.`) lifts a chorus. A ghost snare one 16th before the backbeat at a low velocity (`...4z...`) makes a groove move.

## Make it breathe

- No two neighbouring hats at the same velocity: alternate two or three levels (`q.h.q.k.`).
- Every fourth or eighth bar gets a change: drop the kick for the last beat, add a snare fill, open a hat. Write the variation into another pattern (`pattern=<n>`) and name it with `fl_set kind=pattern index=<n> name="Drums fill"`.
- Kick and bass share the low end. Read where the kick lands (`fl_steps channel=<kick>`), then follow the bass playbook.

## Rolls and triplets

The step grid stops at 16ths. Faster notes go through the piano roll of the hat channel:

`fl_notes channel=<hat> notes=[[60,3,0.125,70],[60,3.125,0.125,85],[60,3.25,0.125,100],[60,3.375,0.125,115]]` is a 32nd roll into beat 4 with a rising velocity. Times are in beats: a 32nd is 0.125, a 16th triplet 0.1667. `transform="ratchet:3"` splits the notes already there into three.

Notes are queued. They reach FL when the user runs Tools > Scripting > FL MCP in the piano roll, or at once with `apply=true` when `fl_desk` is on. `fl_notes read=true` shows what arrived.

## Checks before you say it is done

`fl_steps channel=<i>` for each drum (read back the `view`), `fl_transport action=play`, then `fl_mix action=meter seconds=4`: kick near -8 dBFS, snare near -10, hats near -20. A drum that plays only once or twice in those seconds can read up to 5 dB low: `fl_mix action=listen targets="<the drum tracks>"` reads each one alone at its real peak. Tell the user which patterns hold what.
