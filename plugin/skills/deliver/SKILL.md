---
name: deliver
description: "Render the master, a preview, stems, MIDI or a zipped project from FL Studio and measure every file before handing it over."
when_to_use: "Use when the user wants to export, bounce, render stems, send files to a collaborator, a label or a store, or package a finished track."
---

# Export and deliver

A finished track is a set of files that were each measured after they were written. Export, check every file, then hand over the paths.

## Save, then render

`fl_audio action=render` renders the project as it was last saved, so save first: `fl_transport action=save` writes the user's file, and needs their say-so. Edits that are not saved are not in the render.

| Wanted | Call |
| --- | --- |
| The master as WAV | `fl_audio action=render fmt=wav` |
| A preview to send | `fl_audio action=render fmt=mp3` |
| Lossless for a store | `fl_audio action=render fmt=flac` |
| Stems, one file per mixer track that plays, without the effects on the master | `fl_audio action=render split_mixer=true out_dir=<folder>` |
| The notes for a collaborator | `fl_audio action=render fmt=mid` |
| The project with its samples | `fl_audio action=render fmt=zip` |
| A project that is not open | add `project=<file.flp>` |

On Windows the render runs on a hidden desktop while FL stays open. `fl_audio action=status` says what the machine can do.

## Check each file

- `fl_audio action=analyze path=<file> genre=<g>`: loudness against the target, `true_peak_db`, `integrity.ok` (no dropouts, no cut tail) and `start_offset_s` (silence before the first sound).
- Stems: `fl_audio action=stems path=<folder>` lists each stem's loudness and its low, mid and high share. A stem that is silent or far louder than the rest is a routing mistake: check `fl_list kind=channels` for the mixer track of each channel.
- MP3 and other lossy files need a true peak of -1.0 dBTP or lower; a WAV that passes at -0.3 can clip after encoding.
- A project file before it travels: `fl_produce action=audit template=<file.flp>` finds samples that are missing on disk and patterns that are never played.

## A release package from a score

For a track built with `fl_produce action=score`, the command line makes the rest: `fl-mcp deliver` writes per-channel MIDI files, chapter marks for a video and an MP3 with tags and cover art. The user runs it in a terminal; `fl-mcp deliver --help` lists the options.

## Checks before you say it is done

`gates.ready` is true for the master file (`fl_audio action=analyze genre=<g>`). A list of files with their paths, format, length, loudness and true peak, the stems with their balance, and anything the user must still do by hand (naming, metadata, upload).
