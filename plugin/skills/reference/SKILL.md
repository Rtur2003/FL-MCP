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
   What it plays, one part at a time: `fl_audio action=separate path=<reference>`, then `transcribe` with `ops=drums`, `groove`, `chords` or `bass` on the stem (transcribe guide). Take the swing, the density and the length of the chords from it. The notes are somebody's work.
3. `fl_audio action=arc path=<reference>`: its loudness along the song. This is the energy curve to aim for.

## Measure the project against it

`fl_audio action=render`, then `fl_audio action=compare reference=<reference>`. It returns `loudness_diff_lu`, `width_diff_db`, `crest_diff_db` and `tonal`: the bands where the mix differs, each with a direction. `moves` lists what to do about them in the order to do it: the three largest tonal differences, then width, then dynamics, and loudness last.

Judge tone at equal loudness. A master is louder than a mix in progress, and louder always sounds brighter and fuller. Read the tonal list, not your impression of it.

Between renders, `fl_mix action=listen seconds=8 bar=<the chorus>` returns a `file`; `fl_audio action=compare path=<that file> reference=<reference>` gives the tonal and width differences of that passage in seconds. When the answer has `raised_db`, its loudness is what leaves FL's master; without it, ignore the loudness difference: what was heard follows the system volume.

## Section by section

The moves above average the whole song. A verse that is too loud and a chorus with mud in it need different work, so for a song with parts add `sections`:

- `sections='auto'` finds the sections of both files in the sound and names them by energy: chorus for the full, loud parts, verse for the parts under them, intro, outro and break for what is far quieter.
- `sections='0:Verse,30:Chorus,60:Verse | auto'` gives the times yourself, the mix before the bar and the reference after it. The path of a `.flp` in the place of the times reads its playlist markers: `sections='song.flp | auto'`.

Read `structure` first. The boundaries are where the sound changes, so two parts that sound alike stay one section, and a part that rings on for seconds over the next one ends where the ringing does. The names are a guess: when `structure` does not match what you hear, give the times. Equal names are compared with each other wherever they stand in the two songs, and `drop`, `hook` and `nakarat` count as a chorus. `unmatched` lists what only one of the two has.

Work through the answer in this order:

1. In `sections[].moves`, those with `where: every section`: one move on the master or a bus, done once.
2. Those with `where: this section`: tone, width and dynamics of that section alone, on the tracks that play only there, or automated.
3. Render and compare again. A cut in the chorus makes it quieter, so the level of the verse is only right after it.
4. `level`: volume automation of that section against the loudest one. The loudness move of the loudest section is the limiter, last of all.

`contrast` is the step from the verse into the chorus on both sides: `loudness_lu`, `width_db` and `top_db` (above 2 kHz). A chorus that opens 1 LU where the reference opens 3.5 does not need a louder chorus. It needs a quieter, narrower or darker verse, and `contrast.notes` says which.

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

See both: `ops=picture` with `compare` adds an image of the mix above the reference, on the same scale. `ops=hear` with `compare` sends both files at equal loudness as MP3 for models that take audio.

Take the first entry of `moves`, make it, render and compare again: one move, one render, one comparison. Two moves at once and nobody knows which one helped.

## Sounds like the reference

Cut a single hit out of the reference in an editor, then `fl_library action=similar path=<hit.wav>` finds samples on disk with the same length, decay and brightness. `fl_library action=kit genre=<g>` builds a whole kit that fits the genre.

## Checks before you say it is done

A table with the reference and the project side by side: loudness, true peak, crest factor, width and the bands that differed, before and after. Say what was left different on purpose.
