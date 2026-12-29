---
name: review
description: "Read and measure an FL Studio project and write a ranked report of what works, what is wrong and what to do next, without moving anything."
when_to_use: "Use when the user asks for feedback, an opinion, a critique, an audit or a second pair of ears on a project, or asks what is wrong with a track before deciding anything."
---

# Review a project without changing it

A review reads, measures and reports. It moves no fader and writes no note. The user decides what to act on.

## Read

1. `fl_status include="summary,memory"`: version, tempo, what is in the project and what earlier sessions noted.
2. `fl_list kind=channels`, `kind=mixer`, `kind=patterns`, `kind=playlist`, `kind=plugins`: names, routing and what sits where. Follow `next` for long projects.
3. `fl_produce action=audit template=<saved .flp>`: samples missing on disk, empty or unused patterns, channels that never play, everything routed to the master.
4. `fl_mix action=chain`: each track's plugins against what its role usually needs. Leave `apply` off.

5. `fl_produce action=diff template=<saved .flp>` without `plan`: the earlier versions of the project (FL's backups and autosaves, numbered saves, copies made before an edit), newest first, each with what changed since. `plan="2"` compares with one of them in detail. It answers "what did I do to it since yesterday".

## Measure

- `fl_mix action=doctor`: problems ranked worst first. `fl_mix action=meter seconds=8 bar=<loudest part>`: peaks per track. `fl_mix action=listen seconds=8 bar=<loudest part>`: loudness, stereo width and spectrum of what comes out. All three play the project for a few seconds; tell the user first.
- If a render is wanted: `fl_audio action=render` writes a new audio file and changes nothing in the project. Then `fl_audio action=analyze genre=<g>` (its `gates` say whether the file could be released as it is) and `fl_audio action=arc` for the loudness of each section.
- Against a record: the reference playbook.

Do not call `fl_mix action=balance`, `action=fix` or `action=bus`, `fl_set`, `fl_steps` with changes, `fl_notes`, or `fl_param` with a value. To be certain, the user can start the server with `FL_MCP_READONLY=1`, which refuses renders too.

## Write the report

Keep it short enough to act on.

1. **What it is**: tempo, key if known, length, sections, number of channels and tracks.
2. **What works**: two or three things, with the evidence.
3. **Problems, worst first**: each with the place (track number and name, plugin, bar), the number that shows it, and the fix in one line. Routing and clipping before tone, tone before taste.
4. **The next three moves**, in order, each naming the playbook that does it.
5. **What could not be judged** from here: the performance, the hook, anything that needs ears.

Numbers come from the tools. An opinion is marked as one.
