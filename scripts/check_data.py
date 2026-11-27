"""資料合理性檢查：對所有資料集做物理與交叉比對，輸出 docs/資料檢查報告.md。

執行：.venv\\Scripts\\python.exe scripts\\check_data.py
不連網（百岳／小百岳山頂海拔比對用已建好的 GPX 端點與 DEM 取樣，若無則略過）。
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from hiking_mcp import extras  # noqa: E402
from hiking_mcp.baiyue import load_peaks, peak_tracks  # noqa: E402

DATA = ROOT / "src" / "hiking_mcp" / "data"
TW = (21.8, 26.5, 118.0, 122.2)
issues: dict[str, list[str]] = {}


def flag(cat: str, msg: str) -> None:
    issues.setdefault(cat, []).append(msg)


def hav(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def in_tw(lat, lon) -> bool:
    return TW[0] < lat < TW[1] and TW[2] < lon < TW[3]


def check_route(cat: str, name: str, r: dict, summit: tuple | None = None, top_ele: float | None = None) -> None:
    km, up, down = r.get("distance_km"), r.get("ascent_m"), r.get("descent_m")
    if km is None:
        return
    if km <= 0:
        flag(cat, f"{name}：距離 {km} 公里")
        return
    th = r.get("trailhead")
    if th and not in_tw(th["lat"], th["lon"]):
        flag(cat, f"{name}：登山口座標不在台灣 {th}")
    if th and summit:
        straight = hav((th["lat"], th["lon"]), summit) / 1000
        if km + 0.05 < straight:
            flag(cat, f"{name}：路線 {km} 公里比直線距離 {straight:.2f} 公里還短")
    gain = max(up or 0, down or 0)
    if km >= 0.3 and gain / (km * 1000) > 0.45:
        flag(cat, f"{name}：平均坡度 {gain / (km * 1000):.0%}（{km} 公里、上升 {up}／下降 {down}），疑似海拔或距離有誤")
    if km >= 3 and (up or 0) + (down or 0) < 10:
        flag(cat, f"{name}：{km} 公里但上升下降都接近 0，疑似沒有海拔資料")
    se = r.get("start_ele_m") or (th or {}).get("ele")
    if top_ele and se is not None and up is not None and up + 50 < top_ele - se:
        flag(cat, f"{name}：上升 {up} 公尺小於「山頂 {top_ele} − 登山口 {se}」= {top_ele - se:.0f} 公尺")
    if r.get("time_h") is not None and km > 0 and r["time_h"] / km > 2.5:
        flag(cat, f"{name}：每公里 {r['time_h'] / km:.1f} 小時，時間偏長")


def main() -> None:
    stats = {}
    # ---------------- 百岳
    peaks = load_peaks()
    coords = json.loads((DATA / "peak_coords.json").read_text(encoding="utf-8"))
    stats["百岳"] = len(peaks)
    heights = {p["name"]: float(p["height_m"]) for p in peaks}
    ranks = [p["rank"] for p in peaks]
    if sorted(ranks) != list(range(1, 101)):
        flag("百岳清單", f"排名不是 1～100：缺 {set(range(1, 101)) - set(ranks)}")
    missing = [p["name"] for p in peaks if p["name"] not in coords]
    if missing:
        flag("百岳清單", f"沒有山頂座標 {len(missing)} 座：{'、'.join(missing)}")
    for name, c in coords.items():
        if not in_tw(c["lat"], c["lon"]):
            flag("百岳座標", f"{name} 座標不在台灣")
        try:
            ele = float(str(c.get("ele") or "").replace("m", ""))
        except ValueError:
            ele = None
        if ele is not None and name in heights and abs(ele - heights[name]) > 60:
            flag("百岳座標", f"{name}：OSM 山頂標高 {ele:.0f} 與清單 {heights[name]:.0f} 差 {abs(ele - heights[name]):.0f} 公尺，座標可能點到別的山頭")
        if name in heights and not (2950 <= heights[name] <= 3960):   # 鹿山重測後 2981 公尺，仍列百岳
            flag("百岳清單", f"{name} 標高 {heights[name]} 不在 2950～3952")
    approach = extras.baiyue_approach()["peaks"]
    stats["百岳登山口路線"] = len(approach)
    for name, a in approach.items():
        c = coords.get(name)
        check_route("百岳登山口路線", name, a, (c["lat"], c["lon"]) if c else None, heights.get(name))
        se, te = a["trailhead"].get("ele"), a.get("summit_ele_m")
        if te and name in heights and abs(te - heights[name]) > 150:
            flag("百岳登山口路線", f"{name}：路網在山頂附近的海拔 {te} 與標高 {heights[name]:.0f} 差 {abs(te - heights[name]):.0f} 公尺（路線可能沒到山頂）")
        if a["distance_km"] > 40:
            flag("百岳登山口路線", f"{name}：登山口到山頂 {a['distance_km']} 公里，可能繞了縱走路線")
    for p in peaks:
        for x in peak_tracks(p["name"]):
            check_route("百岳 OSM 路段", f"{p['name']}／{x['name']}", x)

    # ---------------- 百岳上升下降：多來源估計（約 20 筆）比對
    try:
        ens = json.loads((DATA / "climb_ensemble.json").read_text(encoding="utf-8"))["peaks"]
    except FileNotFoundError:
        ens = {}
    stats["百岳多來源估計"] = len(ens)
    for name, e in ens.items():
        if not e["consistent"]:
            flag("百岳上升下降比對", f"{name}：上升 {e['ascent']['lo']}–{e['ascent']['hi']}（中位數 {e['ascent']['median']}），各來源差距超過 20%")
        if e["outliers"]:
            flag("百岳上升下降比對", f"{name}：排除極端值 {len(e['outliers'])} 筆（{'、'.join(f'{o["label"]} ↑{o["ascent"]}↓{o["descent"]}' for o in e['outliers'][:4])}）")
        sv = e["site_value"]
        if abs(sv["ascent"] - e["ascent"]["median"]) > max(60, 0.08 * e["ascent"]["median"]):
            flag("百岳上升下降比對", f"{name}：原本單一來源 ↑{sv['ascent']} 與多來源中位數 ↑{e['ascent']['median']} 差距大，已改用中位數")

    # ---------------- 小百岳
    small = extras.small100()["peaks"]
    stats["小百岳"] = len(small)
    if sorted(p["no"] for p in small) != list(range(1, 101)):
        flag("小百岳清單", "編號不是 1～100")
    for p in small:
        if not p.get("height_m") or not (0 < p["height_m"] < 4000):
            flag("小百岳清單", f"#{p['no']} {p['name']} 標高 {p.get('height_m')}")
        for x in p["tracks"]:
            check_route("小百岳路線", f"#{p['no']} {p['name']}／{x.get('label')}", x,
                        (p["coords"]["lat"], p["coords"]["lon"]) if p.get("coords") else None, p.get("height_m"))
            if x.get("max_ele_m") and p.get("height_m") and abs(x["max_ele_m"] - p["height_m"]) > 120:
                flag("小百岳路線", f"#{p['no']} {p['name']}：軌跡最高 {x['max_ele_m']} 與標高 {p['height_m']} 差 {abs(x['max_ele_m'] - p['height_m'])} 公尺，山頂座標可能有誤")
            if x["distance_km"] > 8:
                flag("小百岳路線", f"#{p['no']} {p['name']}：最近車道到山頂 {x['distance_km']} 公里，偏遠或路網繞路")

    # ---------------- 林業署步道
    forest = extras.forest_trails()["trails"]
    stats["林業署步道"] = len(forest)
    for t in forest:
        for e in t["entrances"]:
            if not in_tw(e["lat"], e["lon"]):
                flag("林業署步道", f"{t['name']} 登山口不在台灣")
        g = t.get("gpx")
        if g and t["length_km"]:
            ratio = g["distance_km"] / t["length_km"]
            if ratio > 2.5 or ratio < 0.4:
                flag("林業署步道", f"{t['name']}：官方長度 {t['length_km']} 公里、軌跡 {g['distance_km']} 公里（{g.get('source')}），相差 {ratio:.1f} 倍")
        r = t.get("ascent_range_m")
        if r and r[1] - r[0] > 400:
            flag("林業署步道", f"{t['name']}：上升各來源差距大 {t.get('ascent_sources')}")
        try:
            alt = float(t["altitude_m"])
            if not 0 < alt < 4000:
                flag("林業署步道", f"{t['name']}：海拔 {t['altitude_m']}")
        except (TypeError, ValueError):
            flag("林業署步道", f"{t['name']}：海拔欄位 {t['altitude_m']!r}")
        if t["length_km"] is None:
            flag("林業署步道", f"{t['name']}：沒有長度（{t['length_text']!r}）")
        if t.get("effort_level") is not None and t.get("time_h") is not None:
            check_route("林業署步道", t["name"], {"distance_km": t["length_km"], "ascent_m": (t.get("gpx") or {}).get("ascent_m", t["est_ascent_m"]),
                                                "descent_m": (t.get("gpx") or {}).get("descent_m", 0), "time_h": t["time_h"]})

    # ---------------- OSM 步道
    osm = extras.osm_trails()["trails"]
    stats["OSM 步道"] = len(osm)
    names = Counter(t["name"] for t in osm)
    dup = [n for n, c in names.items() if c >= 4]
    if dup:
        flag("OSM 步道", f"同名 4 段以上（可能是同一條被切開）：{'、'.join(dup[:15])}{'…' if len(dup) > 15 else ''}")
    for t in osm:
        check_route("OSM 步道", t["name"], t["track"])
        if t["distance_km"] > 40:
            flag("OSM 步道", f"{t['name']}：{t['distance_km']} 公里，可能把多條同名路段接錯")
        if t.get("max_ele_m") is None:
            flag("OSM 步道", f"{t['name']}：沒有海拔")

    # ---------------- 野溪溫泉
    hs = extras.hot_springs()["springs"]
    stats["溫泉"] = len(hs)
    for s in hs:
        if not in_tw(s["lat"], s["lon"]):
            flag("溫泉", f"{s['name']} 不在台灣")
        for r in s["tracks"]:
            check_route("溫泉路線", s["name"], r, (s["lat"], s["lon"]))
            if r.get("end_ele_m") and r.get("start_ele_m") and r["end_ele_m"] > r["start_ele_m"] + 400:
                flag("溫泉路線", f"{s['name']}：溫泉比登山口高 {r['end_ele_m'] - r['start_ele_m']} 公尺（多數野溪溫泉在溪谷），請確認")

    # ---------------- 便利商店／美食
    poi = extras.poi()["trailheads"]
    stats["登山口周邊"] = len(poi)
    far = [k for k, v in poi.items() if v["store"] and v["store"]["dist_km"] > 25]
    if far:
        flag("便利商店", f"{len(far)} 個登山口最近的超商超過 25 公里（偏遠山區屬正常，例：{far[:3]}）")
    nofood = sum(1 for v in poi.values() if not v["food"])
    stats["沒有美食的登山口"] = nofood
    for k, v in poi.items():
        for f in v["food"]:
            if f["dist_km"] > 45:
                flag("美食", f"{k}：{f['name']} 距登山口 {f['dist_km']} 公里")

    # ---------------- 行程規劃路網
    pl = extras.planner()
    stats["規劃節點"] = len(pl["nodes"])
    for e in pl["edges"]:
        if e["km"] >= 0.2 and max(e["up"], e["down"]) / (e["km"] * 1000) > 0.6:
            a, b = pl["nodes"][e["a"]], pl["nodes"][e["b"]]
            flag("規劃路網", f"{a['name']}↔{b['name']}：{e['km']:.2f} 公里上升 {e['up']}／下降 {e['down']}，坡度過陡")
    linked = {e["a"] for e in pl["edges"]} | {e["b"] for e in pl["edges"]}
    lone = [n["name"] for n in pl["nodes"] if n["id"] not in linked and n["kind"] != "junction"]
    if lone:
        flag("規劃路網", f"沒有連到任何路段的節點 {len(lone)} 個：{'、'.join(lone[:10])}")

    # ---------------- 英文名稱
    en = extras.en_names()["names"]
    zh_left = [k for k, v in en.items() if any("一" <= ch <= "鿿" for ch in v)]
    if zh_left:
        flag("英文名稱", f"還有中文：{zh_left[:10]}")

    # ---------------- 報告
    lines = ["# 資料合理性檢查報告", "", f"產生方式：`scripts/check_data.py`（不連網，對已建置資料做物理與交叉比對）", "",
             "## 資料筆數", "", "| 資料 | 筆數 |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in stats.items()]
    lines += ["", "## 需要注意的項目", ""]
    if not issues:
        lines.append("沒有發現異常。")
    notes = {
        "百岳清單": "無雙山在 OSM 沒有山頂點；其餘為正常。",
        "百岳登山口路線": "大霸尖山本峰禁止攀登，路線只到基座，海拔差屬正常；坡度偏陡的多為實際陡峭的短路線。",
        "百岳 OSM 路段": "OSM 路段本身短而陡（例如玉山前峰支線），屬實際地形。",
        "小百岳路線": "「最近車道到山頂」較長的是路網只找得到遠處道路的替代路線，網頁會同時列出較短的路線；集集大山有車道到山頂。",
        "林業署步道": "上升各來源差距大的，網頁以範圍顯示並列出各來源；官方長度與軌跡差很多的，多為官方長度含林道或步道群總長。",
        "OSM 步道": "超過 40 公里的多為真實的長程路線（八通關古道、淡蘭、雪山西稜等）；同名多段的是不同地點的同名步道。",
        "便利商店": "偏遠山區最近的超商本來就遠。",
        "規劃路網": "這些節點所在的 OSM 路線斷開，網頁不會列為可選的起終點或途經點。",
        "百岳上升下降比對": "每條登山口路線用 SRTM 30 m、內政部 20 m DEM、Copernicus 90 m × 多種取樣 × 2 種濾波，約 20 筆估計；排除與中位數相差超過 3 倍 MAD 的極端值後取中位數。差距大的通常是懸崖或峽谷路段（網格海拔誤差大），網頁會標示僅供參考。",
    }
    for cat, msgs in issues.items():
        lines += [f"### {cat}（{len(msgs)}）", ""] + ([f"> 判讀：{notes[cat]}", ""] if cat in notes else []) + [f"- {m}" for m in msgs[:60]]
        if len(msgs) > 60:
            lines.append(f"- …另外 {len(msgs) - 60} 筆")
        lines.append("")
    (ROOT / "docs" / "資料檢查報告.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(f"{k}: {len(v)}" for k, v in issues.items()) or "沒有異常")


if __name__ == "__main__":
    main()
