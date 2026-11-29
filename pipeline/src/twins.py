"""Re-point a misread non-conference opponent to the programme whose own page
proves it.

A match between two collected programmes is published twice, once on each
school's schedule, and each page names its own school exactly. Opponent text
is the weak half: "Loyola" on Green Bay's page is Loyola Chicago, on
Syracuse's it is Loyola Maryland, and "Miami" on Little Rock's page is the
ACC's Miami while the name rules read the MAC's. The name rules decline to
guess (``sidearm_live._resolved_slug``), so such a side mints a stranger or
lands on the wrong programme, and the two sightings of one match never meet:
every reader that folds the whole division counts the match twice.

This pass settles a side by the other page instead of by spelling. For each
final, scored, non-exhibition fixture a member of the file owns against a
non-member, it looks in the season's OTHER fixture files of the same data
home (the same level and gender):

* the side stands when its programme's own page lists the owner that day;
* otherwise, and also when that programme's page was not collected, when exactly one other collected programme's own page lists a
  final against the owner on that date with the same score from the owner's
  side, the side is that programme.

The same holds inside the collect itself: a conference opponent printed in
a spelling the name rules cannot place ("Concordia" where two Concordias are
members, "City College of New York" read by token subset as NYU) is the
member whose own page, collected in this same run, lists that final against
the owner on that date with the same score. A Division III conference filed
such games twice, once under the member and once under the stranger.

Anything short of that is left exactly as the name rules read it: no twin,
two candidates, a score that differs, a match not yet played. The result is
a pure function of the files, and every re-pointing is returned for the run
log, naming the printed slug, the programme and the proving fixture.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Repoint:
    fixture_id: str
    owner: str
    date: str
    side: str  # "home" or "away"
    was: str
    now: str
    proof: str  # the twin's fixture id

    def line(self) -> str:
        return (
            f"twin: {self.fixture_id} {self.date} {self.side} {self.was!r} -> "
            f"{self.now} ({self.now}'s own page, {self.proof}, lists {self.owner} "
            "that day with the same score)"
        )


def _owner(fixture: Mapping[str, object]) -> str | None:
    parts = str(fixture.get("id", "")).split(":")
    return parts[1] if len(parts) >= 3 and parts[1] else None


def _played(fixture: Mapping[str, object]) -> bool:
    return (
        fixture.get("status") == "final"
        and fixture.get("match_type") != "exhibition"
        and isinstance(fixture.get("home_score"), int)
        and isinstance(fixture.get("away_score"), int)
    )


def _score_for(fixture: Mapping[str, object], team: str) -> tuple[int, int]:
    home, away = int(fixture["home_score"]), int(fixture["away_score"])  # type: ignore[arg-type]
    return (home, away) if fixture.get("home") == team else (away, home)


def _members(document: Mapping[str, object]) -> set[str]:
    out: set[str] = set()
    for programme in document.get("programmes") or ():
        if isinstance(programme, Mapping) and programme.get("slug"):
            out.add(str(programme["slug"]))
        elif isinstance(programme, str):
            out.add(programme)
    return out


class SeasonIndex:
    """The other files of one season and gender, by programme."""

    def __init__(self, others: Iterable[Mapping[str, object]]) -> None:
        # programme -> the fixtures its own page published (id owner == slug)
        self.own: dict[str, list[Mapping[str, object]]] = defaultdict(list)
        # every programme some other file lists as a member
        self.programmes: set[str] = set()
        for document in others:
            members = _members(document)
            self.programmes |= members
            for fixture in document.get("fixtures") or ():
                if not isinstance(fixture, Mapping):
                    continue
                owner = _owner(fixture)
                if owner in members:
                    self.own[owner].append(fixture)

    def lists(self, programme: str, team: str, date: str) -> list[Mapping[str, object]]:
        return [
            fixture
            for fixture in self.own.get(programme, ())
            if fixture.get("date") == date
            and {fixture.get("home"), fixture.get("away")} == {programme, team}
        ]


def repoint_by_twins(
    fixtures: Sequence[dict[str, object]],
    members: set[str],
    index: SeasonIndex,
    *,
    within: bool = True,
) -> list[Repoint]:
    """Re-point, in place, each side the other programme's page proves.

    ``within=False`` reads the sibling files only, never a member of this
    file: the home-wide settle writes no dedupe, so a side re-pointed to a
    member would leave that match on two rows of one file."""
    changes: list[Repoint] = []
    # The members' own rows from this very collect: a conference opponent's
    # own page proves a side as well as a sibling file's does.
    collected = SeasonIndex([{"programmes": sorted(members), "fixtures": fixtures}])
    for fixture in fixtures:
        owner = _owner(fixture)
        if owner not in members or not _played(fixture):
            continue
        if fixture.get("home") == owner:
            side = "away"
        elif fixture.get("away") == owner:
            side = "home"
        else:
            continue
        printed = str(fixture.get(side) or "")
        if not printed or printed in members:
            continue
        # A programme whose page was not collected cannot hold the side, but
        # another page can still prove it: Centenary (La.)'s 2025 and 2026
        # pages 404, and 35 Division III rows Centenary (N.J.)'s own page
        # lists stood under it (measured Nov 29 2026; the same replay moved
        # nothing in Division I or II).
        if printed in index.own and index.lists(printed, owner, str(fixture["date"])):
            continue
        date = str(fixture["date"])
        score = _score_for(fixture, owner)
        candidates: list[tuple[str, Mapping[str, object]]] = []
        for source in (index, collected) if within else (index,):
            for programme in source.own:
                if programme in (owner, printed):
                    continue
                if (source is index) == (programme in members):
                    continue
                for twin in source.lists(programme, owner, date):
                    if _played(twin) and _score_for(twin, owner) == score:
                        candidates.append((programme, twin))
                        break
        if len(candidates) != 1:
            continue
        chosen, twin = candidates[0]
        if any(
            other is not fixture
            and _owner(other) == owner
            and other.get("date") == date
            and chosen in (other.get("home"), other.get("away"))
            for other in fixtures
        ):
            continue
        fixture[side] = chosen
        shootout = fixture.get("shootout")
        if isinstance(shootout, dict) and shootout.get("winner") == printed:
            shootout["winner"] = chosen
        changes.append(
            Repoint(
                fixture_id=str(fixture.get("id")),
                owner=owner,
                date=date,
                side=side,
                was=printed,
                now=chosen,
                proof=str(twin.get("id")),
            )
        )
    return changes


def _pair_key(fixture: Mapping[str, object]) -> tuple[str, str, str]:
    pair = sorted((str(fixture.get("home")), str(fixture.get("away"))))
    return (str(fixture.get("date")), pair[0], pair[1])


def _awarded(fixture: Mapping[str, object]) -> str | None:
    side = fixture.get("forfeit")
    if side in ("home", "away"):
        return str(fixture.get(side))
    return None


def borrow_forfeits(
    fixtures: Sequence[dict[str, object]],
    others: Iterable[Mapping[str, object]],
) -> list[str]:
    """Mark a forfeit on each played row whose twin in another file marks one.

    A forfeit is a property of the match: when either school's page says so,
    the match is a forfeit for both (Daniel, Nov 29 2026, after Yeshiva's page
    marked the Sept 4 2026 match with York (N.Y.) a forfeit and York's did
    not, so the site and the desk disagreed about one goal). The twin is the
    row of another file with the same date and pair and the same score; the
    mark names the side by slug, so a twin filed with home and away swapped
    reads the same. Own text wins: a row that already carries ``forfeit`` is
    never touched. Mutates in place; one log line per mark borrowed.
    """
    marked: dict[tuple[str, str, str], tuple[str, Mapping[str, object]]] = {}
    for document in others:
        for row in document.get("fixtures") or ():
            if isinstance(row, Mapping) and _played_or_forfeit(row):
                awarded = _awarded(row)
                if awarded is not None:
                    marked.setdefault(_pair_key(row), (awarded, row))
    lines: list[str] = []
    if not marked:
        return lines
    for fixture in fixtures:
        if "forfeit" in fixture or not _played_or_forfeit(fixture):
            continue
        found = marked.get(_pair_key(fixture))
        if found is None:
            continue
        awarded, twin = found
        if _score_for(fixture, awarded) != _score_for(twin, awarded):
            continue
        if awarded == fixture.get("home"):
            fixture["forfeit"] = "home"
        elif awarded == fixture.get("away"):
            fixture["forfeit"] = "away"
        else:
            continue
        lines.append(
            f"forfeit borrowed: {fixture.get('id')} {fixture.get('date')} "
            f"{fixture.get('home')} v {fixture.get('away')}, awarded to {awarded} "
            f"by {twin.get('id')}"
        )
    return lines


def _played_or_forfeit(fixture: Mapping[str, object]) -> bool:
    return (
        fixture.get("status") == "final"
        and isinstance(fixture.get("home_score"), int)
        and isinstance(fixture.get("away_score"), int)
    )


def sibling_documents(
    fixtures_dir: Path, season_key: str
) -> list[Mapping[str, object]]:
    """``fixtures_dir``'s other files of ``season_key``'s season and gender
    (``<season>-<gender>-<conference>``), parsed; unreadable ones skipped."""
    season, gender, _ = season_key.split("-", 2)
    others: list[Mapping[str, object]] = []
    for path in sorted(fixtures_dir.glob(f"{season}-{gender}-*.json")):
        if path.stem == season_key:
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(document, Mapping):
            others.append(document)
    return others


def season_index(fixtures_dir: Path, season_key: str) -> SeasonIndex:
    """The index of ``fixtures_dir``'s other files of ``season_key``'s season
    and gender (``<season>-<gender>-<conference>``)."""
    return SeasonIndex(sibling_documents(fixtures_dir, season_key))


@dataclass(frozen=True)
class Folded:
    dropped: str  # the row folded away
    kept: str  # the row that now stands for the match
    date: str

    def line(self) -> str:
        return f"folded {self.dropped} into {self.kept} ({self.date})"


@dataclass(frozen=True)
class Settled:
    file: str  # the season file's name
    change: (
        Repoint | Folded | str
    )  # a re-pointing, a fold, or a borrowed forfeit's log line

    def line(self) -> str:
        text = self.change if isinstance(self.change, str) else self.change.line()
        return f"{self.file}: {text}"


def settle_home(
    fixtures_dir: Path,
    seasons: Iterable[int] | None = None,
    *,
    write: bool = True,
    fold: Fold | None = None,
) -> list[Settled]:
    """Run the twin pass, and the forfeit borrow, over every season file of
    ``fixtures_dir`` against all its siblings, until nothing moves, and write
    the files that changed.

    The collect runs the pass only over the file it is writing, against the
    siblings as they stood then. A conference collected before the
    conference whose page proves its side keeps the misread until it is
    collected again, so every reader that folds the division counts that
    match twice (measured Nov 29 2026: 102 doubles in Division III 2025, 22
    in Division I 2025; this pass settled 84 and all 22). The pass is
    a pure function of the files: the same files give the same answer, and
    a settled file is stable under its next collect.

    With ``fold`` (the collect's same-match dedupe), a side may also settle
    on a member of its own file, as the collect does, and the file is then
    folded: the match's two rows become one, and the dropped row's box score
    moves to the kept row's id when that id has none (``data/matches/`` of
    the same name). Without it, the pass never re-points to a member.
    """
    wanted = None if seasons is None else {str(s) for s in seasons}
    cells: dict[tuple[str, str], dict[str, dict[str, object]]] = defaultdict(dict)
    for path in sorted(fixtures_dir.glob("*.json")):
        parts = path.stem.split("-", 2)
        if len(parts) < 3 or (wanted is not None and parts[0] not in wanted):
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(document, dict) and isinstance(document.get("fixtures"), list):
            cells[(parts[0], parts[1])][path.name] = document
    settled: list[Settled] = []
    # file -> dropped row id -> (kept row id, the dropped row's home)
    folds: dict[str, dict[str, tuple[str, str]]] = {}
    for documents in cells.values():
        changed: set[str] = set()
        for _ in range(len(documents) + 1):
            moved = False
            for name, document in documents.items():
                index = SeasonIndex(d for n, d in documents.items() if n != name)
                repointed = repoint_by_twins(
                    document["fixtures"],
                    _members(document),
                    index,
                    within=fold is not None,
                )
                for change in repointed:
                    settled.append(Settled(name, change))
                    changed.add(name)
                    moved = True
                if repointed and fold is not None:
                    for folded in _fold(document, fold, folds.setdefault(name, {})):
                        settled.append(Settled(name, folded))
                others = [d for n, d in documents.items() if n != name]
                for line in borrow_forfeits(document["fixtures"], others):
                    settled.append(Settled(name, line))
                    changed.add(name)
                    moved = True
            if not moved:
                break
        if write:
            for name in sorted(changed):
                path = fixtures_dir / name
                temporary = path.with_name(f".{name}.settle.tmp")
                temporary.write_text(
                    json.dumps(documents[name], indent=2) + "\n", encoding="utf-8"
                )
                temporary.replace(path)
                if folds.get(name):
                    _move_matches(
                        fixtures_dir.parent / "matches" / name,
                        folds[name],
                        documents[name]["fixtures"],
                    )
    return settled


Fold = Callable[[list[dict[str, object]]], tuple[list[dict[str, object]], int]]


def _fold(
    document: dict[str, object], fold: Fold, dropped: dict[str, tuple[str, str]]
) -> list[Folded]:
    """Fold ``document``'s rows that now name one match twice; record each
    dropped row's id against the kept row's id and the dropped row's home."""
    before = list(document["fixtures"])  # type: ignore[arg-type]
    after, duplicates = fold(before)
    if not duplicates:
        return []
    kept = {_pair_key(row): str(row.get("id")) for row in after}
    kept_ids = set(kept.values())
    lines = []
    for row in before:
        row_id = str(row.get("id"))
        if row_id in kept_ids:
            continue
        survivor = kept[_pair_key(row)]
        dropped[row_id] = (survivor, str(row.get("home")))
        lines.append(Folded(row_id, survivor, str(row.get("date"))))
    document["fixtures"] = after
    return lines


def _move_matches(
    path: Path,
    dropped: Mapping[str, tuple[str, str]],
    fixtures: Sequence[Mapping[str, object]],
) -> None:
    """Carry the dropped rows' box scores and gaps onto the kept rows.

    A box score moves only to a kept row that has none, with ``home_index``
    flipped when the kept row names the other side home (the readers map
    the index through the row: ``digest._team_slugs``). A dropped row's
    gap goes with it, and a kept row with a box score has no gap."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    matches = document.get("matches") if isinstance(document, dict) else None
    if not isinstance(matches, dict):
        return
    missing = document.get("missing")
    missing = missing if isinstance(missing, dict) else None
    homes = {str(row.get("id")): str(row.get("home")) for row in fixtures}
    for gone, (survivor, home) in dropped.items():
        while survivor in dropped:  # a kept row folded again later
            survivor = dropped[survivor][0]
        record = matches.pop(gone, None)
        reason = missing.pop(gone, None) if missing is not None else None
        if record is not None and survivor not in matches:
            index = record.get("home_index") if isinstance(record, dict) else None
            if home != homes.get(survivor) and index in (0, 1):
                record = dict(record)  # type: ignore[arg-type]
                record["home_index"] = 1 - index  # an unknown side stays unknown
            matches[survivor] = record
        if missing is not None:
            if survivor in matches:
                missing.pop(survivor, None)
            elif reason is not None:
                missing.setdefault(survivor, reason)
    temporary = path.with_name(f".{path.name}.settle.tmp")
    temporary.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
