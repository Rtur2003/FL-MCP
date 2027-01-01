"""Melody phrasing tests: synthetic fixtures, per-genre engineering targets, and held-out seeds.

Thresholds below are our own engineering targets grounded qualitatively in style families
(continuous sequenced EDM vs punchy synth hooks vs club/groove vs vocal/groove-pocket vs
makam-inflected vs orchestral/spatial), NOT numeric claims taken from musicology books.

Task 6b target revisions (explicitly disclosed — replacing flawed Task 6 limits that held choppy
intraphrase notes and bass-dominated near-zero parallel motion in place):
- Raised `max_sounding` ceilings because vocal/makam/spatial notes now join smoothly inside each
  phrase (~90-100%) while breathing at phrase ends.
- Added explicit intraphrase note-length bounds (`[0.90, 1.00]` for vocal/makam/spatial; shorter
  articulation for sequenced/club) plus slow-style long-note checks so `max_dur` does not chop
  intended sustains.
- Added exact emitted-event `P2 == P0` hook return checks for eligible `occurrence == 0` units
  (and separate `first_lead` reporting).
- Replaced the overstrict Task 6 `pAct` ceilings (`<= 0.45`) with targeted counterpoint gates on
  parallel perfect intervals (`pPerf <= 0.12`) and long contiguous parallel runs (`pRun <= 0.20`,
  runs >= 3 same-phrase active steps), allowing natural parallel thirds/sixths and short similar
  motion while measuring and reporting `pAct` honestly without forcing melodic shape toward an
  artificial target.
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

# Per-genre engineering targets (revised for Task 6b; see module docstring):
# (min_longest_rest, min_phrase_end_rest, min_sounding, max_sounding,
#  min_ip1b, max_ip1b, min_onset_ret, min_contour_ret, min_qa_var,
#  max_par_perfect, max_par_long_run)
_SEQUENCED_CONT = (0.25, 0.25, 0.48, 0.80, 0.55, 0.78, 0.70, 0.50, 0.50, 0.12, 0.20)
_SEQUENCED_HOOK = (0.65, 0.60, 0.45, 0.84, 0.65, 0.88, 0.70, 0.55, 0.50, 0.12, 0.20)
_CLUB = (0.85, 0.75, 0.40, 0.84, 0.60, 0.92, 0.65, 0.50, 0.50, 0.12, 0.20)
_CLUB_DUBSTEP = (0.85, 0.75, 0.40, 0.84, 0.60, 0.92, 0.65, 0.50, 0.50, 0.12, 0.20)
_VOCAL_SPACIOUS = (1.25, 1.10, 0.50, 0.86, 0.90, 1.00, 0.65, 0.50, 0.50, 0.12, 0.20)
_VOCAL_GROOVE = (1.00, 0.90, 0.52, 0.88, 0.90, 1.00, 0.65, 0.50, 0.50, 0.12, 0.20)
_VOCAL_REGGAETON = (1.00, 0.90, 0.52, 0.88, 0.90, 1.00, 0.65, 0.50, 0.50, 0.12, 0.20)
_MAKAM = (1.00, 0.90, 0.52, 0.88, 0.90, 1.00, 0.65, 0.50, 0.50, 0.12, 0.20)
_CINEMATIC = (1.50, 1.25, 0.45, 0.85, 0.90, 1.00, 0.65, 0.50, 0.50, 0.12, 0.20)
_AMBIENT = (2.00, 1.75, 0.35, 0.78, 0.90, 1.00, 0.65, 0.50, 0.50, 0.12, 0.20)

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

JOINED_STYLES = ("vocal", "makam", "spatial")
SLOW_LONG_NOTE_GENRES = ("ambient", "cinematic", "rnb", "lofi", "trip_hop", "boom_bap", "soul")


@cache
def _measured(genre: str, seeds: tuple[int, ...]) -> dict:
    return mm.measure_genre(genre, list(seeds), length="short")


# ---- 1. Hand-checkable synthetic fixtures for metric definitions


def test_synthetic_silence_overlap_and_tail_clipping():
    empty = mm.measure_rests_and_sounding([], 16.0)
    assert empty["sounding_fraction"] == 0.0
    assert empty["longest_rest_beats"] == 16.0
    assert empty["phrase_end_rests"] == [8.0, 8.0]

    overlap = mm.measure_rests_and_sounding([Ev(0.0, 2.0, 60, 90), Ev(1.0, 2.0, 62, 90)], 8.0)
    assert overlap["sounding_fraction"] == pytest.approx(0.375, abs=1e-4)
    assert overlap["longest_rest_beats"] == pytest.approx(5.0, abs=1e-4)

    tail = mm.measure_rests_and_sounding([Ev(6.0, 5.0, 64, 90)], 8.0)
    assert tail["sounding_fraction"] == pytest.approx(0.25, abs=1e-4)
    assert tail["longest_rest_beats"] == pytest.approx(6.0, abs=1e-4)
    assert tail["phrase_end_rests"] == [0.0]

    jitter = mm.measure_rests_and_sounding([Ev(0.015, 7.985, 60, 90)], 8.0)
    assert jitter["longest_rest_beats"] == pytest.approx(0.0, abs=1e-4)


def test_synthetic_intraphrase_durations_and_phrase_boundary_exclusion():
    # Phrase 0: short joined pair (gap 0.5, d 0.47 -> 0.94) + long sustained pair (gap 2.0, d 1.90)
    # Phrase boundary (t=5.5 -> t=8.0, gap 2.5): MUST be excluded from intraphrase ratios!
    evs = [
        Ev(0.0, 0.47, 60, 90),
        Ev(0.5, 1.90, 62, 90),
        Ev(2.5, 0.95, 64, 90),  # gap to next phrase start t=8.0 is 5.5 -> excluded!
        Ev(8.0, 0.60, 60, 90),  # choppy 0.60 / 1.0 = 0.60
        Ev(9.0, 0.50, 62, 90),
    ]
    ip = mm.measure_intraphrase_durations(evs, 16.0)
    assert ip["short_pair_count"] == 2  # (0.0->0.5) and (8.0->9.0) only
    assert ip["long_pair_count"] == 1  # (0.5->2.5) only; phrase boundary (2.5->8.0) excluded!
    assert ip["all_pair_count"] == 3
    assert ip["ratio_1b"]["median"] == pytest.approx(0.77, abs=1e-3)
    assert ip["ratio_long"]["median"] == pytest.approx(0.95, abs=1e-3)


def test_synthetic_exact_hook_copy_rejects_any_timing_dur_pitch_or_vel_drift():
    p0 = [Ev(0.01, 0.94, 60, 92), Ev(1.02, 0.47, 64, 88), Ev(1.50, 0.90, 67, 95)]
    p2_exact = [Ev(e.t + 16.0, e.d, e.p, e.v) for e in p0]
    assert mm.is_exact_p0_p2_copy(p0 + p2_exact) is True

    # Floating-point representation epsilon <= 1e-8 still passes
    p2_eps = [Ev(e.t + 16.0 + 1e-12, e.d, e.p, e.v) for e in p0]
    assert mm.is_exact_p0_p2_copy(p0 + p2_eps) is True

    # Rejects micro-timing difference (0.01 beats > 1e-8)
    p2_time = [Ev(p2_exact[0].t + 0.01, p2_exact[0].d, p2_exact[0].p, p2_exact[0].v), *p2_exact[1:]]
    assert mm.is_exact_p0_p2_copy(p0 + p2_time) is False

    # Rejects duration difference (0.02 beats)
    p2_dur = [Ev(p2_exact[0].t, p2_exact[0].d - 0.02, p2_exact[0].p, p2_exact[0].v), *p2_exact[1:]]
    assert mm.is_exact_p0_p2_copy(p0 + p2_dur) is False

    # Rejects velocity difference (1 MIDI unit)
    p2_vel = [Ev(p2_exact[0].t, p2_exact[0].d, p2_exact[0].p, p2_exact[0].v + 1), *p2_exact[1:]]
    assert mm.is_exact_p0_p2_copy(p0 + p2_vel) is False

    # Rejects pitch difference
    p2_pitch = [Ev(p2_exact[0].t, p2_exact[0].d, p2_exact[0].p + 2, p2_exact[0].v), *p2_exact[1:]]
    assert mm.is_exact_p0_p2_copy(p0 + p2_pitch) is False


def test_synthetic_pure_transposition_vs_interval_change_vs_true_qa():
    # Phrase 0: steps 0, 4, 8, 12 -> 60, 64, 62, 67 (intervals +4, -2, +5; contour +1, -1, +1)
    p0 = [
        Ev(0.0, 0.75, 60, 90),
        Ev(1.0, 0.75, 64, 90),
        Ev(2.0, 0.75, 62, 90),
        Ev(3.0, 0.75, 67, 90),
    ]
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

    # Same signs (+1, -1, +1) with non-constant offsets [5, 4, 5, 4] != exact transposition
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


def test_synthetic_parallel_contrary_oblique_and_contiguous_runs():
    # Parallel octaves (perfect) + 3-step contiguous run inside phrase 0
    bass_4 = [(0.0, 1.0, 36), (1.0, 1.0, 38), (2.0, 1.0, 40), (3.0, 1.0, 41)]
    lead_oct = [(0.0, 0.5, 60), (1.0, 0.5, 62), (2.0, 0.5, 64), (3.0, 0.5, 65)]
    par = mm.measure_parallel_motion(lead_oct, bass_4)
    assert par["parallel_all_lead_steps"] == 1.0
    assert par["parallel_simultaneous_active"] == 1.0
    assert par["parallel_perfect_frac"] == 1.0
    assert par["parallel_long_run_frac"] == 1.0
    assert par["max_parallel_run"] == 3

    # Parallel 3rds (imperfect) broken by contrary step -> max_parallel_run == 2 (no long run!)
    bass_brk = [(0.0, 1.0, 36), (1.0, 1.0, 38), (2.0, 1.0, 40), (3.0, 1.0, 41), (4.0, 1.0, 43)]
    lead_3rds = [(0.0, 0.5, 64), (1.0, 0.5, 65), (2.0, 0.5, 67), (3.0, 0.5, 64), (4.0, 0.5, 67)]
    imp = mm.measure_parallel_motion(lead_3rds, bass_brk)
    assert imp["parallel_perfect_frac"] == 0.0
    assert imp["parallel_imperfect_frac"] > 0.0
    assert imp["max_parallel_run"] == 2
    assert imp["parallel_long_run_frac"] == 0.0

    # Phrase boundary resets run (2 steps in phrase 0 + 2 steps in phrase 1 -> max run == 2, not 4)
    bass_2ph = [
        (0.0, 1.0, 36),
        (1.0, 1.0, 38),
        (2.0, 1.0, 40),
        (8.0, 1.0, 41),
        (9.0, 1.0, 43),
        (10.0, 1.0, 45),
    ]
    lead_2ph = [
        (0.0, 0.5, 64),
        (1.0, 0.5, 65),
        (2.0, 0.5, 67),
        (8.0, 0.5, 69),
        (9.0, 0.5, 71),
        (10.0, 0.5, 72),
    ]
    brk = mm.measure_parallel_motion(lead_2ph, bass_2ph)
    assert brk["max_parallel_run"] == 2
    assert brk["parallel_long_run_frac"] == 0.0

    # Contrary motion
    lead_down = [(0.0, 0.5, 72), (1.0, 0.5, 70), (2.0, 0.5, 67)]
    con = mm.measure_parallel_motion(lead_down, bass_4[:3])
    assert con["parallel_all_lead_steps"] == 0.0
    assert con["parallel_simultaneous_active"] == 0.0
    assert con["contrary_simultaneous_active"] == 1.0

    # Oblique motion (bass holds steady)
    obl = mm.measure_parallel_motion(lead_oct[:3], [(0.0, 4.0, 36)])
    assert obl["parallel_all_lead_steps"] == 0.0
    assert obl["parallel_simultaneous_active"] is None
    assert obl["oblique_all_lead_steps"] == 1.0

    # Silence between short bass notes -> N/A for sounding, reported separately under pHS
    lead_gap = [(1.0, 0.25, 60), (2.0, 0.25, 62)]
    bass_short = [(0.0, 0.1, 36), (1.5, 0.1, 38)]
    silent = mm.measure_parallel_motion(lead_gap, bass_short)
    assert silent["all_lead_steps"] == 0 and silent["both_move_steps"] == 0
    assert silent["parallel_all_lead_steps"] is None
    assert silent["parallel_simultaneous_active"] is None
    assert silent["harmonic_support_both_move_steps"] == 1
    assert silent["parallel_harmonic_support_active"] == 1.0
    assert Composer._bass_at([Ev(0.0, 0.1, 36, 90), Ev(1.5, 0.1, 38, 90)], 1.0) is None

    # Sustained bass crossing a bar boundary
    bass_cross = [(0.0, 6.0, 36)]
    lead_cross = [(1.0, 0.5, 60), (4.5, 0.5, 62)]
    assert mm.sounding_bass_at(bass_cross, 4.5) == 36
    assert Composer._bass_at([Ev(0.0, 6.0, 36, 90)], 4.5) == 36
    cross = mm.measure_parallel_motion(lead_cross, bass_cross)
    assert cross["all_lead_steps"] == 1 and cross["oblique_all_lead_steps"] == 1.0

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


# ---- 2. Task 6b regression tests (expected RED on 8c7f6f4, GREEN after 6b edits)


def test_motion_cost_allows_thirds_sixths_and_penalizes_perfects_and_long_runs():
    # Parallel 3rd (C2/E4 -> D2/F4) and 6th (C2/A4 -> D2/B4) on short run: NO penalty
    assert Composer._motion_cost(64, 65, 36, 38) == 0.0
    assert Composer._motion_cost(69, 71, 36, 38) == 0.0
    # Contrary motion does NOT carry a large reward dominating 3rds/6ths
    assert Composer._motion_cost(67, 65, 36, 38) >= -0.5
    # Parallel octave (C2/C4 -> D2/D4) and fifth (C2/G4 -> D2/A4): strong penalty
    assert Composer._motion_cost(60, 62, 36, 38) >= 6.0
    assert Composer._motion_cost(67, 69, 36, 38) >= 6.0
    # Long parallel run (par_run >= 2, i.e., 3rd+ consecutive parallel step): strong penalty
    assert Composer._motion_cost(64, 65, 36, 38, par_run=2) >= 4.0


@pytest.mark.parametrize(
    "genre",
    [g for g in sorted(GENRE_LIMITS) if GENRES[g].lead.style in JOINED_STYLES],
)
def test_vocal_makam_spatial_intraphrase_notes_are_joined(genre):
    """Task 6b regression (RED on 8c7f6f4): notes inside a phrase join (~0.90-1.00) while
    phrase-end breaths carry the silence."""
    res = _measured(genre, tuple(DEV_SEEDS))
    if res["intraphrase_1b_pair_count"] > 0:
        med = res["intraphrase_ratio_1b"]["median"]
        assert 0.90 <= med <= 1.00, (genre, res["intraphrase_ratio_1b"])


@pytest.mark.parametrize("genre", SLOW_LONG_NOTE_GENRES)
def test_slow_styles_do_not_truncate_long_intraphrase_notes(genre):
    """Task 6b regression: max_dur must not silently chop intended >1-beat notes in slow styles."""
    res = _measured(genre, tuple(DEV_SEEDS))
    if res["intraphrase_long_pair_count"] > 0:
        assert res["intraphrase_ratio_long"]["median"] >= 0.85, (
            genre,
            res["intraphrase_ratio_long"],
        )


@pytest.mark.parametrize("genre", sorted(GENRE_LIMITS))
def test_hook_third_phrase_repeats_first_exactly_on_matching_chords(genre):
    """Task 6b regression (RED on 8c7f6f4): on eligible occurrence==0 hook/drop units whose
    bars 5-6 chords match bars 1-2 chords, P2 repeats P0 verbatim (exact emitted events)."""
    res = _measured(genre, tuple(DEV_SEEDS))
    if res["hook_occ0_eligible"] > 0:
        assert res["hook_occ0_exact"] == res["hook_occ0_eligible"], (
            genre,
            res["hook_occ0_exact"],
            res["hook_occ0_eligible"],
        )


# ---- 3. No-lead genre handling (`jungle` N/A in default arrangement + direct Lead exercise)


def test_jungle_default_arrangement_is_na_not_zero():
    assert all("lead" not in sec.roles for sec in GENRES["jungle"].sections)
    res = _measured("jungle", tuple(DEV_SEEDS))
    assert res["status"] == "N/A (no lead section)"
    assert res["lead_patterns"] == 0 and res["note_count"] == 0 and res["phrase_count"] == 0
    assert res["hook_occ0_exact_frac"] is None and res["intraphrase_ratio_1b"]["median"] is None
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
        assert 0.40 <= rest_info["sounding_fraction"] <= 0.84
        pat = Pattern("Direct", 8, {"lead": Part("lead", False, lead)})
        mot = mm.measure_pattern_motifs(pat)
        assert mot["rhythm_onset_return"] is not None and mot["rhythm_onset_return"] >= 0.65


# ---- 4. Per-genre engineering targets across all 36 lead-bearing genres (seeds 1..6)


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
        min_ip1b,
        max_ip1b,
        min_ons,
        min_cont,
        min_qa,
        max_p_perf,
        max_p_run,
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
    if res["intraphrase_1b_pair_count"] > 0:
        ip1b = res["intraphrase_ratio_1b"]["median"]
        assert min_ip1b <= ip1b <= max_ip1b, (genre, res["intraphrase_ratio_1b"])
    assert res["rhythm_onset_return"]["median"] >= min_ons, (genre, res["rhythm_onset_return"])
    assert res["contour_return"]["median"] >= min_cont, (genre, res["contour_return"])
    assert res["qa_variation_frac"]["median"] >= min_qa, (genre, res["qa_variation_frac"])
    if res["both_move_steps"] >= 4 and res["parallel_simultaneous_active"]["median"] is not None:
        assert res["parallel_perfect_frac"]["median"] <= max_p_perf, (
            genre,
            res["parallel_perfect_frac"],
        )
        assert res["parallel_long_run_frac"]["median"] <= max_p_run, (
            genre,
            res["parallel_long_run_frac"],
        )


def test_genre_differentiation_psytrance_vs_soul_vs_ambient():
    """Style-specific phrasing: vocal soul joins notes inside phrases more tightly than staccato
    psytrance 16ths, while phrase-end breaths rank ambient > soul > psytrance."""
    psy = _measured("psytrance", tuple(DEV_SEEDS))
    soul = _measured("soul", tuple(DEV_SEEDS))
    amb = _measured("ambient", tuple(DEV_SEEDS))
    assert soul["intraphrase_ratio_1b"]["median"] > psy["intraphrase_ratio_1b"]["median"]
    assert amb["longest_rest_beats"]["median"] > soul["longest_rest_beats"]["median"]
    assert soul["longest_rest_beats"]["median"] > psy["longest_rest_beats"]["median"]


# ---- 5. Held-out seed robustness (seeds 11..14, disjoint from 1..6)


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
    (
        min_rest,
        min_ph_rest,
        min_snd,
        max_snd,
        min_ip1b,
        max_ip1b,
        min_ons,
        min_cont,
        min_qa,
        max_p_perf,
        max_p_run,
    ) = GENRE_LIMITS[genre]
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
    if res["intraphrase_1b_pair_count"] > 0:
        assert min_ip1b <= res["intraphrase_ratio_1b"]["median"] <= max_ip1b, (
            genre,
            res["intraphrase_ratio_1b"],
        )
    if res["hook_occ0_eligible"] > 0:
        assert res["hook_occ0_exact"] == res["hook_occ0_eligible"]
    assert res["rhythm_onset_return"]["median"] >= min_ons
    assert res["contour_return"]["median"] >= min_cont
    assert res["qa_variation_frac"]["median"] >= min_qa
    if res["both_move_steps"] >= 4 and res["parallel_simultaneous_active"]["median"] is not None:
        assert res["parallel_perfect_frac"]["median"] <= max_p_perf, (
            genre,
            res["parallel_perfect_frac"],
        )
        assert res["parallel_long_run_frac"]["median"] <= max_p_run, (
            genre,
            res["parallel_long_run_frac"],
        )
