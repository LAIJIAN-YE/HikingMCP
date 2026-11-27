"""小百岳與林業署自然步道（大眾路線）。資料由 scripts/build_extra.py 離線建置。

這兩類路線大多不需入園／入山申請，所以只提供清單、查詢與外部連結：
- 健行筆記：只產生它官方宣告的站內搜尋連結（schema.org SearchAction），不抓取、不轉載其內容。
- Google 地圖：登山口座標導航連結。
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from urllib.parse import quote

BIJI_SEARCH = "https://hiking.biji.co/index.php?q=search&qStr="
GMAPS = "https://www.google.com/maps/search/?api=1&query="

# 林業署步道分級（1 最容易～6 最困難），對照官方「步道分級」說明的大意
TRAIL_LEVELS = {
    "1": "1 級：路面平整，老少咸宜",
    "2": "2 級：短程登山步道，一般體能可走",
    "3": "3 級：有坡度與階梯，需基本體能",
    "4": "4 級：較陡、路況較原始，需健行經驗",
    "5": "5 級：長距離或高海拔，需登山裝備與經驗",
    "6": "6 級：困難路線，需完整登山經驗與裝備",
}


def _load(name: str) -> dict:
    return json.loads(files("hiking_mcp").joinpath("data", name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def small100() -> dict:
    data = _load("small100.json")
    for p in data["peaks"]:
        p["biji_url"] = BIJI_SEARCH + quote(p["name"])
    return data


@lru_cache(maxsize=1)
def forest_trails() -> dict:
    data = _load("forest_trails.json")
    for t in data["trails"]:
        t["biji_url"] = BIJI_SEARCH + quote(t["name"])
        t["level_text"] = TRAIL_LEVELS.get(str(t.get("difficulty")), "")
        for e in t["entrances"]:
            e["map_url"] = f"{GMAPS}{e['lat']},{e['lon']}"
    data["levels"] = TRAIL_LEVELS
    return data


def _match(keyword: str, *fields: str) -> bool:
    k = keyword.strip().replace("台", "臺")
    return not k or any(k in (f or "").replace("台", "臺") for f in fields)


def search_small(keyword: str = "", county: str = "") -> list[dict]:
    return [p for p in small100()["peaks"]
            if _match(keyword, p["name"], p["alias"], p["note"]) and _match(county, p["district"])]


def search_trails(keyword: str = "", county: str = "", max_level: int = 6, national_only: bool = False) -> list[dict]:
    out = []
    for t in forest_trails()["trails"]:
        lvl = int(t["difficulty"]) if str(t.get("difficulty", "")).isdigit() else 0
        if lvl > max_level or (national_only and not t["national"]):
            continue
        if _match(keyword, t["name"], t["system"], t["sub_system"], t["special"]) and _match(county, t["location"]):
            out.append(t)
    return out
