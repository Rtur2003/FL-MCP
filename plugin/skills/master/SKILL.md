---
name: master
description: "Bring the open project to a loudness and true-peak target for streaming or a club, one change per render, with pass or fail gates on peak, crest factor, mono and low end."
when_to_use: "Use when the user asks for a master, a louder track, a streaming-ready or club-ready version, a LUFS or true-peak target, or a final check before release."
---

# Master to a delivery target

Mastering sets loudness, peak and tone for where the track will be played, and proves it with a measurement. It does not fix a mix: if the balance is wrong, go back to the mix guide.

## Before starting

1. `fl_mix action=doctor` has nothing serious left.
2. The master peaks between -6 and -3 dBFS before its limiter: `fl_mix action=meter seconds=8`.
3. A limiter is the last plugin on the master: `fl_list kind=plugins`. None there: `fl_ui action=load query="Fruity Limiter" index=0`.
4. `fl_transport action=checkpoint`.

## Targets

| Where it goes | Loudness (LUFS) | True peak (dBTP) | Crest factor (dB) |
| --- | --- | --- | --- |
| Streaming services | -14, give or take 1 | -1.0 | 8.5-12.5 |
| Trap, drill, hip-hop for clubs | -8.5 to -7.5 | -0.8 | 6.5-9.5 |
| House, techno | -8 to -6.5 | -0.8 | 6.5-9 |
| Drum and bass | -7.5 to -6 | -0.8 | 6-8.5 |
| Lo-fi, boom bap, R&B | -12 to -10 | -1.0 | 9-13 |
| Ambient, cinematic | -18 to -14 | -1.5 | 12-18 |

The genre defaults used by the tools: ambient -14, lofi -13, cinematic -13, trip_hop -11, boom_bap -10, synthwave -10, soul -10, pop -9, rnb -9, disco -9, afrobeats -9, amapiano -9, house -8, techno -8, trance -8, trap -8, hicaz_trap -8, reggaeton -8, melodic_techno -8, uk_garage -8, jungle -8, drill -8, eurodance -8, dancehall -8, grime -8, rock -8, turkish_pop -8, dnb -7, tech_house -7, future_bass -7, jersey_club -7, psytrance -7, dubstep -6, big_room -6, hardstyle -6, phonk -6, hyperpop -6.

## The loop

Measure, change one thing, measure again.

- **On a saved project, FL closed or open**: `fl_audio action=master project=<file.flp> genre=<g>` (or `target=<LUFS>`). It works on a copy in a hidden FL Studio: render, measure, set the Fruity Limiter on the master, render again, up to the target and the ceiling. `reference=<track>` puts an EQ of wide, gentle bands before the limiter that brings the tone near that track, at most 4 dB. The answer has the mastered `project` and its `audio`; your file stays as it is.
  When the target needs more than 5 dB off the peaks, the limiter's saturation (SAT) rounds them off too, and `notes` says so. That is the sound of loud genres; a user who wants it cleaner takes a lower `target`.
- **In the open project**: `fl_audio action=master genre=<g>` (or `target=<LUFS>`, `ceiling=-1`). It sets the ceiling, exports the open project, moves the limiter's input gain by the loudness error and measures again, up to three times. It needs `fl_desk` in polite or foreground mode.
- **By hand**: `fl_param target=mixer index=0 slot=<limiter slot> find="gain"` to find the control, raise or lower it by the difference in LU (`real="+3 dB"` style values work), `fl_param ... param="Ceiling" real="-1 dB"`, then `fl_transport action=save` and `fl_audio action=render genre=<g>`.

Did the last move help? `fl_audio action=compare path=<after> reference=<before> ops=ab` puts two renders on top of each other, makes them equally loud and says what is left of the difference: `changed` in words, `most_changed` with the places. With `out_dir=<folder>` it writes both at the same loudness for the user to listen to. The louder one always seems better, so do not judge a master any other way.

Tone before loudness: fix a band the `advice` complains about with a gentle EQ in front of the limiter, in moves of 1-2 dB.

## Gates

`fl_audio action=analyze genre=<g>` (or `target=<LUFS>`) judges them: `gates.ready` is true when none fails, `gates.failed` lists each failing gate with its value and what it needs, and `gates.not_checked` says what could not be judged (loudness without a target, the stereo gates on a mono file). The master is not done while one fails.

| Gate | Passes when | If it fails |
| --- | --- | --- |
| `true_peak` | `true_peak_db` at or under the ceiling | lower the limiter's ceiling; lossy encoders add peaks |
| `loudness` | `lufs_i` within 1 LU of the target | limiter input gain, by the difference |
| `crest` | `crest_db` 6 or more, and 16 or less unless the target is -15 LUFS or quieter | under 6: ease the limiter or lengthen compressor attacks to 20-35 ms; over 16: 1.5-2.5 dB of bus compression at 2:1 |
| `mono`, `mono_loss` | `stereo.corr` 0.2 or more, `stereo.mono_loss_db` no lower than -3 | find the wide synth or stereo effect that cancels |
| `low_end` | `stereo.low_side_db` at or under -14 | keep kick, bass and sub in the centre |
| `integrity` | `integrity.ok` is true: no dropout, and at most one held note a minute that stops dead | a dropout or a cut tail: render again, check the end marker; cut notes: give the sound a release |
| `clipping`, `dc` | no samples flat at full scale, DC offset 0.002 or less | lower what clips before the limiter; a high-pass at 20 Hz before it (DC that hard limiting makes only goes with less loudness) |

## Checks before you say it is done

The numbers before and after for every gate, the limiter values that were set, the file that was measured, and the advice that remains. If a gate still fails, say which and why, and leave the decision to the user.
