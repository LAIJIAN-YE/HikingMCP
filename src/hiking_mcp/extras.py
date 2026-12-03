"""小百岳與林業署自然步道（大眾路線）。資料由 scripts/build_extra.py 離線建置。

這兩類路線大多不需入園／入山申請，所以只提供清單、查詢與外部連結：
- 小百岳軌跡：scripts/build_small_tracks.py 由 OpenStreetMap 路網與 SRTM 海拔算出（最近車道 → 山頂）。
- Google 地圖：登山口座標導航連結。
"""

from __future__ import annotations

import json
import re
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


def _dupes(kind: str) -> dict[str, str]:
    """跟小百岳、中級山重複的步道（scripts/build_trail_dupes.py 產生）：{步道 id: 「小百岳 X」或「中級山 X」}。"""
    try:
        d = _load("trail_dupes.json").get(kind, {})
    except FileNotFoundError:
        return {}
    return {str(k): v[:40] for k, v in d.items() if isinstance(v, str) and v.startswith(("小百岳 ", "中級山 "))}


def _forest_route_for(peak: str, near: dict | None) -> dict | None:
    """小百岳若有同名的林業署步道（例如加里山 → 加里山登山步道）且有軌跡，轉成一條小百岳路線。"""
    for t in forest_trails()["trails"]:
        g = t.get("gpx")
        if not g or not t["entrances"] or not t["name"].startswith(peak) or not near:
            continue
        # 同名不一定同一座山（例如不同縣市都有石門山）：登山口要在山頂 5 公里內
        from math import cos, radians
        if min(((e["lat"] - near["lat"]) * 111) ** 2 + ((e["lon"] - near["lon"]) * 111 * cos(radians(near["lat"]))) ** 2
               for e in t["entrances"]) > 25:
            continue
        e = min(t["entrances"], key=lambda x: x.get("ele") or 9999)
        km = g["distance_km"]
        x = {"file": g["file"], "label": f"{t['name']}（林業署{'官方軌跡' if g.get('source') == 'official' else '步道'}）",
             "trail_name": t["name"], "road_name": "", "distance_km": km, "ascent_m": g["ascent_m"], "descent_m": g["descent_m"],
             "max_ele_m": g.get("max_ele_m"), "start_ele_m": round(e["ele"]) if e.get("ele") is not None else None,
             "trailhead": {"lat": e["lat"], "lon": e["lon"]}, "road_to_summit": False,
             "trailhead_map_url": f"{GMAPS}{e['lat']},{e['lon']}", "trailhead_nav_url": nav_url(e["lat"], e["lon"])}
        x.update(effort(km, g["ascent_m"]) or {})
        x.update(times(km, g["ascent_m"], g["descent_m"], out_and_back=True))
        return x
    return None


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
        official = _forest_route_for(p["name"], p["coords"])
        if official:
            # 官方軌跡不太長（≤ 5 公里或 ≤ 最短路線 2 倍）才排第一；步道群之類的長軌跡放最後
            shortest = min((x["distance_km"] for x in p["tracks"]), default=None)
            if shortest is None or official["distance_km"] <= max(5, 2 * shortest):
                p["tracks"].insert(0, official)
            else:
                p["tracks"].append(official)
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
    try:
        official_meta = _load("forest_tracks.json")
    except FileNotFoundError:
        official_meta = {"tracks": {}}
    official = official_meta["tracks"]
    # 沒有官方軌跡時，用 OSM 上同名、位置相近的步道（scripts/build_osm_trails.py 標記 forest_id）
    try:
        osm_for = {x["forest_id"]: x for x in _load("osm_trails.json")["trails"] if x.get("forest_id")}
    except FileNotFoundError:
        osm_for = {}
    for t in data["trails"]:
        t["level_text"] = TRAIL_LEVELS.get(str(t.get("difficulty")), "")
        for e in t["entrances"]:
            e["map_url"] = f"{GMAPS}{e['lat']},{e['lon']}"
            e["nav_url"] = nav_url(e["lat"], e["lon"])
        # 沒有軌跡：爬升用「最高海拔 − 最低登山口海拔」估計（淨爬升，實際上上下下會更多）
        top = float(t["altitude_m"]) if str(t.get("altitude_m", "")).replace(".", "", 1).isdigit() else None
        eles = [e["ele"] for e in t["entrances"] if e.get("ele") is not None]
        t["est_ascent_m"] = round(max(0.0, top - min(eles))) if top is not None and eles else None
        # 「最高海拔」不比登山口高（資料只記到登山口附近），估計值沒有意義：當作未知，不要顯示成 0
        if t["est_ascent_m"] is not None and t["est_ascent_m"] < 20 and (t["length_km"] or 0) > 2:
            t["est_ascent_m"] = None
        t["high_altitude"] = (top or 0) >= HIGH_ALTITUDE_M
        t.update(effort(t["length_km"], t["est_ascent_m"]) or {"effort_km": None, "effort_level": None})
        t.update(times(t["length_km"], t["est_ascent_m"], 0))
        # 有林業署官方軌跡：改用軌跡實際算出的上升下降（方向不一定，取較大者當去程上升）
        g = official.get(t["id"]) or osm_for.get(t["id"])
        if t["length_km"] is None and g:   # 官方資料沒有長度：用軌跡長度
            t["length_km"] = g["distance_km"]
            t["length_from_track"] = True
        t["gpx"] = None
        if g:
            km = t["length_km"] if t["length_km"] is not None else g["distance_km"]
            up, down = max(g["ascent_m"], g["descent_m"]), min(g["ascent_m"], g["descent_m"])
            t["gpx"] = {"file": g["file"], "distance_km": g["distance_km"], "ascent_m": up, "descent_m": down, "max_ele_m": g["max_ele_m"]}
            t["ascent_source"] = "track" if t["id"] in official else "osm"
            t["gpx"]["source"] = "official" if t["id"] in official else "osm"
            t.update(effort(km, up) or {})
            t.update(times(km, up, down, out_and_back=True))
        else:
            t["ascent_source"] = "estimate"
        # 多來源比對：官方軌跡、OSM 同名步道、海拔估計，列出上升的範圍
        srcs = {}
        if t["id"] in official:
            o = official[t["id"]]
            srcs["official"] = max(o["ascent_m"], o["descent_m"])
        if t["id"] in osm_for:
            o = osm_for[t["id"]]
            srcs["osm"] = max(o["ascent_m"], o["descent_m"])
        if t["est_ascent_m"] is not None:
            srcs["estimate"] = t["est_ascent_m"]
        t["ascent_sources"] = srcs
        t["ascent_range_m"] = [min(srcs.values()), max(srcs.values())] if srcs else None
    dup = _dupes("forest")
    for t in data["trails"]:
        t["dup_of"] = dup.get(str(t["id"]), "")   # 網頁「步道」清單不列，改到小百岳／中級山看
    data["levels"] = TRAIL_LEVELS
    data["tracks_source"] = official_meta.get("source", "")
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


def _county_points() -> list[tuple[float, float, str]]:
    """已知縣市的點（林業署登山口、小百岳山頂），用來估算溫泉在哪個縣市（取最近的點）。"""
    pts = [(e["lat"], e["lon"], t["county"]) for t in forest_trails()["trails"] for e in t["entrances"] if t.get("county")]
    pts += [(p["coords"]["lat"], p["coords"]["lon"], p["district"].split("、")[0].replace("台", "臺"))
            for p in small100()["peaks"] if p.get("coords")]
    return pts


@lru_cache(maxsize=1)
def hot_springs() -> dict:
    """野溪溫泉與溫泉區（scripts/build_hotsprings.py 產生；還沒建置時回傳空清單）。"""
    try:
        data = _load("hotsprings.json")
    except FileNotFoundError:
        return {"source": "", "note": "", "springs": []}
    known = _county_points()
    for s in data["springs"]:
        near = min(known, key=lambda k: (k[0] - s["lat"]) ** 2 + (k[1] - s["lon"]) ** 2) if known else None
        s["county"] = near[2] if near else ""
        s["map_url"] = f"{GMAPS}{s['lat']},{s['lon']}"
        s["nav_url"] = nav_url(s["lat"], s["lon"])
        seen: dict[str, int] = {}
        for i, r in enumerate(s.get("routes", []), 1):
            th = r["trailhead"]
            r["trailhead_map_url"] = f"{GMAPS}{th['lat']},{th['lon']}"
            r["trailhead_nav_url"] = nav_url(th["lat"], th["lon"])
            # 溫泉多在溪谷：去程下切、回程爬升，體力等級用上升與下降較大者
            r.update(effort(r["distance_km"], max(r["ascent_m"], r["descent_m"])) or {})
            r.update(times(r["distance_km"], r["ascent_m"], r["descent_m"], out_and_back=True))
            lab = r.get("label") or f"路線 {i}"
            seen[lab] = seen.get(lab, 0) + 1
            r["label"] = lab if seen[lab] == 1 else f"{lab}（{seen[lab]}）"
        s["tracks"] = s.pop("routes", [])
        s["track"] = s["tracks"][0] if s["tracks"] else None
    return data


_FILE_OK = re.compile(r"(?:osm|small|hs|ot|ft|ap|mid|tv)-\d{1,12}(?:-\d)?\.gpx")


# 名稱太籠統（看不出是哪裡的步道）就不列在「更多步道」
GENERIC_NAMES = {"步道", "登山步道", "森林步道", "環山步道", "環湖步道", "櫻花步道", "健行步道", "自然步道", "親山步道",
                 "景觀步道", "生態步道", "登山路線", "登山路徑", "古道", "山徑", "產業道路步道"}


def _ok_track(t: dict) -> bool:
    try:
        th = t["trailhead"]
        return bool(_FILE_OK.fullmatch(str(t["file"]))) and all(
            isinstance(v, (int, float)) for v in (t["distance_km"], t["ascent_m"], t["descent_m"], th["lat"], th["lon"]))
    except (KeyError, TypeError):
        return False


@lru_cache(maxsize=1)
def baiyue_approach() -> dict:
    """百岳「登山口 → 山頂」完整路線（scripts/build_baiyue_approach.py 產生）。"""
    try:
        data = _load("baiyue_approach.json")
    except FileNotFoundError:
        return {"source": "", "note": "", "peaks": {}}
    data["peaks"] = {k: a for k, a in data["peaks"].items() if _ok_track(a)}
    # 多來源估計（scripts/build_climb_ensemble.py）：用排除極端值後的中位數取代單一來源的上升下降
    try:
        ens = _load("climb_ensemble.json")["peaks"]
    except FileNotFoundError:
        ens = {}
    for name, a in data["peaks"].items():
        e = ens.get(name)
        if e and e.get("kept", 0) >= 8:
            a["ascent_m"], a["descent_m"] = e["ascent"]["median"], e["descent"]["median"]
            a["ascent_range_m"] = [e["ascent"]["lo"], e["ascent"]["hi"]]
            a["descent_range_m"] = [e["descent"]["lo"], e["descent"]["hi"]]
            a["estimates"] = {"n": e["n"], "kept": e["kept"], "consistent": e["consistent"]}
    for a in data["peaks"].values():
        th = a["trailhead"]
        a["trailhead_nav_url"] = nav_url(th["lat"], th["lon"])
        a["trailhead_map_url"] = f"{GMAPS}{th['lat']},{th['lon']}"
        a.update(effort(a["distance_km"], a["ascent_m"]) or {})
        a.update(times(a["distance_km"], a["ascent_m"], a["descent_m"], out_and_back=True))
    return data


OUTLYING_COUNTIES = {"澎湖縣", "金門縣", "連江縣"}
# 本島縣市底下的離島（緯度、經度範圍）：綠島、蘭嶼、小琉球、龜山島
OUTLYING_ISLANDS = ((22.62, 22.70, 121.45, 121.52), (21.98, 22.10, 121.48, 121.62),
                    (22.31, 22.37, 120.34, 120.40), (24.83, 24.86, 121.93, 121.97))


def on_main_island(county: str, lat: float, lon: float) -> bool:
    """台灣本島（不含澎湖、金門、馬祖，以及綠島、蘭嶼、小琉球、龜山島）。"""
    if county.replace("台", "臺") in OUTLYING_COUNTIES or lon < 119.9:
        return False
    return not any(a <= lat <= b and c <= lon <= d for a, b, c, d in OUTLYING_ISLANDS)


@lru_cache(maxsize=1)
def desserts() -> dict:
    """台灣本島的冰品、豆花、傳統甜品店（scripts/build_desserts.py 產生；離島的店不列）。"""
    try:
        data = _load("desserts.json")
    except FileNotFoundError:
        return {"source": "", "note": "", "kinds": {}, "shops": []}
    data["shops"] = [s for s in data["shops"] if on_main_island(s.get("county", ""), s["lat"], s["lon"])]
    for s in data["shops"]:
        s["nav_url"] = nav_url(s["lat"], s["lon"])
    return data


@lru_cache(maxsize=1)
def mid_peaks() -> dict:
    """全台中級山（海拔 1,000～2,999 公尺具名山頭）與登頂路線（scripts/build_mid_peaks.py 產生）。"""
    try:
        data = _load("mid_peaks.json")
    except FileNotFoundError:
        return {"source": "", "note": "", "peaks": []}
    # 數值欄位不合格的山頭略過：一筆壞資料不該讓整個 /api/mid 回 500
    data["peaks"] = [p for p in data["peaks"] if isinstance(p, dict) and isinstance(p.get("name"), str)
                     and all(isinstance(p.get(k), (int, float)) and not isinstance(p.get(k), bool)
                             for k in ("id", "ele", "lat", "lon"))]
    for p in data["peaks"]:
        p["map_url"] = f"{GMAPS}{p['lat']},{p['lon']}"
        p["osm_url"] = f"https://www.openstreetmap.org/node/{int(p['id'])}"
        p["band"] = min(2500, max(1000, int(p["ele"]) // 500 * 500))
        p["high_altitude"] = p["ele"] >= HIGH_ALTITUDE_M
        p["tracks"] = []
        for r in p.pop("routes", []):
            if not _ok_track(r):   # 檔名或數值不合格的路線略過（防建置資料被汙染）
                continue
            th = r["trailhead"]
            x = {k: r[k] for k in ("file", "label", "trail_name", "road_name", "distance_km", "ascent_m", "descent_m",
                                   "max_ele_m", "start_ele_m", "trailhead", "road_to_summit") if k in r}
            x["trailhead_map_url"] = f"{GMAPS}{th['lat']},{th['lon']}"
            x["trailhead_nav_url"] = nav_url(th["lat"], th["lon"])
            x.update(effort(x["distance_km"], x["ascent_m"]) or {})
            x.update(times(x["distance_km"], x["ascent_m"], x["descent_m"], out_and_back=True))
            p["tracks"].append(x)
        p["track"] = p["tracks"][0] if p["tracks"] else None
    return data


def search_mid_peaks(keyword: str = "", county: str = "", min_ele: int = 0, max_ele: int = 3000,
                     max_level: int = 6, with_route: bool = False) -> list[dict]:
    out = []
    for p in mid_peaks()["peaks"]:
        lvl = (p["track"] or {}).get("effort_level")
        if (_match(keyword, p["name"] + p.get("alias", "")) and _match(county, p["county"]) and min_ele <= p["ele"] < max_ele
                and (not with_route or p["track"]) and (max_level >= 6 or (lvl is not None and lvl <= max_level))):
            out.append(p)
    return out


def search_desserts(keyword: str = "", county: str = "", kind: str = "") -> list[dict]:
    return [s for s in desserts()["shops"]
            if (not kind or s["kind"] == kind) and _match(keyword, s["name"]) and _match(county, s["county"])]


@lru_cache(maxsize=1)
def planner() -> dict:
    """百岳行程規劃路網（scripts/build_planner.py 產生）。"""
    try:
        data = _load("planner.json")
    except FileNotFoundError:
        return {"source": "", "note": "", "nodes": [], "edges": [], "groups": []}
    linked = {e["a"] for e in data["edges"]} | {e["b"] for e in data["edges"]}
    for g in data["groups"]:
        g["nodes"] = [i for i in g["nodes"] if i in linked]
        g["peaks"] = [data["nodes"][i]["name"] for i in g["nodes"] if data["nodes"][i]["kind"] == "peak"]
    data["groups"] = [g for g in data["groups"] if len(g["nodes"]) >= 2 and g["peaks"]]
    return data


@lru_cache(maxsize=1)
def poi() -> dict:
    """登山口周邊：最後一間便利商店、下山順路美食（scripts/build_poi.py 產生）。"""
    try:
        return _load("poi.json")
    except FileNotFoundError:
        return {"source": "", "note": "", "trailheads": {}}


def poi_summary() -> dict:
    """給網頁一開始載入用：只有便利商店、公廁與美食家數（美食清單點開才另外抓，資料小很多）。"""
    data = poi()
    ths = {k: {"store": v.get("store"), "toilet": v.get("toilet"), "nf": len(v.get("food") or [])}
           for k, v in data["trailheads"].items()}
    return {**{k: data.get(k, "") for k in ("source", "note", "built_at")}, "trailheads": ths}


def poi_food(key: str) -> list | None:
    v = poi()["trailheads"].get(key)
    return v.get("food") or [] if v else None


def poi_for(lat: float, lon: float) -> dict | None:
    return poi()["trailheads"].get(f"{lat:.5f},{lon:.5f}")


@lru_cache(maxsize=1)
def osm_trails() -> dict:
    """OSM 全台具名步道（scripts/build_osm_trails.py 產生），格式整理成跟小百岳路線一樣，方便共用畫面。"""
    try:
        data = _load("osm_trails.json")
    except FileNotFoundError:
        data = {"source": "", "note": "", "trails": []}
    try:   # 郊山縱走（scripts/build_traverses.py）：依序經過的山頭沿 OSM 路網算出，格式與 OSM 步道相同
        tv = _load("traverses.json")
        data["trails"] = [x for x in tv.get("trails", []) if x.get("traverse") is True] + data["trails"]
        data["traverse_source"], data["traverse_note"] = tv.get("source", ""), tv.get("note", "")
    except FileNotFoundError:
        pass
    known = _county_points()
    dup = _dupes("osm")
    # 林業署同名步道的軌跡已併到林業署那邊；檔名或數值不合格的項目一律略過（防建置資料被汙染）
    data["trails"] = [t for t in data["trails"] if not t.get("forest_id") and _ok_track(t) and t["name"] not in GENERIC_NAMES]
    for t in data["trails"]:
        th = t["trailhead"]
        if "縱走" in t["name"] and not t.get("traverse"):
            # OSM 上的縱走路線：時間以單程計，不算來回；路段由多段拼成，頭尾不可靠，不判斷是否 O 型
            t["traverse"], t["loop"] = True, False
        near = min(known, key=lambda k: (k[0] - th["lat"]) ** 2 + (k[1] - th["lon"]) ** 2) if known else None
        t["county"] = near[2] if near else ""
        top = t.get("max_ele_m") or 0
        t["zone"] = "high" if top >= 3000 else "mid" if top >= 1500 else "low"
        t["high_altitude"] = top >= HIGH_ALTITUDE_M
        route = {"file": t["file"], "label": t["name"], "distance_km": t["distance_km"], "ascent_m": t["ascent_m"],
                 "descent_m": t["descent_m"], "max_ele_m": t["max_ele_m"], "start_ele_m": t["start_ele_m"],
                 "trailhead": th, "road_to_summit": False, "traverse": bool(t.get("traverse")), "loop": bool(t.get("loop")), "peaks_known": bool(t.get("peaks")),
                 "trailhead_map_url": f"{GMAPS}{th['lat']},{th['lon']}", "trailhead_nav_url": nav_url(th["lat"], th["lon"]),
                 **(effort(t["distance_km"], t["ascent_m"]) or {}),
                 **times(t["distance_km"], t["ascent_m"], t["descent_m"], out_and_back=not t.get("traverse"))}
        t["tracks"] = [route]
        t["track"] = route
        t["osm_url"] = f"https://www.openstreetmap.org/{t['osm']}"
        t["dup_of"] = dup.get(str(t["id"]), "")
    return data


def search_osm_trails(keyword: str = "", county: str = "", max_level: int = 6) -> list[dict]:
    out = []
    for t in osm_trails()["trails"]:
        lvl = t["track"].get("effort_level")
        if (max_level < 6 and lvl is None) or (lvl or 0) > max_level:
            continue
        if _match(keyword, t["name"]) and _match(county, t["county"]):
            out.append(t)
    return out


def search_hot_springs(keyword: str = "", county: str = "", wild_only: bool = True) -> list[dict]:
    return [s for s in hot_springs()["springs"]
            if (not wild_only or s["kind"] == "wild") and _match(keyword, s["name"], s["name_en"]) and _match(county, s["county"])]


def search_trails(keyword: str = "", county: str = "", max_level: int = 6, national_only: bool = False) -> list[dict]:
    out = []
    for t in forest_trails()["trails"]:
        lvl = t.get("effort_level")
        if (max_level < 6 and lvl is None) or (lvl or 0) > max_level or (national_only and not t["national"]):
            continue
        if _match(keyword, t["name"], t["system"], t["sub_system"], t["special"]) and _match(county, t["location"]):
            out.append(t)
    return out
