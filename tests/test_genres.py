"""Each genre's mix: how far its parts duck under the kick and how much they sit in the room."""

import pytest

from fl_mcp.music.compose import build_mix
from fl_mcp.music.genres import BASE_MIX, GENRE_LIST, GENRES

DUCKED = ("bass", "chords", "pad", "lead", "arp")


@pytest.mark.parametrize("genre", ["cinematic", "ambient", "soul", "rnb"])
def test_a_genre_without_pumping_leaves_its_parts_alone_under_the_kick(genre):
    mix = build_mix(GENRES[genre])
    assert all(mix[role].sidechain_db == 0.0 for role in DUCKED), genre


@pytest.mark.parametrize("genre", ["house", "future_bass"])
def test_a_club_genre_still_pumps(genre):
    mix = build_mix(GENRES[genre])
    assert mix["bass"].sidechain_db <= -6.0 and mix["chords"].sidechain_db <= -4.0


def test_the_cinematic_pad_sits_wetter_than_the_techno_pad():
    cinematic, techno = build_mix(GENRES["cinematic"]), build_mix(GENRES["techno"])
    assert cinematic["pad"].reverb_db > techno["pad"].reverb_db


def test_every_genre_ducks_between_none_and_pumping():
    for genre in GENRES:
        mix = build_mix(GENRES[genre])
        assert all(-10.0 <= mix[role].sidechain_db <= 0.0 for role in DUCKED), genre


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_the_space_and_ducking_leave_the_peak_levels_alone(genre):
    raw = next(g for g in GENRE_LIST if g.key == genre)
    for role, row in build_mix(GENRES[genre]).items():
        assert row.peak_db == raw.mix_over.get(role, {}).get("peak_db", BASE_MIX[role][0]), role
