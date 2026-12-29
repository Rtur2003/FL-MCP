---
name: safe
description: "Work on someone's open project without risk: read before writing, checkpoint, roll back, stage edits in draft mode for approval, and respect what the user changed by hand."
when_to_use: "Use when the project matters to the user, they ask to see changes before they happen, want an edit undone, or something changed in a way they did not expect."
---

# Edit a real project safely

Someone's unfinished song is open. Every change must be one they can see, check and take back.

## The routine

1. **Read first.** `fl_status include="summary"`, then `fl_list` for what you are about to touch. Never write to an index you have not read in this session.
2. **Mark the point.** `fl_transport action=checkpoint`.
3. **Change one thing.** One fader group, one pattern, one plugin.
4. **Read it back.** The answer of a write holds the values after it; for anything larger, list it again.
5. **Measure when sound is involved.** `fl_mix action=meter` for peaks, `fl_mix action=listen` for loudness and spectrum while it plays, or a render with `fl_audio`.
6. **Keep it or take it back.** `fl_transport action=rollback` returns to the checkpoint.

## Taking things back

- `fl_transport action=history`: the edits made through these tools, newest last, each with a number.
- `fl_transport action=rollback`: back to the last checkpoint. `rollback value=<n>`: back to just before entry `n`.
- `fl_transport action=redo` after a rollback brings the edits back.
- Rollback restores what FL's own undo does not: names, colours, mutes, record arm, a channel's mixer track, step grids and the mixer's own EQ bands.
- `fl_produce action=edit` (playlist clips, automation points) saves the project and loads it again, so it is not in the journal and FL's undo starts anew. Its answer names a backup in `~/.fl-mcp/backups` and the call that puts it back: `action=edit plan=restore`.
- Earlier versions of a saved file: `fl_produce action=diff template=<song.flp>` lists FL's own backups and autosaves, the copies made before edits and the numbered saves, each with what changed after it; `plan="restore 2"` writes that version as a new file beside it and leaves the present one alone.
- Put a value back with a rollback, not by writing what you read: readings come back rounded to four places, so a fader or an EQ band written back from a reading lands a hair off (a band read at 1500.31 Hz came back at 1500.66 Hz). The journal holds the exact value.

Limits to tell the user about: notes written through the piano roll script are undone by FL's undo, not by the journal; a track that never had a colour comes back in FL's default colour, drawn a shade darker; a solo is not in the journal, and FL unmutes every mixer track when a solo is taken off, so mute the other tracks instead of soloing one when some are muted already; files written to disk (renders, new projects) stay; FL keeps 100 undo steps, and a rollback is refused rather than guessed when edits made by hand have pushed an entry out.

## Plugin knobs

The first real value on a plugin parameter moves that knob through its range to read its scale, then puts it back; what moved along is put back too and named in `moved`. It is refused while FL records, and is normally silent while FL is stopped. On a finished project read the scales first with `fl_param view=learn param=<name>`, or write 0-1 values. If the answer says a knob did not go back, set the value it names before anything else.

## Draft mode: nothing changes until it is approved

`fl_transport action=draft value=1` turns it on. From then on every tool call that would change the open project is queued instead, and its answer says `staged`. Reads still work.

- `fl_transport action=draft` with no value lists what is waiting, in order.
- `fl_transport action=apply` runs the queue under one checkpoint and returns each result. Edits staged for another project than the open one stay staged; `value=1` runs them anyway.
- `fl_transport action=discard` drops it.
- `fl_transport action=draft value=0` turns draft mode off.

The Studio window shows the same queue with Apply and Discard. Use draft mode when the user asks to see changes first, or on a project you were told is finished. Starting the server with `FL_MCP_DRAFT=1` begins in draft mode.

## The user is working too

`fl_status` returns `changed` when something was edited by hand in FL since your last look: mixer tracks and channels by index, and areas such as `tempo`, `patterns` or `playlist`. Read those again before writing to them, and never put back a value the user just changed.

## Things that need the user's say-so

- `fl_transport action=save` and `action=savenew`, and `fl_produce action=edit` with a plan: they write the user's file. FL keeps 100 files in its Backup folder, for all projects together, and every save over a file adds one there and deletes the oldest. Save when a stage is done, not after every edit.
- Any dialog that discards, overwrites or deletes. Show the screenshot and ask.
- `fl_ui action=key` and `fl_call`: they can delete or change things the journal does not see. Say what the call does before making it.
- Changing the tempo of a project that holds audio clips.

## Keep it to some folders

`FL_MCP_ALLOWED_DIRS=D:/Music;E:/Samples` in the server's environment lets the tools read and write only there, in FL-MCP's own folder and in FL Studio's. A path outside is refused with that reason, a link counts as what it points to. Do not look for a way around it: ask the user.

## When something goes wrong

Stop, `fl_transport action=rollback`, read the state again, and tell the user what happened. "No answer from FL Studio": the setup guide. A write that timed out may still have run: read before repeating it.
