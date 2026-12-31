"""Measure lead phrasing, motif return, Q/A variation, and lead/bass motion across all genres.

Reproducible CLI (pure Python, never starts FL Studio or renders audio):

    python scripts/measure_melodies.py --seeds 1-6 --length short --json out.json

Metric definitions (frozen for baseline-vs-final comparison):
- Structural notes: lead events with duration >= 0.15 beats (excludes 0.125-beat grace ornaments).
- Rests & sounding fraction: computed per lead pattern from the merged union of all lead event
  intervals strictly clipped to [0, pat.bars * 4.0]. Leading micro-timing jitter (< 0.03 beats)
  is not counted as a rest. `phrase_end_rest_beats` measures silence from the end of a 2-bar
  phrase's last sounding note to the first sounding note of the next 2-bar phrase (or pattern end),
  strictly clipped to [0, L].
- Returning rhythm & pitch contour (2-bar phrases, structural notes only):
  * `rhythm_onset_return`: best-partner Jaccard similarity of quantized 16th-note onset sets.
  * `rhythm_duration_return`: best-partner overlap of quantized note durations (0..1).
  * `contour_return`: best-partner interval-sign (Parsons) match ratio across non-constant phrases.
    Phrases with < 2 structural notes or constant pitch contour are labelled insufficient and
    excluded from contour/QA scoring instead of awarded automatic 1.0.
  * Question/answer pairs `(P0->P1, P2->P3)` separate four distinct concepts:
    1. `exact_transposition_frac`: identical onsets, identical semitone interval vector (constant
       chromatic pitch offset across all notes), and phrase-end rest difference < 0.25 beats.
    2. `diatonic_transposition_frac`: when `plan` is known, identical onsets, constant scale-degree
       offset within the plan's scale, and phrase-end rest difference < 0.25 beats.
    3. `same_contour_only_frac`: identical onsets, identical direction-sign vector (`contour`),
       and phrase-end rest difference < 0.25 beats (direction-only similarity, NOT labelled exact
       transposition).
    4. `qa_variation_frac`: returning motif (`rhythm_onset_sim >= 0.50` and opening/overall contour
       similarity `>= 0.45`) PLUS genuine variation beyond exact chromatic or constant diatonic
       transposition: changed pitch contour direction (`changed_contour_frac`), distinct phrase-end
       breath (`>= 0.25` beats), rhythmic tail change (`0.50 <= onset_sim < 1.0`), or non-diatonic
       interval-size / modal alteration (`changed_interval_size_frac` when not constant diatonic
       transposition).
- Lead/bass motion (song timeline, structural lead notes vs bass):
  * Active sounding bass lookup: a bass note `(bt, bd, bp)` is actively sounding at lead onset `t`
    iff `bt - BASS_ALIGN_TOL <= t <= bt + bd + BASS_ALIGN_TOL` (`BASS_ALIGN_TOL = 0.08` beats for
    swing/micro-timing boundary alignment; if two notes touch within tolerance, picks the latest
    onset). Silence between bass notes returns `None`; sustained bass crossing a bar boundary is
    properly included.
  * Primary sounding-overlap denominators (returned as `None`/N/A when denominator is 0):
    1. `parallel_all_lead_steps`: same-direction (`dl * db > 0`) / consecutive lead transitions
       where bass is actively sounding at BOTH lead onsets (`all_lead_steps`).
    2. `parallel_simultaneous_active`: same-direction / sounding transitions where BOTH lead and
       bass change pitch (`both_move_steps`).
    3. `parallel_perfect_frac`: parallel unison/octave/fifth fraction among `both_move_steps`.
  * Separate, honestly labelled non-overlap context measures:
    4. `parallel_harmonic_support_active` (`harmonic_support_both_move_steps`): compares lead
       transitions against the latest same-bar bass onset (harmonic-support trajectory when bass
       is staccato between lead onsets; never labelled as simultaneous sounding).
    5. `parallel_bar_onset_boundary` (`bar_both_move_steps`): compares first structural lead onset
       and first bass onset of adjacent bars where both have an onset (an onset comparison, NOT a
       claim that both voices sound simultaneously at lead times).
- No-lead genres (e.g. `jungle` in default `compose()`): reported explicitly with `status="N/A"`
  and `null` metrics rather than zero/pass.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.append(str(ROOT / "src"))

from fl_mcp.music import GENRES, Plan, compose  # noqa: E402
from fl_mcp.music import theory as th  # noqa: E402
from fl_mcp.music.compose import clashes  # noqa: E402
from fl_mcp.music.plan import Ev, Pattern  # noqa: E402

ORNAMENT_MAX_DUR = 0.15  # beats; grace notes in compose.py are 0.125 beats
HUMANIZE_TOL = 0.03  # beats; micro(rng, 2) <= 2/96 = 0.0208 beats
BASS_ALIGN_TOL = 0.08  # beats; boundary tolerance for swing/micro alignment
PHRASE_BEATS = 8.0  # 2-bar phrase window in 4/4


def _sign(x: float) -> int:
    return 1 if x > 0 else (-1 if x < 0 else 0)


def clip_and_merge(events: list[Ev], lo: float, hi: float) -> list[tuple[float, float]]:
    """Clip event intervals to [lo, hi] and merge overlaps."""
    ivs: list[tuple[float, float]] = []
    for e in events:
        s = max(lo, e.t)
        end = min(hi, e.t + max(0.0, e.d))
        if end > s + 1e-9:
            ivs.append((s, end))
    if not ivs:
        return []
    ivs.sort()
    merged: list[tuple[float, float]] = [ivs[0]]
    for s, end in ivs[1:]:
        ps, pe = merged[-1]
        if s <= pe + 1e-9:
            merged[-1] = (ps, max(pe, end))
        else:
            merged.append((s, end))
    return merged


def measure_rests_and_sounding(events: list[Ev], total_beats: float) -> dict[str, Any]:
    """Measure sounding fraction, longest rest, and 2-bar phrase-end rests clipped to [0, L]."""
    if total_beats <= 0:
        return {
            "sounding_fraction": 0.0,
            "longest_rest_beats": 0.0,
            "phrase_end_rests": [],
            "median_phrase_end_rest": None,
        }
    merged = clip_and_merge(events, 0.0, total_beats)
    if not merged:
        n_ph = max(1, int(round(total_beats / PHRASE_BEATS)))
        ph_rests = [min(PHRASE_BEATS, total_beats)] * n_ph
        return {
            "sounding_fraction": 0.0,
            "longest_rest_beats": round(total_beats, 4),
            "phrase_end_rests": [round(r, 4) for r in ph_rests],
            "median_phrase_end_rest": round(statistics.median(ph_rests), 4),
        }

    sounding = sum(end - s for s, end in merged) / total_beats
    gaps: list[float] = []
    if merged[0][0] >= HUMANIZE_TOL:
        gaps.append(merged[0][0])
    for (_, pe), (ns, _) in zip(merged, merged[1:], strict=False):
        gaps.append(max(0.0, ns - pe))
    gaps.append(max(0.0, total_beats - merged[-1][1]))
    longest_rest = max(gaps) if gaps else 0.0

    # Phrase-end rests at 2-bar boundaries (clipped to [0, total_beats])
    n_ph = max(1, int(round(total_beats / PHRASE_BEATS)))
    phrase_bounds = [
        (i * PHRASE_BEATS, min(total_beats, (i + 1) * PHRASE_BEATS)) for i in range(n_ph)
    ]
    phrase_intervals = [clip_and_merge(events, w0, w1) for w0, w1 in phrase_bounds]
    ph_rests: list[float] = []
    for i, ((w0, w1), ivs) in enumerate(zip(phrase_bounds, phrase_intervals, strict=True)):
        if not ivs:
            ph_rests.append(w1 - w0)
            continue
        end_t = ivs[-1][1]
        if i + 1 < n_ph and phrase_intervals[i + 1]:
            nxt_s = phrase_intervals[i + 1][0][0]
            # Ignore tiny humanize jitter when next phrase starts on beat 0 of next bar
            if nxt_s - w1 < HUMANIZE_TOL:
                nxt_s = w1
            rest = max(0.0, nxt_s - end_t)
        else:
            rest = max(0.0, w1 - end_t)
        ph_rests.append(rest)

    return {
        "sounding_fraction": round(min(1.0, max(0.0, sounding)), 4),
        "longest_rest_beats": round(longest_rest, 4),
        "phrase_end_rests": [round(r, 4) for r in ph_rests],
        "median_phrase_end_rest": round(statistics.median(ph_rests), 4) if ph_rests else None,
    }


def _chord_role(pitch: int, chord_pcs_list: list[int]) -> str:
    """Classify pitch relative to its bar's chord: root, fifth, chord_other, or non_chord."""
    if not chord_pcs_list:
        return "unknown"
    pc = pitch % 12
    root = chord_pcs_list[0]
    if pc == root:
        return "root"
    if (pc - root) % 12 == 7 and pc in chord_pcs_list:
        return "fifth"
    if pc in chord_pcs_list:
        return "chord_other"
    return "non_chord"


def _plan_chord_pcs(plan: Plan | None, bar: int) -> list[int]:
    if plan is None or not plan.progression:
        return []
    per = GENRES[plan.genre].chords.per if plan.genre in GENRES else 1
    root, iv = th.parse_chord(plan.progression[(bar // per) % len(plan.progression)])
    return [(plan.tonic + root + i) % 12 for i in iv]


def _extract_phrases(pat: Pattern) -> tuple[list[list[Ev]], bool]:
    """Split a pattern's structural lead notes into 2-bar phrases; flags ornament-only patterns."""
    part = pat.parts.get("lead")
    if not part or not part.events:
        return [], False
    all_evs = sorted(part.events, key=lambda e: (e.t, e.p))
    structural = [e for e in all_evs if e.d >= ORNAMENT_MAX_DUR]
    if not structural:
        return [], True  # ornament-only
    total_beats = pat.bars * 4.0
    n_ph = max(1, int(round(total_beats / PHRASE_BEATS)))
    phrases: list[list[Ev]] = [[] for _ in range(n_ph)]
    for e in structural:
        if e.t < 0 or e.t >= total_beats - 1e-6:
            continue
        idx = min(n_ph - 1, max(0, int((e.t + HUMANIZE_TOL) // PHRASE_BEATS)))
        phrases[idx].append(e)
    return phrases, False


def _phrase_features(
    evs: list[Ev], ph_idx: int, pat_beats: float, plan: Plan | None
) -> dict[str, Any]:
    w0 = ph_idx * PHRASE_BEATS
    w1 = min(pat_beats, (ph_idx + 1) * PHRASE_BEATS)
    onsets: set[int] = set()
    durs: dict[int, float] = {}
    pitches: list[int] = []
    for e in evs:
        rel = max(0.0, e.t - w0)
        step = min(31, max(0, round(rel / 0.25)))
        clipped_d = max(0.0, min(w1, e.t + e.d) - max(w0, e.t))
        onsets.add(step)
        durs[step] = max(durs.get(step, 0.0), clipped_d)
        pitches.append(e.p)
    intervals = [b - a for a, b in zip(pitches, pitches[1:], strict=False)]
    contour = [_sign(x) for x in intervals]
    is_constant = len(contour) > 0 and all(c == 0 for c in contour)
    insufficient = len(pitches) < 2
    end_role = "unknown"
    if evs and plan is not None:
        last_bar = int((evs[-1].t + HUMANIZE_TOL) // 4)
        end_role = _chord_role(evs[-1].p, _plan_chord_pcs(plan, last_bar))
    return {
        "n_notes": len(pitches),
        "onsets": onsets,
        "durs": durs,
        "pitches": pitches,
        "intervals": intervals,
        "contour": contour,
        "is_constant_contour": is_constant,
        "insufficient": insufficient,
        "end_role": end_role,
    }


def _onset_jaccard(a: set[int], b: set[int]) -> float:
    u = len(a | b)
    return len(a & b) / u if u else 0.0


def _duration_similarity(da: dict[int, float], db: dict[int, float]) -> float:
    keys = da.keys() | db.keys()
    if not keys:
        return 0.0
    score = 0.0
    for k in keys:
        if k in da and k in db:
            denom = max(da[k], db[k], 0.25)
            score += max(0.0, 1.0 - abs(da[k] - db[k]) / denom)
    return score / len(keys)


def _contour_similarity(ca: list[int], cb: list[int]) -> float | None:
    if not ca or not cb:
        return None
    if all(x == 0 for x in ca) or all(x == 0 for x in cb):
        return None  # constant contour: do not award automatic 1.0
    m = min(len(ca), len(cb))
    return sum(1 for x, y in zip(ca[:m], cb[:m], strict=False) if x == y) / max(len(ca), len(cb))


def _is_constant_diatonic_shift(
    pq: list[int], pa: list[int], scale_index: dict[int, int] | None
) -> bool:
    """True when every pitch shifts by the exact same diatonic scale-degree offset."""
    if not scale_index or len(pq) != len(pa) or not pq:
        return False
    if any(p not in scale_index for p in pq) or any(p not in scale_index for p in pa):
        return False
    offsets = {scale_index[b] - scale_index[a] for a, b in zip(pq, pa, strict=True)}
    return len(offsets) == 1


def measure_pattern_motifs(pat: Pattern, plan: Plan | None = None) -> dict[str, Any]:
    """Measure returning rhythm (onsets & durations), contour, and Q/A variation for one pattern."""
    empty_out = {
        "ornament_only": False,
        "phrase_count": 0,
        "insufficient_phrases": 0,
        "constant_contour_phrases": 0,
        "rhythm_onset_return": None,
        "rhythm_duration_return": None,
        "contour_return": None,
        "qa_pair_count": 0,
        "exact_transposition_frac": None,
        "diatonic_transposition_frac": None,
        "same_contour_only_frac": None,
        "changed_contour_frac": None,
        "changed_interval_size_frac": None,
        "qa_variation_frac": None,
    }
    phrases, ornament_only = _extract_phrases(pat)
    if ornament_only:
        return {**empty_out, "ornament_only": True}
    if not phrases:
        return empty_out

    pat_beats = pat.bars * 4.0
    rest_info = measure_rests_and_sounding(pat.parts["lead"].events, pat_beats)
    ph_rests = rest_info["phrase_end_rests"]
    feats = [_phrase_features(evs, i, pat_beats, plan) for i, evs in enumerate(phrases)]
    insufficient_n = sum(1 for f in feats if f["insufficient"])
    constant_n = sum(1 for f in feats if f["is_constant_contour"])

    scale_index: dict[int, int] | None = None
    if plan is not None and plan.scale in th.SCALES:
        sp = th.scale_pitches(plan.tonic, plan.scale, 0, 127)
        scale_index = {p: idx for idx, p in enumerate(sp)}

    valid_idxs = [i for i, f in enumerate(feats) if not f["insufficient"]]
    onset_returns: list[float] = []
    dur_returns: list[float] = []
    contour_returns: list[float] = []

    if len(valid_idxs) >= 2:
        for i in valid_idxs:
            best_o = max(
                _onset_jaccard(feats[i]["onsets"], feats[j]["onsets"]) for j in valid_idxs if j != i
            )
            best_d = max(
                _duration_similarity(feats[i]["durs"], feats[j]["durs"])
                for j in valid_idxs
                if j != i
            )
            onset_returns.append(best_o)
            dur_returns.append(best_d)
            csims = [
                c
                for j in valid_idxs
                if j != i
                and (c := _contour_similarity(feats[i]["contour"], feats[j]["contour"])) is not None
            ]
            if csims:
                contour_returns.append(max(csims))

    # Question/Answer pairs: (0, 1), (2, 3), ...
    qa_pairs = 0
    exact_transp = 0
    diatonic_transp = 0
    same_contour_only = 0
    changed_contour = 0
    changed_iv_size = 0
    qa_varied = 0
    for k in range(0, len(feats) - 1, 2):
        fq, fa = feats[k], feats[k + 1]
        if fq["insufficient"] or fa["insufficient"]:
            continue
        if fq["is_constant_contour"] or fa["is_constant_contour"]:
            continue
        qa_pairs += 1
        osim = _onset_jaccard(fq["onsets"], fa["onsets"])
        csim = _contour_similarity(fq["contour"], fa["contour"])
        assert csim is not None
        half = max(1, min(len(fq["contour"]), len(fa["contour"])) // 2)
        head_sim = (
            sum(
                1
                for a, b in zip(fq["contour"][:half], fa["contour"][:half], strict=False)
                if a == b
            )
            / half
        )
        contour_diff = fq["contour"] != fa["contour"]
        iv_diff = fq["intervals"] != fa["intervals"]
        rest_q = ph_rests[k] if k < len(ph_rests) else 0.0
        rest_a = ph_rests[k + 1] if k + 1 < len(ph_rests) else 0.0
        breath_diff = abs(rest_q - rest_a) >= 0.25
        tail_rhythm_diff = 0.50 <= osim < 1.0

        same_onsets = fq["onsets"] == fa["onsets"]
        is_exact_t = same_onsets and not iv_diff and not breath_diff
        is_diatonic_t = (
            same_onsets
            and not breath_diff
            and _is_constant_diatonic_shift(fq["pitches"], fa["pitches"], scale_index)
        )
        is_same_contour = same_onsets and not contour_diff and not breath_diff

        if is_exact_t:
            exact_transp += 1
        if is_diatonic_t:
            diatonic_transp += 1
        if is_same_contour:
            same_contour_only += 1
        if contour_diff:
            changed_contour += 1
        if iv_diff:
            changed_iv_size += 1

        motif_returns = osim >= 0.50 and (csim >= 0.45 or head_sim >= 0.50)
        genuine_change = (
            contour_diff or breath_diff or tail_rhythm_diff or (iv_diff and not is_diatonic_t)
        )
        if motif_returns and genuine_change:
            qa_varied += 1

    return {
        "ornament_only": False,
        "phrase_count": len(phrases),
        "insufficient_phrases": insufficient_n,
        "constant_contour_phrases": constant_n,
        "rhythm_onset_return": round(statistics.fmean(onset_returns), 4) if onset_returns else None,
        "rhythm_duration_return": round(statistics.fmean(dur_returns), 4) if dur_returns else None,
        "contour_return": round(statistics.fmean(contour_returns), 4) if contour_returns else None,
        "qa_pair_count": qa_pairs,
        "exact_transposition_frac": round(exact_transp / qa_pairs, 4) if qa_pairs else None,
        "diatonic_transposition_frac": (
            round(diatonic_transp / qa_pairs, 4) if (qa_pairs and scale_index is not None) else None
        ),
        "same_contour_only_frac": round(same_contour_only / qa_pairs, 4) if qa_pairs else None,
        "changed_contour_frac": round(changed_contour / qa_pairs, 4) if qa_pairs else None,
        "changed_interval_size_frac": round(changed_iv_size / qa_pairs, 4) if qa_pairs else None,
        "qa_variation_frac": round(qa_varied / qa_pairs, 4) if qa_pairs else None,
    }


def sounding_bass_at(
    bass_evs: list[tuple[float, float, int]], t: float, tol: float = BASS_ALIGN_TOL
) -> int | None:
    """Pitch of a bass note actively sounding at `t`: `bt - tol <= t <= bt + bd + tol`.

    Returns `None` during silence between bass notes, and properly includes sustained bass notes
    that started in an earlier bar and still sound at `t`.
    """
    chosen_pitch: int | None = None
    chosen_start = -1e9
    for bt, bd, bp in bass_evs:
        if bt - tol > t:
            break
        if bt - tol <= t <= bt + max(0.0, bd) + tol and bt >= chosen_start:
            chosen_start = bt
            chosen_pitch = bp
    return chosen_pitch


def _harmonic_support_bass_at(
    bass_evs: list[tuple[float, float, int]],
    bass_bars: set[int],
    t: float,
    tol: float = BASS_ALIGN_TOL,
) -> int | None:
    """Latest bass onset at or before `t + tol` within the same bar (harmonic-support context,
    NOT simultaneous sounding)."""
    active = sounding_bass_at(bass_evs, t, tol)
    if active is not None:
        return active
    bar = int((t + HUMANIZE_TOL) // 4)
    if bar not in bass_bars:
        return None
    chosen: int | None = None
    for bt, _, bp in bass_evs:
        if bt <= t + tol:
            if int((bt + HUMANIZE_TOL) // 4) == bar:
                chosen = bp
        else:
            break
    return chosen


def measure_parallel_motion(
    lead_timeline: list[tuple[float, float, int]],
    bass_timeline: list[tuple[float, float, int]],
) -> dict[str, Any]:
    """Measure lead/bass motion using true active sounding bass overlap, plus separate honestly
    labelled harmonic-support (last-onset) and bar-onset boundary comparisons.

    Inputs are `(abs_start_beats, dur_beats, midi_pitch)` tuples.
    """
    lead_evs = sorted([(t, d, p) for t, d, p in lead_timeline if d >= ORNAMENT_MAX_DUR])
    bass_evs = sorted(bass_timeline)
    if len(lead_evs) < 2 or not bass_evs:
        return {
            "all_lead_steps": 0,
            "both_move_steps": 0,
            "harmonic_support_both_move_steps": 0,
            "bar_both_move_steps": 0,
            "parallel_all_lead_steps": None,
            "parallel_simultaneous_active": None,
            "parallel_harmonic_support_active": None,
            "parallel_bar_onset_boundary": None,
            "contrary_simultaneous_active": None,
            "oblique_all_lead_steps": None,
            "parallel_perfect_frac": None,
        }

    bass_bars = {int((t + HUMANIZE_TOL) // 4) for t, _, _ in bass_evs}

    # 1. Primary: true active/sounding bass overlap at BOTH consecutive lead onsets
    n_all = 0
    n_both = 0
    n_par = 0
    n_con = 0
    n_obl = 0
    n_par_perf = 0

    # 2. Separate harmonic-support (last-onset within same bar) trajectory
    hs_both = 0
    hs_par = 0

    for (t0, _, p0), (t1, _, p1) in zip(lead_evs, lead_evs[1:], strict=False):
        if t1 - t0 > PHRASE_BEATS:
            continue
        dl = _sign(p1 - p0)

        b0 = sounding_bass_at(bass_evs, t0)
        b1 = sounding_bass_at(bass_evs, t1)
        if b0 is not None and b1 is not None:
            db = _sign(b1 - b0)
            n_all += 1
            if dl != 0 and db != 0:
                n_both += 1
                if dl * db > 0:
                    n_par += 1
                    iv0 = (p0 - b0) % 12
                    iv1 = (p1 - b1) % 12
                    if iv0 == iv1 and iv1 in (0, 7):
                        n_par_perf += 1
                else:
                    n_con += 1
            elif (dl == 0) != (db == 0):
                n_obl += 1

        s0 = _harmonic_support_bass_at(bass_evs, bass_bars, t0)
        s1 = _harmonic_support_bass_at(bass_evs, bass_bars, t1)
        if s0 is not None and s1 is not None:
            ds = _sign(s1 - s0)
            if dl != 0 and ds != 0:
                hs_both += 1
                if dl * ds > 0:
                    hs_par += 1

    # 3. Bar-onset boundary comparison (first structural lead onset vs first bass onset per bar)
    lead_bars = {int((t + HUMANIZE_TOL) // 4) for t, _, _ in lead_evs}
    shared_bars = sorted(lead_bars & bass_bars)
    bar_both = 0
    bar_par = 0
    for b0, b1 in zip(shared_bars, shared_bars[1:], strict=False):
        if b1 != b0 + 1:
            continue
        l0 = [p for t, _, p in lead_evs if b0 * 4 - HUMANIZE_TOL <= t < (b0 + 1) * 4 - HUMANIZE_TOL]
        l1 = [p for t, _, p in lead_evs if b1 * 4 - HUMANIZE_TOL <= t < (b1 + 1) * 4 - HUMANIZE_TOL]
        ba0 = [
            p for t, _, p in bass_evs if b0 * 4 - HUMANIZE_TOL <= t < (b0 + 1) * 4 - HUMANIZE_TOL
        ]
        ba1 = [
            p for t, _, p in bass_evs if b1 * 4 - HUMANIZE_TOL <= t < (b1 + 1) * 4 - HUMANIZE_TOL
        ]
        if l0 and l1 and ba0 and ba1:
            dl = _sign(l1[0] - l0[0])
            db = _sign(ba1[0] - ba0[0])
            if dl != 0 and db != 0:
                bar_both += 1
                if dl * db > 0:
                    bar_par += 1

    return {
        "all_lead_steps": n_all,
        "both_move_steps": n_both,
        "harmonic_support_both_move_steps": hs_both,
        "bar_both_move_steps": bar_both,
        "parallel_all_lead_steps": round(n_par / n_all, 4) if n_all else None,
        "parallel_simultaneous_active": round(n_par / n_both, 4) if n_both else None,
        "parallel_harmonic_support_active": round(hs_par / hs_both, 4) if hs_both else None,
        "parallel_bar_onset_boundary": round(bar_par / bar_both, 4) if bar_both else None,
        "contrary_simultaneous_active": round(n_con / n_both, 4) if n_both else None,
        "oblique_all_lead_steps": round(n_obl / n_all, 4) if n_all else None,
        "parallel_perfect_frac": round(n_par_perf / n_both, 4) if n_both else None,
    }


def plan_timelines(
    plan: Plan,
) -> tuple[list[tuple[float, float, int]], list[tuple[float, float, int]]]:
    lead_tl: list[tuple[float, float, int]] = []
    bass_tl: list[tuple[float, float, int]] = []
    for c in plan.clips:
        pat = plan.patterns[c.pattern]
        if "lead" in pat.parts:
            for e in pat.parts["lead"].events:
                lead_tl.append((c.bar * 4.0 + e.t, e.d, e.p))
        if "bass" in pat.parts:
            for e in pat.parts["bass"].events:
                bass_tl.append((c.bar * 4.0 + e.t, e.d, e.p))
    return lead_tl, bass_tl


def check_plan_invariants(plan: Plan) -> dict[str, Any]:
    """Verify key, playable range, and zero held strong-beat clashes for lead patterns."""
    g = GENRES[plan.genre]
    scale = th.scale_pcs(plan.tonic, plan.scale)
    in_key = True
    in_range = True
    held_clashes = 0
    for pat in plan.patterns:
        part = pat.parts.get("lead")
        if not part:
            continue
        evs = sorted(part.events, key=lambda e: e.t)
        for i, e in enumerate(evs):
            if not (g.lead.lo <= e.p <= g.lead.hi):
                in_range = False
            bar = int(e.t // 4 + 1e-9)
            allowed = scale | set(_plan_chord_pcs(plan, min(bar, pat.bars - 1)))
            prev_c = set(_plan_chord_pcs(plan, max(bar - 1, 0)))
            if e.p % 12 not in (allowed | prev_c):
                in_key = False
            end = evs[i + 1].t if i + 1 < len(evs) else pat.bars * 4.0
            on_beat = abs(e.t - round(e.t)) < 0.03 and round(e.t) % 4 == 0
            if on_beat and end - e.t >= 1.0 and clashes(e.p % 12, _plan_chord_pcs(plan, bar)):
                held_clashes += 1
    return {"in_key_ok": in_key, "in_range_ok": in_range, "held_clashes": held_clashes}


def _agg(values: list[float | None]) -> dict[str, float | None]:
    clean = [v for v in values if v is not None]
    if not clean:
        return {"median": None, "min": None, "max": None}
    return {
        "median": round(statistics.median(clean), 4),
        "min": round(min(clean), 4),
        "max": round(max(clean), 4),
    }


def measure_plan(plan: Plan) -> dict[str, Any]:
    """Measure all melody phrasing metrics for a single composed Plan."""
    lead_pats = [pat for pat in plan.patterns if "lead" in pat.parts]
    if not lead_pats:
        return {
            "status": "N/A (no lead section)",
            "lead_patterns": 0,
            "note_count": 0,
            "phrase_count": 0,
            "qa_pair_count": 0,
            "ornament_only_patterns": 0,
            "insufficient_phrases": 0,
            "constant_contour_phrases": 0,
            "longest_rest_beats": None,
            "phrase_end_rest_beats": None,
            "sounding_fraction": None,
            "rhythm_onset_return": None,
            "rhythm_duration_return": None,
            "contour_return": None,
            "exact_transposition_frac": None,
            "diatonic_transposition_frac": None,
            "same_contour_only_frac": None,
            "changed_contour_frac": None,
            "changed_interval_size_frac": None,
            "qa_variation_frac": None,
            "parallel": measure_parallel_motion([], []),
            "invariants": check_plan_invariants(plan),
        }

    rests, ph_rests, soundings = [], [], []
    onsets, durs, contours = [], [], []
    ex_t, dia_t, same_c, chg_c, chg_iv, qa_v = [], [], [], [], [], []
    note_count = phrase_count = qa_pair_count = 0
    ornament_only_n = insuff_n = const_n = 0

    for pat in lead_pats:
        evs = pat.parts["lead"].events
        note_count += len(evs)
        r = measure_rests_and_sounding(evs, pat.bars * 4.0)
        rests.append(r["longest_rest_beats"])
        if r["median_phrase_end_rest"] is not None:
            ph_rests.append(r["median_phrase_end_rest"])
        soundings.append(r["sounding_fraction"])

        m = measure_pattern_motifs(pat, plan)
        if m["ornament_only"]:
            ornament_only_n += 1
        phrase_count += m["phrase_count"]
        qa_pair_count += m["qa_pair_count"]
        insuff_n += m["insufficient_phrases"]
        const_n += m["constant_contour_phrases"]
        onsets.append(m["rhythm_onset_return"])
        durs.append(m["rhythm_duration_return"])
        contours.append(m["contour_return"])
        ex_t.append(m["exact_transposition_frac"])
        dia_t.append(m["diatonic_transposition_frac"])
        same_c.append(m["same_contour_only_frac"])
        chg_c.append(m["changed_contour_frac"])
        chg_iv.append(m["changed_interval_size_frac"])
        qa_v.append(m["qa_variation_frac"])

    lead_tl, bass_tl = plan_timelines(plan)
    return {
        "status": "ok",
        "lead_patterns": len(lead_pats),
        "note_count": note_count,
        "phrase_count": phrase_count,
        "qa_pair_count": qa_pair_count,
        "ornament_only_patterns": ornament_only_n,
        "insufficient_phrases": insuff_n,
        "constant_contour_phrases": const_n,
        "longest_rest_beats": round(statistics.median(rests), 4),
        "phrase_end_rest_beats": round(statistics.median(ph_rests), 4) if ph_rests else None,
        "sounding_fraction": round(statistics.median(soundings), 4),
        "rhythm_onset_return": _agg(onsets)["median"],
        "rhythm_duration_return": _agg(durs)["median"],
        "contour_return": _agg(contours)["median"],
        "exact_transposition_frac": _agg(ex_t)["median"],
        "diatonic_transposition_frac": _agg(dia_t)["median"],
        "same_contour_only_frac": _agg(same_c)["median"],
        "changed_contour_frac": _agg(chg_c)["median"],
        "changed_interval_size_frac": _agg(chg_iv)["median"],
        "qa_variation_frac": _agg(qa_v)["median"],
        "parallel": measure_parallel_motion(lead_tl, bass_tl),
        "invariants": check_plan_invariants(plan),
    }


def measure_genre(genre: str, seeds: list[int], length: str = "short") -> dict[str, Any]:
    """Aggregate melody metrics across `seeds` for one genre, preserving per-seed outliers."""
    plans: dict[int, Plan] = {}
    per_seed: dict[int, dict[str, Any]] = {}
    deterministic_ok = True
    for seed in seeds:
        plan = compose(genre, seed=seed, length=length)
        if compose(genre, seed=seed, length=length).to_json() != plan.to_json():
            deterministic_ok = False
        plans[seed] = plan
        per_seed[seed] = measure_plan(plan)

    lead_patterns = sum(r["lead_patterns"] for r in per_seed.values())
    note_count = sum(r["note_count"] for r in per_seed.values())
    phrase_count = sum(r["phrase_count"] for r in per_seed.values())
    qa_pair_count = sum(r["qa_pair_count"] for r in per_seed.values())
    ornament_only = sum(r["ornament_only_patterns"] for r in per_seed.values())
    insuff = sum(r["insufficient_phrases"] for r in per_seed.values())
    const_c = sum(r["constant_contour_phrases"] for r in per_seed.values())

    na_agg = {"median": None, "min": None, "max": None}
    if lead_patterns == 0:
        return {
            "genre": genre,
            "status": "N/A (no lead section)",
            "seeds": seeds,
            "lead_patterns": 0,
            "note_count": 0,
            "phrase_count": 0,
            "qa_pair_count": 0,
            "ornament_only_patterns": 0,
            "insufficient_phrases": 0,
            "constant_contour_phrases": 0,
            "active_bass_lead_steps": 0,
            "both_move_steps": 0,
            "harmonic_support_both_move_steps": 0,
            "bar_both_move_steps": 0,
            "longest_rest_beats": dict(na_agg),
            "phrase_end_rest_beats": dict(na_agg),
            "sounding_fraction": dict(na_agg),
            "rhythm_onset_return": dict(na_agg),
            "rhythm_duration_return": dict(na_agg),
            "contour_return": dict(na_agg),
            "exact_transposition_frac": dict(na_agg),
            "diatonic_transposition_frac": dict(na_agg),
            "same_contour_only_frac": dict(na_agg),
            "changed_contour_frac": dict(na_agg),
            "changed_interval_size_frac": dict(na_agg),
            "qa_variation_frac": dict(na_agg),
            "parallel_all_lead_steps": dict(na_agg),
            "parallel_simultaneous_active": dict(na_agg),
            "parallel_harmonic_support_active": dict(na_agg),
            "parallel_bar_onset_boundary": dict(na_agg),
            "parallel_perfect_frac": dict(na_agg),
            "in_key_ok": True,
            "in_range_ok": True,
            "held_clashes": 0,
            "deterministic_ok": deterministic_ok,
        }

    pat_rests: list[float] = []
    pat_ph_rests: list[float] = []
    pat_soundings: list[float] = []
    pat_onsets: list[float | None] = []
    pat_durs: list[float | None] = []
    pat_contours: list[float | None] = []
    pat_ex_t: list[float | None] = []
    pat_dia_t: list[float | None] = []
    pat_same_c: list[float | None] = []
    pat_chg_c: list[float | None] = []
    pat_chg_iv: list[float | None] = []
    pat_qa_v: list[float | None] = []

    for seed in seeds:
        plan = plans[seed]
        for pat in plan.patterns:
            if "lead" not in pat.parts:
                continue
            r = measure_rests_and_sounding(pat.parts["lead"].events, pat.bars * 4.0)
            pat_rests.append(r["longest_rest_beats"])
            if r["median_phrase_end_rest"] is not None:
                pat_ph_rests.append(r["median_phrase_end_rest"])
            pat_soundings.append(r["sounding_fraction"])
            m = measure_pattern_motifs(pat, plan)
            pat_onsets.append(m["rhythm_onset_return"])
            pat_durs.append(m["rhythm_duration_return"])
            pat_contours.append(m["contour_return"])
            pat_ex_t.append(m["exact_transposition_frac"])
            pat_dia_t.append(m["diatonic_transposition_frac"])
            pat_same_c.append(m["same_contour_only_frac"])
            pat_chg_c.append(m["changed_contour_frac"])
            pat_chg_iv.append(m["changed_interval_size_frac"])
            pat_qa_v.append(m["qa_variation_frac"])

    seed_vals = list(per_seed.values())
    return {
        "genre": genre,
        "status": "ok",
        "seeds": seeds,
        "lead_patterns": lead_patterns,
        "note_count": note_count,
        "phrase_count": phrase_count,
        "qa_pair_count": qa_pair_count,
        "ornament_only_patterns": ornament_only,
        "insufficient_phrases": insuff,
        "constant_contour_phrases": const_c,
        "active_bass_lead_steps": sum(r["parallel"]["all_lead_steps"] for r in seed_vals),
        "both_move_steps": sum(r["parallel"]["both_move_steps"] for r in seed_vals),
        "harmonic_support_both_move_steps": sum(
            r["parallel"]["harmonic_support_both_move_steps"] for r in seed_vals
        ),
        "bar_both_move_steps": sum(r["parallel"]["bar_both_move_steps"] for r in seed_vals),
        "longest_rest_beats": _agg(pat_rests),
        "phrase_end_rest_beats": _agg(pat_ph_rests),
        "sounding_fraction": _agg(pat_soundings),
        "rhythm_onset_return": _agg(pat_onsets),
        "rhythm_duration_return": _agg(pat_durs),
        "contour_return": _agg(pat_contours),
        "exact_transposition_frac": _agg(pat_ex_t),
        "diatonic_transposition_frac": _agg(pat_dia_t),
        "same_contour_only_frac": _agg(pat_same_c),
        "changed_contour_frac": _agg(pat_chg_c),
        "changed_interval_size_frac": _agg(pat_chg_iv),
        "qa_variation_frac": _agg(pat_qa_v),
        "parallel_all_lead_steps": _agg(
            [r["parallel"]["parallel_all_lead_steps"] for r in seed_vals]
        ),
        "parallel_simultaneous_active": _agg(
            [r["parallel"]["parallel_simultaneous_active"] for r in seed_vals]
        ),
        "parallel_harmonic_support_active": _agg(
            [r["parallel"]["parallel_harmonic_support_active"] for r in seed_vals]
        ),
        "parallel_bar_onset_boundary": _agg(
            [r["parallel"]["parallel_bar_onset_boundary"] for r in seed_vals]
        ),
        "parallel_perfect_frac": _agg([r["parallel"]["parallel_perfect_frac"] for r in seed_vals]),
        "in_key_ok": all(r["invariants"]["in_key_ok"] for r in seed_vals),
        "in_range_ok": all(r["invariants"]["in_range_ok"] for r in seed_vals),
        "held_clashes": sum(r["invariants"]["held_clashes"] for r in seed_vals),
        "deterministic_ok": deterministic_ok,
    }


def _git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except OSError:
        return "unknown"


def _parse_seeds(spec: str) -> list[int]:
    if "-" in spec:
        a, b = spec.split("-", 1)
        return list(range(int(a), int(b) + 1))
    return [int(x.strip()) for x in spec.split(",") if x.strip()]


def _fmt(v: float | None, width: int = 5) -> str:
    return f"{'N/A':>{width}}" if v is None else f"{v:>{width}.2f}"


def measure_all(seeds: list[int], length: str = "short") -> dict[str, Any]:
    genres_out = {g: measure_genre(g, seeds, length=length) for g in sorted(GENRES)}
    active = [r for r in genres_out.values() if r["status"] == "ok"]
    na_genres = [g for g, r in genres_out.items() if r["status"] != "ok"]
    under_02 = [
        g
        for g, r in genres_out.items()
        if r["longest_rest_beats"]["median"] is not None and r["longest_rest_beats"]["median"] < 0.2
    ]
    p_all_vals = [
        r["parallel_all_lead_steps"]["median"]
        for r in active
        if r["parallel_all_lead_steps"]["median"] is not None
    ]
    p_act_vals = [
        r["parallel_simultaneous_active"]["median"]
        for r in active
        if r["parallel_simultaneous_active"]["median"] is not None
    ]
    p_hs_vals = [
        r["parallel_harmonic_support_active"]["median"]
        for r in active
        if r["parallel_harmonic_support_active"]["median"] is not None
    ]
    return {
        "meta": {
            "head": _git_head(),
            "seeds": seeds,
            "length": length,
            "total_genres": len(GENRES),
            "measured_lead_genres": len(active),
            "na_lead_genres": na_genres,
            "ornament_max_dur": ORNAMENT_MAX_DUR,
            "humanize_tol": HUMANIZE_TOL,
            "bass_align_tol": BASS_ALIGN_TOL,
        },
        "summary": {
            "genres_longest_rest_under_0_2": len(under_02),
            "median_longest_rest_across_genres": round(
                statistics.median(r["longest_rest_beats"]["median"] for r in active), 4
            ),
            "median_sounding_across_genres": round(
                statistics.median(r["sounding_fraction"]["median"] for r in active), 4
            ),
            "sounding_overlap_genres": len(p_act_vals),
            "median_parallel_all_across_genres": (
                round(statistics.median(p_all_vals), 4) if p_all_vals else None
            ),
            "median_parallel_active_across_genres": (
                round(statistics.median(p_act_vals), 4) if p_act_vals else None
            ),
            "median_parallel_harmonic_support_across_genres": (
                round(statistics.median(p_hs_vals), 4) if p_hs_vals else None
            ),
            "all_in_key": all(r["in_key_ok"] for r in genres_out.values()),
            "all_in_range": all(r["in_range_ok"] for r in genres_out.values()),
            "total_held_clashes": sum(r["held_clashes"] for r in genres_out.values()),
            "all_deterministic": all(r["deterministic_ok"] for r in genres_out.values()),
        },
        "genres": genres_out,
    }


def print_table(report: dict[str, Any]) -> None:
    m = report["meta"]
    s = report["summary"]
    print(
        f"HEAD={m['head']} | genres={m['total_genres']} (lead={m['measured_lead_genres']}, "
        f"N/A={','.join(m['na_lead_genres']) or 'none'}) | "
        f"seeds={m['seeds']} | length={m['length']}"
    )
    print(
        f"Summary: rest<0.2b={s['genres_longest_rest_under_0_2']}/{m['measured_lead_genres']} | "
        f"med_rest={s['median_longest_rest_across_genres']:.2f}b | "
        f"med_snd={s['median_sounding_across_genres']:.2f} | "
        f"med_pAll={_fmt(s['median_parallel_all_across_genres'], 4)} | "
        f"med_pAct={_fmt(s['median_parallel_active_across_genres'], 4)} "
        f"(n={s['sounding_overlap_genres']}) | "
        f"med_pHS={_fmt(s['median_parallel_harmonic_support_across_genres'], 4)} | "
        f"key={s['all_in_key']} range={s['all_in_range']} clashes={s['total_held_clashes']} "
        f"det={s['all_deterministic']}"
    )
    print(
        f"{'genre':<15} {'pats':>4} {'maxR':>5} {'phR':>5} {'snd':>5} "
        f"{'rOns':>5} {'cont':>5} {'exT':>5} {'sameC':>5} {'qaVar':>5} "
        f"{'nBth':>4} {'pAll':>5} {'pAct':>5} {'pHS':>5} {'pBar':>5}"
    )
    for g, r in sorted(report["genres"].items()):
        if r["status"] != "ok":
            print(
                f"{g:<15} {r['lead_patterns']:>4}   "
                f"{r['status']} (notes={r['note_count']}, phrases={r['phrase_count']})"
            )
            continue
        print(
            f"{g:<15} {r['lead_patterns']:>4} "
            f"{_fmt(r['longest_rest_beats']['median'])} "
            f"{_fmt(r['phrase_end_rest_beats']['median'])} "
            f"{_fmt(r['sounding_fraction']['median'])} "
            f"{_fmt(r['rhythm_onset_return']['median'])} "
            f"{_fmt(r['contour_return']['median'])} "
            f"{_fmt(r['exact_transposition_frac']['median'])} "
            f"{_fmt(r['same_contour_only_frac']['median'])} "
            f"{_fmt(r['qa_variation_frac']['median'])} "
            f"{r['both_move_steps']:>4} "
            f"{_fmt(r['parallel_all_lead_steps']['median'])} "
            f"{_fmt(r['parallel_simultaneous_active']['median'])} "
            f"{_fmt(r['parallel_harmonic_support_active']['median'])} "
            f"{_fmt(r['parallel_bar_onset_boundary']['median'])}"
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Measure lead phrasing across all FL-MCP genres.")
    ap.add_argument("--seeds", default="1-6", help="Seed range (e.g. 1-6) or comma list")
    ap.add_argument("--length", default="short", choices=("sketch", "short", "full"))
    ap.add_argument("--json", dest="json_out", type=Path, default=None, help="Write JSON report")
    args = ap.parse_args(argv)
    report = measure_all(_parse_seeds(args.seeds), length=args.length)
    print_table(report)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
