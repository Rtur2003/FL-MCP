"""What the transforms of `music.moves` do to notes and chords."""

from itertools import pairwise

import pytest

from fl_mcp.music import moves, theory

CHORDS = "Am@0:4, F@4:4"


def moved(spec, transform, **how):
    rows = theory.chords_to_notes(spec) if isinstance(spec, str) else spec
    return theory.transform_notes(rows, transform, **how)


def at(rows, start):
    return sorted(r[0] for r in rows if abs(r[1] - start) < 1e-6)


def test_a_chord_is_played_as_an_arpeggio():
    up = moved(CHORDS, "arp=up")
    assert len(up) == 32 and [r[0] for r in up[:4]] == [69, 72, 76, 69]
    assert up[1][1:3] == [0.25, 0.225] and up[16][:2] == [65, 4.0]
    eighths = moved("Am@0:2", "arp=updown:1/8:2")
    assert [r[0] for r in eighths] == [69, 72, 76, 81]
    assert [r[0] for r in moved("Am@0:1", "arp=down")] == [76, 72, 69, 76]
    assert moved(CHORDS, "arp=random", seed=1) == moved(CHORDS, "arp=random", seed=1)


def test_a_strum_ends_with_the_chord():
    rows = moved("Am@0:4", "strum=0.05")
    assert [(r[0], r[1], r[1] + r[2]) for r in rows] == [(69, 0, 4), (72, 0.05, 4), (76, 0.1, 4)]
    assert [r[0] for r in moved("Am@0:4", "strum=-0.05")] == [76, 72, 69]


def test_a_rhythm_plays_what_sounds():
    rows = moved(CHORDS, "rhythm=x..x..x-........")
    assert sorted({r[1] for r in rows}) == [0, 0.75, 1.5, 4, 4.75, 5.5]
    assert at(rows, 4.75) == [65, 69, 72]
    assert next(r[2] for r in rows if r[1] == 1.5) == pytest.approx(1.9 * 0.25)
    assert len({r[1] for r in moved("Am@0:4", "rhythm=5/16")}) == 5


def test_a_bass_line_follows_the_roots():
    assert [r[:3] for r in moved(CHORDS, "bass=root")] == [[33, 0, 3.8], [29, 4, 3.8]]
    assert [r[0] for r in moved("Am@0:2", "bass=octave:1/8")] == [33, 45, 33, 45]
    walk = [r[0] for r in moved(CHORDS, "bass=walk")]
    assert walk[0] == 33 and walk[4] == 29 and abs(walk[3] - walk[4]) == 1
    assert moved("Am/G@0:4", "bass=root")[0][0] == 31


def test_voices_are_led_and_chords_turned():
    led = moved("C@0:4, F@4:4, G@8:4, C@12:4", "voicelead")
    chords = [at(led, b) for b in (0, 4, 8, 12)]
    steps = [sum(abs(x - y) for x, y in zip(a, b, strict=True)) for a, b in pairwise(chords)]
    assert max(steps) <= 7 and [p % 12 for p in chords[1]] != [5, 9, 0]
    assert at(moved("C@0:4", "invert=1"), 0) == [64, 67, 72]
    assert at(moved("C@0:4", "invert=-1"), 0) == [55, 60, 64]
    assert at(moved("Cmaj7@0:4", "open"), 0) == [55, 60, 64, 71]


def test_a_motif_is_turned_over_and_echoed():
    motif = [[60, 0, 1, 100], [64, 1, 1, 100], [67, 2, 2, 100]]
    assert [r[0] for r in moved(motif, "mirror")] == [60, 56, 53]
    assert sorted(r[:3] for r in moved(motif, "reverse")) == [[60, 3, 1], [64, 2, 1], [67, 0, 2]]
    assert [r[1:3] for r in moved(motif, "time=0.5")] == [[0, 0.5], [0.5, 0.5], [1, 1]]
    rows = moved([[60, 0, 0.5, 100]], "echo=1/8:2:0.5")
    assert [r[1:] for r in rows] == [[0, 0.5, 100], [0.5, 0.5, 50], [1, 0.5, 25]]


@pytest.mark.parametrize(
    "transform, says",
    [
        ("arp=sideways", "up, down, updown or random"),
        ("rhythm=", "a grid is 1 to 512"),
        ("bass=slap", "root, octave, fifth or walk"),
        ("strum=fast", "strum must be a number"),
        ("time=99", "between 0.125 and 8"),
        ("mirror=127", "out of 0 to 127"),
        ("rhythm=...", "rhythm needs a pattern"),
        ("dance", "unknown transform 'dance'"),
    ],
)
def test_a_move_that_cannot_be_made_is_said(transform, says):
    with pytest.raises(ValueError, match=says):
        moved("Am@0:4", transform)


def test_grids_can_be_spread_evenly():
    assert moves.grid("x.x.|x.x.*2") == "x.x.x.x." * 2
    assert moves.grid("3/8") == "s..s..s."
    assert moves.grid("3/8>1*2") == ".s..s..s" * 2
    assert moves.grid("x.*20") == "x." * 20
    for wrong in ("", "x!x", "9/8", "x" * 600, "x.*300"):
        with pytest.raises(ValueError):
            moves.grid(wrong)


def test_a_chord_over_another_bass_and_the_wider_chords():
    assert theory.parse_named_chord("Am/G") == [67, 69, 72, 76]
    assert theory.parse_named_chord("C/E") == [52, 60, 64, 67]
    assert theory.parse_named_chord("C6/9") == [60, 64, 67, 69, 74]
    assert theory.parse_named_chord("G7b9")[-1] == 67 + 13
