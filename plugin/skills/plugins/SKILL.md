---
name: plugins
description: "Find and control any FL Studio plugin by name in real units, load presets, choose instruments and effects by role, and find sounds on disk."
when_to_use: "Use when the user wants a plugin parameter set, a preset loaded, a synth or effect chosen, a sample or drum kit picked, or asks what a plugin does."
---

# Plugins and sounds

Every plugin FL can host is reachable by name, stock or third party.

## Read

- `fl_list kind=plugins`: every plugin in the project: where it sits (`c` channel rack, `m` mixer), its index and slot, name, parameter and preset counts.
- `fl_param target=mixer index=<track> slot=<0-9>` or `target=channel index=<channel>`: parameters as `[i, name, val, text]`: `val` is FL's 0-1 position, `text` is what the plugin shows ("-18 dB", "2.5 kHz", "4:1"). Use `find=<text>` or semantic category filters `find="cat:Filter"` (`Filter`, `Env`, `Comp`, `Space`, `Drive`, `Mod`, `Osc`, `Level`, customizable in `~/.fl-mcp/fx_prefs.json`). `start`/`limit` page with `next` cursor. `view=info` gives counts and preset; `view=io` reads routing, sends, `out_ctrls`, `out_voices`, FPC/drum `notes` pads, `mix`, `muted`, `track_slots_enabled`, `automation_enabled`, `midi_in_port`.
- Parameter names are whatever the plugin exposes (multi-word search matches tokens such as `"cutoff freq"` -> `"Filter 1 Cutoff Frequency"`). If a third-party plugin shows only "Param 1..n", use presets or read the window with `fl_desk`.

## Set

- One parameter in the plugin's own unit: `param="Threshold" real="-18 dB"`, on any plugin that shows its values as text. Units: dB, Hz and kHz, ms and s, %, ratios like 4:1, semitones; also the plugin's own words (`real="Hall"`, `real="1/8"`, `real="on"`, `real="-inf dB"`). The answer returns the `text` reached and `ok`, `off` when it is not exactly the value asked for, and `range` when the plugin cannot go there.
- The first real value on a parameter reads its scale (`learned` in the answer): the knob runs through its range once and goes back, which can be heard while the song plays. It is kept for good, so the next one is a single write. `view=learn` with `param=` or `find=` reads scales ahead of time while FL is stopped, and `param=` also reads a known one again; `next` continues a long list.
- A plugin that shows plain numbers without a unit takes a number: `real="0.35"` (in `settings`: `Amount=~0.35`).
- Wrapper controls: `param="fl:mix" real="80%"` (dry/wet `0-1` or `%` on mixer slots), `param="fl:mute" value=1` (`1` bypass/mute or `0` active), `param="fl:slots" value=0` (track FX rack enable `1`/`0`), and `param="fl:focus"` (focuses the plugin editor on channel or mixer slot); each also works in `settings` name-value pairs.
- Several at once: `settings="Threshold=-18 dB, Ratio=4:1, Attack=20 ms, Gain=0.6"` (a bare number is the 0-1 position). At most 40 per call.
- 0-1 position: `param=<name or index> value=0.5`.
- Presets: `view=presets` lists names; `preset="Warm Pad"` loads one; `preset="+1"` or `"-1"` steps through them.
- Meaning instead of names: `fl_mix action=chain apply=true` finds the threshold, ratio, attack, release, makeup, ceiling, wet, decay, pre-delay, low cut, high cut, feedback, time, width and drive parameters of a plugin by meaning and unit and sets them for the track's role.

## A new sound from the one you have

Before each change the state of the open plugin is kept as `before`, so nothing is lost.

- `settings="mutate=0.1"` moves up to 40 of the sounding knobs by about a tenth of their range, a few by twice that; level, pitch, tuning and tempo knobs are left alone. `find="cat:filter"` or `find="osc"` limits it, `seed=3` in the same text repeats a result.
- `settings="keep=soft"` keeps the state under a name, `settings="back=soft"` or `"back=before"` returns to it, `settings="blend=0.5:soft"` goes half of the way there.
- Small steps, and let the user listen each time. Only what the plugin shows as a parameter is kept, not a wavetable or sample it loaded by itself.

## Stock effects (starting points)

| Job | Plugin | Start with |
| --- | --- | --- |
| EQ | Fruity Parametric EQ 2 | high-pass the role (table in the mix guide), cut 200-300 Hz if boxy, +2 dB at 8-12 kHz for air |
| Compression | Fruity Limiter (compressor section), Maximus (multiband), Fruity Compressor | threshold -18 dB, ratio 3-4:1, 2-4 dB of reduction |
| Limiter | Fruity Limiter | last on the master, ceiling -1.0 dB |
| Reverb | Fruity Reeverb 2, LuxeVerb | on a send, 25-35 % wet, pre-delay 20-40 ms, low cut 150 Hz |
| Delay | Fruity Delay 3 | on a send, feedback 30-40 %, time synced to the tempo |
| Saturation | Fruity Fast Dist, Fruity WaveShaper, Soundgoodizer | small amounts add harmonics to bass on small speakers |
| Width | Fruity Stereo Shaper | widen mids and highs; keep the lows mono |
| Modulation | Fruity Chorus, Fruity Phaser, Fruity Flanger | light, on pads and leads |
| Filter | Fruity Filter, Fruity Love Philter | sweeps for builds |
| Pitch | Pitcher, NewTone, Vocodex | vocals |
| Meter | Wave Candy, Spectroman | look, do not change the sound |

## Instruments by role

- **kick**: Fruit Kick (Kick synth: tune the pitch and decay); Drumsynth Live (Synthesised drums); Sampler (A sample on a channel: the standard way to play one-shots); Bassdrum (Dedicated kick synthesizer with sub and click layers); Drumaxx (Physical-modeling drum machine)
- **snare**: Drumsynth Live (Synthesised drums); Sampler (A sample on a channel: the standard way to play one-shots); Drumaxx (Physical-modeling drum machine)
- **hat**: Drumsynth Live (Synthesised drums); Sampler (A sample on a channel: the standard way to play one-shots); Drumaxx (Physical-modeling drum machine)
- **clap**: Sampler (A sample on a channel: the standard way to play one-shots)
- **perc**: Drumsynth Live (Synthesised drums); Sampler (A sample on a channel: the standard way to play one-shots); Ogun (Metallic and shimmer additive synthesizer); Slicex (Beat slicer and loop rearrangement sampler); Drumaxx (Physical-modeling drum machine)
- **bass**: 3X Osc (Three oscillators: the quickest way to a clean sub or simple saw); Sytrus (FM/subtractive hybrid with many presets); Harmor (Additive synth; strong presets for leads and pads); Toxic Biohazard (Aggressive modulation synth); Transistor Bass (Acid bass line machine); Wasp (Gritty monosynth); Flex (Preset-based synth with a large library); Boobass (Monophonic electric bass guitar generator); Harmless (Additive synth with subtractive-style controls); Sawer (Vintage Soviet-inspired analog lead and bass synth); Gms (Groove Machine Synth: multi-timbral synth with built-in effects); Minisynth (Lightweight single-page synthesizer)
- **chords**: Fl Keys (Piano and electric piano sampler); Sytrus (FM/subtractive hybrid with many presets); Flex (Preset-based synth with a large library); Directwave (Multisample player); Morphine (Four-voice resynthesis and additive pad/keys synth); Fl Slayer (Electric guitar simulator with amp and cabinet modeling)
- **pad**: 3X Osc (Three oscillators: the quickest way to a clean sub or simple saw); Sytrus (FM/subtractive hybrid with many presets); Harmor (Additive synth; strong presets for leads and pads); Flex (Preset-based synth with a large library); Kepler (Vintage-flavoured polysynth); Directwave (Multisample player); Harmless (Additive synth with subtractive-style controls); Poizone (Streamlined subtractive polysynth); Morphine (Four-voice resynthesis and additive pad/keys synth); Ogun (Metallic and shimmer additive synthesizer); Gms (Groove Machine Synth: multi-timbral synth with built-in effects); Minisynth (Lightweight single-page synthesizer)
- **lead**: 3X Osc (Three oscillators: the quickest way to a clean sub or simple saw); Sytrus (FM/subtractive hybrid with many presets); Harmor (Additive synth; strong presets for leads and pads); Sakura (Physical model of plucked strings); Toxic Biohazard (Aggressive modulation synth); Wasp (Gritty monosynth); Flex (Preset-based synth with a large library); Kepler (Vintage-flavoured polysynth); Plucked (Physical model: plucks and guitars); Directwave (Multisample player); Harmless (Additive synth with subtractive-style controls); Sawer (Vintage Soviet-inspired analog lead and bass synth); Poizone (Streamlined subtractive polysynth); Morphine (Four-voice resynthesis and additive pad/keys synth); Gms (Groove Machine Synth: multi-timbral synth with built-in effects); Minisynth (Lightweight single-page synthesizer); Fl Slayer (Electric guitar simulator with amp and cabinet modeling)
- **arp**: Plucked (Physical model: plucks and guitars); Poizone (Streamlined subtractive polysynth)
- **fx**: Sampler (A sample on a channel: the standard way to play one-shots); Ogun (Metallic and shimmer additive synthesizer)
- **drums**: Fpc (Pad-based drum sampler; pad names come from the kit); Slicex (Beat slicer and loop rearrangement sampler); Drumaxx (Physical-modeling drum machine)
- **pluck**: Sakura (Physical model of plucked strings)

Quick recipes: **kick** Fruit Kick, tune the pitch to the song's root note, short decay, a little click; **sub bass** 3x Osc with a sine/saw mix, low-pass about 800 Hz, mono; **pad** Harmor or Sytrus with attack 300 ms or more, a long release and a wide chorus; **pluck** Sakura or Plucked!, short decay; **lead** Sytrus, Harmor, Wasp or Toxic Biohazard with a filter envelope; **piano** FL Keys; **drums from samples** the Sampler or FPC, one pack per kit. For complex synths choose by preset (`view=presets`), then adjust two or three parameters.

## Adding a plugin or a sample

FL's API cannot create plugins, so load them the way a person does, driven from inside FL: `fl_ui action=load query="Fruity Limiter" index=<mixer track>` (no `index` for an instrument or sample, which becomes a new channel). It checks that something really appeared and tells you where; the automation guide has the step-by-step route and the `fl_desk` fallback. Afterwards `fl_list kind=plugins` confirms the track and slot.

## Which plugin for the job

`fl_library action=plugins query="<what it should do>"` ranks the plugins that are installed, best first: `query="warm vocal compression"`, `"plate reverb"`, `"sub bass synth"`, `"tape saturation"`. Turkish works too (`"sıcak vokal kompresörü"`, `"bant doygunluğu"`). `role=effect`, `role=generator` or a job (`role=reverb`) narrows it.

- `jobs` and `does` say what the plugin is for, `source` how that is known: `curated` (a checked table), `nfo` (the category the plugin gives itself), `folder` (where it is sorted in FL's browser), `knobs` (its parameter names), `name`, or `unknown`. Nothing is made up: a plugin nobody described is listed under `unknown`.
- `why` says which of your words matched and where, `no_plugin_for` which matched nothing. "no plugin answers every word" means the first row is the nearest one, not a perfect one.
- `calibrated: true` means `fl_param` already knows the scale of at least one of its parameters.
- `on_disk_not_scanned_by_fl` are plugin files FL has not listed yet, so it cannot load them: in FL, Options > Manage plugins > Find installed plugins.
- Load the choice by its name: `fl_ui action=load query="Fruity Reeverb 2" index=<mixer track>`.

## Sounds on disk

`fl_library action=scan` indexes FL's sample packs, SoundFonts, `.fst` presets and `FL_MCP_SAMPLES`, and reads the plugin list again.

- `find` by role: `role="kick,snare,hat"` (kick, snare, clap, hat, ohat, perc, cymbal, bass, fx, chords, pad, lead, vocal, loop, other). `query="guitar"` finds only files with that word in their name or folder.
- `find` by sound: words after a colon are heard, not read. `role=kick query=": short dark punchy"` or `query="808: deep long"` ranks by measured length, brightness, attack, noise, width and low end. New files are measured first: call again when the answer says some are left.
- `similar path=<wav>`: the nearest samples to a recording. `info path=<file>` measures one file, `kit genre=<g>` picks one coherent drum kit.
- `action=plugins role=soundfont` and `role=preset` list SoundFonts and `.fst` presets. `find role=preset query="bell: dark short"` plays the presets of that name in a hidden FL Studio and ranks them by sound; `similar role=preset path=<sound.wav>` looks for the preset nearest to a recording.
