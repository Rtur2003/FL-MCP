"""Write the reference score shipped as fl://example/score (an original 16-bar piece).

It shows every field `fl_produce(action="score")` reads, at the level of detail a finished
arrangement needs: voice-led chords, a mono bass under C3, swung hats with ghost notes,
per-note velocity and timing, sections, mixer levels, a tempo ritardando and automation.
"""

import json
import random
from pathlib import Path

OUT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "fl_mcp"
    / "data"
    / "examples"
    / "lofi_detailed.json"
)
BARS, BEATS = 16, 4
CHORDS = [  # ii9 - V13 - Imaj9 - VI7b9, upper structures that move by step
    ("Dm9", 38, (53, 57, 60, 64)),
    ("G13", 31, (53, 57, 59, 64)),
    ("Cmaj9", 36, (52, 55, 59, 62)),
    ("A7b9", 33, (52, 55, 58, 61)),
]
SECTIONS = [[0, "Intro"], [16, "Verse"], [32, "Lift"], [48, "Outro"]]
SWING = 0.04  # every second 1/16 lands this many beats late (58 % swing)
LEAD = [  # (beat in a 4-bar phrase, length, pitch, velocity): D minor pentatonic, answers itself
    (0.5, 1.0, 74, 86),
    (1.75, 0.5, 72, 70),
    (2.5, 1.25, 69, 78),
    (4.5, 0.75, 72, 82),
    (5.5, 0.5, 74, 74),
    (6.25, 1.5, 77, 92),
    (8.5, 1.0, 76, 84),
    (9.75, 0.5, 74, 68),
    (10.5, 1.5, 72, 76),
    (12.5, 0.5, 69, 72),
    (13.25, 0.5, 72, 80),
    (14.0, 1.75, 74, 88),
]


def build() -> dict:
    rng = random.Random(82)

    def vel(base: int, spread: int = 6) -> int:
        return max(1, min(127, base + rng.randint(-spread, spread)))

    def late(beat: float, amount: float = 0.008) -> float:
        return round(max(0.0, beat + rng.uniform(-amount, amount)), 4)

    keys, bass, kick, snare, hat, lead = [], [], [], [], [], []
    for bar in range(BARS):
        t0 = bar * BEATS
        section = bar // 4
        _, root, voicing = CHORDS[bar % 4]
        soft = section in (0, 3)
        for i, pitch in enumerate(voicing):  # rolled upward, top voice loudest
            keys.append(
                [late(t0 + 0.012 * i, 0.004), 2.4, pitch, vel((50 if soft else 62) + 4 * i, 4)]
            )
        if not soft:  # a shorter push into beat 3
            for i, pitch in enumerate(voicing[1:]):
                keys.append([late(t0 + 2.5 + 0.01 * i, 0.004), 1.2, pitch, vel(48 + 3 * i, 4)])
        if section:
            nxt = CHORDS[(bar + 1) % 4][1]
            bass.append([late(t0, 0.004), 1.5, root, vel(96, 4)])
            bass.append([late(t0 + 1.75), 0.5, root, vel(72)])
            bass.append([late(t0 + 2.5), 0.9, root + 7, vel(84)])
            bass.append([late(t0 + 3.5), 0.45, nxt + (1 if nxt < root else -1), vel(78)])
        if section in (1, 2) or bar in (12, 13):
            kick.append([t0, 0.5, 60, vel(112, 3)])
            kick.append([late(t0 + 2.5, 0.004), 0.5, 60, vel(98, 4)])
            if bar % 4 == 3:
                kick.append([late(t0 + 3.75, 0.004), 0.25, 60, vel(84, 4)])
            for beat in (1, 3):  # the backbeat sits a little behind
                snare.append([round(t0 + beat + 0.03, 4), 0.5, 60, vel(100, 5)])
            if bar % 2:
                snare.append([late(t0 + 3.75 + SWING), 0.25, 60, vel(36, 5)])
        if section:
            steps = 16 if section == 2 else 8
            for k in range(steps):
                if steps == 16 and k % 4 == 1 and bar % 2 == 0:
                    continue  # leave a hole so the 1/16 line breathes
                beat = k * 4 / steps
                swung = beat + (SWING if round(beat * 4) % 2 else 0.0)
                accent = (84, 46, 68, 52)[round(beat * 4) % 4]
                hat.append(
                    [late(t0 + swung, 0.006), 0.15, 60, vel(accent - (14 if section == 3 else 0))]
                )
        elif bar >= 2:
            for beat in (1, 3):
                hat.append([late(t0 + beat, 0.006), 0.15, 60, vel(44)])
    for phrase in (32, 48):
        for beat, length, pitch, base in LEAD:
            if phrase == 48 and beat >= 8:
                break  # the outro states the first half only
            lead.append(
                [
                    late(phrase + beat + 0.02, 0.01),
                    length,
                    pitch,
                    vel(base - (10 if phrase == 48 else 0), 4),
                ]
            )

    def channel(cid, name, insert, events, **source):
        return {"id": cid, "name": name, "insert": insert, **source, "events": sorted(events)}

    return {
        "title": "Graphite Hours",
        "about": "Reference score. Replace every sf2 / wav with a file from fl_library.",
        "tempo": 82.0,
        "time_unit": "beats",
        "tempo_map": [[0, 82.0], [56, 82.0], [60, 78.0], [62, 74.0]],
        "time_signatures": [[0, 4, 4]],
        "sections": SECTIONS,
        "channels": [
            channel("keys", "Rhodes", 1, keys, kind="sf2", sf2="FluidR3_GM.sf2"),
            channel("bass", "Sub Bass", 2, bass, kind="sf2", sf2="FluidR3_GM.sf2"),
            channel("kick", "Kick", 3, kick, kind="wav", wav="kick.wav"),
            channel("snare", "Snare", 4, snare, kind="wav", wav="snare.wav"),
            channel("hat", "Closed Hat", 5, hat, kind="wav", wav="hat.wav", pan=0.15),
            channel("lead", "Lead", 6, lead, kind="sf2", sf2="FluidR3_GM.sf2", pan=-0.1),
        ],
        "inserts": {
            "1": {"name": "Rhodes", "gain_db": -11.0, "stereo": 0.3},
            "2": {"name": "Sub Bass", "gain_db": -8.0, "pan": 0.0, "stereo": -1.0},
            "3": {"name": "Kick", "gain_db": -7.0},
            "4": {"name": "Snare", "gain_db": -7.5},
            "5": {"name": "Closed Hat", "gain_db": -16.0, "pan": 0.15},
            "6": {"name": "Lead", "gain_db": -9.0, "pan": -0.1},
        },
        "automation": [
            {"target": "master:vol", "points": [[0, -9.0], [4, 0.0], [56, 0.0], [64, -30.0]]},
            {
                "target": "insert:1:vol",
                "points": [[31, -11.0], [32, -13.0], [47, -13.0], [48, -11.0]],
            },
            {"target": "insert:6:pan", "points": [[32, -0.1], [40, 0.2], [48, -0.1]]},
            {"target": "channel:hat:pan", "points": [[16, -0.1], [32, 0.25], [48, -0.05]]},
            {
                "target": "channel:snare:vol",
                "points": [[44, 0.78], [47.5, 1.0], [48, 0.78]],
                "curve": "hold",
            },
        ],
    }


def dumps(score: dict) -> str:
    """One line per channel's events keeps the file readable and the diffs small."""
    rows = []
    for key, value in score.items():
        if key == "channels":
            parts = []
            for ch in value:
                head = ", ".join(
                    f"{json.dumps(k)}: {json.dumps(v)}" for k, v in ch.items() if k != "events"
                )
                parts.append(f'    {{{head},\n     "events": {json.dumps(ch["events"])}}}')
            rows.append('  "channels": [\n' + ",\n".join(parts) + "\n  ]")
        elif key in ("inserts", "automation"):
            body = (
                json.dumps(value, indent=2).replace("\n", "\n  ")
                if key == "inserts"
                else ("[\n" + ",\n".join(f"    {json.dumps(a)}" for a in value) + "\n  ]")
            )
            rows.append(f"  {json.dumps(key)}: {body}")
        else:
            rows.append(f"  {json.dumps(key)}: {json.dumps(value)}")
    return "{\n" + ",\n".join(rows) + "\n}\n"


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(dumps(build()), encoding="utf-8", newline="\n")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
