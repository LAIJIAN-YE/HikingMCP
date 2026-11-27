"""百岳上升下降的合理性檢查：每條「登山口 → 山頂」路線產生約 20 筆獨立估計，排除極端值後取中位數與範圍。

為什麼：單一海拔資料、單一取樣間距、單一濾波方式算出的上升下降都可能偏差（懸崖邊的網格雜訊、
小起伏被平滑掉等）。用多個來源交叉比對，排除離群值，比單一數字可靠。

每條路線的估計組合（共 20 筆）：
- SRTM 30 m（OpenTopoData，建置時已存在 GPX 裡）：取樣 50、100 公尺 × 濾波 2 種 = 4
- 內政部 20 m 數值地形（osmhacktw terrain-rgb 圖磚，zoom 12 約 35 m）：取樣 25、35、50、70、100、150 公尺 × 濾波 2 種 = 12
- Copernicus 90 m（Open-Meteo Elevation API）：取樣 50、100 公尺 × 濾波 2 種 = 4
濾波：3 點中位數＋3 公尺門檻（網站目前用的）、不濾波＋5 公尺門檻。
排除極端值：與中位數的差距超過 3 倍「中位數絕對偏差」（MAD×1.4826）。

資料來源授權：SRTM（公有領域）、內政部數值地形模型（政府資料開放授權條款；圖磚由 OSM 台灣社群製作）、
Copernicus DEM（© DLR / Airbus，免費使用需標示）。只用來計算數字，不轉載圖資。

執行：.venv\\Scripts\\python.exe scripts\\build_climb_ensemble.py
結果：data/climb_ensemble.json
"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import re
import statistics
import sys
import time
from pathlib import Path

import httpx
from PIL import Image

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build_tracks", HERE / "build_tracks.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)
DATA, TRACKS = bt.DATA, bt.TRACKS
TILE_URL = "https://osmhacktw.github.io/terrain-rgb/tiles/12/{x}/{y}.png"
TILE_DIR = HERE / ".dem_cache"
Z = 12
TRK = re.compile(r'<trkpt lat="([-\d.]+)" lon="([-\d.]+)">(?:<ele>([-\d.]+)</ele>)?')


# ---------------------------------------------------------------- 內政部 DEM（terrain-rgb 圖磚，雙線性內插）
_tiles: dict[tuple[int, int], object] = {}


def _tile(x: int, y: int):
    if (x, y) in _tiles:
        return _tiles[(x, y)]
    TILE_DIR.mkdir(exist_ok=True)
    f = TILE_DIR / f"{Z}-{x}-{y}.png"
    if not f.exists():
        r = httpx.get(TILE_URL.format(x=x, y=y), headers=bt.UA, timeout=60)
        if r.status_code != 200 or not r.content.startswith(b"\x89PNG"):
            _tiles[(x, y)] = None
            return None
        f.write_bytes(r.content)
        time.sleep(0.2)
    img = Image.open(f).convert("RGB")
    _tiles[(x, y)] = img
    return img


def moi_ele(lat: float, lon: float) -> float | None:
    n = 2 ** Z
    fx = (lon + 180) / 360 * n * 256
    fy = (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n * 256
    vals = []
    x0, y0 = math.floor(fx - 0.5), math.floor(fy - 0.5)
    for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
        px, py = x0 + dx, y0 + dy
        img = _tile(px // 256, py // 256)
        if img is None:
            return None
        r, g, b = img.getpixel((px % 256, py % 256))
        vals.append(-10000 + (r * 65536 + g * 256 + b) * 0.1)
    tx, ty = fx - 0.5 - x0, fy - 0.5 - y0
    top = vals[0] * (1 - tx) + vals[1] * tx
    bot = vals[2] * (1 - tx) + vals[3] * tx
    return top * (1 - ty) + bot * ty


# ---------------------------------------------------------------- Copernicus 90 m（Open-Meteo）
def cop_eles(points: list[tuple[float, float]]) -> list[float | None]:
    out: list[float | None] = []
    for i in range(0, len(points), 100):
        got = bt._open_meteo(points[i:i + 100])
        out += got if got else [None] * len(points[i:i + 100])
        time.sleep(0.3)
    return out


# ---------------------------------------------------------------- 濾波
def climb_median(e):
    return bt.climb(e)          # 網站目前用的：3 點中位數＋3 公尺門檻


def climb_raw(e):
    v = [x for x in e if x is not None]
    if len(v) < 2:
        return 0.0, 0.0
    up = down = 0.0
    ref = v[0]
    for x in v[1:]:
        if x - ref >= 5:
            up += x - ref
            ref = x
        elif ref - x >= 5:
            down += ref - x
            ref = x
    return up, down


def robust(values: list[float]) -> tuple[float, list[int]]:
    """中位數與離群值索引（|x − 中位數| > 3 × MAD × 1.4826；MAD 太小時至少容許 10%）。"""
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values) * 1.4826
    lim = max(3 * mad, 0.10 * abs(med), 15)
    return med, [i for i, v in enumerate(values) if abs(v - med) > lim]


def main() -> None:
    approach = json.loads((DATA / "baiyue_approach.json").read_text(encoding="utf-8"))["peaks"]
    out = {}
    for name, a in approach.items():
        text = (TRACKS / a["file"]).read_text(encoding="utf-8").split("<trk>")[1]
        pts = [(float(la), float(lo), float(e) if e else None) for la, lo, e in TRK.findall(text)]
        geom = [(p[0], p[1]) for p in pts]
        est = []   # (標籤, 上升, 下降)
        # SRTM：GPX 裡已有 50 公尺取樣的海拔；100 公尺取每隔一點
        srtm50 = [p[2] for p in pts]
        for samp, e in (("50", srtm50), ("100", srtm50[::2] + ([srtm50[-1]] if len(srtm50) % 2 == 0 else []))):
            for fname, f in (("中位數", climb_median), ("原始", climb_raw)):
                est.append((f"SRTM30/{samp}m/{fname}", *f(e)))
        # 內政部 DEM：任意取樣間距
        for samp in (25, 35, 50, 70, 100, 150):
            rs = bt.resample(geom, samp)
            e = [moi_ele(la, lo) for la, lo in rs]
            if sum(x is None for x in e) > len(e) * 0.2:
                continue
            for fname, f in (("中位數", climb_median), ("原始", climb_raw)):
                est.append((f"內政部DEM/{samp}m/{fname}", *f(e)))
        # Copernicus 90 m
        for samp in (50, 100):
            rs = bt.resample(geom, samp)
            e = cop_eles(rs)
            if sum(x is None for x in e) > len(e) * 0.2:
                continue
            for fname, f in (("中位數", climb_median), ("原始", climb_raw)):
                est.append((f"Copernicus90/{samp}m/{fname}", *f(e)))
        ups, downs = [e[1] for e in est], [e[2] for e in est]
        mu, out_u = robust(ups)
        md, out_d = robust(downs)
        bad = sorted(set(out_u) | set(out_d))
        kept = [e for i, e in enumerate(est) if i not in bad]
        ku, kd = [e[1] for e in kept], [e[2] for e in kept]
        res = {
            "n": len(est), "kept": len(kept),
            "ascent": {"median": round(statistics.median(ku)), "lo": round(min(ku)), "hi": round(max(ku))},
            "descent": {"median": round(statistics.median(kd)), "lo": round(min(kd)), "hi": round(max(kd))},
            "outliers": [{"label": est[i][0], "ascent": round(est[i][1]), "descent": round(est[i][2])} for i in bad],
            "site_value": {"ascent": a["ascent_m"], "descent": a["descent_m"]},
        }
        spread = (res["ascent"]["hi"] - res["ascent"]["lo"]) / max(res["ascent"]["median"], 1)
        res["consistent"] = spread <= 0.20
        out[name] = res
        print(f"  {name}: 上升 {res['ascent']['median']}（{res['ascent']['lo']}–{res['ascent']['hi']}）、"
              f"下降 {res['descent']['median']}（{res['descent']['lo']}–{res['descent']['hi']}）；"
              f"{len(est)} 筆、排除 {len(bad)}；網站原值 ↑{a['ascent_m']} ↓{a['descent_m']}{'' if res['consistent'] else '　⚠ 各來源差距大'}")
    meta = {
        "method": "每條登山口 → 山頂路線用 3 種海拔資料（SRTM 30 m、內政部 20 m DEM、Copernicus 90 m）× 多種取樣間距 × 2 種濾波，"
                  "共約 20 筆估計；排除與中位數相差超過 3 倍 MAD 的極端值，取中位數與範圍。",
        "sources": "SRTM（公有領域，OpenTopoData）；內政部數值地形模型（政府資料開放授權條款，osmhacktw terrain-rgb 圖磚）；Copernicus DEM GLO-90（© DLR e.V./Airbus，Open-Meteo）",
        "built_at": time.strftime("%Y-%m-%d"),
        "peaks": out,
    }
    (DATA / "climb_ensemble.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成：{len(out)} 座；各來源一致 {sum(1 for v in out.values() if v['consistent'])} 座")


if __name__ == "__main__":
    main()
