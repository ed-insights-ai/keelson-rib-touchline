"""The direct collect driver: work homes, the cadence's change rules, landing."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts import collect_direct as cd

SEASON = 2026


def git(home: Path, *args: str) -> str:
    return cd._git(home, *args)


def write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def board(
    stamp: str, slugs: list[str], missing: list[str] | None = None, extra: str = ""
) -> dict:
    return {
        "collected_at": stamp,
        "programmes": [{"slug": s, "note": extra} for s in slugs],
        "rosters": {s: {"players": []} for s in slugs},
        "teams": {s: {"players": [], "keepers": []} for s in slugs},
        "missing": missing or [],
    }


def make_home(root: Path, level: str = "d2") -> Path:
    home = root / "home"
    (home / "data" / "raw_html" / "a").mkdir(parents=True)
    (home / "touchline-data.yaml").write_text(
        f"kind: touchline-data\nversion: 1\nlevel: {level}\n", encoding="utf-8"
    )
    (home / ".gitignore").write_text("data/raw_html/\n", encoding="utf-8")
    (home / "data" / "raw_html" / "a" / f"{SEASON}-men-schedule.html").write_text(
        "<html/>"
    )
    write(home / "data" / "reference" / "membership.json", {"memberships": {}})
    write(
        home / "data" / "coverage.json",
        {
            "schema": "touchline.coverage/1",
            "updated_at": "t0",
            "cells": {
                f"{SEASON}/men/a/schedule": {"state": "complete"},
                f"{SEASON}/men/x/schedule": {"state": "complete"},
                "2019/men/a/schedule": {"state": "complete"},
            },
        },
    )
    for layer in cd.BOARD_DIRS:
        write(home / "data" / layer / f"{SEASON}-men-gac.json", board("t0", ["a", "b"]))
        write(home / "data" / layer / f"{SEASON}-men-sac.json", board("t0", ["x"]))
        write(home / "data" / layer / "2019-men-gac.json", board("t0", ["a"]))
    write(
        home / "data" / "errors" / f"collect-board-{SEASON}-men-gac.json",
        {"errors": []},
    )
    git_init(home)
    return home


def git_init(home: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main", str(home)], check=True)
    git(home, "add", "-A")
    git(home, "commit", "-q", "-m", "seed")


def unit(
    conf: str = "GAC", slugs: tuple[str, ...] = ("a", "b"), job: str = "hosted"
) -> cd.Unit:
    return cd.Unit(conf, "men", list(slugs), False, job)


def fake_runner(writes: dict[str, dict], code: int = 0, coverage: dict | None = None):
    """A stand-in for collect-board: writes the given board files (by layer)
    and coverage cells, then exits ``code``."""

    def run(home, u, season, timeout, extra):
        for layer, payload in writes.items():
            write(home / "data" / layer / f"{season}-{u.gender}-{u.key}.json", payload)
        if coverage:
            manifest = json.loads((home / cd.COVERAGE).read_text())
            manifest["cells"].update(coverage)
            manifest["updated_at"] = "t1"
            (home / cd.COVERAGE).write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n"
            )
        return code, "collector output"

    return run


@pytest.fixture
def work(tmp_path: Path) -> Path:
    home = make_home(tmp_path)
    dest = tmp_path / "work"
    cd.make_work_home(home, dest, SEASON)
    return dest


def test_default_season_follows_the_fall_semester() -> None:
    assert cd.default_season(datetime(2026, 11, 23, tzinfo=timezone.utc)) == 2026
    assert cd.default_season(datetime(2027, 3, 1, tzinfo=timezone.utc)) == 2026
    assert cd.default_season(datetime(2027, 6, 1, tzinfo=timezone.utc)) == 2027


def test_work_home_carries_the_season_and_nothing_else(work: Path) -> None:
    files = git(work, "ls-files").split()
    assert f"data/fixtures/{SEASON}-men-gac.json" in files
    assert (
        f"data/fixtures/{SEASON}-men-sac.json" in files
    )  # siblings: identities read them
    assert f"data/errors/collect-board-{SEASON}-men-gac.json" in files
    assert "data/reference/membership.json" in files
    assert "data/coverage.json" in files
    assert not any(f.startswith("data/fixtures/2019") for f in files)
    assert not any("raw_html" in f for f in files)
    assert git(work, "status", "--porcelain") == ""
    # The fetch cache never becomes tracked in the work home.
    (work / "data" / "raw_html" / "a").mkdir(parents=True)
    (work / "data" / "raw_html" / "a" / "p.html").write_text("x")
    assert git(work, "status", "--porcelain") == ""


def test_work_home_refuses_a_directory_that_is_not_a_data_home(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    with pytest.raises(cd.DirectError, match="not a Touchline data home"):
        cd.make_work_home(tmp_path / "src", tmp_path / "dest", SEASON)


def test_stamp_only_churn_is_rolled_back_and_recorded_with_its_stamp(
    work: Path,
) -> None:
    writes = {layer: board("t1", ["a", "b"]) for layer in cd.BOARD_DIRS}
    r = cd.collect_unit(
        work,
        unit(),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(
            writes,
            coverage={f"{SEASON}/men/a/schedule": {"state": "complete", "at": "t1"}},
        ),
    )
    assert r.result == cd.RESULT_NO_CHANGE
    assert r.collected_at == "t1"
    assert git(work, "status", "--porcelain") == ""
    assert len(cd.work_commits(work)) == 0


def test_a_real_change_is_one_commit(work: Path) -> None:
    writes = {"fixtures": board("t1", ["a", "b"], extra="new score")}
    r = cd.collect_unit(
        work, unit(), SEASON, accept_loss=False, timeout=60, runner=fake_runner(writes)
    )
    assert r.result == cd.RESULT_CHANGED
    assert r.collected_at == "t1"
    commits = cd.work_commits(work)
    assert len(commits) == 1
    assert (
        git(work, "log", "-1", "--format=%s").strip()
        == f"collect(shadow): GAC men {SEASON}"
    )


def test_a_new_board_file_is_a_change(work: Path) -> None:
    writes = {"fixtures": board("t1", ["q"])}
    r = cd.collect_unit(
        work,
        unit("NEWCONF", ("q",)),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(writes),
    )
    assert r.result == cd.RESULT_CHANGED


def test_a_failed_collect_is_rolled_back(work: Path) -> None:
    writes = {"fixtures": board("t1", ["a"], extra="half written")}
    r = cd.collect_unit(
        work,
        unit(),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(
            writes, code=1, coverage={"2026/men/a/roster": {"state": "x"}}
        ),
    )
    assert r.result == cd.RESULT_FAILED
    assert "exited 1" in (r.reason or "")
    assert r.collected_at is None
    assert git(work, "status", "--porcelain") == ""


def test_a_programme_that_went_missing_is_a_loss_and_rolled_back(work: Path) -> None:
    writes = {
        "fixtures": board("t1", ["a"], missing=["b"]),
        "rosters": board("t1", ["a"], missing=["b"]),
    }
    r = cd.collect_unit(
        work, unit(), SEASON, accept_loss=False, timeout=60, runner=fake_runner(writes)
    )
    assert r.result == cd.RESULT_LOST
    assert r.lost == ["fixtures:b", "rosters:b"]
    assert git(work, "status", "--porcelain") == ""


def test_a_gap_head_already_carried_is_not_a_loss(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    write(
        home / "data" / "fixtures" / f"{SEASON}-men-gac.json",
        board("t0", ["a"], missing=["b"]),
    )
    git(home, "commit", "-qam", "b already missing")
    dest = tmp_path / "w"
    cd.make_work_home(home, dest, SEASON)
    writes = {"fixtures": board("t1", ["a"], missing=["b"], extra="moved")}
    r = cd.collect_unit(
        dest, unit(), SEASON, accept_loss=False, timeout=60, runner=fake_runner(writes)
    )
    assert r.result == cd.RESULT_CHANGED


def test_an_accepted_loss_lands(work: Path) -> None:
    writes = {"fixtures": board("t1", ["a"], missing=["b"])}
    r = cd.collect_unit(
        work, unit(), SEASON, accept_loss=True, timeout=60, runner=fake_runner(writes)
    )
    assert r.result == cd.RESULT_CHANGED
    assert r.lost == ["fixtures:b"]


def test_route_sends_any_prestosports_member_to_the_presto_runner() -> None:
    table = {("a", "men"): "sidearm", ("p", "men"): "prestosports", ("w", "men"): "wmt"}
    assert cd.route(["a", "w"], "men", table) == cd.JOB_HOSTED
    assert cd.route(["a", "p"], "men", table) == cd.JOB_PRESTO
    assert cd.route(["p"], "women", table) == cd.JOB_HOSTED  # another gender's stanza


def test_two_jobs_land_different_units_without_losing_either(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    w1, w2 = tmp_path / "w1", tmp_path / "w2"
    cd.make_work_home(home, w1, SEASON)
    cd.make_work_home(home, w2, SEASON)
    cd.collect_unit(
        w1,
        unit("GAC"),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(
            {"fixtures": board("t1", ["a", "b"], extra="gac moved")},
            coverage={f"{SEASON}/men/a/schedule": {"state": "complete", "at": "t1"}},
        ),
    )
    cd.collect_unit(
        w2,
        unit("SAC", ("x",), job="presto"),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(
            {"fixtures": board("t2", ["x"], extra="sac moved")},
            coverage={f"{SEASON}/men/x/schedule": {"state": "empty", "at": "t2"}},
        ),
    )
    assert cd.replay(w1, home) == [f"collect(shadow): GAC men {SEASON}"]
    assert cd.replay(w2, home) == [f"collect(shadow): SAC men {SEASON}"]
    cells = json.loads((home / cd.COVERAGE).read_text())["cells"]
    assert cells[f"{SEASON}/men/a/schedule"]["at"] == "t1"
    assert cells[f"{SEASON}/men/x/schedule"]["at"] == "t2"
    assert "2019/men/a/schedule" in cells  # cells outside the work home survive
    gac = json.loads((home / "data/fixtures" / f"{SEASON}-men-gac.json").read_text())
    assert gac["programmes"][0]["note"] == "gac moved"
    # Older seasons, never in the work home, are untouched.
    assert (home / "data/fixtures/2019-men-gac.json").is_file()
    # Replaying again is a no-op: landing is idempotent.
    assert cd.replay(w1, home) == []


def test_land_pushes_and_replays_when_the_branch_moved(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(home), str(remote)], check=True)
    git(remote, "branch", "shadow", "main")
    clone_a, clone_b = tmp_path / "a", tmp_path / "b"
    for clone in (clone_a, clone_b):
        subprocess.run(
            ["git", "clone", "-q", "-b", "shadow", str(remote), str(clone)], check=True
        )
    w1, w2 = tmp_path / "w1", tmp_path / "w2"
    cd.make_work_home(clone_a, w1, SEASON)
    cd.make_work_home(clone_b, w2, SEASON)
    cd.collect_unit(
        w1,
        unit("GAC"),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner({"stats": board("t1", ["a", "b"], extra="g")}),
    )
    cd.collect_unit(
        w2,
        unit("SAC", ("x",)),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner({"stats": board("t1", ["x"], extra="s")}),
    )
    made_b, _ = cd.land(
        w2, clone_b, push=True, remote="origin", branch="shadow", retries=2
    )
    assert made_b == [f"collect(shadow): SAC men {SEASON}"]
    # clone_a is now behind: its push is refused, it refetches and replays.
    made_a, head = cd.land(
        w1, clone_a, push=True, remote="origin", branch="shadow", retries=2
    )
    assert made_a == [f"collect(shadow): GAC men {SEASON}"]
    log = git(remote, "log", "--format=%s", "shadow").splitlines()
    assert log[:2] == [
        f"collect(shadow): GAC men {SEASON}",
        f"collect(shadow): SAC men {SEASON}",
    ]
    assert git(remote, "rev-parse", "shadow").strip() == head
    assert (
        git(remote, "rev-parse", "main").strip()
        == git(home, "rev-parse", "HEAD").strip()
    )


def test_skipped_units_carry_the_reason() -> None:
    [r] = cd.skipped_results([unit("SAC", ("p",), job="presto")], "no presto runner")
    assert (r.result, r.reason, r.job) == (
        cd.RESULT_SKIPPED,
        "no presto runner",
        "presto",
    )


def _record(**memberships: list[dict[str, object]]) -> dict[str, object]:
    return {
        "conferences": ["UPPER", "LOWER", "ENDED", "independent", "non_member"],
        "conference_profiles": {
            "UPPER": {"level": "d2", "names": ["Upper Conference"]},
            "LOWER": {"level": "d2", "names": ["Lower Conference"]},
            "ENDED": {"level": "d2", "names": ["Ended Conference"]},
        },
        "memberships": {
            slug: {"men": windows} for slug, windows in memberships.items()
        },
    }


def _window(conference: str, start: int, end: int) -> dict[str, object]:
    return {"conference": conference, "from_season": start, "to_season": end}


def test_conferences_resolve_from_the_membership_record() -> None:
    record = _record(
        alpha=[_window("UPPER", 2022, 2026)],
        beta=[_window("ENDED", 2022, 2025), _window("UPPER", 2026, 2026)],
        gamma=[_window("LOWER", 2022, 2025)],
    )
    # ENDED is past its horizon with its one member authored elsewhere: named,
    # not collected. LOWER is past its horizon too, and gamma is carried.
    assert cd.resolve_conferences(record, "men", "d2", SEASON) == (
        ["LOWER", "UPPER"],
        "skipped (no men 2026 members): ENDED",
    )
    assert cd.resolve_programmes(record, "upper", "men", SEASON) == (
        False,
        ["alpha", "beta"],
    )
    assert cd.resolve_programmes(record, "LOWER", "men", SEASON) == (True, ["gamma"])
    assert cd.resolve_programmes(record, "ENDED", "men", SEASON) == (True, [])
    # No d3 profile, no women's window: an answer, not a fault.
    assert cd.resolve_conferences(record, "men", "d3", SEASON) == (
        [],
        "no d3 conference has a men member in 2026",
    )
    assert cd.resolve_conferences(record, "women", "d2", SEASON) == (
        [],
        "no d2 conference has a women member in 2026",
    )


def test_a_resolver_fault_is_not_an_empty_division() -> None:
    record = _record(alpha=[_window("UPPER", 2022, 2026)])
    del record["conference_profiles"]["UPPER"]  # type: ignore[attr-defined]
    with pytest.raises(
        cd.DirectError, match="cannot resolve the d2 men 2026 conferences"
    ):
        cd.resolve_conferences(record, "men", "d2", SEASON)


def test_replaying_cells_already_landed_leaves_the_manifest_alone(
    tmp_path: Path,
) -> None:
    home = make_home(tmp_path)
    work = tmp_path / "w"
    cd.make_work_home(home, work, SEASON)
    cd.collect_unit(
        work,
        unit("GAC"),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(
            {"fixtures": board("t1", ["a", "b"], extra="moved")},
            coverage={f"{SEASON}/men/a/schedule": {"state": "complete", "at": "t1"}},
        ),
    )
    assert cd.replay(work, home)
    # Another job lands later and moves updated_at on.
    manifest = json.loads((home / cd.COVERAGE).read_text())
    manifest["updated_at"] = "t9"
    manifest["cells"][f"{SEASON}/men/x/schedule"] = {"state": "empty", "at": "t9"}
    write(home / cd.COVERAGE, manifest)
    git(home, "commit", "-qam", "other job")
    before = (home / cd.COVERAGE).read_text()
    assert cd.replay(work, home) == []
    assert (home / cd.COVERAGE).read_text() == before


def test_the_label_names_the_pipeline_in_the_commit(work: Path) -> None:
    writes = {"fixtures": board("t1", ["a", "b"], extra="new score")}
    cd.collect_unit(
        work,
        unit(),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(writes),
        label="actions",
    )
    assert (
        git(work, "log", "-1", "--format=%s").strip()
        == f"collect(actions): GAC men {SEASON}"
    )


def test_a_fixed_address_stanza_routes_to_the_presto_runner(tmp_path: Path) -> None:
    config = tmp_path / "schools.toml"
    config.write_text(
        "\n".join(
            f'[[schools]]\nname = "{name}"\nabbreviation = "{abbr}"\nconference = "X"\n'
            f'prefix = "{abbr.lower()}"\nbase_url = "https://{abbr.lower()}.example/sports/mens-soccer"\n'
            f'gender = "men"\nscraper = "sidearm"\nenabled = true\n{extra}\n'
            for name, abbr, extra in (
                ("Open Site", "OS", ""),
                ("Walled Site", "WS", "fixed_address = true"),
            )
        )
    )
    table = cd.platforms(config)
    assert cd.route(["open-site"], "men", table) == cd.JOB_HOSTED
    assert cd.route(["open-site", "walled-site"], "men", table) == cd.JOB_PRESTO


def test_stop_after_lands_what_ran_and_skips_the_rest(
    work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import asdict

    units = [unit(c, ("a",)) for c in ("GAC", "SAC", "LSC")]
    plan = tmp_path / "plan.json"
    write(
        plan,
        {
            "schema": cd.PLAN_SCHEMA,
            "season": SEASON,
            "divisions": {"d2": {"units": [asdict(u) for u in units]}},
        },
    )
    now = [0.0]
    monkeypatch.setattr(cd.time, "monotonic", lambda: now[0])
    budgets: list[float] = []

    def fake_collect(home, u, season, *, timeout, **kw):
        budgets.append(timeout)
        now[0] += 1000.0
        return cd.UnitResult(u.conference, u.gender, u.job, cd.RESULT_NO_CHANGE, 1)

    monkeypatch.setattr(cd, "collect_unit", fake_collect)
    record = tmp_path / "record.json"
    rc = cd.main(
        [
            "collect",
            "--plan",
            str(plan),
            "--home",
            str(work),
            "--division",
            "d2",
            "--job",
            "hosted",
            "--record",
            str(record),
            "--stop-after",
            "1500",
        ]
    )
    assert rc == 0
    # The second unit gets only what is left; the third is never started.
    assert budgets == [1500.0, 500.0]
    rows = json.loads(record.read_text())["units"]
    assert [r["result"] for r in rows] == [
        cd.RESULT_NO_CHANGE,
        cd.RESULT_NO_CHANGE,
        cd.RESULT_SKIPPED,
    ]
    assert "budget ran out" in rows[2]["reason"]


def test_shards_keep_units_that_share_a_programme_or_host_together() -> None:
    units = [
        unit("GAC", ("a", "b")),
        unit("SAC", ("b", "c")),
        unit("LSC", ("d",)),
        unit("MIAA", ("e",)),
        unit("NSIC", ("f",)),
    ]
    hosts = {"e": {"shared.example"}, "f": {"shared.example"}}
    parts = cd.shard_units(units, 3, hosts)
    names = [[u.conference for u in p] for p in parts]
    # GAC and SAC share b; MIAA and NSIC share a host; LSC stands alone.
    assert sorted(names) == [["GAC", "SAC"], ["LSC"], ["MIAA", "NSIC"]]
    assert cd.shard_units(units, 3, hosts) == parts  # the same split every time
    assert [len(p) for p in cd.shard_units(units, 1, hosts)] == [5]


PART_STAND_IN = """
import json, sys
from pathlib import Path
sys.path.insert(0, {pipeline!r})
from scripts import collect_direct as cd

def run(home, u, season, timeout, extra):
    page = home / "data" / "raw_html" / u.programmes[0] / "page.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(u.conference)
    if u.conference == "BAD":
        return 1, "collect-board fell over"
    for layer in cd.BOARD_DIRS:
        path = home / "data" / layer / f"{{season}}-{{u.gender}}-{{u.key}}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({{"collected_at": "t1", "programmes":
            [{{"slug": s, "note": "new"}} for s in u.programmes]}}) + "\\n")
    return 0, "collected " + u.conference

cd.collect_unit.__kwdefaults__["runner"] = run
raise SystemExit(cd.main(sys.argv[1:]))
"""


def test_parallel_parts_join_into_one_work_home(
    work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import asdict

    units = [unit("GAC", ("a", "b")), unit("LSC", ("y",)), unit("BAD", ("z",))]
    plan = tmp_path / "plan.json"
    write(
        plan,
        {
            "schema": cd.PLAN_SCHEMA,
            "season": SEASON,
            "divisions": {"d2": {"units": [asdict(u) for u in units]}},
        },
    )
    # An earlier unit commit every part inherits: a part joins only its own.
    write(
        work / "data" / "stats" / f"{SEASON}-men-gac.json",
        board("t0", ["a", "b"], extra="old"),
    )
    cd.commit_all(work, "collect(shadow): GAC men earlier")
    stand_in = tmp_path / "part.py"
    pipeline = Path(cd.__file__).resolve().parents[1]
    stand_in.write_text(PART_STAND_IN.format(pipeline=str(pipeline)), encoding="utf-8")
    monkeypatch.setattr(cd, "PART_COMMAND", [cd.sys.executable, str(stand_in)])
    record = tmp_path / "record.json"
    rc = cd.main(
        [
            "collect",
            "--plan",
            str(plan),
            "--home",
            str(work),
            "--division",
            "d2",
            "--job",
            "hosted",
            "--record",
            str(record),
            "--parallel",
            "3",
        ]
    )
    assert rc == 1  # BAD failed
    rows = json.loads(record.read_text())["units"]
    assert [(r["conference"], r["result"]) for r in rows] == [
        ("GAC", cd.RESULT_CHANGED),
        ("LSC", cd.RESULT_CHANGED),
        ("BAD", cd.RESULT_FAILED),
    ]
    subjects = git(work, "log", "--format=%s").splitlines()
    assert f"collect(shadow): GAC men {SEASON}" in subjects
    assert f"collect(shadow): LSC men {SEASON}" in subjects
    assert len(subjects) == 4  # baseline, the earlier GAC commit, GAC and LSC
    # Every part wrote into the one fetch cache, which stays untracked.
    raw = work / "data" / "raw_html"
    assert {p.parent.name for p in raw.glob("*/page.html")} == {"a", "y", "z"}
    assert "raw_html" not in git(work, "ls-files")
    assert not list(tmp_path.glob("work.part*"))
    joined = git(work, "log", "--format=%s", "-3").splitlines()
    assert "collect(shadow): GAC men earlier" not in joined[:2]
    assert subjects.count("collect(shadow): GAC men earlier") == 1
    # A later part replaying the inherited commit would put "old" back.
    stats = json.loads((work / "data/stats" / f"{SEASON}-men-gac.json").read_text())
    assert stats["programmes"][0]["note"] == "new"


def test_shards_follow_what_a_unit_already_holds(work: Path) -> None:
    # SAC plans only x, but its stats file already carries b, which GAC
    # holds too: collect-board would fetch b in both, so they stay together.
    write(work / "data" / "stats" / f"{SEASON}-men-sac.json", board("t0", ["x", "b"]))
    units = [unit("GAC", ("a",)), unit("SAC", ("x",)), unit("LSC", ("y",))]
    scopes = [cd.unit_scope(work, SEASON, u) for u in units]
    assert scopes == [["a", "b"], ["b", "x"], ["y"]]
    parts = cd.shard_units(units, 3, {}, scopes)
    assert sorted([u.conference for u in p] for p in parts if p) == [
        ["GAC", "SAC"],
        ["LSC"],
    ]


def test_programmes_on_a_shared_host_platform_share_a_key() -> None:
    hosts = cd.programme_hosts()
    wmt = [
        slug for slug, keys in hosts.items() if f"platform:{cd.WMT_PLATFORM}" in keys
    ]
    assert len(wmt) > 1


def _fixtures(members: list[str], rows: list[dict]) -> dict:
    return {
        "collected_at": "t0",
        "programmes": [{"slug": s} for s in members],
        "fixtures": rows,
    }


def _final(owner: str, n: int, home: str, away: str, hs: int, as_: int) -> dict:
    return {
        "id": f"sidearm:{owner}:{n}",
        "date": f"{SEASON}-09-12",
        "home": home,
        "away": away,
        "status": "final",
        "home_score": hs,
        "away_score": as_,
    }


def test_landing_settles_a_sibling_misread_the_new_unit_proves(tmp_path: Path) -> None:
    # SAC landed earlier with "rv-nr-a" for a; GAC lands today with a's own
    # row, and the landing re-points SAC's side in a commit of its own.
    home = make_home(tmp_path)
    write(
        home / "data/fixtures" / f"{SEASON}-men-sac.json",
        _fixtures(["x"], [_final("x", 1, "x", "rv-nr-a", 0, 1)]),
    )
    git(home, "commit", "-qam", "sac misread")
    work = tmp_path / "work"
    cd.make_work_home(home, work, SEASON)
    cd.collect_unit(
        work,
        unit("GAC"),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(
            {"fixtures": _fixtures(["a", "b"], [_final("a", 9, "x", "a", 0, 1)])}
        ),
    )
    made = cd.replay(work, home, settle=True)
    assert made[0] == f"collect(shadow): GAC men {SEASON}"
    assert made[1].startswith("settle: 1 opponent side(s) re-pointed in 1 file(s)")
    sac = json.loads((home / "data/fixtures" / f"{SEASON}-men-sac.json").read_text())
    assert sac["fixtures"][0]["away"] == "a"
    assert git(home, "status", "--porcelain") == ""
    assert cd.replay(work, home, settle=True) == []


def test_a_replay_without_settle_leaves_the_siblings_alone(tmp_path: Path) -> None:
    # A part joining its work home must not carry sibling files with it.
    home = make_home(tmp_path)
    write(
        home / "data/fixtures" / f"{SEASON}-men-sac.json",
        _fixtures(["x"], [_final("x", 1, "x", "rv-nr-a", 0, 1)]),
    )
    git(home, "commit", "-qam", "sac misread")
    work = tmp_path / "work"
    cd.make_work_home(home, work, SEASON)
    cd.collect_unit(
        work,
        unit("GAC"),
        SEASON,
        accept_loss=False,
        timeout=60,
        runner=fake_runner(
            {"fixtures": _fixtures(["a", "b"], [_final("a", 9, "x", "a", 0, 1)])}
        ),
    )
    assert cd.replay(work, home) == [f"collect(shadow): GAC men {SEASON}"]
    sac = json.loads((home / "data/fixtures" / f"{SEASON}-men-sac.json").read_text())
    assert sac["fixtures"][0]["away"] == "rv-nr-a"
