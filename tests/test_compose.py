"""Musical rules of a composed Plan, checked over every genre."""

import pytest

from fl_mcp import produce
from fl_mcp.music import theory as th
from fl_mcp.music.compose import clashes, compose, song_picks
from fl_mcp.music.genres import GENRES


def chord_pcs(plan, bar):
    per = GENRES[plan.genre].chords.per
    root, iv = th.parse_chord(plan.progression[(bar // per) % len(plan.progression)])
    return [(plan.tonic + root + i) % 12 for i in iv]


def test_a_tone_of_the_chord_never_clashes_with_it():
    major_seventh, dominant = [0, 4, 7, 11], [7, 11, 2, 5]
    assert not any(clashes(p, major_seventh) for p in (60, 64, 67, 71))
    assert not any(clashes(p, dominant) for p in (71, 65))
    assert clashes(65, major_seventh) and clashes(61, [0, 4, 7]) and clashes(66, [0, 4, 7])


def held_lead_clashes(plan):
    """Lead notes on a beat, held a beat or more, against a semitone or tritone of their chord."""
    for pat in plan.patterns:
        lead = sorted(pat.parts["lead"].events, key=lambda e: e.t) if "lead" in pat.parts else []
        for i, e in enumerate(lead):
            end = lead[i + 1].t if i + 1 < len(lead) else pat.bars * 4.0
            on_beat = abs(e.t - round(e.t)) < 0.03 and round(e.t) % 4 == 0
            if on_beat and end - e.t >= 1.0 and clashes(e.p % 12, chord_pcs(plan, int(e.t // 4))):
                yield e


def density_by_kind(plan):
    """Average notes per bar of each section kind, over all its parts."""
    notes, bars = {}, {}
    for section in plan.sections:
        bars[section.kind] = bars.get(section.kind, 0) + section.bars
    for clip in plan.clips:
        pat = plan.patterns[clip.pattern]
        kind = next(s.kind for s in plan.sections if s.bar <= clip.bar < s.bar + s.bars)
        count = sum(len(p.events) for p in pat.parts.values())
        notes[kind] = notes.get(kind, 0.0) + count * clip.bars / pat.bars
    return {kind: notes[kind] / bars[kind] for kind in notes}


def section_patterns(plan):
    """Per section: the pattern indices of its clips in order."""
    return [
        (s.kind, tuple(c.pattern for c in plan.clips if s.bar <= c.bar < s.bar + s.bars))
        for s in plan.sections
    ]


@pytest.mark.parametrize("genre", sorted(GENRES))
@pytest.mark.parametrize("seed", [1, 5])
def test_no_lead_note_is_held_against_a_clash_on_a_beat(genre, seed):
    plan = compose(genre, length="short", seed=seed, mood="dark")
    assert list(held_lead_clashes(plan)) == []


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_a_hook_is_fuller_than_a_verse(genre):
    """Sections must differ: a chorus with no more notes than the verse is no lift."""
    plan = compose(genre, length="full", seed=1, mood="bright")
    density = density_by_kind(plan)
    if "verse" in density and "hook" in density:
        assert density["hook"] > density["verse"], genre


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_the_line_never_leaps_an_octave_and_rarely_a_fifth(genre):
    plan = compose(genre, length="full", seed=2, mood="dark")
    leaps = []
    for pat in plan.patterns:
        lead = sorted(pat.parts["lead"].events, key=lambda e: e.t) if "lead" in pat.parts else []
        leaps += [abs(b.p - a.p) for a, b in zip(lead, lead[1:], strict=False)]
    assert all(d <= 12 for d in leaps), genre
    assert sum(d > 7 for d in leaps) <= 0.05 * max(1, len(leaps)), genre


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_a_later_section_is_not_a_copy_and_a_long_line_does_not_stall(genre):
    plan = compose(genre, length="full", seed=3, mood=None)
    seen = section_patterns(plan)
    for kind in ("verse", "hook", "drop"):
        same = [p for k, p in seen if k == kind]
        assert len(same) == len(set(same)), (genre, kind)
    for s in plan.sections:
        if s.bars <= 8:
            continue
        bars: dict[tuple, int] = {}
        for c in plan.clips:
            pat = plan.patterns[c.pattern]
            if not (s.bar <= c.bar < s.bar + s.bars) or "lead" not in pat.parts:
                continue
            for b in range(pat.bars):
                key = tuple(
                    (round(e.t - b * 4, 2), e.p)
                    for e in pat.parts["lead"].events
                    if b * 4 <= e.t < (b + 1) * 4
                )
                bars[key] = bars.get(key, 0) + 1
        assert max(bars.values(), default=0) <= 4, (genre, s.name)


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_a_section_ends_with_a_snare_or_clap_fill(genre):
    plan = compose(genre, length="full", seed=4, mood=None)
    for s in plan.sections[:-1]:
        last = max((c for c in plan.clips if s.bar <= c.bar < s.bar + s.bars), key=lambda c: c.bar)
        pat = plan.patterns[last.pattern]
        if not any(r in pat.parts for r in ("snare", "clap")):
            continue
        hits = [e.t for r in ("snare", "clap") if r in pat.parts for e in pat.parts[r].events]
        assert any(t >= (pat.bars - 1) * 4 + 3.0 for t in hits), (genre, s.name)


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_forty_seeds_give_twenty_arrangements_and_no_neighbour_repeats(genre):
    g = GENRES[genre]
    family = g.default_scale
    keys = []
    for seed in range(1, 41):
        picks = song_picks(g, seed, family)
        keys.append((g.progressions[family][picks["prog"]], tuple(sorted(picks.items()))))
    assert len(set(keys)) >= 20, genre
    assert all(a != b for a, b in zip(keys, keys[1:], strict=False)), genre


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_the_same_seed_gives_the_same_song(genre):
    first = compose(genre, length="short", seed=7, mood="chill").to_json()
    assert compose(genre, length="short", seed=7, mood="chill").to_json() == first


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_a_hook_says_one_idea_twice_and_comes_to_rest(genre):
    """Four phrases of two bars: idea, answer, idea, answer. A listener keeps what comes back.
    The last note is the root of its chord, or its fifth where the root is a leap away."""
    plan = compose(genre, length="full", seed=4)
    hooks = [
        pat
        for kind, name in {(s.kind, s.name) for s in plan.sections}
        for pat in plan.patterns
        if kind in ("hook", "drop") and pat.name.startswith(f"{name} ")
        if pat.bars >= 8 and "lead" in pat.parts
    ]
    for pat in hooks:
        notes = [e for e in pat.parts["lead"].events if e.d >= 0.15 and e.t < 31.9]
        phrases = [[], [], [], []]
        for e in sorted(notes, key=lambda e: e.t):
            phrases[int((e.t + 0.1) // 8)].append(e)
        steps = [[round((e.t + 0.1) % 8 * 4 - 0.4) for e in phrase] for phrase in phrases]
        assert steps[0] == steps[1] == steps[2] == steps[3], (genre, pat.name)
        last = phrases[3][-1]
        root, _, fifth, *_ = chord_pcs(plan, int((last.t + 0.1) // 4))
        assert last.p % 12 in (root, fifth), (genre, pat.name)


@pytest.mark.parametrize("length", ["sketch", "short", "full"])
@pytest.mark.parametrize("genre", sorted(GENRES))
def test_the_low_end_is_out_before_a_drop_and_back_with_it(genre, length):
    plan = compose(genre, length=length, seed=6)
    low = []
    for c in plan.clips:
        for role in ("kick", "bass"):
            part = plan.patterns[c.pattern].parts.get(role)
            low += [(c.bar * 4 + e.t, c.bar * 4 + e.t + e.d) for e in (part.events if part else ())]
    for a, b in zip(plan.sections, plan.sections[1:], strict=False):
        if a.kind != "build":
            continue
        drop = b.bar * 4.0
        assert not [n for n in low if n[0] < drop - 0.1 and n[1] > drop - 7.9], (genre, a.name)
        assert [n for n in low if drop - 0.1 <= n[0] < drop + 4], (genre, b.name)


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_a_second_build_or_drop_is_not_the_first_one_again(genre):
    kinds: dict[str, list[set[str]]] = {}
    for s in GENRES[genre].sections:
        if s.kind in ("build", "drop"):
            kinds.setdefault(s.kind, []).append(set(s.roles))
    for sets in kinds.values():
        assert all(a != b for a, b in zip(sets, sets[1:], strict=False)), genre


@pytest.mark.parametrize("genre", sorted(GENRES))
def test_a_chorus_brings_in_two_parts_that_its_verse_had_not(genre):
    g = GENRES[genre]
    for a, b in zip(g.sections, g.sections[1:], strict=False):
        if a.kind == "verse" and b.kind in ("hook", "drop"):
            new = [r for r in b.roles if r not in a.roles and (r in g.drums or getattr(g, r, None))]
            assert len(new) >= 2, (a.name, b.name, new)


def test_the_last_note_of_a_phrase_stays_on_its_chord():
    plan = compose("trap", seed=9, length="full")
    assert not list(held_lead_clashes(plan))
    for pat in plan.patterns:
        if "lead" in pat.parts and pat.bars == 8:
            last = max(pat.parts["lead"].events, key=lambda e: e.t)
            assert last.p % 12 in chord_pcs(plan, int((last.t + 0.1) // 4)), pat.name


@pytest.mark.parametrize("seed", [0, 2**32, 10**18, 2**64 - 1])
def test_a_plan_of_any_seed_is_found_again(seed, tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path))
    plan = compose("house", seed=seed, length="sketch")
    produce.save_plan(plan)
    assert produce.load_plan(plan.id).seed == seed


def test_a_seed_out_of_range_is_refused():
    for seed in (-1, 2**64):
        with pytest.raises(ValueError, match="seed must be"):
            compose("house", seed=seed)
