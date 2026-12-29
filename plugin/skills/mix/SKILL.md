---
name: mix
description: "Mix and master the open FL Studio project with measurements: fader balance, plugin chains, loudness in LUFS, true peak, stereo and spectrum checks, and comparison with a reference track."
when_to_use: "Use when the user wants a mix or master, asks about levels, loudness, EQ, compression or reverb settings, says a track sounds muddy, quiet, harsh, thin or too loud, or wants you to hear what plays."
---

# Mix and master

Order matters: level and balance, then tone, then dynamics, then space, then the master. A balance problem is never fixed on the master limiter.

## The loop

1. `fl_mix action=doctor`: problems worst first (clipping, headroom, routing, pan, missing plugins). Fix the worst before anything else.
2. `fl_mix action=fix`: one-call cleanup. It spreads hats, percussion and keys by role, puts kick, bass and snare back in the centre, cuts mud on the mixer's own EQ (-4 dB low shelf at 110 Hz, 200 Hz on hats; -1.5 dB at 320 Hz, 260 Hz on a bass), flags channels that go straight to the Master and pulls down clipping inserts, then reads their peaks again (`peaks_db`, `clipping`). It writes only where nothing was set: `kept` lists the pans and EQ bands it left alone, so a second call changes nothing.
3. `fl_mix action=balance`: moves faders so each role peaks at its target while the project plays `seconds` (default 6) from `bar`. The roles come from the plan when the project was made from one, otherwise from the channel names (a channel named `808 Kick` is the kick); `roles`, `targets_db` and `from` in the answer say what it took each track for. `fl_mix action=meter` reads the same peaks without moving anything: dBFS, exact for a sustained sound and for the master, up to 5 dB low when only one or two short hits fall in the window, so do not chase a snare or a hat by a single dB. Targets in dBFS peak: kick -8, snare -10, clap -12, hat -20, open hat -22, bass -9, chords -16, pad -20, lead -14, arp -18, fx -16; the master peaks under -3 before its limiter. `targets="1=-8,2=-9"` overrides by mixer track. `action=meter` only reads (supports >64 inserts seamlessly in chunked batches). `action=listen` records FL Studio while the project plays `seconds` from `bar` and returns `lufs_i`, `crest_db`, `stereo` and `bands_db` without a render: use it between moves to hear what a change did. On Windows it hears FL Studio alone, not the browser or a call beside it (`device` then says so); where that is not possible, or with an ASIO driver that goes past Windows, it records the whole output device. It hears FL at the volume the system gives it, so render for release loudness and true peak. Its `file` works as `path` for `fl_audio action=compare` and `action=masking`.
4. `fl_mix action=bus targets="1,2,3->10@0.35" role="Drum Bus"`: creates and balances send routing to reverb, delay, or stem buses in one call.
5. `fl_mix action=sidechain targets="1->5"`: keys the Fruity Limiter on track 5 from track 1 (kick ducks bass or pad). Without `apply=true` the limiter's own settings stay; with it they start at -24 dB, 4:1, 1 ms attack, 150 ms release. Repeat the call after changing which tracks are routed into the ducked track: FL numbers the inputs by source track. `fl_mix action=meter targets="1->5"` measures the dip: it plays the bars twice, once with track 1 muted, and compares track 5 on FL's meter; `source_db` is how loud track 1 was in those bars.
6. `fl_mix action=chain`: shows each track's plugins against what its role wants and in what order; `apply=true` sets compressor, limiter, reverb and delay values by meaning on plugins already there, and names missing ones.
7. `fl_mix action=listen targets="1,2,5" seconds=3`: hears those tracks one at a time (needs the `listen` extra) and returns `collisions`: two tracks strong in the same band. Each row's `lufs` and `peak_db` are what leaves FL's master with that track alone, whatever the system's volume, and a short hit reads at its real peak there (the meter of step 3 can read one or two hits up to 5 dB low). With `apply=true` it cuts the `cut` track there by 2 to 4 dB on the mixer's own EQ, hears it again and returns `cuts` with `measured_db` (how far the band moved) and `left` (what still collides). It leaves alone an EQ band that already holds a move, and a low end that is a track's strongest band: duck that one instead (step 5). `fl_transport action=rollback` takes the cuts back.
8. Hear & inspect deeper:
   - `fl_audio action=render fmt=<wav|mp3|ogg|flac|mid|zip>` (`/M` MIDI export, `/Z` Zipped Loop Package supported alongside audio renders, including parallel hidden-desktop render on Windows while FL stays open).
   - `fl_audio action=masking path=<folder of stems>` (or a comma list of files): which stem hides which, in the ear's critical bands. `action=render split_mixer=true out_dir=<new folder>` writes the stems, each with its sends and without the effects on the master. A track that ducks under another one is at its full level there. `matrix[row][column]` is the % of the row stem's loudness that the column stem hides while both play. `collisions` come worst first, `moves` are the cuts for them (`stem`, `hz`, `db`, `q`, also `octaves` as a score's `inserts.<n>.eq` takes it) with `hidden_pct` before and after. Set them on an EQ of that track, render again, and `masking_index` should be near `after_moves`. The tool does not know what the song is about: if a move cuts the lead for a pad, cut the pad instead. Read `notes` first: a stem that is too loud needs its fader, not an EQ.
   - `fl_audio action=masking path=<vocal.wav> reference=<beat.wav>`: one vocal against its backing in six zones, with `freq_hz` / `gain_db` / `q` for the backing.
   - `fl_audio action=compare reference=<file>`: compares loudness, crest, width, and 7-band spectrum. `ops=ab` is for two renders of the same music, before and after a change: it lines them up to the sample, makes them equally loud and says what is left, so that "louder" is not taken for "better".
   - `ops=picture` with `analyze`, `compare` or `render` adds one image: the wave, the spectrum over time and the loudness. `ops=hear` (also `hear@1:15`) adds the loudest 10 s as an MP3 for models that take audio; `compare` sends both files at equal loudness. Only with the user's OK when the song is unreleased: the sound goes to the AI service the user talks to. A client that takes no audio shows only the numbers.
   - `fl_audio action=transcribe path=<audio.wav>`: extracts BPM, Krumhansl key/mode, and F0 melody notes (`fl_notes` tuples); `ops="hum"` for a hummed or sung voice.

## Mix a saved project, FL closed

`fl_audio action=master project=<file.flp> ops=mix genre=<g>` mixes a copy: it renders every mixer track alone in a hidden FL Studio, moves the faders until each track is as loud as its role should be (a peak in dBFS, moved up for a plucked, spiky sound and down for a held one; lead and chords 3 dB higher in a song where no track is a voice), tries the EQ cuts that masking asks for, and renders again until the levels are right. The project itself is not touched. It takes up to three renders, the first with every track alone, so minutes, not seconds.

- `rows` hold `target_db`, `before_db`, `after_db` and `fader_db` of each track. A track is known by its name or the names of its channels (kick, bass, lead, vocal); one whose name says nothing keeps its level (an insert's own name counts before those of its channels), and `notes` says how to give it one: `ops="mix 7=-14"`.
- `cuts` are made only when the mix wins by them: `masking_index` compares balanced against with cuts. `ops="mix nocuts"` leaves them out.
- `ops="mix master" target=-9` masters the mix afterwards (master guide). `out_dir` says where the new project and its WAV go.
- What a machine cannot know: which part the song is about. Play the result to the user, then fix single tracks by number in the next call.

## Reading the measurements

| Measurement | Healthy | If not |
| --- | --- | --- |
| Integrated loudness (LUFS) | near the genre target below; streaming services turn everything to about -14 | lower or raise the input gain of the master limiter by the difference, not the faders |
| True peak (dBTP) | at or under -1 | set the limiter ceiling to -1.0 so lossy encoders do not distort |
| Crest factor | 6-9 dB electronic, 9-14 acoustic | under 6: over-limited, ease the limiter; over 16: glue with bus compression |
| Clipped samples, DC | none, DC under 0.002 | find the track that clips (`fl_mix action=meter`); high-pass at 20 Hz on the master |
| Stereo correlation, mono loss | correlation above 0.2, mono loss under 3 dB | check phase of wide synths and stereo effects |
| Low-end side level | low end centred (side under about -14 dB below 120 Hz) | keep kick, bass and sub mono |
| Loudness range (LU) | 4-8 electronic, more for dynamic music | |

Loudness targets (LUFS integrated): ambient -14, lofi -13, cinematic -13, trip_hop -11, boom_bap -10, synthwave -10, soul -10, pop -9, rnb -9, disco -9, afrobeats -9, amapiano -9, house -8, techno -8, trance -8, trap -8, hicaz_trap -8, reggaeton -8, melodic_techno -8, uk_garage -8, jungle -8, drill -8, eurodance -8, dancehall -8, grime -8, rock -8, turkish_pop -8, dnb -7, tech_house -7, future_bass -7, jersey_club -7, psytrance -7, dubstep -6, big_room -6, hardstyle -6, phonk -6, hyperpop -6. Do not chase loudness before the balance is right.

## Where things live in frequency

sub 20-60 Hz (weight, only kick and bass), bass 60-250 (body), low mid 250-500 (mud: cut here when it sounds boxy), mid 500-2k (the instrument itself), high mid 2-6k (presence and harshness), high 6-12k (hats, air), air 12-20k. Cut before you boost; moves of 1.5-4 dB are plenty. Two instruments fighting: cut one where the other needs room, or pan them apart.

## Compression starting points

| Role | Threshold | Ratio | Attack | Release |
| --- | --- | --- | --- | --- |
| kick | -12 dB | 3:1 | 15 ms | 80 ms |
| snare, clap | -14 dB | 3-4:1 | 8-10 ms | 90-100 ms |
| bass | -18 dB | 4:1 | 20 ms | 150 ms |
| chords | -20 dB | 2:1 | 30 ms | 200 ms |
| lead | -18 dB | 3:1 | 10 ms | 120 ms |
| drum bus | -16 dB | 3:1 | 30 ms | 150 ms |

Set them in real units: `fl_param target=mixer index=<track> slot=<n> settings="Threshold=-18 dB, Ratio=4:1, Attack=20 ms"`. This works on third-party compressors too; the answer's `off` and `range` say when one cannot reach a value. Aim for 2-4 dB of gain reduction.

## Space and width

Reverb and delay belong on sends (one reverb, one delay, shared) rather than inserts: `fl_set kind=mixer index=<track> send=<fx track> level=0.3`. Pads and leads take more, kicks and bass none. Pan hats and percussion lightly (+-0.2 to 0.3), keep kick, snare, bass and lead near the centre. Reverb pre-delay 20-40 ms keeps a sound clear.

## Master

Chain: gentle EQ, bus glue (optional), limiter last with ceiling -1.0 dB. Raise loudness with the limiter's input gain until the integrated loudness reaches the target while the true peak stays under -1. `fl_audio action=master genre=<g>` (or `target=<LUFS>`) does exactly that loop: it sets the ceiling, exports the open project, moves the limiter's gain (found by meaning, in dB; a threshold-driven limiter is turned down instead) by the loudness error, and measures again, up to three adjustments. It needs `fl_desk` for the exports and a limiter on the master (`fl_ui action=load query="Fruity Limiter" index=0`), reports each pass and the gain it started from, and stops with a note when the limiter saturates. Never put the master fader above 0 dB (volume 0.8).
