# Produce a track fast

One request becomes a playable, varied, in-key arrangement in FL Studio; then it is mixed and measured. Check `fl_status include="summary,memory"` first to respect existing producer context and channels. State a crisp **Production Brief** (genre, key, BPM, section map) when choices are inferred.

## The shortest path

1. `fl_status include="summary,memory"`: inspect active tempo, pattern, channels, mixer tracks, plugins, and saved producer context in one call.
2. `fl_produce action=make genre=<g> mood=<m> length=short`: builds a section plan (intro, verse, build, drop, break, outro), writes drum patterns into Channel Rack channels matched by name with tempo, markers, EQ and pan, and exports a multi-track MIDI file. Tell the user the Production Brief in two lines (key, tempo, sections).
3. Expanding an existing loop (Melody-Preservation Rule): `fl_produce action=arrange template=<file.flp|.zip> length=short` promotes a saved user loop `.flp` or Zipped Loop Package (`.zip`) into full contrasting sections (dropping drums/bass in Intro/Break/Outro) while **preserving every user pattern and melody untouched**.
4. A whole song as a project, with sounds: `fl_produce action=flp genre=<g>`. See the next section. `action=inspect` reads `.flp`, `.zip`, `.fsc` scores, or `.fst` presets.
5. Mix and measure: see the mix guide.

## A song that plays at once

`fl_produce action=flp genre=<g> length=<sketch|short|full>` needs no template and no open project. It writes a new `.flp` in which every part of the plan has

- **a sound**: drums from the user's samples (a kit that belongs together), the melodic parts from FL Studio's own instruments, chosen by how each preset was heard to sound and by the words the genre has for the part ("warm Rhodes or soft piano"), an 808 in tune where the genre wants a sub, a riser as long as the build, an impact, a downlifter;
- **a mixer insert** at the level the plan asks for, with its EQ, pan, and sends to one shared reverb and echo;
- **ducking** under the kick, as automation of the channel, so the mixer faders stay free;
- the sections as patterns, clips and markers.

`instruments` in the answer names the sounds, `mix` the levels, `edition` says when a preset needs more than the smallest FL Studio. Another `seed` chooses others; `sounds="auto; lead=fst:<preset>; kick=<file>"` sets some yourself. With `template=<file.flp> sounds=auto` the project's own channels are used first and only the missing parts are added.

**Around a voice**: `fl_produce action=flp genre=<g> sounds="vocal=<file>"`. The recording is read as notes; the song takes its tempo (or half, or twice, whichever the genre plays) and its key, uses the chord progression of the genre that carries most of what is sung, and leaves the lead out. A take of up to 16 bars comes back in every hook, a longer one starts after the intro. `vocal` in the answer says where it lies, how much of it is on the chords and how far the singer is from concert pitch. Give `bpm=` when the user knows it; a dry voice alone reads best, so take one out of a mix first (`fl_audio action=separate`).

Then, without opening it: `fl_audio action=render project=<file>` to hear it, `action=master project=<file> ops=mix` for the balance, `action=master project=<the mixed .flp> genre=<g>` for the loudness (`ops="mix master"` does both).

From a drum loop: `fl_produce action=score plan=<loop.wav> bpm=<tempo>` writes a project that plays the same beat with samples cut out of that loop, every hit an editable note (transcribe guide). From notes of your own: the compose guide.

`seed` repeats a song deterministically; `energy` 0.4–1.0 scales density; `roles=kick,bass,lead` isolates stems; `action=genres` lists supported styles.

## Genres

{{genres}}

## Notes into the piano roll

`fl_notes` queues notes (`[midi, start_beat, length_beats, vel]`) or chord progressions in either beat offset (`Am7@0:4`) or `bar|beat` + note value notation (`Dm7@2|1:n/8, G7@2|3:1/4@95`), and applies optional musical transforms via `transform="humanize:10,swing:60,snap:A minor,legato:0.95,ratchet:3"`. The same field turns chords into parts: `arp=up:1/16`, `strum=0.03`, `rhythm=5/16`, `bass=walk`, `voicelead`, `groove=<loop.wav>` (the list is in the compose guide). Passing `transform` without `notes` transforms the notes of the last export (up to 1000) with their slides, colours and pan: run the script in that roll first.

Every queue write updates `inbox.json` AND embeds `_BAKED` into the installed `FL MCP.pyscript` (so sandboxed FL 25.2.5+ builds work reliably). Pass `apply=true` (when `fl_desk` is enabled) or run **Tools > Scripting > FL MCP** manually — it **applies immediately (no Accept dialog)**, merges `(pitch, time, color)` in place, and writes back `state.json`. Verify with `fl_notes read=true` (which also returns compact `summary` stats). MIDI 60 is C4 (labeled C5 in FL).

Drums can also be programmed with `fl_steps channel=<i> on=[0,4,8,12]` or compact velocity strings: `fl_steps channel=<i> grid="z...x...|z.o.x.z.*4" swing=58` (`*N` tiles across N bars; FL MCP warns if your grid is shorter than the target pattern length).

## Make it musical and not repetitive

- Stay in the key and scale declared in the Production Brief; use `fl_audio action=transcribe` on audio stems to extract BPM, key, and monophonic F0 melody notes (`[midi, beat, dur, vel]`) directly into `fl_notes`.
- A melody the user hums or sings: `fl_audio action=transcribe path=<recording> ops="hum grid=1/16"`, with `bpm` when they sang to a click. Send its `notes` to `fl_notes`; `fmt=mid` writes a MIDI file as well. Read `remarks` before you trust it: `bpm_confidence` under 0.5 means the tempo is a guess, and a full song needs `action=separate` first. About three notes in four land as a careful listener would write them, so play the result to the user before you build on it.
- Vary velocity and timing (`transform="humanize:10,swing:58"`), add fill/ratchet variation at 4/8-bar boundaries (`ratchet:3@1`), and preserve user melodies when arranging or harmonizing existing projects.
- One element owns sub energy (<100 Hz); check kits with `fl_library action=kit genre=<g>` or find matching samples with `fl_library action=similar path=<wav>`.

## Checks before you say it is done

`fl_list kind=channels` (names & mixer routing), `fl_transport action=play`, `fl_mix action=doctor`, `fl_audio action=render` + read measurements/advice. Report what changed, what was measured, and any manual steps remaining.
