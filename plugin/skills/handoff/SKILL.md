---
name: handoff
description: "Keep a plan and notes with an FL Studio project, tick off what is done, and pick up the work in a new chat, another client or another model."
when_to_use: "Use when the user comes back to a song, says continue, resume or what is left to do, wants something remembered, or the work is too long for one chat."
---

# Go on where the last session stopped

A song takes more than one chat, and the next one may be another model in another client. Each project has a notebook with a plan and notes. It is kept under the project's name, so it is there again when the project is.

## Starting

1. `fl_status` shows `notebook` when there is one: how much of the plan is done, the next step, and how many notes there are for this project and `for_every_project`. `fl_transport action=note` without a text returns all of it.
2. Tell the user in two lines where the work stands and what comes next. Go on with the open steps unless they want something else.
3. Trust the project, not the plan, when they differ: read what is there with `fl_list` before you build on a step that says it is done. The user may have changed it since.
4. `from_version` means that the project was saved as a new version and that this is the notebook of the one before. The first thing you write copies it. If it is about another song that only has a similar name, say so and write nothing before the user has renamed one of them.

## Planning

Write the plan when the work has more than two or three steps, before the first edit, in the user's words where they gave some.

`fl_transport action=note text="[ ] drums, 8 bars\n[ ] bass that leaves room for the kick\n[ ] rough mix, kick at -8 dBFS\n[ ] master for streaming"`

- One line is one step. A step ends in something that can be heard or measured.
- `[x] drums` ticks a step off; the beginning of its text is enough when only one step begins so. Tick when it is done and checked, not when it is started.
- A tick also sets a checkpoint, so `fl_transport action=rollback` comes back to the last finished step. In draft mode it sets none: nothing has been changed yet.
- `[ ]` with the whole text of a finished step opens it again. `[-] drums` takes a step or a note out; the beginning is enough here as well when only one entry begins so.
- Several lines in one call are written together, or not at all.

## Notes

A line without a mark is a note and gets today's date. Write down what the project does not show:

- what the user decided and why: `Vocal stays dry, they want it close`
- what was tried and did not work: `Pad an octave up fought the lead, went back`
- what must not be touched: `Track 7 is the singer's own mix`
- where files are: `Stems from 3 March are in D:/song/stems`

Leave out what a read answers in one call: tempo, track names, fader positions.

`[all] mono below 120 Hz` is a note for every project. Use it for what the user says about their taste or their setup, and only when they mean it in general. `[-] [all] mono` takes it out.

## Handing over to another role

When the one who writes, the one who mixes and the one who masters are different sessions or agents, they talk through the notebook. Say who a note is for:

- `to the mix: the pad is meant to be quiet, the bass has its high-pass already`
- `to the master: peaks at -4 dBFS, the chorus must not get louder`
- `to the arrangement: bar 33 needs a gap before the drop, no EQ fixes that`

Read the notes to your role first. When one is done, take it out with `[-]` and the beginning of its text.

## Stopping

Before the work ends, or when a long chat is about to: tick what is done, add the steps that came up, and write one note that says what you would do next and what you are not sure of.

## Limits

- A project that was never saved has no name, so it has no notebook. Ask the user to save it first.
- With two FL Studio windows open nobody can tell which project answers. Ask the user to close one.
- Two projects with the same file name in different folders share one notebook.
- On a Mac the name comes from the title in the project info (F11), because FL does not give the file's name away there.
- `problem` says why the notebook cannot be read or written. Tell the user; do not start a second one under another name.
- The user can read, write and tick in the Session tab of the Studio window too, or edit the markdown file that `file` names.
