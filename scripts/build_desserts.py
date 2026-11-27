"""全台冰品與豆花店（離線建置，結果存進 src/hiking_mcp/data/desserts.json）。

資料來源：OpenStreetMap（© OpenStreetMap contributors，ODbL），經 Overpass API。
- 店家：amenity=ice_cream、shop=ice_cream，以及餐廳／小吃／咖啡中，名稱或 cuisine 是豆花、冰品、傳統甜品的店
- 縣市：OSM 縣市行政界（admin_level=4）做「點在多邊形內」判斷
OSM 是志工標記，不是完整名錄；沒有評分，營業與否以店家為準。

執行：.venv\\Scripts\\python.exe scripts\\build_desserts.py
"""

from __future__ import annotations

import importlib.util
import json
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
TW = "(21.8,118.1,26.4,122.1)"

DOUHUA = re.compile(r"豆花")
SHAVED = re.compile(r"(剉冰|挫冰|刨冰|雪花冰|綿綿冰|冰店|冰菓|冰果|冰品|冰城|冰室|冰舖|冰鋪|冰饌|冰館|冰坊|圓仔冰|豆腐冰|粉粿冰|冰$)")
ICECREAM = re.compile(r"(冰淇淋|霜淇淋|義式冰|雪糕|gelato|gelateria|ice ?cream|Häagen|Cold Stone|MADO|Baskin|31冰)", re.I)
SWEET = re.compile(r"(芋圓|仙草|愛玉|粉圓|甜湯|甜品|糖水|杏仁豆腐|豆漿豆花)")
NOT = re.compile(r"(紅豆餅|車輪餅|雞蛋糕|鹹湯圓|鮮肉湯圓|冰箱|冰熱|火鍋|燒肉|牛排|拉麵|便當|自助餐)")
CUISINE = re.compile(r"(ice_cream|shaved_ice|frozen_yogurt|dessert|douhua|gelato)")
KIND_ZH = {"douhua": "豆花", "shaved": "剉冰／雪花冰", "icecream": "冰淇淋", "sweet": "傳統甜品"}


def kind_of(tags: dict) -> str | None:
    name = tags.get("name", "")
    if NOT.search(name) and not (DOUHUA.search(name) or SHAVED.search(name)):
        return None
    if DOUHUA.search(name):
        return "douhua"
    if SHAVED.search(name):
        return "shaved"
    if ICECREAM.search(name) or tags.get("amenity") == "ice_cream" or tags.get("shop") == "ice_cream" \
            or re.search(r"(ice_cream|gelato|frozen_yogurt)", tags.get("cuisine", "")):
        return "icecream"
    if SWEET.search(name) or re.search(r"(dessert|douhua|shaved_ice)", tags.get("cuisine", "")):
        return "sweet"
    return None


# ---------------------------------------------------------------- 縣市界（點在多邊形內：所有外框／內框線段一起做奇偶判斷）
def county_polys() -> list[tuple[str, list]]:
    raw = st.overpass_strict(f'[out:json][timeout:180];relation["boundary"="administrative"]["admin_level"="4"]{TW};out geom;', deadline=170)
    out = []
    for r in raw["elements"]:
        name = r.get("tags", {}).get("name", "")
        segs = []
        for m in r.get("members", []):
            g = m.get("geometry")
            if m.get("type") == "way" and g:
                pts = [(p["lon"], p["lat"]) for p in g]
                segs += list(zip(pts, pts[1:]))
        if name in ("福建省", "臺灣省", "台灣省"):   # 省級界和縣市同一層級但範圍包含金門、連江，跳過
            continue
        if name and segs:
            xs = [p[0] for s in segs for p in s]
            ys = [p[1] for s in segs for p in s]
            out.append((name.replace("台", "臺"), segs, (min(xs), min(ys), max(xs), max(ys))))
    return out


def inside(lon: float, lat: float, segs) -> bool:
    c = False
    for (x1, y1), (x2, y2) in segs:
        if (y1 > lat) != (y2 > lat):
            x = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if x > lon:
                c = not c
    return c


def main() -> None:
    eat = st.overpass_strict(
        f'[out:json][timeout:180];nwr["amenity"~"^(restaurant|fast_food|cafe|food_court|ice_cream)$"]["name"]{TW};out center tags;', deadline=170)
    shops = st.overpass_strict(f'[out:json][timeout:180];nwr["shop"~"^(ice_cream|confectionery|pastry)$"]["name"]{TW};out center tags;', deadline=170)
    polys = county_polys()
    print(f"縣市界 {len(polys)} 個：{'、'.join(p[0] for p in polys)}")
    out, seen = [], set()
    for e in eat["elements"] + shops["elements"]:
        tags = e.get("tags", {})
        k = kind_of(tags)
        if not k:
            continue
        lat = e.get("lat") or e.get("center", {}).get("lat")
        lon = e.get("lon") or e.get("center", {}).get("lon")
        if not lat:
            continue
        key = (tags["name"], round(lat, 4), round(lon, 4))
        if key in seen:
            continue
        seen.add(key)
        county = next((n for n, segs, bb in polys if bb[0] <= lon <= bb[2] and bb[1] <= lat <= bb[3] and inside(lon, lat, segs)), "")
        if not county:   # 查詢範圍是矩形，會包到對岸（福州、泉州）；不在任何台灣縣市界內的就不收
            continue
        name = re.sub(r"[\x00-\x1f\x7f  ]", "", tags["name"]).strip()[:60]
        out.append({
            "id": f"{e['type'][0]}{e['id']}", "name": name, "kind": k, "county": county,
            "town": re.sub(r"[\x00-\x1f]", "", tags.get("addr:district", "") or tags.get("addr:city", ""))[:20],
            "hours": re.sub(r"[\x00-\x1f]", "", tags.get("opening_hours", ""))[:80],
            "lat": round(lat, 6), "lon": round(lon, 6),
        })
    out.sort(key=lambda x: (x["county"], x["kind"], x["name"]))
    meta = {
        "source": "© OpenStreetMap contributors（ODbL）：amenity=ice_cream、shop=ice_cream，以及名稱／料理類型為豆花、冰品、傳統甜品的店家；縣市依 OSM 行政界判斷",
        "note": "OpenStreetMap 是志工標記，不是完整名錄，也沒有評分；營業時間與是否還在營業請以店家為準。",
        "kinds": KIND_ZH,
        "built_at": time.strftime("%Y-%m-%d"),
        "shops": out,
    }
    (DATA / "desserts.json").write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    from collections import Counter
    print(f"完成：{len(out)} 家；類型 {dict(Counter(x['kind'] for x in out))}；沒有縣市 {sum(1 for x in out if not x['county'])}")
    print("縣市：", dict(Counter(x["county"] for x in out).most_common(25)))


if __name__ == "__main__":
    main()
