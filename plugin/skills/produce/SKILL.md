---
name: produce
description: "Make a complete track in FL Studio quickly: a genre-aware plan, drums written into the Channel Rack, MIDI and .flp export, piano roll notes, arrangement and humanising rules."
when_to_use: "Use when the user asks for a beat, a song, drums, a bassline, chords, a melody or an arrangement in FL Studio, in any genre."
---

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

| Genre | Tempo (min-default-max) | Scale | Swing % | Loudness (LUFS) | Sections |
| --- | --- | --- | --- | --- | --- |
| house (House) | 120-124-128 | minor | 52 | -8 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| techno (Techno) | 125-130-140 | minor | 50 | -8 | Intro, Groove, Build, Peak, Break, Peak 2, Outro |
| trance (Trance) | 132-138-145 | minor | 50 | -8 | Intro, Build, Drop, Breakdown, Build 2, Drop 2, Outro |
| dnb (Drum and Bass) | 168-174-178 | minor | 50 | -7 | Intro, Drop, Break, Build, Drop 2, Outro |
| dubstep (Dubstep) | 138-140-142 | minor | 50 | -6 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| trap (Trap) | 130-140-160 | minor | 50 | -8 | Intro, Hook, Verse, Hook 2, Verse 2, Hook 3, Outro |
| hicaz_trap (Oriental trap (hicaz)) | 130-140-150 | hicaz | 50 | -8 | Intro, Hook, Verse, Hook 2, Verse 2, Hook 3, Outro |
| boom_bap (Boom bap) | 84-90-96 | minor | 58 | -10 | Intro, Verse, Hook, Verse 2, Hook 2, Outro |
| lofi (Lo-fi hip hop) | 68-76-84 | major | 60 | -13 | Intro, A, B, A 2, B 2, Outro |
| pop (Pop) | 100-112-125 | major | 52 | -9 | Intro, Verse, Pre-chorus, Chorus, Verse 2, Chorus 2, Bridge, Final chorus, Outro |
| synthwave (Synthwave) | 84-100-118 | minor | 50 | -10 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Outro |
| reggaeton (Reggaeton) | 88-94-100 | minor | 50 | -8 | Intro, Verse, Chorus, Verse 2, Chorus 2, Outro |
| tech_house (Tech house) | 124-127-130 | minor | 55 | -7 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| melodic_techno (Melodic techno) | 120-123-126 | minor | 50 | -8 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| big_room (Big room and electro house) | 126-128-130 | minor | 50 | -6 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| future_bass (Future bass) | 140-150-160 | major | 50 | -7 | Intro, Verse, Build, Drop, Break, Build 2, Drop 2, Outro |
| uk_garage (UK garage (2-step)) | 128-132-136 | minor | 62 | -8 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| jersey_club (Jersey club) | 130-138-145 | minor | 50 | -7 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| hardstyle (Hardstyle) | 150-150-160 | minor | 50 | -6 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| psytrance (Psytrance) | 138-142-148 | phrygian | 50 | -7 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| jungle (Jungle) | 160-166-172 | minor | 54 | -8 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| drill (Drill) | 138-142-146 | minor | 50 | -8 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| phonk (Calm phonk) | 120-130-160 | phrygian | 50 | -6 | Intro, Drop, Break, Drop 2, Outro |
| rnb (Contemporary R&B) | 60-72-95 | minor | 56 | -9 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| soul (Soul and funk) | 88-102-116 | dorian | 56 | -10 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| disco (Disco and nu-disco) | 108-116-126 | minor | 52 | -9 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| eurodance (Eurodance) | 130-138-145 | minor | 50 | -8 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| hyperpop (Hyperpop) | 140-155-175 | major | 50 | -6 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| afrobeats (Afrobeats) | 96-104-114 | major | 54 | -9 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| amapiano (Amapiano) | 108-112-116 | minor | 56 | -9 | Intro, Build, Drop, Break, Build 2, Drop 2, Outro |
| dancehall (Dancehall) | 88-98-110 | minor | 52 | -8 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| grime (Grime) | 138-140-142 | minor | 50 | -8 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| trip_hop (Trip hop) | 72-84-96 | minor | 57 | -11 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| rock (Rock) | 90-124-170 | minor | 50 | -8 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| turkish_pop (Turkish pop) | 95-112-132 | harmonic_minor | 50 | -8 | Intro, Verse, Chorus, Verse 2, Chorus 2, Bridge, Chorus 3, Outro |
| cinematic (Cinematic) | 70-96-140 | minor | 50 | -13 | Opening, Theme, Rise, Climax, Calm, Climax 2, Ending |
| ambient (Ambient) | 60-78-100 | major | 50 | -14 | Opening, Theme, Peak, Calm, Closing |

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
