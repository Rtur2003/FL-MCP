"""Melody phrasing tests: synthetic fixtures, per-genre engineering targets, and held-out seeds.

Thresholds below are engineering targets grounded qualitatively in the style families documented in
`genres.py` (continuous sequenced EDM vs punchy synth hooks vs club/groove vs vocal/groove-pocket
vs makam-inflected vs orchestral/spatial), NOT numeric claims taken from musicology books.
`jungle` has no lead section in its default arrangement and is tested separately as N/A in the
default 37-genre report plus an explicit direct Lead-profile exercise.
"""

from __future__ import annotations

import sys
from functools import cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import measure_melodies as mm  # noqa: E402

from fl_mcp.music import GENRES, compose  # noqa: E402
from fl_mcp.music.compose import Composer, song_picks, tidy_mono  # noqa: E402
from fl_mcp.music.genres import Sec  # noqa: E402
from fl_mcp.music.plan import Ev, Part, Pattern  # noqa: E402

DEV_SEEDS = [1, 2, 3, 4, 5, 6]
HELDOUT_SEEDS = [11, 12, 13, 14]

# Pre-defined per-genre engineering targets:
# (min_longest_rest, min_phrase_end_rest, min_sounding, max_sounding,
#  min_onset_ret, min_contour_ret, min_qa_var, max_par_all, max_par_active)
_SEQUENCED_CONT = (0.25, 0.25, 0.50, 0.85, 0.70, 0.50, 0.50, 0.18, 0.48)
_SEQUENCED_HOOK = (0.65, 0.60, 0.40, 0.78, 0.70, 0.55, 0.50, 0.18, 0.45)
_CLUB = (0.85, 0.75, 0.30, 0.72, 0.65, 0.50, 0.50, 0.18, 0.45)
_CLUB_DUBSTEP = (0.85, 0.75, 0.30, 0.72, 0.65, 0.50, 0.50, 0.15, 0.40)
_VOCAL_SPACIOUS = (1.25, 1.10, 0.25, 0.62, 0.65, 0.50, 0.50, 0.18, 0.45)
_VOCAL_GROOVE = (1.00, 0.90, 0.28, 0.68, 0.65, 0.50, 0.50, 0.18, 0.45)
_VOCAL_REGGAETON = (1.00, 0.90, 0.28, 0.68, 0.65, 0.50, 0.50, 0.16, 0.42)
_MAKAM = (1.00, 0.90, 0.30, 0.68, 0.65, 0.50, 0.50, 0.18, 0.45)
_CINEMATIC = (1.50, 1.25, 0.22, 0.62, 0.65, 0.50, 0.50, 0.15, 0.40)
_AMBIENT = (2.00, 1.75, 0.15, 0.52, 0.65, 0.50, 0.50, 0.15, 0.40)

GENRE_LIMITS: dict[str, tuple[float, ...]] = {
    # Continuous / sequenced EDM
    "psytrance": _SEQUENCED_CONT,
    "big_room": _SEQUENCED_HOOK,
    "hardstyle": _SEQUENCED_HOOK,
    "eurodance": _SEQUENCED_HOOK,
    "hyperpop": _SEQUENCED_HOOK,
    # Club & groove electronic
    "house": _CLUB,
    "tech_house": _CLUB,
    "techno": _CLUB,
    "melodic_techno": _CLUB,
    "trance": _CLUB,
    "dnb": _CLUB,
    "dubstep": _CLUB_DUBSTEP,
    "future_bass": _CLUB,
    "uk_garage": _CLUB,
    "jersey_club": _CLUB,
    "synthwave": _CLUB,
    "disco": _CLUB,
    "phonk": _CLUB,
    "grime": _CLUB,
    # Spacious vocal / soul / jazz-pocket
    "soul": _VOCAL_SPACIOUS,
    "rnb": _VOCAL_SPACIOUS,
    "lofi": _VOCAL_SPACIOUS,
    "trip_hop": _VOCAL_SPACIOUS,
    "boom_bap": _VOCAL_SPACIOUS,
    # Song-hook / groove-pocket / hip-hop
    "pop": _VOCAL_GROOVE,
    "rock": _VOCAL_GROOVE,
    "afrobeats": _VOCAL_GROOVE,
    "amapiano": _VOCAL_GROOVE,
    "dancehall": _VOCAL_GROOVE,
    "reggaeton": _VOCAL_REGGAETON,
    "trap": _VOCAL_GROOVE,
    "drill": _VOCAL_GROOVE,
    # Makam-inflected
    "turkish_pop": _MAKAM,
    "hicaz_trap": _MAKAM,
    # Orchestral / spatial
    "cinematic": _CINEMATIC,
    "ambient": _AMBIENT,
}


@cache
def _measured(genre: str, seeds: tuple[int, ...]) -> dict:
    return mm.measure_genre(genre, list(seeds), length="short")


# ---- 1. Hand-checkable synthetic fixtures for metric definitions


def test_synthetic_silence_overlap_and_tail_clipping():
    # Pure silence
    empty = mm.measure_rests_and_sounding([], 16.0)
    assert empty["sounding_fraction"] == 0.0
    assert empty["longest_rest_beats"] == 16.0
    assert empty["phrase_end_rests"] == [8.0, 8.0]

    # Overlapping notes: [0, 2] U [1, 3] = [0, 3] -> 3 / 8 = 0.375 (never 4 / 8)
    overlap = mm.measure_rests_and_sounding([Ev(0.0, 2.0, 60, 90), Ev(1.0, 2.0, 62, 90)], 8.0)
    assert overlap["sounding_fraction"] == pytest.approx(0.375, abs=1e-4)
    assert overlap["longest_rest_beats"] == pytest.approx(5.0, abs=1e-4)

    # Long tail running past pattern end [6, 11] clipped to [6, 8] -> 2 / 8 = 0.25
    tail = mm.measure_rests_and_sounding([Ev(6.0, 5.0, 64, 90)], 8.0)
    assert tail["sounding_fraction"] == pytest.approx(0.25, abs=1e-4)
    assert tail["longest_rest_beats"] == pytest.approx(6.0, abs=1e-4)
    assert tail["phrase_end_rests"] == [0.0]

    # Leading micro-timing jitter (< 0.03 beats) is not counted as a rest
    jitter = mm.measure_rests_and_sounding([Ev(0.015, 7.985, 60, 90)], 8.0)
    assert jitter["longest_rest_beats"] == pytest.approx(0.0, abs=1e-4)


def test_synthetic_pure_transposition_vs_interval_change_vs_true_qa():
    # Phrase 0: steps 0, 4, 8, 12 -> 60, 64, 62, 67 (intervals +4, -2, +5; contour +1, -1, +1)
    p0 = [
        Ev(0.0, 0.75, 60, 90),
        Ev(1.0, 0.75, 64, 90),
        Ev(2.0, 0.75, 62, 90),
        Ev(3.0, 0.75, 67, 90),
    ]
    # 1) Exact chromatic transposition (+5 constant semitone offset)
    p1_exact = [Ev(e.t + 8.0, e.d, e.p + 5, e.v) for e in p0]
    m_exact = mm.measure_pattern_motifs(
        Pattern("ExactT", 4, {"lead": Part("lead", False, p0 + p1_exact)})
    )
    assert m_exact["rhythm_onset_return"] == 1.0
    assert m_exact["rhythm_duration_return"] == 1.0
    assert m_exact["contour_return"] == 1.0
    assert m_exact["exact_transposition_frac"] == 1.0
    assert m_exact["same_contour_only_frac"] == 1.0
    assert m_exact["changed_interval_size_frac"] == 0.0
    assert m_exact["changed_contour_frac"] == 0.0
    assert m_exact["qa_variation_frac"] == 0.0

    # 2) Same signs (+1, -1, +1) with non-constant offsets [5, 4, 5, 4] != exact transposition
    p1_modal = [
        Ev(8.0, 0.75, 65, 90),
        Ev(9.0, 0.75, 68, 90),
        Ev(10.0, 0.75, 67, 90),
        Ev(11.0, 0.75, 71, 90),
    ]
    m_modal = mm.measure_pattern_motifs(
        Pattern("ModalVar", 4, {"lead": Part("lead", False, p0 + p1_modal)})
    )
    assert m_modal["contour_return"] == 1.0
    assert m_modal["exact_transposition_frac"] == 0.0
    assert m_modal["same_contour_only_frac"] == 1.0
    assert m_modal["changed_interval_size_frac"] == 1.0
    assert m_modal["changed_contour_frac"] == 0.0
    assert m_modal["qa_variation_frac"] == 1.0

    # 3) Constant diatonic shift (+1 scale degree in C major) is distinguished from Q/A variation
    c_maj_plan = compose("pop", key="C major", seed=1, length="sketch")
    p1_dia = [
        Ev(8.0, 0.75, 62, 90),
        Ev(9.0, 0.75, 65, 90),
        Ev(10.0, 0.75, 64, 90),
        Ev(11.0, 0.75, 69, 90),
    ]
    m_dia = mm.measure_pattern_motifs(
        Pattern("DiatonicT", 4, {"lead": Part("lead", False, p0 + p1_dia)}), c_maj_plan
    )
    assert m_dia["exact_transposition_frac"] == 0.0
    assert m_dia["diatonic_transposition_frac"] == 1.0
    assert m_dia["qa_variation_frac"] == 0.0

    # 4) True Q/A answer: same opening contour (+1, -1), turned tail (-1 instead of +1)
    p1_qa = [
        Ev(8.0, 0.75, 65, 90),
        Ev(9.0, 0.75, 69, 90),
        Ev(10.0, 0.75, 67, 90),
        Ev(11.0, 0.50, 64, 90),
    ]
    m_qa = mm.measure_pattern_motifs(
        Pattern("TrueQA", 4, {"lead": Part("lead", False, p0 + p1_qa)})
    )
    assert m_qa["rhythm_onset_return"] == 1.0
    assert m_qa["contour_return"] == pytest.approx(2 / 3, abs=1e-3)
    assert m_qa["exact_transposition_frac"] == 0.0
    assert m_qa["changed_contour_frac"] == 1.0
    assert m_qa["qa_variation_frac"] == 1.0


def test_synthetic_ornament_only_and_constant_contour_excluded():
    orn = Pattern(
        "OrnOnly",
        4,
        {"lead": Part("lead", False, [Ev(0.5, 0.125, 60, 70), Ev(8.5, 0.125, 62, 70)])},
    )
    m_orn = mm.measure_pattern_motifs(orn)
    assert m_orn["ornament_only"] is True
    assert m_orn["rhythm_onset_return"] is None
    assert m_orn["contour_return"] is None
    assert m_orn["qa_variation_frac"] is None

    flat = Pattern(
        "ConstPitch",
        4,
        {
            "lead": Part(
                "lead",
                False,
                [
                    Ev(0.0, 0.5, 60, 90),
                    Ev(1.0, 0.5, 60, 90),
                    Ev(2.0, 0.5, 60, 90),
                    Ev(8.0, 0.5, 62, 90),
                    Ev(9.0, 0.5, 62, 90),
                    Ev(10.0, 0.5, 62, 90),
                ],
            )
        },
    )
    m_flat = mm.measure_pattern_motifs(flat)
    assert m_flat["constant_contour_phrases"] == 2
    assert m_flat["contour_return"] is None
    assert m_flat["qa_variation_frac"] is None


def test_synthetic_parallel_contrary_oblique_motion():
    bass_up = [(0.0, 1.0, 36), (1.0, 1.0, 38), (2.0, 1.0, 40)]
    lead_up = [(0.0, 0.5, 60), (1.0, 0.5, 62), (2.0, 0.5, 64)]  # parallel octaves!
    par = mm.measure_parallel_motion(lead_up, bass_up)
    assert par["parallel_all_lead_steps"] == 1.0
    assert par["parallel_simultaneous_active"] == 1.0
    assert par["contrary_simultaneous_active"] == 0.0
    assert par["parallel_perfect_frac"] == 1.0

    lead_down = [(0.0, 0.5, 72), (1.0, 0.5, 70), (2.0, 0.5, 67)]  # contrary!
    con = mm.measure_parallel_motion(lead_down, bass_up)
    assert con["parallel_all_lead_steps"] == 0.0
    assert con["parallel_simultaneous_active"] == 0.0
    assert con["contrary_simultaneous_active"] == 1.0

    bass_static = [(0.0, 4.0, 36)]  # oblique: bass holds while lead moves
    obl = mm.measure_parallel_motion(lead_up, bass_static)
    assert obl["parallel_all_lead_steps"] == 0.0
    assert obl["parallel_simultaneous_active"] is None
    assert obl["oblique_all_lead_steps"] == 1.0

    # Bass silent at BOTH lead onsets (silence between short bass notes) -> N/A for sounding,
    # while separately reported under harmonic-support last-onset context
    lead_gap = [(1.0, 0.25, 60), (2.0, 0.25, 62)]
    bass_short = [(0.0, 0.1, 36), (1.5, 0.1, 38)]
    silent = mm.measure_parallel_motion(lead_gap, bass_short)
    assert silent["all_lead_steps"] == 0
    assert silent["both_move_steps"] == 0
    assert silent["parallel_all_lead_steps"] is None
    assert silent["parallel_simultaneous_active"] is None
    assert silent["harmonic_support_both_move_steps"] == 1
    assert silent["parallel_harmonic_support_active"] == 1.0
    assert Composer._bass_at([Ev(0.0, 0.1, 36, 90), Ev(1.5, 0.1, 38, 90)], 1.0) is None

    # Sustained bass crossing a bar boundary (no onset in bar 1, still sounding at t=4.5)
    bass_cross = [(0.0, 6.0, 36)]
    lead_cross = [(1.0, 0.5, 60), (4.5, 0.5, 62)]
    assert mm.sounding_bass_at(bass_cross, 4.5) == 36
    assert Composer._bass_at([Ev(0.0, 6.0, 36, 90)], 4.5) == 36
    cross = mm.measure_parallel_motion(lead_cross, bass_cross)
    assert cross["all_lead_steps"] == 1
    assert cross["oblique_all_lead_steps"] == 1.0
    assert cross["parallel_all_lead_steps"] == 0.0

    # Boundary tolerance (0.08 beats) and strict non-overlap outside tolerance
    bass_bnd = [(0.0, 1.0, 36), (4.0, 1.0, 41)]
    bass_bnd_ev = [Ev(0.0, 1.0, 36, 90), Ev(4.0, 1.0, 41, 90)]
    assert mm.sounding_bass_at(bass_bnd, 1.06) == 36
    assert Composer._bass_at(bass_bnd_ev, 1.06) == 36
    assert mm.sounding_bass_at(bass_bnd, 1.12) is None
    assert Composer._bass_at(bass_bnd_ev, 1.12) is None
    assert mm.sounding_bass_at(bass_bnd, 3.95) == 41
    assert Composer._bass_at(bass_bnd_ev, 3.95) == 41
    assert mm.sounding_bass_at(bass_bnd, 3.85) is None
    assert Composer._bass_at(bass_bnd_ev, 3.85) is None

    # Bass absent in bar 0 -> excluded
    no_overlap = mm.measure_parallel_motion(lead_up, [(8.0, 1.0, 36)])
    assert no_overlap["all_lead_steps"] == 0
    assert no_overlap["parallel_all_lead_steps"] is None


# ---- 2. No-lead genre handling (`jungle` N/A in default arrangement + direct Lead exercise)


def test_jungle_default_arrangement_is_na_not_zero():
    assert all("lead" not in sec.roles for sec in GENRES["jungle"].sections)
    res = _measured("jungle", tuple(DEV_SEEDS))
    assert res["status"] == "N/A (no lead section)"
    assert res["lead_patterns"] == 0 and res["note_count"] == 0 and res["phrase_count"] == 0
    for field in (
        "longest_rest_beats",
        "phrase_end_rest_beats",
        "sounding_fraction",
        "rhythm_onset_return",
        "contour_return",
        "qa_variation_frac",
        "parallel_all_lead_steps",
        "parallel_simultaneous_active",
    ):
        assert res[field]["median"] is None, field


def test_jungle_lead_profile_direct_synthetic_section_exercise():
    """Directly exercises GENRES['jungle'].lead without altering jungle.sections."""
    g = GENRES["jungle"]
    sec = Sec("SyntheticDirect", "hook", 8, 1.0, ("bass", "lead"))
    for seed in (1, 2, 3):
        picks = song_picks(g, seed, g.default_scale)
        prog = g.progressions[g.default_scale][picks["prog"]]
        cp = Composer(
            g, seed, 9, g.default_scale, g.default_scale, prog, 0.75, {"bass", "lead"}, picks
        )
        bass = tidy_mono(cp.bass(sec, "Direct:A:0", 8, 1.0), 32.0)
        cp._unit_bass["Direct:A:0"] = bass
        lead = tidy_mono(cp.lead(sec, "Direct:A:0", 8, 0, 1.0), 32.0)
        assert lead and all(g.lead.lo <= e.p <= g.lead.hi for e in lead)
        rest_info = mm.measure_rests_and_sounding(lead, 32.0)
        assert rest_info["longest_rest_beats"] >= 0.85
        assert 0.30 <= rest_info["sounding_fraction"] <= 0.72
        pat = Pattern("Direct", 8, {"lead": Part("lead", False, lead)})
        mot = mm.measure_pattern_motifs(pat)
        assert mot["rhythm_onset_return"] is not None and mot["rhythm_onset_return"] >= 0.65


# ---- 3. Per-genre engineering targets across all 36 lead-bearing genres (seeds 1..6)


def test_every_lead_bearing_genre_has_explicit_limits():
    expected = {k for k, g in GENRES.items() if any("lead" in s.roles for s in g.sections)}
    assert set(GENRE_LIMITS) == expected


@pytest.mark.parametrize("genre", sorted(GENRE_LIMITS))
def test_genre_meets_phrasing_motif_and_counterpoint_targets(genre):
    res = _measured(genre, tuple(DEV_SEEDS))
    (
        min_rest,
        min_ph_rest,
        min_snd,
        max_snd,
        min_ons,
        min_cont,
        min_qa,
        max_p_all,
        max_p_act,
    ) = GENRE_LIMITS[genre]

    assert res["status"] == "ok" and res["lead_patterns"] > 0 and res["note_count"] > 0
    assert res["in_key_ok"] and res["in_range_ok"] and res["held_clashes"] == 0
    assert res["deterministic_ok"]
    assert res["ornament_only_patterns"] == 0

    assert res["longest_rest_beats"]["median"] >= min_rest, (genre, res["longest_rest_beats"])
    assert res["phrase_end_rest_beats"]["median"] >= min_ph_rest, (
        genre,
        res["phrase_end_rest_beats"],
    )
    snd = res["sounding_fraction"]["median"]
    assert min_snd <= snd <= max_snd, (genre, res["sounding_fraction"])
    assert res["rhythm_onset_return"]["median"] >= min_ons, (genre, res["rhythm_onset_return"])
    assert res["contour_return"]["median"] >= min_cont, (genre, res["contour_return"])
    assert res["qa_variation_frac"]["median"] >= min_qa, (genre, res["qa_variation_frac"])
    if res["parallel_all_lead_steps"]["median"] is not None:
        assert res["parallel_all_lead_steps"]["median"] <= max_p_all, (
            genre,
            res["parallel_all_lead_steps"],
        )
    if res["both_move_steps"] >= 4 and res["parallel_simultaneous_active"]["median"] is not None:
        assert res["parallel_simultaneous_active"]["median"] <= max_p_act, (
            genre,
            res["parallel_simultaneous_active"],
            res["both_move_steps"],
        )
    if res["parallel_harmonic_support_active"]["median"] is not None:
        assert res["parallel_harmonic_support_active"]["median"] <= max_p_act, (
            genre,
            res["parallel_harmonic_support_active"],
        )


def test_genre_differentiation_psytrance_vs_soul_vs_ambient():
    """Style-specific phrasing: continuous psytrance > vocal soul > sparse ambient."""
    psy = _measured("psytrance", tuple(DEV_SEEDS))
    soul = _measured("soul", tuple(DEV_SEEDS))
    amb = _measured("ambient", tuple(DEV_SEEDS))
    assert psy["sounding_fraction"]["median"] > soul["sounding_fraction"]["median"]
    assert soul["sounding_fraction"]["median"] > amb["sounding_fraction"]["median"]
    assert amb["longest_rest_beats"]["median"] > soul["longest_rest_beats"]["median"]
    assert soul["longest_rest_beats"]["median"] > psy["longest_rest_beats"]["median"]


# ---- 4. Held-out seed robustness (seeds 11..14, disjoint from 1..6)


@pytest.mark.parametrize(
    "genre",
    [
        "psytrance",
        "house",
        "dubstep",
        "soul",
        "rnb",
        "pop",
        "reggaeton",
        "trap",
        "turkish_pop",
        "hicaz_trap",
        "cinematic",
        "ambient",
    ],
)
def test_heldout_seeds_preserve_invariants_and_phrasing(genre):
    res = _measured(genre, tuple(HELDOUT_SEEDS))
    min_rest, min_ph_rest, min_snd, max_snd, min_ons, min_cont, min_qa, max_p_all, max_p_act = (
        GENRE_LIMITS[genre]
    )
    assert res["in_key_ok"] and res["in_range_ok"] and res["held_clashes"] == 0
    assert res["deterministic_ok"]
    assert res["longest_rest_beats"]["median"] >= min_rest, (genre, res["longest_rest_beats"])
    assert res["phrase_end_rest_beats"]["median"] >= min_ph_rest, (
        genre,
        res["phrase_end_rest_beats"],
    )
    assert min_snd <= res["sounding_fraction"]["median"] <= max_snd, (
        genre,
        res["sounding_fraction"],
    )
    assert res["rhythm_onset_return"]["median"] >= min_ons
    assert res["contour_return"]["median"] >= min_cont
    assert res["qa_variation_frac"]["median"] >= min_qa
    if res["parallel_all_lead_steps"]["median"] is not None:
        assert res["parallel_all_lead_steps"]["median"] <= max_p_all
    if res["both_move_steps"] >= 4 and res["parallel_simultaneous_active"]["median"] is not None:
        assert res["parallel_simultaneous_active"]["median"] <= max_p_act
    if res["parallel_harmonic_support_active"]["median"] is not None:
        assert res["parallel_harmonic_support_active"]["median"] <= max_p_act
