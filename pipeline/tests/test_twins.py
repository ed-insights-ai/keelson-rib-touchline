"""A misread non-conference side is re-pointed only when the other
programme's own page proves it: one candidate, same day, same score."""

from __future__ import annotations

import json
from pathlib import Path

from src.twins import SeasonIndex, repoint_by_twins, season_index


def _row(
    owner: str, n: int, date: str, home: str, away: str, hs=None, as_=None, **extra
):
    row = {
        "id": f"sidearm:{owner}:{n}",
        "date": date,
        "home": home,
        "away": away,
        "status": "final" if hs is not None else "scheduled",
        **extra,
    }
    if hs is not None:
        row["home_score"], row["away_score"] = hs, as_
    return row


def _doc(members: list[str], rows: list[dict]) -> dict:
    return {"programmes": [{"slug": s} for s in members], "fixtures": rows}


A10 = _doc(
    ["loyola-chicago", "dayton"],
    [
        _row("loyola-chicago", 1, "2026-08-20", "green-bay", "loyola-chicago", 0, 2),
        _row("loyola-chicago", 2, "2026-09-13", "uic", "loyola-chicago", 1, 0),
    ],
)
PATRIOT = _doc(
    ["loyola-maryland"],
    [_row("loyola-maryland", 1, "2026-08-28", "syracuse", "loyola-maryland", 2, 0)],
)
ACC = _doc(
    ["miami"],
    [_row("miami", 1, "2026-08-20", "little-rock", "miami", 0, 3)],
)
MAC = _doc(
    ["miami-ohio"],
    [_row("miami-ohio", 1, "2026-08-20", "miami-ohio", "morehead-state", 2, 1)],
)
UNCOLLECTED = {"programmes": [{"slug": "quiet"}], "fixtures": []}


def _index(*docs: dict) -> SeasonIndex:
    return SeasonIndex(docs)


def test_a_stranger_takes_the_programme_whose_page_lists_the_match() -> None:
    rows = [_row("green-bay", 1, "2026-08-20", "green-bay", "loyola", 0, 2)]
    changes = repoint_by_twins(rows, {"green-bay"}, _index(A10, PATRIOT))
    assert rows[0]["away"] == "loyola-chicago"
    assert [(c.was, c.now, c.proof) for c in changes] == [
        ("loyola", "loyola-chicago", "sidearm:loyola-chicago:1")
    ]
    assert "loyola-chicago's own page" in changes[0].line()


def test_a_wrong_programme_whose_page_has_no_such_match_is_re_pointed() -> None:
    rows = [_row("little-rock", 1, "2026-08-20", "little-rock", "miami-ohio", 0, 3)]
    repoint_by_twins(rows, {"little-rock"}, _index(ACC, MAC))
    assert rows[0]["away"] == "miami"


def test_a_side_its_own_page_confirms_stands() -> None:
    rows = [
        _row("morehead-state", 1, "2026-08-20", "miami-ohio", "morehead-state", 2, 1)
    ]
    assert repoint_by_twins(rows, {"morehead-state"}, _index(ACC, MAC)) == []
    assert rows[0]["home"] == "miami-ohio"


def test_nothing_moves_without_proof() -> None:
    cases = [
        # a different score
        _row("green-bay", 1, "2026-08-20", "green-bay", "loyola", 1, 2),
        # another day
        _row("green-bay", 2, "2026-08-21", "green-bay", "loyola", 0, 2),
        # not played yet
        _row("green-bay", 3, "2026-08-20", "green-bay", "loyola"),
        # an exhibition
        _row(
            "green-bay",
            4,
            "2026-08-20",
            "green-bay",
            "loyola",
            0,
            2,
            match_type="exhibition",
        ),
    ]
    for row in cases:
        rows = [row]
        assert repoint_by_twins(rows, {"green-bay"}, _index(A10)) == [], row
        assert row["away"] == "loyola"


def test_two_candidates_stay_as_read_and_an_uncollected_programme_yields() -> None:
    twin = _doc(
        ["loyola-maryland"],
        [
            _row(
                "loyola-maryland", 9, "2026-08-20", "green-bay", "loyola-maryland", 0, 2
            )
        ],
    )
    rows = [_row("green-bay", 1, "2026-08-20", "green-bay", "loyola", 0, 2)]
    assert repoint_by_twins(rows, {"green-bay"}, _index(A10, twin)) == []
    # A programme whose page was not collected holds nothing against the
    # page that lists the match: Centenary (La.) for Centenary (N.J.).
    rows = [_row("green-bay", 1, "2026-08-20", "green-bay", "quiet", 0, 2)]
    assert [
        c.now for c in repoint_by_twins(rows, {"green-bay"}, _index(A10, UNCOLLECTED))
    ] == ["loyola-chicago"]
    # With no page listing it, the uncollected programme's side stands.
    rows = [_row("green-bay", 1, "2026-08-21", "green-bay", "quiet", 0, 2)]
    assert repoint_by_twins(rows, {"green-bay"}, _index(A10, UNCOLLECTED)) == []
    assert rows[0]["away"] == "quiet"


def test_conference_sides_and_rows_another_member_owns_are_untouched() -> None:
    rows = [
        _row("green-bay", 1, "2026-08-20", "green-bay", "milwaukee", 0, 2),
        _row("milwaukee", 1, "2026-08-20", "green-bay", "loyola", 0, 2),
    ]
    assert repoint_by_twins(rows, {"green-bay", "milwaukee"}, _index(A10)) == []


def test_the_owner_already_holding_the_match_is_not_duplicated() -> None:
    rows = [
        _row("green-bay", 1, "2026-08-20", "green-bay", "loyola", 0, 2),
        _row("green-bay", 2, "2026-08-20", "green-bay", "loyola-chicago", 0, 2),
    ]
    assert repoint_by_twins(rows, {"green-bay"}, _index(A10)) == []


def test_the_index_reads_the_sibling_files_only(tmp_path: Path) -> None:
    fixtures = tmp_path / "data" / "fixtures"
    fixtures.mkdir(parents=True)
    (fixtures / "2026-men-a10.json").write_text(json.dumps(A10))
    (fixtures / "2026-men-horizon.json").write_text(
        json.dumps(
            _doc(
                ["green-bay"],
                [_row("green-bay", 1, "2026-08-20", "green-bay", "x", 0, 2)],
            )
        )
    )
    (fixtures / "2026-women-acc.json").write_text(json.dumps(ACC))
    (fixtures / "2025-men-a10.json").write_text("not json")
    index = season_index(fixtures, "2026-men-horizon")
    assert set(index.own) == {"loyola-chicago"}
    assert "green-bay" not in index.programmes


def test_a_shootout_winner_follows_the_re_pointed_side() -> None:
    twin = _doc(
        ["loyola-chicago"],
        [_row("loyola-chicago", 1, "2026-11-01", "green-bay", "loyola-chicago", 1, 1)],
    )
    row = _row("green-bay", 1, "2026-11-01", "green-bay", "loyola", 1, 1)
    row["shootout"] = {"winner": "loyola", "home": 3, "away": 4}
    repoint_by_twins([row], {"green-bay"}, _index(twin))
    assert row["away"] == "loyola-chicago"
    assert row["shootout"] == {"winner": "loyola-chicago", "home": 3, "away": 4}


def test_a_conference_opponent_misread_takes_the_member_whose_page_lists_it() -> None:
    # Two Concordias in one conference: "Concordia" on Benedictine's page
    # mints a stranger; Concordia Wisconsin's own row in the same collect
    # proves which one played.
    rows = [
        _row("benedictine", 1, "2026-09-16", "benedictine", "concordia", 2, 1),
        _row(
            "concordia-wisconsin",
            7,
            "2026-09-16",
            "benedictine",
            "concordia-wisconsin",
            2,
            1,
        ),
        _row("concordia-chicago", 3, "2026-09-16", "concordia-chicago", "aurora", 1, 0),
    ]
    members = {"benedictine", "concordia-wisconsin", "concordia-chicago"}
    changes = repoint_by_twins(rows, members, _index())
    assert rows[0]["away"] == "concordia-wisconsin"
    assert [(c.was, c.now, c.proof) for c in changes] == [
        ("concordia", "concordia-wisconsin", "sidearm:concordia-wisconsin:7")
    ]


def test_a_conference_twin_needs_the_same_score_and_one_candidate() -> None:
    rows = [
        _row("benedictine", 1, "2026-09-16", "benedictine", "concordia", 2, 1),
        _row(
            "concordia-wisconsin",
            7,
            "2026-09-16",
            "benedictine",
            "concordia-wisconsin",
            3,
            1,
        ),
    ]
    assert (
        repoint_by_twins(rows, {"benedictine", "concordia-wisconsin"}, _index()) == []
    )
    assert rows[0]["away"] == "concordia"
    rows = [
        _row("benedictine", 1, "2026-09-16", "benedictine", "concordia", 2, 1),
        _row(
            "concordia-wisconsin",
            7,
            "2026-09-16",
            "benedictine",
            "concordia-wisconsin",
            2,
            1,
        ),
        _row(
            "concordia-chicago",
            3,
            "2026-09-16",
            "benedictine",
            "concordia-chicago",
            2,
            1,
        ),
    ]
    members = {"benedictine", "concordia-wisconsin", "concordia-chicago"}
    assert repoint_by_twins(rows, members, _index()) == []
    assert rows[0]["away"] == "concordia"


def _write(fixtures: Path, name: str, document: dict) -> None:
    (fixtures / name).write_text(json.dumps(document, indent=2) + "\n")


def test_settle_home_re_points_a_file_collected_before_its_proof(
    tmp_path: Path,
) -> None:
    # VCU's file was collected before Penn's existed, so its rank-labelled
    # side never met Penn's own row; the home-wide pass joins them.
    from src.twins import settle_home

    fixtures = tmp_path / "data" / "fixtures"
    fixtures.mkdir(parents=True)
    a10 = _doc(["vcu"], [_row("vcu", 1, "2025-09-12", "rv-nr-penn", "vcu", 0, 1)])
    ivy = _doc(["penn"], [_row("penn", 2, "2025-09-12", "penn", "vcu", 0, 1)])
    _write(fixtures, "2025-men-a10.json", a10)
    _write(fixtures, "2025-men-ivy.json", ivy)
    _write(fixtures, "2025-women-a10.json", a10)  # another gender: no proof there
    before = (fixtures / "2025-men-ivy.json").read_bytes()

    assert [s.change.now for s in settle_home(fixtures, write=False)] == ["penn"]
    assert "rv-nr-penn" in (fixtures / "2025-men-a10.json").read_text()

    settled = settle_home(fixtures, [2025])
    assert [(s.file, s.change.was, s.change.now) for s in settled] == [
        ("2025-men-a10.json", "rv-nr-penn", "penn")
    ]
    row = json.loads((fixtures / "2025-men-a10.json").read_text())["fixtures"][0]
    assert row["home"] == "penn"
    assert (fixtures / "2025-men-ivy.json").read_bytes() == before
    assert "rv-nr-penn" in (fixtures / "2025-women-a10.json").read_text()
    # Settled files are stable, and another season is never read.
    assert settle_home(fixtures) == []
    assert settle_home(fixtures, [2024]) == []


def test_a_forfeit_either_page_marks_is_borrowed_by_its_twin() -> None:
    from src.twins import borrow_forfeits

    yeshiva = _doc(
        ["yeshiva"],
        [_row("yeshiva", 1, "2026-09-04", "yeshiva", "york-ny", 1, 0, forfeit="home")],
    )
    york = _row("york-ny", 7, "2026-09-04", "yeshiva", "york-ny", 1, 0)
    lines = borrow_forfeits([york], [yeshiva])
    assert york["forfeit"] == "home" and len(lines) == 1
    assert "awarded to yeshiva" in lines[0]
    # Home and away swapped on the other page: the mark follows the slug.
    swapped = _row("york-ny", 8, "2026-09-04", "york-ny", "yeshiva", 0, 1)
    borrow_forfeits([swapped], [yeshiva])
    assert swapped["forfeit"] == "away"


def test_a_forfeit_is_not_borrowed_against_a_different_score_or_own_text() -> None:
    from src.twins import borrow_forfeits

    yeshiva = _doc(
        ["yeshiva"],
        [_row("yeshiva", 1, "2026-09-04", "yeshiva", "york-ny", 1, 0, forfeit="home")],
    )
    other_score = _row("york-ny", 7, "2026-09-04", "yeshiva", "york-ny", 2, 0)
    own_text = _row(
        "york-ny", 7, "2026-09-04", "yeshiva", "york-ny", 1, 0, forfeit="away"
    )
    not_played = _row("york-ny", 7, "2026-09-04", "yeshiva", "york-ny")
    assert borrow_forfeits([other_score, own_text, not_played], [yeshiva]) == []
    assert "forfeit" not in other_score and own_text["forfeit"] == "away"


def test_settle_home_carries_a_forfeit_across_files(tmp_path: Path) -> None:
    from src.twins import settle_home

    fixtures = tmp_path / "data" / "fixtures"
    fixtures.mkdir(parents=True)
    skyline = _doc(
        ["yeshiva"],
        [_row("yeshiva", 1, "2026-09-04", "yeshiva", "york-ny", 1, 0, forfeit="home")],
    )
    cunyac = _doc(
        ["york-ny"], [_row("york-ny", 7, "2026-09-04", "yeshiva", "york-ny", 1, 0)]
    )
    _write(fixtures, "2026-men-cunyac.json", cunyac)
    _write(fixtures, "2026-men-skyline.json", skyline)
    settled = settle_home(fixtures)
    assert [s.file for s in settled] == ["2026-men-cunyac.json"]
    assert "forfeit borrowed" in settled[0].line()
    row = json.loads((fixtures / "2026-men-cunyac.json").read_text())["fixtures"][0]
    assert row["forfeit"] == "home"
    assert settle_home(fixtures) == []


def test_settle_home_never_re_points_to_a_member_of_the_same_file(
    tmp_path: Path,
) -> None:
    # Benedictine's misread conference opponent: the member's own row is in
    # the same file, and re-pointing without the collector's dedupe would
    # leave the match on two rows. The next collect of the conference settles it.
    from src.twins import settle_home

    fixtures = tmp_path / "data" / "fixtures"
    fixtures.mkdir(parents=True)
    nacc = _doc(
        ["benedictine", "concordia-wisconsin"],
        [
            _row("benedictine", 1, "2026-09-16", "benedictine", "concordia", 2, 1),
            _row(
                "concordia-wisconsin",
                7,
                "2026-09-16",
                "benedictine",
                "concordia-wisconsin",
                2,
                1,
            ),
        ],
    )
    _write(fixtures, "2026-men-nacc.json", nacc)
    assert settle_home(fixtures) == []


def test_settle_home_with_the_fold_joins_a_same_file_double_and_its_box_score(
    tmp_path: Path,
) -> None:
    # Harding's page printed "Okla. Baptist"; Oklahoma Baptist's own row is in
    # the same file. With the collector's dedupe the two rows become one, and
    # the folded row's box score stands under the kept row's id.
    from scripts.collect_board import _dedupe_fixtures
    from src.twins import settle_home

    fixtures = tmp_path / "data" / "fixtures"
    matches = tmp_path / "data" / "matches"
    fixtures.mkdir(parents=True)
    matches.mkdir()
    gac = _doc(
        ["harding", "oklahoma-baptist"],
        [
            _row("harding", 1, "2024-10-12", "harding", "okla-baptist", 4, 1),
            _row(
                "oklahoma-baptist", 2, "2024-10-12", "harding", "oklahoma-baptist", 4, 1
            ),
        ],
    )
    _write(fixtures, "2024-women-gac.json", gac)
    _write(matches, "2024-women-gac.json", {"matches": {"sidearm:harding:1": {"n": 1}}})

    settled = settle_home(fixtures, fold=_dedupe_fixtures)
    assert [s.line().split(": ", 1)[1].split(" ")[0] for s in settled] == [
        "twin:",
        "folded",
    ]
    rows = json.loads((fixtures / "2024-women-gac.json").read_text())["fixtures"]
    assert len(rows) == 1 and {rows[0]["home"], rows[0]["away"]} == {
        "harding",
        "oklahoma-baptist",
    }
    kept = rows[0]["id"]
    box = json.loads((matches / "2024-women-gac.json").read_text())["matches"]
    assert list(box) == [kept] and box[kept] == {"n": 1}
    assert settle_home(fixtures, fold=_dedupe_fixtures) == []


def test_a_folded_box_score_follows_the_kept_rows_orientation_and_gaps_follow(
    tmp_path: Path,
) -> None:
    # Each page lists itself home (a neutral site). The dedupe keeps the
    # member's row, so the moved box's home_index must name the same team
    # through the kept row, and the kept row's gap closes.
    from scripts.collect_board import _dedupe_fixtures
    from src.twins import settle_home

    fixtures = tmp_path / "data" / "fixtures"
    matches = tmp_path / "data" / "matches"
    fixtures.mkdir(parents=True)
    matches.mkdir()
    gac = _doc(
        ["harding", "oklahoma-baptist"],
        [
            _row(
                "harding", 1, "2024-10-12", "harding", "okla-baptist", 4, 1, venue="x"
            ),
            _row(
                "oklahoma-baptist",
                2,
                "2024-10-12",
                "oklahoma-baptist",
                "harding",
                1,
                4,
                venue="x",
                time="19:00",
            ),
        ],
    )
    _write(fixtures, "2024-women-gac.json", gac)
    box = {
        "teams": [
            {"name": "Harding", "score": 4},
            {"name": "Oklahoma Baptist", "score": 1},
        ],
        "home_index": 0,
    }
    _write(
        matches,
        "2024-women-gac.json",
        {
            "matches": {"sidearm:harding:1": box},
            "missing": {"sidearm:oklahoma-baptist:2": "no box-score link"},
        },
    )

    settle_home(fixtures, fold=_dedupe_fixtures)
    rows = json.loads((fixtures / "2024-women-gac.json").read_text())["fixtures"]
    assert [row["id"] for row in rows] == ["sidearm:oklahoma-baptist:2"]
    document = json.loads((matches / "2024-women-gac.json").read_text())
    moved = document["matches"]["sidearm:oklahoma-baptist:2"]
    home = moved["teams"][moved["home_index"]]["name"]
    assert home == "Oklahoma Baptist" and rows[0]["home"] == "oklahoma-baptist"
    assert document["missing"] == {}


def test_a_moved_box_with_no_known_home_side_stays_unknown(tmp_path: Path) -> None:
    from src.twins import _move_matches

    path = tmp_path / "m.json"
    path.write_text(json.dumps({"matches": {"a": {"teams": []}}}))
    _move_matches(path, {"a": ("b", "x")}, [{"id": "b", "home": "y"}])
    assert json.loads(path.read_text())["matches"] == {"b": {"teams": []}}
