"""建置百岳路線的 GPX、距離與累積爬升（離線執行一次，結果存進 src/hiking_mcp/data/）。

資料來源：
- 路線軌跡與山頂座標：OpenStreetMap（© OpenStreetMap contributors，ODbL 授權），經 Overpass API 取得。
- 海拔：SRTM 30 m 數值地形，經 OpenTopoData 公開 API 取得。爬升為估算值。

執行：.venv\\Scripts\\python.exe scripts\\build_tracks.py
重跑會覆蓋 data/tracks/ 與 data/tracks.json、data/peak_coords.json。
"""

from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path
from xml.sax.saxutils import escape

import httpx

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "src" / "hiking_mcp" / "data"
TRACKS = DATA / "tracks"
UA = {"User-Agent": "HikingMCP/0.1 (personal project; build_tracks.py)"}
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
BBOX = "(22.2,120.5,24.8,121.7)"
NEAR_M = 400        # 軌跡經過山頂多少公尺內，算這條路線會到這座山
SAMPLE_M = 50       # 取海拔的間距
GAP_M = 250         # 路段之間超過這個距離就斷開成新的 trkseg
HYSTERESIS_M = 3    # 爬升計算的門檻（先做 3 點中位數濾波）

# 只取高山登山路線（OSM 上的 relation 名稱 → id），其餘郊山步道不需要
RELATIONS = {
    "玉山步道": 13678202, "玉山北峰步道": 18229953, "玉山東峰步道": 13678201, "玉山西峰步道": 13678206,
    "玉山前峰步道": 13678205, "玉山後四峰": 18232409, "八通關上玉山": 18229965, "八通關古道": 13678191,
    "雪東線": 7417736, "聖稜線": 13942433, "雪山主峰翠池步道": 12508513, "雪劍線": 12508512, "雪山西稜": 19936719,
    "武陵四秀": 7417552, "大霸線": 8247581, "新達→霸南山屋": 13942432, "志佳陽線": 18232307,
    "奇萊主北": 18232290, "奇萊南華": 9296111, "奇萊東稜": 18232299,
    "畢祿羊頭縱走": 7424724, "畢祿山步道": 7424624, "羊頭山步道": 7424616,
    "北合歡山步道": 14698660, "合歡山東峰步道": 14698657, "石門山步道": 14698658, "西合歡山步道": 14698661,
    "石門北峰步道": 14698659,
    "丹大東郡橫斷": 18300514, "干卓萬群峰": 19930450, "能高安東軍縱走": 14522297, "能高越嶺道": 10609897,
    "白姑大山山徑": 10742618, "北大武登山步道": 12340706, "郡大山登山步道": 11909937, "新康橫斷": 21799516,
    "馬博橫斷": 18300500, "嘉明湖國家步道": 9299801, "南三段橫斷": 13578865, "羅馬縱走": 19345822,
    "鹿林山登山步道": 13678204,
}

# OSM 山頂名稱 → 現行百岳名稱
PEAK_ALIAS = {
    "雪山主峰": "雪山", "合歡山北峰": "北合歡山", "合歡山西峰": "西合歡山", "合歡山主峰": "合歡山",
    "合歡東峰": "合歡山東峰", "南湖大山東峰": "南湖大山東峰", "玉山主峰": "玉山", "志佳陽山": "志佳陽大山",
    "火山": "萬東山西峰", "萬東山": "萬東山西峰", "盤石山": "磐石山", "盆駒山": "駒盆山", "達芬尖山": "達芬尖山",
    "馬利亞文路山": "馬利加南山", "南雙頭山": "南雙頭山", "東小南山": "東小南山",
}


def overpass(query: str) -> dict:
    for attempt in range(8):
        url = OVERPASS[attempt % len(OVERPASS)]
        try:
            r = httpx.post(url, data={"data": query}, headers=UA, timeout=180)
            if r.status_code == 200:
                return r.json()
            print("  overpass", url, r.status_code)
        except httpx.HTTPError as e:
            print("  overpass", url, type(e).__name__)
        time.sleep(10 * (attempt + 1))
    raise RuntimeError("Overpass 一直失敗，請稍後再試")


def hav(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def stitch(ways: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    """把 relation 的路段依序接起來；方向不對就反轉；接不上就開新的一段。"""
    segs: list[list[tuple[float, float]]] = []
    for w in ways:
        if len(w) < 2:
            continue
        if not segs:
            segs.append(list(w))
            continue
        cur = segs[-1]
        end, start = cur[-1], cur[0]
        options = [
            (hav(end, w[0]), "append", w),
            (hav(end, w[-1]), "append", w[::-1]),
        ]
        if len(segs[-1]) == len(ways[0]) and len(segs) == 1:  # 第一段方向可能反了
            options += [(hav(start, w[0]), "prepend", w[::-1]), (hav(start, w[-1]), "prepend", w)]
        d, how, pts = min(options, key=lambda o: o[0])
        if d > GAP_M:
            segs.append(list(w))
        elif how == "append":
            cur.extend(pts[1:])
        else:
            segs[-1] = list(pts[:-1]) + cur
    return segs


def resample(seg: list[tuple[float, float]], step: float) -> list[tuple[float, float]]:
    out = [seg[0]]
    carry = 0.0
    for a, b in zip(seg, seg[1:]):
        d = hav(a, b)
        while carry + d >= step:
            t = (step - carry) / d
            a = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            out.append(a)
            d = hav(a, b)
            carry = 0.0
        carry += d
    if out[-1] != seg[-1]:
        out.append(seg[-1])
    return out


_OTD_DOWN = [False]   # OpenTopoData 公開 API 每天上限 1000 次；被拒絕後改用 Open-Meteo


def _open_meteo(chunk: list[tuple[float, float]]) -> list[float | None] | None:
    """備援：Open-Meteo Elevation API（Copernicus DEM 90 m，非商業使用免金鑰，一次最多 100 點）。"""
    params = {"latitude": ",".join(f"{la:.6f}" for la, _ in chunk), "longitude": ",".join(f"{lo:.6f}" for _, lo in chunk)}
    for attempt in range(4):
        try:
            r = httpx.get("https://api.open-meteo.com/v1/elevation", params=params, headers=UA, timeout=60)
            if r.status_code == 200:
                return [float(v) for v in r.json()["elevation"]]
            print("  open-meteo", r.status_code)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            print("  open-meteo", type(e).__name__)
        time.sleep(3 * (attempt + 1))
    return None


def elevations(points: list[tuple[float, float]]) -> list[float | None]:
    out: list[float | None] = []
    for i in range(0, len(points), 100):
        chunk = points[i:i + 100]
        if _OTD_DOWN[0]:
            got = _open_meteo(chunk)
            out += got if got else [None] * len(chunk)
            time.sleep(0.3)
            continue
        locs = "|".join(f"{lat:.6f},{lon:.6f}" for lat, lon in chunk)
        for attempt in range(5):
            try:
                r = httpx.post("https://api.opentopodata.org/v1/srtm30m", json={"locations": locs}, headers=UA, timeout=60)
                if r.status_code == 200:
                    out += [x.get("elevation") for x in r.json()["results"]]
                    break
                print("  opentopodata", r.status_code)
                if r.status_code == 429 and attempt >= 1:   # 連續被限流：多半是每日上限，改用備援
                    break
            except httpx.HTTPError as e:
                print("  opentopodata", type(e).__name__)
            time.sleep(3 * (attempt + 1))
        else:
            r = None
        if r is None or r.status_code != 200:
            print("  OpenTopoData 無法使用，改用 Open-Meteo")
            _OTD_DOWN[0] = True
            got = _open_meteo(chunk)
            out += got if got else [None] * len(chunk)
            continue
        time.sleep(1.1)  # 公開 API：每秒最多 1 次
    return out


def climb(elev: list[float | None]) -> tuple[float, float]:
    vals = [e for e in elev if e is not None]
    if len(vals) < 2:
        return 0.0, 0.0
    # 3 點中位數濾波：去掉單點的跳動（步道沿著懸崖時，30 公尺網格常有忽高忽低的雜訊），
    # 但保留連續兩點以上的真實起伏；平均值平滑會把小起伏也抹平，造成「下降 0」。
    med = [sorted(vals[max(0, i - 1): i + 2])[len(vals[max(0, i - 1): i + 2]) // 2] for i in range(len(vals))]
    up = down = 0.0
    ref = med[0]
    for v in med[1:]:
        if v - ref >= HYSTERESIS_M:
            up += v - ref
            ref = v
        elif ref - v >= HYSTERESIS_M:
            down += ref - v
            ref = v
    return up, down


def write_gpx(path: Path, name: str, segs: list[list[tuple[float, float, float | None]]], wpts: list[dict], osm_id: int,
              osm_type: str = "relation") -> None:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="HikingMCP build_tracks.py" xmlns="http://www.topografix.com/GPX/1/1">',
        "<metadata>",
        f"<name>{escape(name)}</name>",
        "<copyright author=\"OpenStreetMap contributors\"><license>https://opendatacommons.org/licenses/odbl/</license></copyright>",
        f"<link href=\"https://www.openstreetmap.org/{osm_type}/{osm_id}\"><text>OpenStreetMap {osm_type} {osm_id}</text></link>",
        "<desc>軌跡：© OpenStreetMap contributors（ODbL）。海拔：SRTM 30 m（OpenTopoData），為估算值。僅供行前參考，請搭配正式地圖與現地判斷。</desc>",
        "</metadata>",
    ]
    for w in wpts:
        ele = f"<ele>{w['ele']}</ele>" if w.get("ele") else ""
        lines.append(f"<wpt lat=\"{w['lat']:.6f}\" lon=\"{w['lon']:.6f}\">{ele}<name>{escape(w['name'])}</name></wpt>")
    lines.append(f"<trk><name>{escape(name)}</name>")
    for seg in segs:
        lines.append("<trkseg>")
        for lat, lon, ele in seg:
            e = f"<ele>{ele:.0f}</ele>" if ele is not None else ""
            lines.append(f"<trkpt lat=\"{lat:.6f}\" lon=\"{lon:.6f}\">{e}</trkpt>")
        lines.append("</trkseg>")
    lines += ["</trk>", "</gpx>"]
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    baiyue = json.loads((DATA / "baiyue.json").read_text(encoding="utf-8"))
    names = {p["name"] for p in baiyue}

    print("1/4 山頂座標")
    peaks_raw = overpass(f'[out:json][timeout:120];node["natural"="peak"]["ele"](if: number(t["ele"]) >= 2900){BBOX};out;')
    coords: dict[str, dict] = {}
    for e in peaks_raw["elements"]:
        n = e.get("tags", {}).get("name", "")
        n = PEAK_ALIAS.get(n, n)
        if n in names and n not in coords:
            coords[n] = {"lat": e["lat"], "lon": e["lon"], "ele": e["tags"].get("ele"), "osm": e["id"]}
    print(f"  百岳有座標：{len(coords)}/100；缺：{sorted(names - set(coords))}")

    print("2/4 路線軌跡")
    ids = ",".join(str(i) for i in RELATIONS.values())
    rels = overpass(f"[out:json][timeout:180];relation(id:{ids});out geom;")
    TRACKS.mkdir(parents=True, exist_ok=True)
    tracks: dict[str, dict] = {}
    for rel in rels["elements"]:
        name = rel.get("tags", {}).get("name") or str(rel["id"])
        ways = [[(g["lat"], g["lon"]) for g in m["geometry"]] for m in rel.get("members", [])
                if m.get("type") == "way" and m.get("geometry")]
        segs = stitch(ways)
        if not segs:
            continue
        dist = sum(hav(a, b) for s in segs for a, b in zip(s, s[1:]))
        near = sorted(
            n for n, c in coords.items()
            if min(hav((c["lat"], c["lon"]), p) for s in segs for p in s) <= NEAR_M
        )
        tracks[name] = {"osm_id": rel["id"], "segs": segs, "distance_km": round(dist / 1000, 1), "peaks": near}
        print(f"  {name}: {dist / 1000:.1f} km，{len(segs)} 段，經過百岳 {near}")

    print("3/4 海拔與爬升（OpenTopoData，約每秒 1 次）")
    out_tracks = {}
    for name, t in tracks.items():
        if not t["peaks"]:
            continue
        rs = [resample(s, SAMPLE_M) for s in t["segs"]]
        flat = [p for s in rs for p in s]
        elev = elevations(flat)
        up = down = 0.0
        i = 0
        segs3 = []
        for s in rs:
            e = elev[i:i + len(s)]
            i += len(s)
            u, d = climb(e)
            up, down = up + u, down + d
            segs3.append([(lat, lon, z) for (lat, lon), z in zip(s, e)])
        vals = [z for z in elev if z is not None]
        slug = f"osm-{t['osm_id']}"
        wpts = [{"name": n, **coords[n]} for n in t["peaks"]]
        write_gpx(TRACKS / f"{slug}.gpx", name, segs3, wpts, t["osm_id"])
        out_tracks[slug] = {
            "name": name, "osm_id": t["osm_id"], "file": f"{slug}.gpx",
            "distance_km": t["distance_km"], "ascent_m": round(up), "descent_m": round(down),
            "max_ele_m": round(max(vals)) if vals else None, "min_ele_m": round(min(vals)) if vals else None,
            "segments": len(t["segs"]), "peaks": t["peaks"],
        }
        print(f"  {name}: 爬升 {up:.0f} m、下降 {down:.0f} m、最高 {max(vals) if vals else '-'} m")

    print("4/4 存檔")
    meta = {
        "source": "軌跡與山頂座標：© OpenStreetMap contributors（ODbL）；海拔：SRTM 30 m（OpenTopoData）",
        "note": "距離與上升／下降依 OSM 路線關係計算，方向依 OSM 繪製方向（反向走則上升與下降對調），多為單程；海拔為 30 m 網格估算值，實際可能有 ±10% 以上差異。",
        "built_at": time.strftime("%Y-%m-%d"),
        "tracks": out_tracks,
    }
    (DATA / "tracks.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA / "peak_coords.json").write_text(json.dumps(coords, ensure_ascii=False, indent=1), encoding="utf-8")
    covered = {p for t in out_tracks.values() for p in t["peaks"]}
    print(f"完成：{len(out_tracks)} 條路線，涵蓋百岳 {len(covered)}/100")
    print("沒有軌跡的百岳：", sorted(names - covered))


if __name__ == "__main__":
    main()
