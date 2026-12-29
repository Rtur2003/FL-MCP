---
name: arrange
description: "Lay a loop out as intro, verse, build, drop, break and outro with an energy curve, write it as a new project, and check each section's loudness."
when_to_use: "Use when the user has a loop or an idea and wants a full song, a structure, sections, a drop, a breakdown or an ending, or says the track is repetitive or goes nowhere."
---

# Turn a loop into a song

A loop is one level of energy. A song is a curve: it withholds, builds, delivers and lets go. Plan the curve first, then decide which layers play in each section.

## The curve

| Section | Bars | Energy | What plays |
| --- | --- | --- | --- |
| Intro | 4-8 | 25-40 % | the motif or a filtered pad; no sub, so the drop has contrast |
| Verse | 8-16 | 55-70 % | kick, snare, bass; few upper-mid layers so a vocal has room |
| Build | 4-8 | 70-85 % | low end thinned in the last two bars, snare roll, riser |
| Drop or chorus | 8-16 | 95-100 % | full sub, wide chords, open hats, the hook |
| Break | 4-8 | 35-50 % | drums out, chords re-voiced, space |
| Outro | 4-8 | 20-30 % | a layer leaves every two bars; a clean tail |

## Which tool builds it

A whole arrangement is written into a new project file; the user's file is never touched.

- **A loop saved as a project**: `fl_produce action=arrange template=<loop.flp> length=short` (or `full`) keeps every pattern and melody as it is and lays them out as sections, leaving drums and bass out of the intro, break and outro, and drums out of the verses and the pre-chorus. A zipped loop package works too. Audio and automation clips stay where they are (`kept_clips`) unless `replace_playlist=true`. At most 12 patterns play at once; `not_placed` names those left out.
- **From a genre**: `fl_produce action=flp genre=<g> mood=<m> length=<sketch|short|full>` plans the sections and writes a project with the patterns, the playlist, a sound for every part and a first mix (produce guide).
- **A plan first**: `fl_produce action=plan genre=<g>` then `action=show plan=<id>` lists sections and patterns; `action=show plan=<id> pattern=<name>` shows the notes. Change what you want, then `action=flp plan=<id>`, with `template=<project>` to build on the user's own.
- **A few clips in the open song**: `fl_produce action=edit` moves, cuts, mutes, copies and places clips and edits automation points, with a backup first (the automation guide has the list).
- **Every note under control**: the compose guide and `fl_produce action=score`.

Open the result with `fl_desk macro=open path=<new.flp>` when desktop control is on, or tell the user the path. Before opening, `fl_produce action=inspect template=<new.flp>` shows what the file holds and `action=diff template=<loop.flp> plan=<new.flp>` shows what changed against the loop.

## Transitions

The sample guide covers them: a reversed tail into a section, a tape stop out of one, a stutter on the last beat, a sweep through a build (`fl_audio action=chop`). One transition per boundary is enough.

## Check the curve with numbers

Render, then measure each section:

`fl_audio action=render` and `fl_audio action=arc`. Without `reference` the sections are found in the audio and named by their energy; `reference=<project.flp>` takes the markers of the project, and `reference="0:Intro,15:Verse,45:Build,60:Drop,90:Outro"` your own times in seconds (a bar of 4/4 lasts `240 / BPM` seconds, so eight bars at 128 BPM are 15 s).

- Each row has loudness, width (`width_db`) and how busy it is (`hits_per_s`); `steps` says what changes from one section to the next.
- `notes` names what the ear would miss: a chorus that does not lift, with what to try, or a section that sounds the same as an earlier one.

- The drop should be the loudest section, about 3-6 LU above the intro.
- `dynamic_span_lu` under 2 means every section sits at one level: take layers out of the quiet sections rather than turning the loud ones up.
- A verse as loud as the drop leaves the drop nowhere to go.

## Checks before you say it is done

The section list with bar numbers, the path of the new project, the per-section loudness, and what is left for the user (opening the file, automation by ear, the ending).
