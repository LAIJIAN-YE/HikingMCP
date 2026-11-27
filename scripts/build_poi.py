"""建置登山口周邊資訊（離線執行，結果存進 src/hiking_mcp/data/poi.json）：
- 去登山口前最後補給：離登山口最近、有廁所的 7-ELEVEN、全家、萊爾富（OSM toilets=yes 優先；沒標示的註明廁所未確認），以及登山口附近公廁。
- 下山順路美食：登山口往最近便利商店（下山往鄉鎮）方向、1.5 公里走廊內的餐廳、小吃、咖啡、冰品（最多 12 家，依離登山口距離排序）。

資料來源：OpenStreetMap（© OpenStreetMap contributors，ODbL），經 Overpass API。
OSM 沒有評分；網站只提供名稱、類型、距離與 Google 地圖連結（評價請在 Google 地圖查看）。

執行：.venv\\Scripts\\python.exe scripts\\build_poi.py（需先有 small_tracks、forest_trails、hotsprings、tracks 資料）
"""

from __future__ import annotations

import importlib.util
import json
import math
import re
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build_small_tracks", HERE / "build_small_tracks.py")
st = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(st)
DATA = st.DATA
TAIWAN = "(21.8,118.1,26.4,122.1)"
STORE_RX = re.compile(r"(7-?ELEVEN|7-?11|統一超商|全家|Family ?Mart|萊爾富|Hi-?Life)", re.I)
BRANDS = [("7-ELEVEN", re.compile(r"7-?ELEVEN|7-?11|統一超商", re.I)), ("全家", re.compile(r"全家|Family ?Mart", re.I)),
          ("萊爾富", re.compile(r"萊爾富|Hi-?Life", re.I))]
FOOD_RADIUS_M = 5000
FOOD_MAX = 12
STORE_MAX_M = 40000
TOILET_DETOUR_M = 10000  # 為了有廁所的便利商店，最多願意比最近那間多遠
CUISINE_ZH = {"chinese": "中式", "taiwanese": "台式", "japanese": "日式", "noodle": "麵食", "noodles": "麵食", "coffee_shop": "咖啡",
              "burger": "漢堡", "pizza": "披薩", "ramen": "拉麵", "hot_pot": "火鍋", "bubble_tea": "手搖飲", "ice_cream": "冰品",
              "breakfast": "早餐", "dumpling": "水餃", "seafood": "海鮮", "barbecue": "燒烤", "vegetarian": "素食", "korean": "韓式",
              "thai": "泰式", "italian": "義式", "american": "美式", "western": "西式", "rice": "飯類", "beef_noodle": "牛肉麵",
              "hakka": "客家菜", "indigenous": "原住民風味", "local": "在地小吃", "bakery": "麵包", "regional": "在地料理"}
AMENITY_ZH = {"restaurant": "餐廳", "fast_food": "小吃速食", "cafe": "咖啡", "food_court": "美食街", "ice_cream": "冰品"}


def hav(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def trailheads() -> dict[str, tuple[float, float]]:
    """網站上所有登山口（百岳路線最低端點、小百岳、林業署步道、野溪溫泉）。key = 'lat,lon'（5 位小數）。"""
    sys.path.insert(0, str(HERE.parent / "src"))
    from hiking_mcp import extras
    from hiking_mcp.baiyue import load_peaks, peak_tracks
    pts: list[tuple[float, float]] = []
    for p in extras.small100()["peaks"]:
        pts += [(x["trailhead"]["lat"], x["trailhead"]["lon"]) for x in p["tracks"]]
    for t in extras.forest_trails()["trails"]:
        pts += [(e["lat"], e["lon"]) for e in t["entrances"]]
    for s in extras.hot_springs()["springs"]:
        pts += [(x["trailhead"]["lat"], x["trailhead"]["lon"]) for x in s["tracks"]]
    for a in extras.baiyue_approach()["peaks"].values():
        pts.append((a["trailhead"]["lat"], a["trailhead"]["lon"]))
    for t in extras.osm_trails()["trails"]:
        pts.append((t["trailhead"]["lat"], t["trailhead"]["lon"]))
    for pk in load_peaks():
        ths = [h for x in peak_tracks(pk["name"]) for h in x["trailheads"] if h.get("ele") is not None]
        pts += [(h["lat"], h["lon"]) for h in ths]
    return {f"{la:.5f},{lo:.5f}": (la, lo) for la, lo in pts}


def grid(items, cell=0.05):
    g: dict[tuple[int, int], list] = {}
    for it in items:
        g.setdefault((int(it["lat"] / cell), int(it["lon"] / cell)), []).append(it)
    return g, cell


def near(g, cell, lat, lon, radius_m):
    r = int(radius_m / 5000) + 1
    ci, cj = int(lat / cell), int(lon / cell)
    out = []
    for i in range(ci - r, ci + r + 1):
        for j in range(cj - r, cj + r + 1):
            for it in g.get((i, j), []):
                d = hav((lat, lon), (it["lat"], it["lon"]))
                if d <= radius_m:
                    out.append((d, it))
    return sorted(out, key=lambda x: x[0])


CORRIDOR_M = 1500        # 「順路」：離「登山口 → 最近便利商店」這條線多遠以內
BEYOND_M = 3000          # 過了便利商店再往山下延伸多遠（通常是往鄉鎮的方向）


def along_way(th: tuple[float, float], store: tuple[float, float], fg, fc) -> list[tuple[float, dict]]:
    """下山順路的店家：以登山口到最近便利商店的方向當作下山路線（直線近似），
    取離這條線 1.5 公里內、而且在登山口到「便利商店再往前 3 公里」之間的店家，依離登山口的距離排序。"""
    lat0 = math.radians(th[0])
    to_xy = lambda p: ((p[1] - th[1]) * 111320 * math.cos(lat0), (p[0] - th[0]) * 110540)
    sx, sy = to_xy(store)
    seg = math.hypot(sx, sy) or 1.0
    ux, uy = sx / seg, sy / seg
    reach = seg + BEYOND_M
    cands = near(fg, fc, th[0], th[1], reach + CORRIDOR_M)
    out = []
    for d, it in cands:
        x, y = to_xy((it["lat"], it["lon"]))
        along = x * ux + y * uy
        off = abs(x * uy - y * ux)
        if (-1000 <= along <= reach and off <= CORRIDOR_M) or d <= 1000:
            out.append((d, it))
    return out[:FOOD_MAX]


def store_name(x: dict) -> str:
    """「7-ELEVEN 竹子湖門市」：有分店名就用分店名，否則用 OSM 名稱（去掉跟品牌重複的部分）。"""
    if x.get("branch"):
        b = x["branch"]
        return b if b.endswith(("門市", "店")) else f"{b}門市"
    n = re.sub(r"(7-?ELEVEN|7-?11|統一超商|全家便利商店|全家|Family ?Mart|萊爾富便利商店|萊爾富|Hi-?Life)", "", x["name"], flags=re.I).strip(" -")
    return n


def main() -> None:
    ths = trailheads()
    print(f"登山口 {len(ths)} 個")

    print("便利商店（全台）")
    raw = st.overpass_strict(f'[out:json][timeout:180];nwr["shop"="convenience"]{TAIWAN};out center tags;', deadline=170)
    stores = []
    for e in raw["elements"]:
        tags = e.get("tags", {})
        label = " ".join(tags.get(k, "") for k in ("brand", "name", "brand:zh", "name:en", "operator"))
        brand = next((b for b, rx in BRANDS if rx.search(label)), None)
        lat = e.get("lat") or e.get("center", {}).get("lat")
        lon = e.get("lon") or e.get("center", {}).get("lon")
        if brand and lat:
            toilet = {"yes": "yes", "customers": "yes", "no": "no"}.get(tags.get("toilets", ""), "unknown")
            if toilet == "no":
                continue   # 明確標示沒有廁所的不選
            stores.append({"brand": brand, "name": tags.get("name", brand), "branch": tags.get("branch", ""), "lat": lat, "lon": lon,
                           "toilet": toilet})
    print(f"  7-ELEVEN／全家／萊爾富 共 {len(stores)} 間")

    print("公共廁所（全台）")
    raw = st.overpass_strict(f'[out:json][timeout:180];nwr["amenity"="toilets"]{TAIWAN};out center;', deadline=170)
    toilets = []
    for e in raw["elements"]:
        lat = e.get("lat") or e.get("center", {}).get("lat")
        lon = e.get("lon") or e.get("center", {}).get("lon")
        if lat:
            toilets.append({"lat": round(lat, 6), "lon": round(lon, 6)})
    print(f"  公廁 {len(toilets)} 處")

    print("餐飲（全台）")
    raw = st.overpass_strict(
        f'[out:json][timeout:180];nwr["amenity"~"^(restaurant|fast_food|cafe|food_court|ice_cream)$"]["name"]{TAIWAN};out center tags;',
        deadline=170)
    foods = []
    for e in raw["elements"]:
        tags = e.get("tags", {})
        lat = e.get("lat") or e.get("center", {}).get("lat")
        lon = e.get("lon") or e.get("center", {}).get("lon")
        if not lat or STORE_RX.search(tags.get("name", "")):
            continue
        cuisine = [CUISINE_ZH.get(c.strip(), "") for c in tags.get("cuisine", "").split(";")]
        foods.append({
            "name": tags["name"], "kind": AMENITY_ZH.get(tags.get("amenity", ""), ""), "cuisine": "、".join(c for c in cuisine if c),
            "hours": tags.get("opening_hours", "")[:80], "lat": round(lat, 6), "lon": round(lon, 6), "osm": f"{e['type'][0]}{e['id']}",
        })
    print(f"  餐飲 {len(foods)} 家")

    sg, sc = grid(stores, 0.1)
    tg, tc = grid(toilets, 0.05)
    fg, fc = grid(foods, 0.05)
    out = {}
    for key, (lat, lon) in ths.items():
        s = near(sg, sc, lat, lon, STORE_MAX_M)
        if s:
            # 優先選標示「有廁所」的：多繞不超過 10 公里就選它，否則用最近的一間（廁所未確認）
            with_wc = [x for x in s if x[1]["toilet"] == "yes" and x[0] <= s[0][0] + TOILET_DETOUR_M]
            if with_wc:
                s = with_wc
            f = along_way((lat, lon), (s[0][1]["lat"], s[0][1]["lon"]), fg, fc)
        else:
            f = near(fg, fc, lat, lon, FOOD_RADIUS_M)[:FOOD_MAX]
        out[key] = {
            "store": ({"brand": s[0][1]["brand"], "name": store_name(s[0][1]), "lat": round(s[0][1]["lat"], 6), "lon": round(s[0][1]["lon"], 6),
                       "dist_km": round(s[0][0] / 1000, 1), "toilet": s[0][1]["toilet"]} if s else None),
            "toilet": ({"lat": w[0][1]["lat"], "lon": w[0][1]["lon"], "dist_km": round(w[0][0] / 1000, 1)}
                       if (w := near(tg, tc, lat, lon, 3000)) else None),
            "food": [{**it, "dist_km": round(d / 1000, 1)} for d, it in f],
        }
    meta = {
        "source": "便利商店與餐飲：© OpenStreetMap contributors（ODbL）",
        "note": "便利商店取離登山口最近、OSM 標示有廁所的 7-ELEVEN、全家、萊爾富（比最近那間多不到 10 公里時）；沒有標示時取最近一間並註明廁所未確認；"
                "實際行車路線上的最後一間可能不同。公廁為登山口 3 公里內 OSM 標記的 amenity=toilets。"
                "美食為「登山口 → 最近便利商店」方向（下山往鄉鎮）1.5 公里走廊內 OSM 有標記的店家，以直線近似，不是實際行車路線；沒有評分，營業時間以店家為準。",
        "built_at": time.strftime("%Y-%m-%d"),
        "trailheads": out,
    }
    (DATA / "poi.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    with_store = sum(1 for v in out.values() if v["store"])
    with_food = sum(1 for v in out.values() if v["food"])
    print(f"完成：{len(out)} 個登山口；有便利商店 {with_store}、有美食 {with_food}；檔案 {(DATA / 'poi.json').stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
