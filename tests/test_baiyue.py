"""百岳對照的離線測試（用 fixtures 裡存下的路線頁）。"""

from collections import Counter
from pathlib import Path

from hiking_mcp import parsers as p
from hiking_mcp.baiyue import GROUP_RULES, PEAK_RULES, load_peaks, plan_peaks

FX = Path(__file__).parent / "fixtures"


def all_rule_cabins() -> dict[str, list[str]]:
    names: dict[str, list[str]] = {}
    for rules in (GROUP_RULES, PEAK_RULES):
        for rule in rules.values():
            for park, cabins in rule.cabins:
                names.setdefault(park, []).extend(cabins)
    return names


def test_peak_list_has_100_unique_peaks():
    peaks = load_peaks()
    assert len(peaks) == 100
    assert [x["rank"] for x in peaks] == list(range(1, 101))
    assert len({x["name"] for x in peaks}) == 100


def test_every_peak_has_a_rule_and_rules_have_no_typos():
    peaks = load_peaks()
    names = {x["name"] for x in peaks}
    areas = {x["route"] for x in peaks}
    assert set(PEAK_RULES) <= names, set(PEAK_RULES) - names
    assert set(GROUP_RULES) <= areas, set(GROUP_RULES) - areas
    missing = [x["name"] for x in peaks if x["name"] not in PEAK_RULES and x["route"] not in GROUP_RULES]
    assert not missing


def test_plan_peaks_against_fixture_routes():
    routes = p.parse_routes((FX / "open_all.html").read_text(encoding="utf-8"))
    plans = plan_peaks(routes, all_rule_cabins())
    coverage = Counter(x.coverage for x in plans)
    assert coverage["已對到路線"] >= 90
    assert coverage["不需申請"] == 5  # 合歡群峰
    by = {x.name: x for x in plans}

    # 合歡群峰不需申請
    assert by["合歡山"].no_permit and not by["合歡山"].routes
    # 南湖大山要入園證＋入山證
    assert "入園許可證（國家公園）" in by["南湖大山"].required_permits
    assert "入山許可證（警政署）" in by["南湖大山"].required_permits
    # 秀姑巒山不會配到乙女瀑布單日往返
    assert all("乙女瀑布" not in r["name"] for r in by["秀姑巒山"].routes)
    # 北大武山住檜谷山莊（林業署）
    assert {"park": "林業署", "name": "檜谷山莊/營地"} in by["北大武山"].cabins
    # 玉山的路線以玉管處為主，且附山屋
    assert any(r["agency"] == "玉管處" for r in by["玉山"].routes)
    assert {"park": "玉山", "name": "排雲山莊"} in by["玉山"].cabins


def test_abc_grades_cover_all_peaks():
    from collections import Counter

    from hiking_mcp.baiyue import load_abc

    abc = load_abc()
    names = {x["name"] for x in load_peaks()}
    assert set(abc["grades"]) == names
    assert set(abc["grades"].values()) <= {"A", "B", "C", "C+"}
    assert Counter(abc["grades"].values()) == Counter({"C": 35, "A": 33, "C+": 16, "B": 16})
    assert set(abc["levels"]) == {"A", "B", "C", "C+"}


def test_abc_known_values_and_conflict_note():
    routes = p.parse_routes((FX / "open_all.html").read_text(encoding="utf-8"))
    by = {x.name: x for x in plan_peaks(routes, {})}
    assert (by["玉山"].abc, by["玉山東峰"].abc, by["中央尖山"].abc, by["奇萊北峰"].abc) == ("A", "C+", "C+", "B")
    assert by["西巒大山"].abc == "A" and "C+" in by["西巒大山"].abc_note
    assert by["雪山"].abc_note == ""


def test_cabins_missing_on_site_are_dropped():
    routes = p.parse_routes((FX / "open_all.html").read_text(encoding="utf-8"))
    plans = plan_peaks(routes, {"玉山": ["排雲山莊"]})
    yushan = next(x for x in plans if x.name == "玉山")
    assert yushan.cabins == [{"park": "玉山", "name": "排雲山莊"}]
