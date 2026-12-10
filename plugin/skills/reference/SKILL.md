---
name: reference
description: "Measure a reference record, compare the project against it in loudness, tone, width and dynamics, and turn each difference into one move."
when_to_use: "Use when the user names a song or artist to sound like, supplies a reference file, or asks why their track sounds different from a released one."
---

# Match a reference track

A reference answers "how loud, how bright, how wide, how dynamic" with a record the user trusts. Match those four numbers and the shape of its sections. Never copy its notes.

## Measure the reference first

1. `fl_audio action=analyze path=<reference>`: loudness (`lufs_i`), true peak, crest factor, `stereo` and the seven `bands_db`. Write these down: they are the target.
2. `fl_audio action=transcribe path=<reference>`: tempo and key, so the project can sit in the same place.
3. `fl_audio action=arc path=<reference>`: loudness per section. This is the energy curve to aim for.

## Measure the project against it

`fl_audio action=render`, then `fl_audio action=compare reference=<reference>`. It returns `loudness_diff_lu`, `width_diff_db`, `crest_diff_db` and `tonal`: the bands where the mix differs, each with a direction. `moves` lists what to do about them in the order to do it: the three largest tonal differences, then width, then dynamics, and loudness last.

Judge tone at equal loudness. A master is louder than a mix in progress, and louder always sounds brighter and fuller. Read the tonal list, not your impression of it.

Between renders, `fl_mix action=listen seconds=8 bar=<the chorus>` returns a `file`; `fl_audio action=compare path=<that file> reference=<reference>` gives the tonal and width differences of that passage in seconds. Ignore its loudness difference: what was heard follows the system volume.

## Turn differences into moves

| The comparison says | Move | Where |
| --- | --- | --- |
| less sub or bass than the reference | raise the bass or the kick, or lengthen the 808 | the bass playbook, `fl_mix action=balance` |
| more low mid | cut 250-500 Hz on pads, keys and guitars | `fl_param` on their EQs |
| less high mid | a small lift at 2-5 kHz on the lead, or cuts on what masks it | the vocal playbook |
| less high or air | open the hats, shelf above 10 kHz on the drum bus | `fl_param` |
| narrower | widen pads and effects above 200 Hz, never the low end | `fl_set kind=mixer` pan, a stereo plugin |
| wider with a weaker centre | bring kick, snare, bass and lead back to the centre | `fl_mix action=fix` |
| quieter | the master limiter's input gain, last of all | the master playbook |
| lower crest factor than the reference | less limiting or compression | `fl_param` on the master chain |

Take the first entry of `moves`, make it, render and compare again: one move, one render, one comparison. Two moves at once and nobody knows which one helped.

## Sounds like the reference

Cut a single hit out of the reference in an editor, then `fl_library action=similar path=<hit.wav>` finds samples on disk with the same length, decay and brightness. `fl_library action=kit genre=<g>` builds a whole kit that fits the genre.

## Checks before you say it is done

A table with the reference and the project side by side: loudness, true peak, crest factor, width and the bands that differed, before and after. Say what was left different on purpose.
