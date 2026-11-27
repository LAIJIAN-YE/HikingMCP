"""建置野溪溫泉清單與步行路線（離線執行，結果存進 src/hiking_mcp/data/hotsprings.json 與 tracks/hs-*.gpx）。

資料來源：OpenStreetMap 的 natural=hot_spring（© OpenStreetMap contributors，ODbL），經 Overpass API。
路線：與小百岳相同，從 OSM 路網找「可開車抵達的道路 → 溫泉」的最短步行路線（最多 3 條），SRTM 海拔算上升下降。

注意：野溪溫泉多在溪谷，雨後暴漲、落石、林道中斷、私有地或保護區禁入都很常見；
OSM 只是群眾標記，不代表可以進入。網站上會清楚標示，出發前請查當地公告。

執行：.venv\\Scripts\\python.exe scripts\\build_hotsprings.py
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
bt = st.bt
DATA, TRACKS = bt.DATA, bt.TRACKS
TAIWAN = "(21.8,119.3,25.4,122.1)"

# 名稱看起來是開發過的溫泉區、旅館、浴室、井口等，就不算「野溪」
DEVELOPED = re.compile(r"(公共|浴室|山莊|飯店|旅館|會館|渡假|度假|湯屋|風呂|會社|一號井|二號井|井$|示範區|溫泉區|警光|總督|將軍)")
WILD_HINT = re.compile(r"(野溪|露頭|溪|洞)")
# 名稱是知名溫泉鄉（多為開發區），沒有「野溪」字樣時歸到「溫泉區」
RESORT_AREAS = {"廬山溫泉", "東埔溫泉", "谷關溫泉", "四重溪溫泉", "知本溫泉", "瑞穗溫泉", "安通溫泉", "泰安溫泉", "清泉溫泉",
                "烏來溫泉", "礁溪溫泉", "北投溫泉", "關子嶺溫泉", "金山溫泉", "寶來溫泉", "不老溫泉", "蘇澳冷泉"}


def classify(tags: dict) -> str:
    name = tags.get("name", "")
    if tags.get("amenity") == "public_bath" and tags.get("access") != "no":
        return "developed"
    if DEVELOPED.search(name) or name in RESORT_AREAS:
        return "developed"
    return "wild"


def main() -> None:
    raw = st.overpass_strict(f'[out:json][timeout:120];(node["natural"="hot_spring"]{TAIWAN};way["natural"="hot_spring"]{TAIWAN};);out center tags;')
    springs = []
    seen = set()
    for e in raw["elements"]:
        tags = e.get("tags", {})
        name = tags.get("name", "").strip()
        if not name:
            continue
        lat = e.get("lat") or e.get("center", {}).get("lat")
        lon = e.get("lon") or e.get("center", {}).get("lon")
        if lat is None:
            continue
        key = (name, round(lat, 3), round(lon, 3))
        if key in seen:
            continue
        seen.add(key)
        springs.append({
            "id": f"{e['type'][0]}{e['id']}", "osm_type": e["type"], "osm_id": e["id"], "name": name,
            "name_en": tags.get("name:en", ""), "lat": round(lat, 6), "lon": round(lon, 6),
            "kind": classify(tags), "access_no": tags.get("access") == "no",
            "osm_note": tags.get("note", "") or tags.get("description", ""),
            "water": tags.get("water_characteristic", ""), "fee": tags.get("fee", ""),
        })
    springs.sort(key=lambda s: (-s["lat"]))
    print(f"溫泉點 {len(springs)}：野溪 {sum(s['kind'] == 'wild' for s in springs)}、溫泉區 {sum(s['kind'] == 'developed' for s in springs)}")

    for old in TRACKS.glob("hs-*.gpx"):
        old.unlink()
    for i in range(0, len(springs), st.BATCH):
        group = springs[i:i + st.BATCH]
        try:
            ways = st.fetch_ways([(s["lat"], s["lon"]) for s in group])
        except RuntimeError as err:
            print(f"  批次 {[s['name'] for s in group]}: {err}")
            continue
        for s in group:
            found = st.routes_to_roads(s["lat"], s["lon"], ways)
            routes = []
            for k, r in enumerate(found, 1):
                pts = r["pts"]
                rs = bt.resample(pts, bt.SAMPLE_M) if len(pts) > 1 else pts
                elev = bt.elevations(rs)
                up, down = bt.climb(elev)
                dist = sum(bt.hav(a, b) for a, b in zip(pts, pts[1:]))
                vals = [z for z in elev if z is not None]
                fname = f"hs-{s['osm_id']}.gpx" if k == 1 else f"hs-{s['osm_id']}-{k}.gpx"
                label = r["trail"] or (f"由{r['road']}" if r["road"] else f"路線 {k}")
                bt.write_gpx(TRACKS / fname, f"{s['name']}：{label}", [[(la, lo, z) for (la, lo), z in zip(rs, elev)]],
                             [{"name": s["name"], "lat": s["lat"], "lon": s["lon"]},
                              {"name": f"登山口（{r['road'] or '車道'}）", "lat": pts[0][0], "lon": pts[0][1]}], s["osm_id"], s["osm_type"])
                routes.append({
                    "file": fname, "label": label, "trail_name": r["trail"], "road_name": r["road"],
                    "distance_km": round(dist / 1000, 2), "ascent_m": round(up), "descent_m": round(down),
                    "max_ele_m": round(max(vals)) if vals else None, "start_ele_m": round(vals[0]) if vals else None,
                    "end_ele_m": round(vals[-1]) if vals else None,
                    "trailhead": {"lat": round(pts[0][0], 6), "lon": round(pts[0][1], 6)},
                    "road_to_summit": r["kind"] == "summit-road" or dist < 150,
                })
            s["routes"] = routes
            print(f"  {s['name']}（{s['kind']}）: " + ("；".join(f"{x['label']} {x['distance_km']} km ↓{x['descent_m']} m" for x in routes) or "找不到路網"))

    meta = {
        "source": "溫泉位置：© OpenStreetMap contributors（ODbL）natural=hot_spring；路網同上；海拔：SRTM 30 m（OpenTopoData）",
        "note": "野溪溫泉多位於溪谷，常因颱風、豪雨、落石、林道中斷或私有地、保護區而封閉，OSM 標記不代表可以進入。"
                "路線為「可開車抵達的道路 → 溫泉」的最短步行路徑估算（單程），往往需要溯溪或涉水，實際路況請查當地公所、林業署或國家公園公告。",
        "built_at": time.strftime("%Y-%m-%d"),
        "springs": springs,
    }
    (DATA / "hotsprings.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成：{len(springs)} 處，有路線 {sum(1 for s in springs if s.get('routes'))} 處，共 {sum(len(s.get('routes', [])) for s in springs)} 條")


if __name__ == "__main__":
    main()
