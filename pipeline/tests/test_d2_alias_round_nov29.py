"""Spellings and cell text a Division II peer page printed for a member,
each filed as a stranger beside the member's own record (desk report, Nov
29 2026): the match counted twice in every reader that folds the division.

Each row below is the measured text; the settle pass (src/twins.py) folded
the archived rows, and these keep the next collect from minting them again.
"""

import pytest

from src.config import load_schools
from src.membership import load_membership
from src.sidearm_live import (
    conference_members,
    identity_aliases,
    opponent_slug,
    own_side_opponent,
    resolution_scope,
)

SCHOOLS = load_schools()
WOMEN = identity_aliases(SCHOOLS, "women")
MEN = identity_aliases(SCHOOLS, "men")

WOMEN_SPELLINGS = [
    ("Oklahoma Bapt.", "oklahoma-baptist"),
    ("Okla. Baptist", "oklahoma-baptist"),
    ("Grand Valley", "grand-valley-state"),
    ("Montana St. Billings", "montana-state-billings"),
    ("Sul Ross", "sul-ross-state"),
    ("NM Highlands", "new-mexico-highlands"),
    ("Black Hills", "black-hills-state"),
    ("S.C. Beaufort", "usc-beaufort"),
    ("Westmost", "westmont"),
    ("American Internantional", "american-international"),
    ("Regis Univerisity", "regis"),
    ("UMary Pink Game", "umary"),
    ("Southwest Minnesota State Gypsy Days", "southwest-minnesota-state"),
]
MEN_SPELLINGS = [
    ("Erksine", "erskine"),
    ("LeMoyne", "le-moyne"),
    ("Dominican Senior Night", "dominican"),
    ("Wilmington Senior Day", "wilmington"),
    ("Wilmington UB wins PKs", "wilmington"),
]


@pytest.mark.parametrize(("published", "slug"), WOMEN_SPELLINGS)
def test_a_womens_peer_spelling_resolves_to_the_member(
    published: str, slug: str
) -> None:
    assert opponent_slug(published, WOMEN) == slug


@pytest.mark.parametrize(("published", "slug"), MEN_SPELLINGS)
def test_a_mens_peer_spelling_resolves_to_the_member(published: str, slug: str) -> None:
    assert opponent_slug(published, MEN) == slug


def test_a_promotion_alone_is_not_dropped() -> None:
    assert opponent_slug("Senior Night", MEN) == "senior-night"
    assert opponent_slug("Homecoming", MEN) == "homecoming"


def _scope(conference: str, season: int):
    members = conference_members(
        SCHOOLS, "women", conference, season=season, document=load_membership()
    )
    return resolution_scope(
        SCHOOLS, "women", members, conference=conference, season=season
    )


def test_a_bare_name_resolves_only_inside_its_conference() -> None:
    assert (
        opponent_slug("Western", WOMEN, scope=_scope("RMAC", 2023))
        == "western-colorado"
    )
    assert opponent_slug("Cal", WOMEN, scope=_scope("PSAC", 2022)) == "california-pa"
    assert opponent_slug("Western", WOMEN) != "western-colorado"
    assert opponent_slug("Cal", WOMEN) != "california-pa"


def test_a_bracket_line_on_the_owners_page_reads_the_other_side() -> None:
    for line, other in (
        ("#12 Ferrum at #5 Barton", "barton"),
        ("#11 Ferrum at #6 Chowan", "chowan"),
    ):
        side = own_side_opponent(line, owner_slug="ferrum", aliases=MEN)
        assert opponent_slug(side, MEN, owner="ferrum") == other
    # "at" inside a school's name, or with no seed after it, is left whole.
    assert own_side_opponent("Texas at Dallas", owner_slug="texas", aliases=MEN) == (
        "Texas at Dallas"
    )
    assert own_side_opponent("Ferrum at Barton", owner_slug="ferrum", aliases=MEN) == (
        "Ferrum at Barton"
    )
