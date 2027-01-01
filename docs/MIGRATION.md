# Migration notes

What to do and what behaves differently when you move from one release to the next. [CHANGELOG.md](../CHANGELOG.md) has everything that was added; this file has what can surprise a setup that already works.

For every step:

1. Update the server the way you installed it (README, Setup).
2. If the table below shows another script, run `fl-mcp install` and restart FL Studio. An older script is refused with that hint; a newer one keeps working with an older server.
3. Run `fl-mcp doctor`.

| Release | Script | Protocol | Tools compared with the release before |
|---|---|---|---|
| 0.4.0 | v7 | 1.7.0 | |
| 0.5.0 | v8 | 1.8.0 | 4 new values, nothing removed |
| 0.6.0 | v9 | 1.9.0 | 7 new values, nothing removed |
| 0.6.1 | v10 | 1.10.0 | nothing added or removed |
| 0.7.0 | v11 | 1.11.0 | 4 new values, 2 new parameters, nothing removed |
| 0.7.1 | v11 | 1.11.0 | nothing added or removed |

The last column comes from the tool lists of the tagged releases, compared by the rules in [CONTRACT.md](CONTRACT.md). No tool, parameter or value was removed or narrowed since 0.2.0, so a call that was right for an older release is still accepted. The differences are in what some calls do and answer.

## 0.4.x to 0.5.x

**Do:** install the script (v7 to v8) and restart FL Studio.

**Behaves differently**

- **Colours.** 0.4 sent red and blue swapped. `fl_set(color="#E04A4A")` is red now. Remove any code that swaps the channels first, and set colours again that were written by 0.4.
- **Long payloads are files.** Anything over 96 bytes travels as `flmcp_in.json` or `flmcp_out.json` in the script's folder. Where a policy or a virus scanner does not allow that, `FL_MCP_BOX=0` keeps everything on MIDI, as in 0.4.
- **Undo.** `fl_transport(action="undo", value=3)` takes a number of steps back. Reading steps with `fl_steps` no longer adds an entry to FL's undo history.

**New values:** `fl_transport(action="redo")`, `fl_transport(action="history")`, `fl_transport(action="checkpoint")`, `fl_transport(action="rollback")`.

## 0.5.x to 0.6.x

**Do:** install the script (v8 to v9) and restart FL Studio.

**Behaves differently**

- **A parameter that does not exist is an error.** 0.5 ignored it without a word, so a mistyped name made a call do something else. The answer names the parameters the tool has.
- **Peaks are dBFS.** 0.5 read FL's meter scale as an amplitude: a kick at -8.2 dBFS came back as -2.4. Numbers from `fl_mix(action="meter")`, `fl_mix(action="doctor")` and `fl_mix(action="balance")` are lower than before for the same sound. Thresholds that were tuned to the old numbers need new ones.
- **More inserts count as used.** An insert that a channel plays into is measured and listed, also when it was never renamed or moved. `fl_list(kind="mixer")` has more rows in a new project.
- **`fl_mix(action="fix")` leaves alone what was set by hand** and lists it in `kept`. In 0.5 it overwrote pans and EQ bands. It also gives an unnamed insert the name of its only channel.
- **A level in dB or an EQ band on the master lands where it was asked.** In 0.5 it went to one end: `-6 dB` set the master's fader to 0.
- **`FL_MCP_READONLY=1` holds for the Studio window too.** Its buttons that change the project are refused.
- **A rollback takes mixer EQ moves back.** They stayed in 0.5.

**New values:** `fl_produce(action="diff")`, `fl_produce(action="audit")`, `fl_mix(action="listen")`, `fl_mix(action="sidechain")`, `fl_transport(action="draft")`, `fl_transport(action="apply")`, `fl_transport(action="discard")`. While draft mode is on, calls that edit the open project are queued and `fl_desk` is refused.

## 0.6.0 to 0.6.1

**Do:** install the script (v9 to v10) and restart FL Studio. Run `fl-mcp config <client> --write` once: 0.6.0 wrote a command into the client's settings that names a package which is not ours. Update every AI client that uses FL-MCP: an older version does not wait for its turn on the MIDI port.

**Behaves differently**

- **`fl_set(stereo=...)`** passed FL's own scale on, where mono is 1. Now 1 is wide and -1 is mono, as in a score. `fl_call` still speaks FL's scale.
- **A set with one bad value writes none of them.** 0.6.0 wrote the others.
- **`fl_steps(clear=True)`** empties the whole pattern, not its first 16 steps.
- **The Studio and `fl-mcp service` refuse requests from other web pages.** A service that is reached by another name than its IP address or the computer's name needs that name in `FL_MCP_ALLOWED_HOSTS`.
- **`fl-mcp config --source pypi`** is gone.

## 0.6.1 to 0.7.0

**Do:** install the script (v10 to v11) and restart FL Studio. On macOS allow Accessibility and Screen Recording for the program that runs the server; `fl-mcp doctor` names what is missing, and `cliclick` is no longer used. On Linux `fl-mcp install` finds the Wine prefix by itself, or in `FL_MCP_WINEPREFIX`.

**Projects to build again**

- **Stereo separation.** Projects written by 0.6 or earlier with a `stereo` value have it 100 times too large and the wrong way round. The value you pass keeps its meaning (-1 merged, 1 separated): build the project again from the same score.
- **`sends` in a score.** They did nothing before and work now. A send at 1 adds a full copy at 0 dB, so a mix that was balanced without them gets louder.
- **`hall` in a score.** Four of its fields went to other controls of the reverb. Scores tuned by ear against the old sound need another look. `hall` without a Reeverb 2 to work on is an error.
- **Songs built on the bundled `FL-MCP_*.flp` templates** were silent, and FL dropped the names of their channels and everything set on the mixer. Building on an old template repairs the copy and says so in `mended`.

**Behaves differently**

- **`fl_mix(action="listen")` answers at FL's own level.** Loudness and peaks no longer follow the system's volume, so they are not comparable with captures from 0.6. `raised_db` says by how much the capture was raised.
- **`fl_audio(action="masking")` without a reference** takes a folder of stems or a comma list and answers with a matrix. It was an error in 0.6. With a reference it answers as before, but finds the vocal where it sings: the voice detector never heard one in 0.6.
- **`fl_audio(action="render")` waits until FL has closed**, and has `peak_db` and `warnings`.
- **`nan` and `inf` are refused** in every number, also inside `targets`.
- **A real value such as `real="-18 dB"` in `fl_param` reads a table first.** 0.6 searched for the position on every call and did not reach some. Now the first real value on a parameter moves its knob through a sweep to read what the plugin shows, puts it back, and keeps the table in `~/.fl-mcp/knobs`. While the song plays that sweep can be heard; while FL records it is refused.
- **`fl_param(real="70%")` answers with the text the plugin reached.** 0.6 could answer with the value from before the write.
- **`fl_library(action="plugins", query="warm vocal compression")` searches by what a plugin does**, not only by its name. The rows start with the same three columns (`name`, `kind`, `format`) and have more after them.

**New:** `fl_transport(action="note", text=...)`, a notebook for each project; the values `fl_audio(action="separate")` and `fl_audio(action="transcribe", ops="hum")`, and the parameter `sections` of `fl_audio(action="compare")`. Stem separation needs a model of its own (304 MB): `fl-mcp vault download --target stems`.

`fl_produce(action="edit")` changes playlist clips and automation of the open project: FL saves the project, the file is changed and loaded again; a copy goes to `~/.fl-mcp/backups` first. `fl_param(view="learn")` reads the tables of a whole plugin.

## 0.7.0 to 0.7.1

**Do:** run `fl-mcp install`. The controller script is the same; the piano roll script now exports pan, release and filter values of a note as well.

**Behaves differently**

- **A score in seconds keeps its notes.** The harmony solver was always on. Add `"resolve_harmony": true` to a score that was tuned by ear with it.
- **A score in seconds with a `tempo_map`** is laid out along that map. A score whose times were corrected by hand for the old error has to go back to real seconds.
- **`fl_produce(action="arrange")` keeps audio and automation clips.** `replace_playlist=true` drops them, as before.
- **`fl_audio(action="render", split_mixer=true)` writes the stems.** It wrote one mix. FL renders the project once more for each mixer track that plays, so a song with six tracks takes about seven times as long as its mix.

## 0.7.1 to the next release

**Do:** run `fl-mcp install` and restart FL Studio for the new controller script (v11 to v12, protocol 1.12.0) and the new piano roll script; the piano roll script keeps muted and grouped notes. A client that keeps tool schemas has to read them again (schema version 1.1.0: nothing was removed).

**Behaves differently**

- **A long call can answer before it is done.** `fl_audio` with `action="render"` or `action="master"`, and a `fl_library` search that plays presets, answer with `running` and how far they are when the client would stop waiting. Make the same call again: it goes on where the work is. An answer without `running` is the result, as before.
- **`fl_audio(action="render", fmt="mid")` and `fmt="zip"`** are written from the project file. They asked FL's command line before, which answers with a WAV.
- **`fl_steps(swing=...)`** takes percent from 50 to 75, as everything else does: 50 is straight, 66 a triplet. 0 to 48 are still FL's own ticks.
- **`fl_mix(action="listen")` hears FL Studio alone** on Windows 10 (2004) and later. Set `FL_MCP_LISTEN_DEVICE` to an output device to record that one as before.
- **`fl_audio(action="arc")` without times** finds the sections in the audio, where it was refused.
- **`genre` of `fl_library` and `fl_audio` is free text**, and an unknown one is refused by the tool with the list. `fl_produce` keeps its list of values, now 37.
- **A time signature that FL cannot hold is refused.** It was changed to the nearest one.
- **An error says what went wrong.** Failures that nobody had foreseen came as "Error executing tool" alone.
- **The bass of trap, hicaz trap, drill, reggaeton and phonk** has its target at -8 dBFS in plans and in `fl_mix(action="balance")`, where it was -6.
- **The same `seed` gives another song and lead melody than in 0.7.1** (and earlier builds of this release), because lead phrasing now adds genre-aware phrase-end breaths with joined vocal/makam/spatial notes, verbatim third-phrase returns on matching hook/drop chords, question/answer contour variations, and counterpoint checks against parallel fifths/octaves and long parallel runs. Within one release the same `seed` stays deterministic, and a plan that was already saved keeps its notes.
- **`fl_notes` refuses notes for another roll while notes wait** that the script in FL has not taken yet. They were lost before. `clear="queue"` drops them.
- **A render into an `out_dir` that holds a file of its name is refused**, and the kept states of a plugin end at 24. Both replaced something without a word.
- **`fl_transport(action="stop")` and `action="pause"` are errors when FL does not answer.** They pressed the space bar, which can start a song.
- **A render waits for its turn.** Two calls that render start one FL after the other, not two at once.
- **Controller script v12 refuses oversized lists and malformed colours instead of truncating or guessing.** `peaks`, `markers` and playlist clip `paste`/`duplicate` destinations refuse more than 64 items instead of silently dropping the rest; colours accept `#RGB` shorthand (expanded before validation) or six hexadecimal digits with at most one leading `#` (no sign, underscore, `0x` or extra `#`); and non-ratio colon strings such as `"3:12"` return no numeric value instead of `3`.
- **Built-in mixer EQ reports clamping.** When a requested gain or frequency exceeds FL Studio's band range (±18 dB, 10–16000 Hz), the answer includes `"clamped": true`.

**New settings:** `FL_MCP_ALLOWED_DIRS`, `FL_MCP_MIC`, `FL_MCP_RENDER_PRIORITY`, `FL_MCP_RENDER_TIMEOUT`.

## The next release to 1.0.0

Not released, so this section says what is decided and no more.

- **The contract starts.** From 1.0.0 on the rules in [CONTRACT.md](CONTRACT.md) hold: a call that works keeps working until 2.0.0, and what is to go is marked as deprecated first.
- **The refusal of a script names the side to update.** The server already compares both versions: a script with a later protocol number says that the server is outdated, where 0.6 said that the script is.
- **For a client that stores tool schemas:** `src/fl_mcp/data/contract.json` has them for each release, with `version` under `schema`. The same major version means that stored calls are still right.
- **Nothing is planned to be removed at 1.0.0.** If that changes, the release before it marks it and this section names it.
