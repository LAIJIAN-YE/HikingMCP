"""小百岳與林業署自然步道（大眾路線）。資料由 scripts/build_extra.py 離線建置。

這兩類路線大多不需入園／入山申請，所以只提供清單、查詢與外部連結：
- 小百岳軌跡：scripts/build_small_tracks.py 由 OpenStreetMap 路網與 SRTM 海拔算出（最近車道 → 山頂）。
- Google 地圖：登山口座標導航連結。
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files

from .effort import HIGH_ALTITUDE_M, effort, nav_url, scale, times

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
    try:
        tracks = _load("small_tracks.json")
    except FileNotFoundError:
        tracks = {"peaks": {}, "source": "", "note": ""}
    for p in data["peaks"]:
        t = tracks["peaks"].get(str(p["no"]), {})
        p["coords"] = {"lat": t["lat"], "lon": t["lon"]} if "lat" in t else None
        p["map_url"] = f"{GMAPS}{t['lat']},{t['lon']}" if "lat" in t else None
        routes = t.get("routes") or ([t] if t.get("file") else [])
        p["tracks"] = []
        for r in routes:
            x = {k: r[k] for k in ("file", "label", "trail_name", "road_name", "distance_km", "ascent_m", "descent_m",
                                   "max_ele_m", "start_ele_m", "trailhead", "road_to_summit") if k in r}
            th = x["trailhead"]
            x["trailhead_map_url"] = f"{GMAPS}{th['lat']},{th['lon']}"
            x["trailhead_nav_url"] = nav_url(th["lat"], th["lon"])
            x.update(effort(x["distance_km"], x["ascent_m"]) or {})
            x.update(times(x["distance_km"], x["ascent_m"], x["descent_m"], out_and_back=True))  # 小百岳多半原路來回
            p["tracks"].append(x)
        seen: dict[str, int] = {}
        for i, x in enumerate(p["tracks"], 1):   # 同名路線（例如都從同一條路進去）加上編號區分
            lab = x.get("label") or f"路線 {i}"
            seen[lab] = seen.get(lab, 0) + 1
            x["label"] = lab if seen[lab] == 1 else f"{lab}（{seen[lab]}）"
        p["track"] = p["tracks"][0] if p["tracks"] else None
    data["tracks_source"] = tracks.get("source", "")
    data["tracks_note"] = tracks.get("note", "")
    return data


@lru_cache(maxsize=1)
def forest_trails() -> dict:
    data = _load("forest_trails.json")
    for t in data["trails"]:
        t["level_text"] = TRAIL_LEVELS.get(str(t.get("difficulty")), "")
        for e in t["entrances"]:
            e["map_url"] = f"{GMAPS}{e['lat']},{e['lon']}"
            e["nav_url"] = nav_url(e["lat"], e["lon"])
        # 沒有軌跡：爬升用「最高海拔 − 最低登山口海拔」估計（淨爬升，實際上上下下會更多）
        top = float(t["altitude_m"]) if str(t.get("altitude_m", "")).replace(".", "", 1).isdigit() else None
        eles = [e["ele"] for e in t["entrances"] if e.get("ele") is not None]
        t["est_ascent_m"] = round(max(0.0, top - min(eles))) if top is not None and eles else None
        t["high_altitude"] = (top or 0) >= HIGH_ALTITUDE_M
        t.update(effort(t["length_km"], t["est_ascent_m"]) or {"effort_km": None, "effort_level": None})
        t.update(times(t["length_km"], t["est_ascent_m"], 0))
    data["levels"] = TRAIL_LEVELS
    data["effort_scale"] = scale()
    return data


@lru_cache(maxsize=1)
def en_names() -> dict:
    """英文介面用的名稱對照（scripts/build_en_names.py 產生）。"""
    try:
        return _load("en_names.json")
    except FileNotFoundError:
        return {"note": "", "names": {}}


def _match(keyword: str, *fields: str) -> bool:
    k = keyword.strip().replace("台", "臺")
    return not k or any(k in (f or "").replace("台", "臺") for f in fields)


def search_small(keyword: str = "", county: str = "") -> list[dict]:
    return [p for p in small100()["peaks"]
            if _match(keyword, p["name"], p["alias"], p["note"]) and _match(county, p["district"])]


def search_trails(keyword: str = "", county: str = "", max_level: int = 6, national_only: bool = False) -> list[dict]:
    out = []
    for t in forest_trails()["trails"]:
        lvl = t.get("effort_level")
        if (max_level < 6 and lvl is None) or (lvl or 0) > max_level or (national_only and not t["national"]):
            continue
        if _match(keyword, t["name"], t["system"], t["sub_system"], t["special"]) and _match(county, t["location"]):
            out.append(t)
    return out
