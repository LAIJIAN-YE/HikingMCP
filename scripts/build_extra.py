"""建置「小百岳」與「林業署自然步道」資料（離線執行，結果存進 src/hiking_mcp/data/）。

資料來源：
- 小百岳：維基百科「台灣小百岳」條目（CC BY-SA 4.0），該表引用教育部體育署 i 運動資訊平台的官方清單。
- 林業署自然步道：農業部「林業保育署自然步道基本資料」開放資料（政府資料開放授權條款第 1 版）。
  登山口座標原為 TWD97 TM2（EPSG:3826），這裡換算成 WGS84 經緯度，方便地圖導航。

執行：.venv\\Scripts\\python.exe scripts\\build_extra.py
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path

import httpx

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "src" / "hiking_mcp" / "data"
UA = {"User-Agent": "HikingMCP/0.1 (personal project; build_extra.py)"}
TRAILS_URL = "https://data.moa.gov.tw/Service/OpenData/ForestRtBasic.aspx?IsTransData=1&UnitId=D51"


# ---------------------------------------------------------------- TWD97 TM2 → WGS84


def twd97_to_wgs84(x: float, y: float) -> tuple[float, float]:
    """TWD97 TM2（中央經線 121°E、尺度 0.9999、東偏 250000 m）反算經緯度。TWD97 與 WGS84 差異在公尺以下。"""
    a, f = 6378137.0, 1 / 298.257222101  # GRS80
    k0, lon0, dx = 0.9999, math.radians(121), 250000.0
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)
    m = y / k0
    mu = m / (a * (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
            + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
            + (151 * e1**3 / 96) * math.sin(6 * mu) + (1097 * e1**4 / 512) * math.sin(8 * mu))
    c1 = ep2 * math.cos(phi1) ** 2
    t1 = math.tan(phi1) ** 2
    n1 = a / math.sqrt(1 - e2 * math.sin(phi1) ** 2)
    r1 = a * (1 - e2) / (1 - e2 * math.sin(phi1) ** 2) ** 1.5
    d = (x - dx) / (n1 * k0)
    lat = phi1 - (n1 * math.tan(phi1) / r1) * (
        d**2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * ep2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * ep2 - 3 * c1**2) * d**6 / 720)
    lon = lon0 + (d - (1 + 2 * t1 + c1) * d**3 / 6
                  + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * ep2 + 24 * t1**2) * d**5 / 120) / math.cos(phi1)
    return round(math.degrees(lat), 6), round(math.degrees(lon), 6)


# ---------------------------------------------------------------- 小百岳


def clean_wiki(s: str) -> str:
    s = re.sub(r"<ref[^>]*/>", "", s)  # 先拿掉自閉合 ref，免得被下一條當成開頭吃掉整列
    s = re.sub(r"(?s)<ref[^>]*>.*?</ref>", "", s)
    while re.search(r"\{\{[^{}]*\}\}", s):  # 巢狀模板由內往外剝
        s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"(?s)<s>.*?</s>", "", s)  # 刪除線＝舊名或誤植
    s = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"<br\s*/?>", "、", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"'''?|→", "", s)
    s = re.sub(r"^\s*(?:[a-z-]+\s*=\s*\"[^\"]*\"\s*)+\|", "", s)
    return s.strip(" 、")


def build_small100(c: httpx.Client) -> list[dict]:
    r = c.get("https://zh.wikipedia.org/w/api.php", params={
        "action": "parse", "page": "台灣小百岳", "prop": "wikitext", "format": "json", "formatversion": "2", "variant": "zh-tw"})
    wt = r.json()["parse"]["wikitext"]
    start = wt.find("{|")
    table = wt[start: wt.find("\n|}", start)]
    out = []
    for chunk in table.split("\n|-")[1:]:
        chunk = re.sub(r"<ref[^>]*/>", "", chunk)
        chunk = re.sub(r"(?s)<ref[^>]*>.*?</ref>", "", chunk)
        while re.search(r"\{\{[^{}]*\}\}", chunk):
            chunk = re.sub(r"\{\{[^{}]*\}\}", "", chunk)
        lines = [ln[1:] for ln in chunk.strip().splitlines() if ln.startswith("|")]
        cells = [clean_wiki(x) for x in "||".join(lines).split("||")]
        if len(cells) < 4 or not cells[0].strip().isdigit():
            continue
        raw = cells[1]
        paren = [a.strip() for a in re.findall(r"[（(]([^）)]+)[)）]", raw)]
        names = [x.strip() for x in re.sub(r"[（(][^）)]*[)）]", "", raw).split("、") if x.strip()]
        h = re.search(r"\d[\d,]*", cells[2])
        out.append({
            "no": int(cells[0]),
            "name": names[0],
            "alias": "、".join(names[1:] + paren),
            "height_m": int(h.group().replace(",", "")) if h else None,
            "district": cells[3],
            "note": cells[4] if len(cells) > 4 else "",
        })
    return out


# ---------------------------------------------------------------- 林業署自然步道


def build_trails(c: httpx.Client) -> list[dict]:
    rows = c.get(TRAILS_URL, timeout=60).json()
    out = []
    for r in rows:
        try:
            ents = json.loads(r.get("TR_ENTRANCE") or "[]")
        except ValueError:
            ents = []
        entrances = []
        for e in ents:
            if e.get("x") and e.get("y"):
                lat, lon = twd97_to_wgs84(float(e["x"]), float(e["y"]))
                if 21.5 < lat < 26.5 and 119 < lon < 122.5:  # 台灣本島與離島範圍外的值丟掉
                    entrances.append({"lat": lat, "lon": lon, "ele": e.get("height"), "memo": e.get("memo") or ""})
        length = re.search(r"[\d.]+", r.get("TR_LENGTH") or "")
        out.append({
            "id": r["TRAILID"],
            "name": r["TR_CNAME"].strip(),
            "national": r.get("TR_CLASS") == "0",  # 0 = 國家步道
            "system": r.get("TR_MAIN_SYS", ""),
            "sub_system": r.get("TR_SUB_SYS", ""),
            "admin": r.get("TR_ADMIN", ""),
            "phone": r.get("TR_ADMIN_PHONE", ""),
            "location": r.get("TR_POSITION", ""),
            "county": (r.get("TR_POSITION") or "")[:3],
            "length_km": float(length.group()) if length else None,
            "length_text": r.get("TR_LENGTH", ""),
            "altitude_m": r.get("TR_ALT", ""),
            "pavement": r.get("TR_PAVE", ""),
            "difficulty": r.get("TR_DIF_CLASS", ""),
            "tour": r.get("TR_TOUR", ""),
            "season": r.get("TR_BEST_SEASON", ""),
            "special": (r.get("TR_SPECIAL") or "").strip(),
            "entrances": entrances,
        })
    return sorted(out, key=lambda x: x["id"])


def fill_entrance_elevations(trails: list[dict]) -> None:
    """林業署資料有些登山口沒有海拔：用 SRTM 30 m（OpenTopoData）補上，標記 ele_source。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_tracks", Path(__file__).with_name("build_tracks.py"))
    bt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bt)
    todo = [e for t in trails for e in t["entrances"] if not e.get("ele")]
    for e in (e for t in trails for e in t["entrances"] if e.get("ele")):
        e["ele_source"] = "林業署"
    if not todo:
        return
    for e, z in zip(todo, bt.elevations([(e["lat"], e["lon"]) for e in todo])):
        if z is not None:
            e["ele"], e["ele_source"] = round(z), "SRTM"
    print(f"補登山口海拔 {sum(1 for e in todo if e.get('ele'))}/{len(todo)}")


def main() -> None:
    with httpx.Client(headers=UA, timeout=60, follow_redirects=True) as c:
        small = build_small100(c)
        print(f"小百岳：{len(small)} 座", small[0], small[-1], sep="\n  ")
        trails = build_trails(c)
        fill_entrance_elevations(trails)
        print(f"林業署步道：{len(trails)} 條；有登山口座標：{sum(1 for t in trails if t['entrances'])}")
        print("  ", trails[0])
    meta_small = {
        "source": "維基百科「台灣小百岳」（CC BY-SA 4.0），引用教育部體育署 i 運動資訊平台官方清單",
        "built_at": time.strftime("%Y-%m-%d"),
        "peaks": small,
    }
    meta_trails = {
        "source": "農業部林業及自然保育署「自然步道基本資料」開放資料（政府資料開放授權條款第 1 版）",
        "source_url": TRAILS_URL,
        "note": "登山口座標由 TWD97 TM2 換算為經緯度；難度依林業署步道分級。開放狀態請以林業署公告為準。",
        "built_at": time.strftime("%Y-%m-%d"),
        "trails": trails,
    }
    (DATA / "small100.json").write_text(json.dumps(meta_small, ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA / "forest_trails.json").write_text(json.dumps(meta_trails, ensure_ascii=False, indent=1), encoding="utf-8")
    print("已存檔：small100.json、forest_trails.json")


if __name__ == "__main__":
    main()
