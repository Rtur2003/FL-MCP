---
name: vocal
description: "Make a vocal or lead audible by measuring where the backing covers it, cutting those bands, then setting the chain, the sends and the level."
when_to_use: "Use when the user has a vocal, a rap or a lead that gets lost, sounds buried, harsh, boxy or dry, or asks for a vocal chain, de-essing, reverb or delay on a voice."
---

# Seat a vocal or a lead

A vocal is not made louder until it is heard; the things in its way are moved. Measure where the backing covers it, cut there, then set the chain and the level.

## What is needed

Two audio files: the vocal alone and the backing without it. If the project is saved, `fl_audio action=render split_mixer=true` writes one file per mixer track; otherwise ask the user to export the two stems.

Only a finished song? `fl_audio action=separate path=<song>` writes `drums.wav`, `bass.wav`, `other.wav` and `vocals.wav` into one folder. When it answers `running`, call it again with the same arguments. When the model is missing it answers with the command that fetches it (304 MB): ask the user first. Collisions measured on separated stems come out in the right order but too small, because what the mix hid cannot be brought back; `fl_audio action=masking path=<folder>` reads all four at once.

## Find the collisions

`fl_audio action=masking path=<vocal.wav> reference=<backing.wav>` compares the two in six zones and returns where to cut the backing: `freq_hz`, `gain_db` and `q` for each move.

| Zone | Range | What to do on the backing |
| --- | --- | --- |
| Low warmth | 120-250 Hz | high-pass what is not bass; dip pads and guitars |
| Boxy mud | 250-500 Hz | cut 2 to 4.5 dB when the masking is strong |
| Body | 500-1200 Hz | make a pocket in chord instruments |
| Clarity | 1.2-2.8 kHz | notch synths and guitars 1.5 to 3.5 dB where consonants sit |
| Presence | 2.8-5.2 kHz | dip the backing rather than boosting the vocal |
| Air | 5.2-10 kHz | de-ess before adding any high shelf |

Apply a move on the backing bus or on the track that causes it, with an EQ that is already there: `fl_param target=mixer index=<track> slot=<n> find="freq"` to read the band names, then `settings="<band> Freq=2.2 kHz, <band> Gain=-2.5 dB"`. No EQ on the track: `fl_ui action=load query="Fruity Parametric EQ 2" index=<track>`.

## The chain on the vocal track

In this order: high-pass at 80-100 Hz, compressor (3:1, attack 10 ms, release 120 ms, 3-6 dB of reduction), de-esser, then sends. `fl_mix action=chain track=<n> role=lead` shows what the track has against that order; `apply=true` sets the plugins that are there and names the missing ones.

Reverb and delay go on sends, shared with the rest of the mix: `fl_mix action=bus targets="<vocal track>-><reverb track>@0.25"`. A plate of 1.4-2.2 s suits a vocal. On the return, high-pass at 180-250 Hz and low-pass at 7.5-10 kHz so the tail clouds neither the sub nor the air.

## Level

A vocal peaks between -8 and -6.5 dBFS, about as high as the kick. `balance` takes a lead for a synth and puts it at -14, so give the vocal's track its own target: `fl_mix action=balance targets="<vocal track>=-7"`. If it still disappears in a busy section, the answer is another cut on the backing, not more level.

## Checks before you say it is done

Render and run `fl_audio action=masking` again: the suggested cuts should be smaller. `fl_audio action=analyze` must not report new harshness between 2 and 6 kHz. Report each cut (track, frequency, gain), the chain, the send levels and the vocal's peak.
