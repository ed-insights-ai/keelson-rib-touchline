"""Collect a division's season straight through ``collect-board``: no Keelson
server, no model call.  The GitHub Actions collect workflow
(``.github/workflows/collect.yml``) is its one caller today; at cutover it
replaces the Mac's ``bin/touchline-collect-cadence.sh collect``.

It keeps the cadence's rules exactly, because the parity check compares the
two pipelines' output:

* one season unit (season, gender, conference) per ``collect-board`` call,
  every programme membership resolves for it (``src.membership``, held to
  the cadence's ``bin/resolve-membership.ts`` by the membership parity test);
* a unit whose only diff is the ``collected_at`` stamp is rolled back, not
  committed (``no-change``);
* a unit that would drop a programme HEAD held (it became a named gap) is
  rolled back and counted ``lost``, unless the run accepts the loss;
* a unit whose collect exits non-zero is rolled back and counted ``failed``;
  the other units still run.

The work happens in a *work home*: a slim copy of the target data home (the
marker, the reference mirrors, the coverage manifest and every season file of
the season being collected, which ``collect-board`` reads for sibling
identities), with its own throwaway git repository whose first commit is the
target's state.  Each changed unit is one commit there.  ``land`` replays
those commits onto the target checkout (the data home's ``shadow`` branch in
the pilot), overlaying only the coverage cells each commit changed, so two
jobs collecting different units of one division land cleanly in either
order, and ``land --push`` retries on a moved branch by replaying again.

Parts.  ``collect --parallel N`` splits the units into up to N parts that
share no programme and no host, collects each part in its own copy of the
work home side by side, and replays every part's commits onto the work home,
so a backfill's units do not wait on one another and each host still sees
one request at a time.

Platforms.  PrestoSports refuses GitHub-hosted runners, so a unit with any
PrestoSports member is a ``presto`` unit, collected on the self-hosted runner
with that label; every other unit is ``hosted``.  The split is by unit, never
by programme, because ``collect-board`` writes a unit's season files whole.

Subcommands (``uv run collect-direct <cmd> --help``):

  plan      resolve the units to collect, per division, into plan JSON
  slim      make a work home from a data home
  slugs     print the programmes of a plan's units (for the raw-HTML sync)
  collect   collect a plan's units into a work home, writing the run record
  land      replay a work home's unit commits onto a data-home checkout

Exit codes: 0 done (gaps and rolled-back units are recorded, not failures),
1 a unit failed or was lost (``collect``) or the push never landed
(``land``), 2 the command could not run at all.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from src import membership, paths
from src.config import DEFAULT_CONFIG, load_schools
from src.recipes import PRESTO
from src.twins import Folded, settle_home
from src.wmt import PLATFORM as WMT_PLATFORM
from src.sidearm_live import programme_slug

PLAN_SCHEMA = "touchline.collect-plan/1"
RECORD_SCHEMA = "touchline.collect-record/1"

#: The four board layers, as directories under data/.
BOARD_DIRS = ("fixtures", "rosters", "stats", "matches")
#: Every season-keyed directory a work home carries (errors included, so a
#: unit's errors file travels with it).
SEASON_DIRS = (*BOARD_DIRS, "errors")
COVERAGE = "data/coverage.json"

JOB_HOSTED = "hosted"
JOB_PRESTO = "presto"
JOBS = (JOB_HOSTED, JOB_PRESTO)

RESULT_CHANGED = "changed"
RESULT_NO_CHANGE = "no-change"
RESULT_LOST = "lost"
RESULT_FAILED = "failed"
RESULT_SKIPPED = "skipped"

#: Seconds one unit's collect-board may run before it is killed and the unit
#: counted failed.  collect-board bounds every programme and box score on its
#: own (five minutes each); this only stops a wedged process from eating the
#: job's whole budget.
DEFAULT_UNIT_TIMEOUT = 2400.0
#: A unit is not started with less than this left of --stop-after.
MIN_UNIT_SECONDS = 120.0
#: collect-board workers under the backfill profile (one host each).
BACKFILL_WORKERS = 16
#: A backfill task's budget counts its wait for the host's slot, so it is
#: widened to cover every worker queued on one host at the longest honoured
#: Crawl-delay (60 s), on top of the usual five minutes of network work.
BACKFILL_TASK_BUDGET = 300 + BACKFILL_WORKERS * 60

#: Set in a part's environment under ``collect --parallel``.
PART_ENV = "TOUCHLINE_COLLECT_PART"
#: How ``collect --parallel`` starts each part (the tests swap in a stand-in).
PART_COMMAND = [sys.executable, "-m", "scripts.collect_direct"]

GIT_AUTHOR = ("touchline-collect", "touchline-collect@users.noreply.github.com")


class DirectError(RuntimeError):
    """The command cannot run: named on stderr, exit 2."""


# ── small helpers ────────────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_season(today: datetime | None = None) -> int:
    """The college-soccer season is the calendar year of its fall semester:
    June onward is this year's, January to May still last fall's (the
    cadence's rule)."""
    today = today or datetime.now(timezone.utc)
    return today.year if today.month >= 6 else today.year - 1


def _git(home: Path, *args: str, check: bool = True, **kw: Any) -> str:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", GIT_AUTHOR[0])
    env.setdefault("GIT_AUTHOR_EMAIL", GIT_AUTHOR[1])
    env.setdefault("GIT_COMMITTER_NAME", GIT_AUTHOR[0])
    env.setdefault("GIT_COMMITTER_EMAIL", GIT_AUTHOR[1])
    done = subprocess.run(
        ["git", "-C", str(home), *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        **kw,
    )
    if check and done.returncode != 0:
        raise DirectError(
            f"git {' '.join(args)} in {home} exited {done.returncode}: "
            f"{(done.stderr or done.stdout).strip()}"
        )
    return done.stdout


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _group(title: str) -> None:
    # A part's lines are interleaved with its siblings', so it opens no group.
    if os.environ.get("GITHUB_ACTIONS") == "true" and not os.environ.get(PART_ENV):
        print(f"::group::{title}", flush=True)
    else:
        print(f"── {title}", flush=True)


def _endgroup() -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true" and not os.environ.get(PART_ENV):
        print("::endgroup::", flush=True)


# ── plan ─────────────────────────────────────────────────────────────────────


@dataclass
class Unit:
    conference: str
    gender: str
    programmes: list[str]
    extrapolated: bool
    job: str

    @property
    def key(self) -> str:
        return programme_slug(self.conference)


@dataclass
class DivisionPlan:
    units: list[Unit] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def resolve_levels() -> list[str]:
    """The NCAA levels, one data home each (``src.membership.LEVELS``)."""
    return list(membership.LEVELS)


def _advertised(document: dict[str, Any]) -> list[str]:
    """Every conference the record declares, less the two structural codes."""
    declared = document.get("conferences")
    if not isinstance(declared, list):
        raise DirectError("the membership record declares no conferences list")
    return [
        code
        for code in declared
        if isinstance(code, str) and code not in membership.STRUCTURAL_CODES
    ]


def _windows(document: dict[str, Any], gender: str) -> Iterable[dict[str, Any]]:
    memberships = document.get("memberships")
    if not isinstance(memberships, dict):
        return
    for genders in memberships.values():
        windows = genders.get(gender) if isinstance(genders, dict) else None
        for window in windows if isinstance(windows, list) else []:
            if isinstance(window, dict) and isinstance(window.get("conference"), str):
                yield window


def resolve_programmes(
    document: dict[str, Any], conference: str, gender: str, season: int
) -> tuple[bool, list[str]]:
    """Whether the season is past the conference's authored horizon (its last
    members carried forward), and the programmes membership places in it,
    sorted: ``members_in_effect``, the rule the collector files a season by."""
    wanted = conference.strip().upper()
    through = max(
        (
            window["to_season"]
            for window in _windows(document, gender)
            if window["conference"].upper() == wanted
            and isinstance(window.get("to_season"), int)
        ),
        default=0,
    )
    extrapolated = 0 < through < season
    effective = through if extrapolated else season
    slugs = sorted(
        slug
        for slug in document.get("memberships", {})
        if isinstance(slug, str)
        and (
            membership.conference_in_effect(
                slug, gender, season, wanted, document=document, effective=effective
            )
            or ""
        ).upper()
        == wanted
    )
    return extrapolated, slugs


def resolve_conferences(
    document: dict[str, Any], gender: str, level: str, season: int
) -> tuple[list[str], str]:
    """The conferences at ``level`` with a ``gender`` member in ``season``,
    sorted, and a note naming each conference the record authors for the
    gender that has no member that season (an ended conference), or saying
    that none resolve (d3 before its stanzas existed).

    A conference that authors a window but has no profile is a fault, never
    an empty division: its level is unknown, and a sweep that dropped it
    would read as "collected everything"."""
    advertised = set(_advertised(document))
    active = sorted(
        {
            window["conference"].upper()
            for window in _windows(document, gender)
            if window["conference"].upper() in advertised
        }
    )
    profiles = membership.conference_profiles(document)
    conferences: list[str] = []
    skipped: list[str] = []
    for conference in active:
        profile = profiles.get(conference)
        if profile is None:
            raise DirectError(
                f"cannot resolve the {level} {gender} {season} conferences: "
                f"conference '{conference}' has no conference_profiles entry "
                "in the membership record; its level is unknown"
            )
        if profile.level != level:
            continue
        if resolve_programmes(document, conference, gender, season)[1]:
            conferences.append(conference)
        else:
            skipped.append(conference)
    notes: list[str] = []
    if skipped:
        notes.append(f"skipped (no {gender} {season} members): {' '.join(skipped)}")
    if not conferences:
        notes.append(f"no {level} conference has a {gender} member in {season}")
    return conferences, "\n".join(notes)


def load_membership_record() -> dict[str, Any]:
    try:
        return membership.load_membership()
    except (OSError, ValueError) as exc:
        raise DirectError(f"cannot read the membership record: {exc}") from exc


def platforms(config: Path) -> dict[tuple[str, str], str]:
    """(slug, gender) -> live platform, from the enabled stanzas. A stanza
    whose site serves only our fixed address routes as PrestoSports does."""
    table: dict[tuple[str, str], str] = {}
    for school in load_schools(config):
        platform = PRESTO.platform if school.fixed_address else school.live_collector()
        table[(programme_slug(school.name), school.gender)] = platform
    return table


def route(
    programmes: Iterable[str], gender: str, table: dict[tuple[str, str], str]
) -> str:
    """``presto`` when any member collects through PrestoSports, which
    refuses GitHub-hosted runners; ``hosted`` otherwise."""
    for slug in programmes:
        if table.get((slug, gender)) == PRESTO.platform:
            return JOB_PRESTO
    return JOB_HOSTED


def build_plan(
    *,
    config: Path,
    season: int,
    genders: Sequence[str],
    divisions: Sequence[str] | None,
    conferences: Sequence[str] | None,
) -> dict[str, Any]:
    document = load_membership_record()
    levels = resolve_levels()
    wanted = list(divisions) if divisions else levels
    unknown = [d for d in wanted if d not in levels]
    if unknown:
        raise DirectError(
            f"unknown division(s) {', '.join(unknown)}; the list is {' '.join(levels)}"
        )
    pinned = {c.strip().upper() for c in conferences or [] if c.strip()}
    table = platforms(config)
    plan: dict[str, DivisionPlan] = {}
    seen_pins: set[str] = set()
    for level in wanted:
        division = plan.setdefault(level, DivisionPlan())
        for gender in genders:
            confs, note = resolve_conferences(document, gender, level, season)
            if note:
                division.notes.append(f"{gender}: {note}")
            for conference in confs:
                if pinned and conference.upper() not in pinned:
                    continue
                seen_pins.add(conference.upper())
                extrapolated, slugs = resolve_programmes(
                    document, conference, gender, season
                )
                division.units.append(
                    Unit(
                        conference,
                        gender,
                        slugs,
                        extrapolated,
                        route(slugs, gender, table),
                    )
                )
    missing = sorted(pinned - seen_pins)
    if missing:
        raise DirectError(
            f"pinned conference(s) {', '.join(missing)} have no {'/'.join(genders)} "
            f"members in {season} at {'/'.join(wanted)}"
        )
    return {
        "schema": PLAN_SCHEMA,
        "season": season,
        "genders": list(genders),
        "divisions": {
            level: {
                "units": [asdict(u) for u in div.units],
                "jobs": sorted({u.job for u in div.units}),
                "notes": div.notes,
            }
            for level, div in plan.items()
        },
    }


def plan_units(
    plan: dict[str, Any], division: str, job: str | None = None
) -> list[Unit]:
    entry = (plan.get("divisions") or {}).get(division)
    if entry is None:
        raise DirectError(f"the plan has no division {division}")
    units = [Unit(**u) for u in entry.get("units") or []]
    return [u for u in units if job in (None, "all") or u.job == job]


#: Platforms whose programmes share a host beyond their own sites (every WMT
#: programme sends statistics and box scores to one statistics host), so all
#: of their units go in one part.
SHARED_HOST_PLATFORMS = frozenset({WMT_PLATFORM})


def programme_hosts(config: Path = DEFAULT_CONFIG) -> dict[str, set[str]]:
    """slug -> the hosts its stanzas fetch from (either gender), plus a
    platform key for a platform whose programmes share a host."""
    hosts: dict[str, set[str]] = {}
    for school in load_schools(config):
        platform = school.live_collector()
        if platform in SHARED_HOST_PLATFORMS:
            hosts.setdefault(programme_slug(school.name), set()).add(
                f"platform:{platform}"
            )
        try:
            url = school.live_sport_url()
        except Exception:  # noqa: BLE001 - a stanza with no live URL has its base_url
            url = school.base_url
        host = urlsplit(url).hostname
        if host:
            hosts.setdefault(programme_slug(school.name), set()).add(host.lower())
    return hosts


def unit_scope(home: Path, season: int, unit: Unit) -> list[str]:
    """The programmes collect-board will fetch for ``unit`` in ``home``: the
    planned ones plus any its season files already carry (the scope only
    widens)."""
    scope = set(unit.programmes)
    for layer in ("fixtures", "rosters", "stats"):
        payload = _read_json(
            home / "data" / layer / f"{season}-{unit.gender}-{unit.key}.json"
        )
        if not isinstance(payload, dict):
            continue
        for entry in payload.get("programmes") or []:
            if isinstance(entry, dict) and entry.get("slug"):
                scope.add(str(entry["slug"]))
        for name in ("rosters", "teams"):
            if isinstance(payload.get(name), dict):
                scope.update(str(slug) for slug in payload[name])
        scope.update(str(slug) for slug in payload.get("missing") or [])
    return sorted(scope)


def shard_units(
    units: Sequence[Unit],
    parts: int,
    hosts: dict[str, set[str]],
    scopes: Sequence[Sequence[str]] | None = None,
) -> list[list[Unit]]:
    """Split ``units`` into ``parts`` lists that share no programme and no
    host, so parts collected side by side never put two requests on one host
    at once.  Units joined by a programme or a host stay together; the groups
    go, largest first, to the lightest part.  Each part keeps plan order, and
    the split depends only on its inputs, so every caller computes the same
    one.  ``scopes`` gives each unit's full fetch scope when it is wider than
    its planned programmes."""
    parts = max(1, parts)
    parent = list(range(len(units)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[tuple[str, str], int] = {}
    for index, unit in enumerate(units):
        scope = scopes[index] if scopes is not None else unit.programmes
        keys = {("programme", s) for s in scope}
        keys |= {("host", h) for s in scope for h in hosts.get(s, ())}
        for key in sorted(keys):
            if key in owner:
                parent[find(index)] = find(owner[key])
            else:
                owner[key] = index
    groups: dict[int, list[int]] = {}
    for index in range(len(units)):
        groups.setdefault(find(index), []).append(index)
    ordered = sorted(
        groups.values(),
        key=lambda g: (-sum(max(1, len(units[i].programmes)) for i in g), g[0]),
    )
    loads = [0] * parts
    members: list[list[int]] = [[] for _ in range(parts)]
    for group in ordered:
        lightest = min(range(parts), key=lambda p: (loads[p], p))
        members[lightest] += group
        loads[lightest] += sum(max(1, len(units[i].programmes)) for i in group)
    return [[units[i] for i in sorted(m)] for m in members]


def parse_shard(text: str) -> tuple[int, int]:
    index, _, total = text.partition("/")
    try:
        i, n = int(index), int(total)
    except ValueError:
        raise DirectError(f"--shard takes INDEX/COUNT, not {text}") from None
    if not 0 <= i < n:
        raise DirectError(f"--shard {text}: the index must be below the count")
    return i, n


# ── work home ────────────────────────────────────────────────────────────────


def make_work_home(source: Path, dest: Path, season: int) -> str:
    """Copy what a collect of ``season`` reads and writes from the data home
    at ``source`` into ``dest``, and commit it as the baseline.  Returns the
    baseline commit."""
    marker = source / paths.MARKER_FILE
    text = marker.read_text(encoding="utf-8") if marker.is_file() else ""
    if "kind: touchline-data" not in text:
        raise DirectError(
            f"{source} is not a Touchline data home (no {paths.MARKER_FILE} of kind touchline-data)"
        )
    if dest.exists() and any(dest.iterdir()):
        raise DirectError(f"{dest} exists and is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(marker, dest / paths.MARKER_FILE)
    if (source / ".gitignore").is_file():
        shutil.copy2(source / ".gitignore", dest / ".gitignore")
    copies: list[Path] = [Path(COVERAGE)]
    reference = source / "data" / "reference"
    if reference.is_dir():
        copies += [p.relative_to(source) for p in sorted(reference.glob("*.json"))]
    for directory in SEASON_DIRS:
        folder = source / "data" / directory
        if not folder.is_dir():
            continue
        pattern = (
            f"collect-board-{season}-*.json"
            if directory == "errors"
            else f"{season}-*.json"
        )
        copies += [p.relative_to(source) for p in sorted(folder.glob(pattern))]
    for relative in copies:
        origin = source / relative
        if origin.is_file():
            (dest / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, dest / relative)
    _git(dest, "init", "-q", "-b", "work")
    exclude = dest / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    # The fetch cache is never tracked, here or in a data home.
    exclude.write_text("data/raw_html/\n", encoding="utf-8")
    _git(dest, "add", "-A")
    _git(
        dest,
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        f"baseline: {source.name} season {season}",
    )
    return _git(dest, "rev-parse", "HEAD").strip()


def unit_paths(season: int, gender: str, key: str) -> list[str]:
    stem = f"{season}-{gender}-{key}"
    return [f"data/{d}/{stem}.json" for d in BOARD_DIRS]


def has_signal(home: Path, season: int, gender: str, key: str) -> bool:
    """A real change: a new board file, or a board diff with any line beyond
    the ``collected_at`` stamp (the cadence's has_signal, line for line)."""
    board = unit_paths(season, gender, key)
    status = _git(home, "status", "--porcelain", "--", *board)
    if any(line.startswith("??") for line in status.splitlines()):
        return True
    diff = _git(home, "diff", "HEAD", "-U0", "--", *board)
    for line in diff.splitlines():
        if not line.startswith(("+", "-")) or line.startswith(("+++", "---")):
            continue
        if '"collected_at"' in line:
            continue
        return True
    return False


def lost_programmes(home: Path, season: int, gender: str, key: str) -> list[str]:
    """``layer:slug`` for each programme the collected file lists under
    ``missing`` that HEAD neither listed there nor lacked data for (the
    cadence's lost_programmes)."""
    lost: list[str] = []
    for layer in ("fixtures", "rosters", "stats"):
        relative = f"data/{layer}/{season}-{gender}-{key}.json"
        current = _read_json(home / relative)
        if not isinstance(current, dict):
            continue
        shown = subprocess.run(
            ["git", "-C", str(home), "show", f"HEAD:{relative}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if shown.returncode != 0:
            continue
        try:
            head = json.loads(shown.stdout)
        except json.JSONDecodeError:
            continue
        if not isinstance(head, dict):
            continue
        head_missing = {s for s in head.get("missing") or [] if isinstance(s, str)}
        for slug in current.get("missing") or []:
            if not isinstance(slug, str) or slug in head_missing:
                continue
            if layer == "rosters":
                held = isinstance(head.get("rosters"), dict) and slug in head["rosters"]
            elif layer == "stats":
                held = isinstance(head.get("teams"), dict) and slug in head["teams"]
            else:
                held = any(
                    isinstance(p, dict) and p.get("slug") == slug
                    for p in head.get("programmes") or []
                )
            if held:
                lost.append(f"{layer}:{slug}")
    return lost


def restore_unit(home: Path, season: int, gender: str, key: str) -> None:
    """Undo a unit's writes: its board and errors files and the coverage
    manifest go back to HEAD, new ones are removed.  The raw pages stay:
    they are the fetch cache, never tracked."""
    targets = [
        *unit_paths(season, gender, key),
        f"data/errors/collect-board-{season}-{gender}-{key}.json",
        COVERAGE,
    ]
    status = _git(home, "status", "--porcelain", "-uall", "--", *targets)
    for line in status.splitlines():
        path = line[3:]
        if line.startswith("??"):
            _git(home, "clean", "-qfd", "--", path)
        else:
            _git(home, "checkout", "-q", "HEAD", "--", path)


def commit_all(home: Path, message: str) -> bool:
    _git(home, "add", "-A")
    if not _git(home, "diff", "--cached", "--name-only").strip():
        return False
    _git(home, "commit", "-q", "-m", message)
    return True


# ── collect ──────────────────────────────────────────────────────────────────


@dataclass
class UnitResult:
    conference: str
    gender: str
    job: str
    result: str
    programmes: int
    collected_at: str | None = None
    reason: str | None = None
    lost: list[str] = field(default_factory=list)
    seconds: float = 0.0


def run_collect_board(
    home: Path, unit: Unit, season: int, timeout: float, extra: Sequence[str]
) -> tuple[int, str]:
    pipeline = Path(__file__).resolve().parents[1]
    command = [
        sys.executable,
        "-m",
        "scripts.collect_board",
        "--season",
        str(season),
        "--gender",
        unit.gender,
        "--conference",
        unit.conference,
        "--programmes",
        ",".join(unit.programmes),
        *extra,
    ]
    if unit.extrapolated:
        command.append("--membership-extrapolated")
    env = dict(os.environ, TOUCHLINE_DATA_DIR=str(home))
    try:
        done = subprocess.run(
            command,
            cwd=pipeline,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else ""
        return (
            124,
            out
            + f"\ncollect-board passed its {timeout:.0f}s unit budget and was stopped",
        )
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def collect_unit(
    home: Path,
    unit: Unit,
    season: int,
    *,
    accept_loss: bool,
    timeout: float,
    extra: Sequence[str] = (),
    runner=run_collect_board,
    label: str = "shadow",
) -> UnitResult:
    key = unit.key
    started = time.monotonic()
    code, output = runner(home, unit, season, timeout, extra)
    print(output.rstrip(), flush=True)
    result = UnitResult(
        unit.conference, unit.gender, unit.job, "", len(unit.programmes)
    )
    if code != 0:
        restore_unit(home, season, unit.gender, key)
        result.result = RESULT_FAILED
        last = [line for line in output.strip().splitlines() if line.strip()]
        result.reason = f"collect-board exited {code}" + (
            f": {last[-1][:300]}" if last else ""
        )
    else:
        stamp = _read_json(
            home / "data" / "fixtures" / f"{season}-{unit.gender}-{key}.json"
        )
        collected_at = stamp.get("collected_at") if isinstance(stamp, dict) else None
        lost = lost_programmes(home, season, unit.gender, key)
        if lost and not accept_loss:
            restore_unit(home, season, unit.gender, key)
            result.result = RESULT_LOST
            result.lost = lost
            result.reason = (
                "collect drops data HEAD held; rolled back so the board keeps "
                "the complete record (accept_loss lands a loss that is real)"
            )
        elif has_signal(home, season, unit.gender, key):
            commit_all(
                home, f"collect({label}): {unit.conference} {unit.gender} {season}"
            )
            result.result = RESULT_CHANGED
            result.collected_at = collected_at
            result.lost = lost
            if lost:
                result.reason = "loss accepted by accept_loss"
        else:
            restore_unit(home, season, unit.gender, key)
            result.result = RESULT_NO_CHANGE
            result.collected_at = collected_at
    result.seconds = round(time.monotonic() - started, 1)
    return result


def skipped_results(units: Iterable[Unit], reason: str) -> list[UnitResult]:
    return [
        UnitResult(
            u.conference,
            u.gender,
            u.job,
            RESULT_SKIPPED,
            len(u.programmes),
            reason=reason,
        )
        for u in units
    ]


def write_summary(
    path: str | None, division: str, job: str, results: list[UnitResult]
) -> None:
    if not path:
        return
    lines = [
        f"### Collect {division} ({job})",
        "",
        "| Unit | Job | Result | Programmes | Seconds | Note |",
        "| --- | --- | --- | ---: | ---: | --- |",
    ]
    for r in results:
        note = (r.reason or "") + (f" ({', '.join(r.lost)})" if r.lost else "")
        lines.append(
            f"| {r.conference} {r.gender} | {r.job} | {r.result} | {r.programmes} "
            f"| {r.seconds:.0f} | {note.replace('|', '/')} |"
        )
    counts: dict[str, int] = {}
    for r in results:
        counts[r.result] = counts.get(r.result, 0) + 1
    lines += [
        "",
        ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "no units",
        "",
    ]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


# ── land ─────────────────────────────────────────────────────────────────────


def _show(home: Path, rev: str, path: str) -> bytes | None:
    done = subprocess.run(
        ["git", "-C", str(home), "show", f"{rev}:{path}"],
        check=False,
        capture_output=True,
    )
    return done.stdout if done.returncode == 0 else None


def _cells(blob: bytes | None) -> dict[str, Any]:
    if blob is None:
        return {}
    try:
        payload = json.loads(blob)
    except json.JSONDecodeError:
        return {}
    cells = payload.get("cells") if isinstance(payload, dict) else None
    return cells if isinstance(cells, dict) else {}


def overlay_coverage(target: Path, before: bytes | None, after: bytes | None) -> None:
    """Apply the cells one work commit changed to the target's manifest, so
    cells another job landed meanwhile survive."""
    old, new = _cells(before), _cells(after)
    changed = {k: v for k, v in new.items() if old.get(k) != v}
    removed = [k for k in old if k not in new]
    if not changed and not removed:
        return
    path = target / COVERAGE
    manifest = _read_json(path)
    if not isinstance(manifest, dict):
        manifest = {}
    cells = manifest.get("cells") if isinstance(manifest.get("cells"), dict) else {}
    if all(cells.get(k) == v for k, v in changed.items()) and not any(
        k in cells for k in removed
    ):
        # Already landed (a replay after the branch moved): leave the
        # manifest, its updated_at included, exactly as it stands.
        return
    cells.update(changed)
    for k in removed:
        cells.pop(k, None)
    manifest["cells"] = cells
    try:
        after_doc = json.loads(after) if after is not None else {}
    except json.JSONDecodeError:
        after_doc = {}
    for field_name in ("schema", "updated_at"):
        if isinstance(after_doc, dict) and field_name in after_doc:
            manifest[field_name] = after_doc[field_name]
    # The collector writes the manifest sorted and indented; keep that shape.
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def work_commits(work: Path, since: str | None = None) -> list[str]:
    """The unit commits in a work home after ``since`` (default: the
    baseline), oldest first."""
    root = since or _git(work, "rev-list", "--max-parents=0", "HEAD").split()[0]
    return _git(work, "rev-list", "--reverse", f"{root}..HEAD").split()


def replay(
    work: Path, target: Path, since: str | None = None, *, settle: bool = False
) -> list[str]:
    """Replay each work commit (after ``since``) onto the target checkout as
    one commit.  Returns the subjects of the commits made (a commit that
    changes nothing on the target makes none).

    With ``settle`` (a landing on the data home, never a part joining its
    work home: a settle commit there would carry whole sibling files onto
    the target), the landed seasons are then settled as one more commit."""
    made: list[str] = []
    for commit in work_commits(work, since):
        subject = _git(work, "log", "-1", "--format=%s", commit).strip()
        changes = _git(
            work, "diff", "--name-status", "--no-renames", f"{commit}^", commit
        )
        for line in changes.splitlines():
            status, _, path = line.partition("\t")
            if path == COVERAGE:
                overlay_coverage(
                    target, _show(work, f"{commit}^", path), _show(work, commit, path)
                )
            elif status.startswith("D"):
                (target / path).unlink(missing_ok=True)
            else:
                blob = _show(work, commit, path)
                if blob is None:
                    raise DirectError(f"cannot read {path} at {commit} in {work}")
                (target / path).parent.mkdir(parents=True, exist_ok=True)
                (target / path).write_bytes(blob)
        if commit_all(target, subject):
            made.append(subject)
    if made and settle:
        settled = settle_landed(work, target, since)
        if settled:
            made.append(settled)
    return made


def landed_seasons(work: Path, since: str | None = None) -> list[int]:
    """The seasons whose fixture files the work commits (after ``since``) touched."""
    seasons: set[int] = set()
    for commit in work_commits(work, since):
        names = _git(work, "diff", "--name-only", "--no-renames", f"{commit}^", commit)
        for path in names.splitlines():
            folder, _, name = path.rpartition("/")
            head = name.split("-", 1)[0]
            if folder == "data/fixtures" and head.isdigit():
                seasons.add(int(head))
    return sorted(seasons)


def settle_landed(work: Path, target: Path, since: str | None = None) -> str | None:
    """Settle the landed seasons' misread opponent sides against every sibling
    file now on the target (src/twins.py), as one commit. Returns its subject."""
    seasons = landed_seasons(work, since)
    if not seasons:
        return None
    from scripts.collect_board import _dedupe_fixtures

    settled = settle_home(target / "data" / "fixtures", seasons, fold=_dedupe_fixtures)
    for item in settled:
        print(f"settle: {item.line()}", flush=True)
    files = len({item.file for item in settled})
    forfeits = sum(isinstance(item.change, str) for item in settled)
    folds = sum(isinstance(item.change, Folded) for item in settled)
    sides = len(settled) - forfeits - folds
    parts = [f"{sides} opponent side(s) re-pointed"] if sides else []
    if folds:
        parts.append(f"{folds} double row(s) folded")
    if forfeits:
        parts.append(f"{forfeits} forfeit mark(s) borrowed")
    subject = f"settle: {' and '.join(parts)} in {files} file(s) by the other school's own page"
    return subject if settled and commit_all(target, subject) else None


def land(
    work: Path,
    target: Path,
    *,
    push: bool,
    remote: str,
    branch: str,
    retries: int,
) -> tuple[list[str], str]:
    made = replay(work, target, settle=True)
    if not push or not made:
        return made, _git(target, "rev-parse", "HEAD").strip()
    for attempt in range(retries + 1):
        pushed = subprocess.run(
            ["git", "-C", str(target), "push", remote, f"HEAD:refs/heads/{branch}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if pushed.returncode == 0:
            return made, _git(target, "rev-parse", "HEAD").strip()
        print(
            f"push refused (attempt {attempt + 1}): {pushed.stderr.strip()}", flush=True
        )
        if attempt == retries:
            break
        time.sleep(2 * (attempt + 1))
        # The branch moved under us (another job landed): start again from it.
        _git(target, "fetch", "-q", "--depth", "1", remote, branch)
        _git(target, "reset", "-q", "--hard", "FETCH_HEAD")
        made = replay(work, target, settle=True)
        if not made:
            return made, _git(target, "rev-parse", "HEAD").strip()
    raise DirectError(f"could not push {branch} after {retries + 1} attempts")


# ── command line ─────────────────────────────────────────────────────────────


def _csv(text: str | None) -> list[str]:
    return [v.strip() for v in (text or "").replace(" ", ",").split(",") if v.strip()]


def cmd_plan(args: argparse.Namespace) -> int:
    season = args.season or default_season()
    genders = _csv(args.genders) or ["men", "women"]
    for gender in genders:
        if gender not in ("men", "women"):
            raise DirectError(f"unknown gender {gender}")
    plan = build_plan(
        config=Path(args.config),
        season=season,
        genders=genders,
        divisions=_csv(args.divisions) or None,
        conferences=_csv(args.conferences) or None,
    )
    _write_json(Path(args.out), plan)
    for level, entry in plan["divisions"].items():
        units = entry["units"]
        by_job = {job: sum(1 for u in units if u["job"] == job) for job in JOBS}
        print(
            f"{level}: {len(units)} unit(s) "
            + ", ".join(f"{job} {n}" for job, n in by_job.items())
            + "".join(f"\n  note: {n}" for n in entry["notes"])
        )
    return 0


def cmd_slim(args: argparse.Namespace) -> int:
    head = make_work_home(Path(args.source), Path(args.dest), args.season)
    print(
        f"work home {args.dest} from {args.source} season {args.season} at {head[:12]}"
    )
    return 0


def cmd_slugs(args: argparse.Namespace) -> int:
    plan = _read_json(Path(args.plan))
    if not isinstance(plan, dict):
        raise DirectError(f"cannot read plan {args.plan}")
    slugs = sorted(
        {s for u in plan_units(plan, args.division, args.job) for s in u.programmes}
    )
    print("\n".join(slugs))
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    plan = _read_json(Path(args.plan))
    if not isinstance(plan, dict) or plan.get("schema") != PLAN_SCHEMA:
        raise DirectError(f"{args.plan} is not a {PLAN_SCHEMA} plan")
    season = int(plan["season"])
    home = Path(args.home).resolve()
    units = plan_units(plan, args.division, args.job)
    skip = plan_units(plan, args.division, JOB_PRESTO) if args.skip_presto else []
    shard = parse_shard(args.shard) if args.shard else None
    if shard or args.parallel > 1:
        split = shard_units(
            units,
            shard[1] if shard else args.parallel,
            programme_hosts(),
            [unit_scope(home, season, u) for u in units],
        )
        if shard:
            units = split[shard[0]]
    accept = {c.upper() for c in _csv(args.accept_loss)}
    extra = ["--refetch"] if args.refetch else []
    if os.environ.get("TOUCHLINE_FETCH_PROFILE", "").strip().lower() == "backfill":
        # Hosts are 5 s apart in a backfill, so more of them run side by side;
        # each still sees one request at a time.
        extra += [
            "--workers",
            str(BACKFILL_WORKERS),
            "--programme-timeout",
            str(BACKFILL_TASK_BUDGET),
        ]
    started = _now()
    clock = time.monotonic()
    base = _git(home, "rev-parse", "HEAD").strip()
    results: list[UnitResult] = []
    if not shard and args.parallel > 1 and sum(1 for p in split if p) > 1:
        order = {(u.conference, u.gender): i for i, u in enumerate(units)}
        results = collect_in_parts(args, home, split, clock, order)
        units = []
    for index, unit in enumerate(units):
        timeout = args.unit_timeout
        if args.stop_after:
            left = args.stop_after - (time.monotonic() - clock)
            if left < MIN_UNIT_SECONDS:
                reason = (
                    f"the job's {args.stop_after:.0f}s collect budget ran out; "
                    "the next run collects it"
                )
                results += skipped_results(units[index:], reason)
                print(
                    f"stopping: {reason} ({len(units) - index} units left)", flush=True
                )
                break
            timeout = min(timeout, left)
        _group(
            f"{unit.conference} {unit.gender} {season} ({unit.job}, {len(unit.programmes)} programmes)"
        )
        try:
            outcome = collect_unit(
                home,
                unit,
                season,
                accept_loss=unit.conference.upper() in accept,
                timeout=timeout,
                extra=extra,
                label=args.label,
            )
        finally:
            _endgroup()
        print(
            f"{unit.conference} {unit.gender}: {outcome.result}"
            + (f" ({outcome.reason})" if outcome.reason else ""),
            flush=True,
        )
        results.append(outcome)
    results += skipped_results(skip, args.skip_presto or "")
    record = {
        "schema": RECORD_SCHEMA,
        "division": args.division,
        "season": season,
        "job": args.job,
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "rib_sha": os.environ.get("GITHUB_SHA"),
        "started_at": started,
        "finished_at": _now(),
        "work_base": base,
        "units": [asdict(r) for r in results],
    }
    _write_json(Path(args.record), record)
    if not shard:
        write_summary(
            os.environ.get("GITHUB_STEP_SUMMARY"), args.division, args.job, results
        )
    bad = [r for r in results if r.result in (RESULT_FAILED, RESULT_LOST)]
    return 1 if bad else 0


def _relay(stream: Any, prefix: str, lock: threading.Lock) -> None:
    for line in stream:
        with lock:
            print(f"{prefix}{line.rstrip()}", flush=True)


def collect_in_parts(
    args: argparse.Namespace,
    home: Path,
    split: list[list[Unit]],
    clock: float,
    plan_order: dict[tuple[str, str], int],
) -> list[UnitResult]:
    """Collect each non-empty part of ``split`` in its own copy of ``home``,
    side by side, then replay every part's unit commits onto ``home`` so the
    landing sees one work home.  The parts share the fetch cache: they hold
    no programme in common, so no page is written twice."""
    pipeline = Path(__file__).resolve().parents[1]
    raw = home / "data" / "raw_html"
    raw.mkdir(parents=True, exist_ok=True)
    # Each part joins only the commits it made, never ones it inherited.
    start = _git(home, "rev-parse", "HEAD").strip()
    count = len(split)
    lock = threading.Lock()
    running: list[tuple[int, Path, Path, subprocess.Popen[str], threading.Thread]] = []
    for index, part in enumerate(split):
        if not part:
            continue
        dest = home.parent / f"{home.name}.part{index}"
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(
            home, dest, symlinks=True, ignore=shutil.ignore_patterns("raw_html")
        )
        (dest / "data" / "raw_html").symlink_to(raw.resolve(), target_is_directory=True)
        with open(dest / ".git" / "info" / "exclude", "a", encoding="utf-8") as handle:
            handle.write("data/raw_html\n")
        record = home.parent / f"{home.name}.part{index}.record.json"
        record.unlink(missing_ok=True)
        # Measured per part, after its copy, so the parts end by the job's
        # own --stop-after.
        budget = "0"
        if args.stop_after:
            budget = f"{max(args.stop_after - (time.monotonic() - clock), 1.0):.0f}"
        command = [
            *PART_COMMAND, "collect",
            "--plan", str(Path(args.plan).resolve()),
            "--home", str(dest),
            "--division", args.division,
            "--job", args.job,
            "--record", str(record),
            "--shard", f"{index}/{count}",
            "--unit-timeout", str(args.unit_timeout),
            "--stop-after", budget,
            "--label", args.label,
            "--accept-loss", args.accept_loss,
        ]  # fmt: skip
        if args.refetch:
            command.append("--refetch")
        names = ", ".join(f"{u.conference} {u.gender}" for u in part)
        print(f"part {index}: {len(part)} unit(s): {names}", flush=True)
        child = subprocess.Popen(
            command,
            cwd=pipeline,
            env=dict(os.environ, **{PART_ENV: str(index)}),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        relay = threading.Thread(
            target=_relay, args=(child.stdout, f"[part {index}] ", lock), daemon=True
        )
        relay.start()
        running.append((index, dest, record, child, relay))
    by_unit: dict[tuple[str, str], UnitResult] = {}
    for index, dest, record, child, relay in running:
        code = child.wait()
        relay.join()
        payload = _read_json(record)
        landed = payload.get("units") if isinstance(payload, dict) else None
        if isinstance(landed, list):
            for entry in landed:
                result = UnitResult(**entry)
                by_unit[(result.conference, result.gender)] = result
        else:
            for unit in split[index]:
                by_unit[(unit.conference, unit.gender)] = UnitResult(
                    unit.conference,
                    unit.gender,
                    unit.job,
                    RESULT_FAILED,
                    len(unit.programmes),
                    reason=f"its part exited {code} without a record",
                )
        made = replay(dest, home, since=start)
        print(
            f"part {index}: exit {code}, {len(made)} unit commit(s) joined", flush=True
        )
        shutil.rmtree(dest)
        record.unlink(missing_ok=True)
    order = sorted(
        (u for part in split for u in part),
        key=lambda u: plan_order[(u.conference, u.gender)],
    )
    return [
        by_unit[(u.conference, u.gender)]
        for u in order
        if (u.conference, u.gender) in by_unit
    ]


def cmd_land(args: argparse.Namespace) -> int:
    target = Path(args.target).resolve()
    base = _git(target, "rev-parse", "HEAD").strip()
    made, head = land(
        Path(args.work).resolve(),
        target,
        push=args.push,
        remote=args.remote,
        branch=args.branch,
        retries=args.retries,
    )
    for subject in made:
        print(f"landed: {subject}")
    if not made:
        print("nothing to land: no unit changed")
    if args.record:
        record_path = Path(args.record)
        record = _read_json(record_path)
        if isinstance(record, dict):
            record["target_base"] = base
            record["target_head"] = head
            record["target_branch"] = args.branch
            record["landed"] = made
            record["pushed"] = bool(args.push and made)
            if args.main_sha:
                record["main_sha"] = args.main_sha
            _write_json(record_path, record)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="collect-direct", description=__doc__.split("\n\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("plan", help="resolve the units to collect into plan JSON")
    p.add_argument("--out", required=True)
    p.add_argument(
        "--season", type=int, default=None, help="default: the current season"
    )
    p.add_argument("--genders", default="men,women")
    p.add_argument(
        "--divisions", default="", help="default: every level in the one list"
    )
    p.add_argument("--conferences", default="", help="pin to these conferences")
    p.add_argument("--config", default=str(DEFAULT_CONFIG))
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("slim", help="make a work home from a data home")
    p.add_argument("--source", required=True)
    p.add_argument("--dest", required=True)
    p.add_argument("--season", type=int, required=True)
    p.set_defaults(func=cmd_slim)

    p = sub.add_parser("slugs", help="print the programmes of a plan's units")
    p.add_argument("--plan", required=True)
    p.add_argument("--division", required=True)
    p.add_argument("--job", choices=[*JOBS, "all"], default="all")
    p.set_defaults(func=cmd_slugs)

    p = sub.add_parser("collect", help="collect a plan's units into a work home")
    p.add_argument("--plan", required=True)
    p.add_argument("--home", required=True)
    p.add_argument("--division", required=True)
    p.add_argument("--job", choices=[*JOBS, "all"], required=True)
    p.add_argument("--record", required=True)
    p.add_argument("--accept-loss", default="", help="conferences whose loss lands")
    p.add_argument("--refetch", action="store_true")
    p.add_argument(
        "--skip-presto",
        default="",
        metavar="REASON",
        help="record the plan's presto units as skipped, with this reason",
    )
    p.add_argument("--unit-timeout", type=float, default=DEFAULT_UNIT_TIMEOUT)
    p.add_argument(
        "--parallel",
        type=int,
        default=1,
        metavar="N",
        help=(
            "collect the units in up to N parts side by side, each in its own copy "
            "of the work home; parts share no programme and no host, so each host "
            "still sees one request at a time"
        ),
    )
    p.add_argument(
        "--shard",
        default="",
        metavar="INDEX/COUNT",
        help="collect only this part of the units (what --parallel runs in each part)",
    )
    p.add_argument(
        "--stop-after",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help=(
            "start no unit past this many seconds and cut a running unit's budget to "
            "what is left, so the job lands what it has before its own timeout "
            "(0: no limit); the units not started are recorded as skipped"
        ),
    )
    p.add_argument(
        "--label",
        default="shadow",
        help="names the pipeline in each unit's commit subject: collect(LABEL): ...",
    )
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("land", help="replay a work home's unit commits onto a checkout")
    p.add_argument("--work", required=True)
    p.add_argument("--target", required=True)
    p.add_argument("--record", default="")
    p.add_argument("--push", action="store_true")
    p.add_argument("--remote", default="origin")
    p.add_argument("--branch", default="shadow")
    p.add_argument("--main-sha", default="")
    p.add_argument("--retries", type=int, default=4)
    p.set_defaults(func=cmd_land)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except DirectError as exc:
        print(f"collect-direct: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
