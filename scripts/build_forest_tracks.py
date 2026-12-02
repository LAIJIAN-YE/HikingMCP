"""林業保育署自然步道官方軌跡（KMZ）→ GPX、距離、實際爬升（離線執行，結果存進 data/forest_tracks.json 與 tracks/ft-*.gpx）。

資料來源：農業部林業及自然保育署「林業保育署所轄自然步道軌跡圖」開放資料（政府資料開放授權條款第 1 版），
經 data.moa.gov.tw 下載（每條步道一個 KMZ）。海拔：SRTM 30 m（OpenTopoData；不可用時改用 Open-Meteo）。

執行：.venv\\Scripts\\python.exe scripts\\build_forest_tracks.py
"""

from __future__ import annotations

import importlib.util
import io
import json
import re
import sys
import time
import shutil
import tempfile
import zipfile
import zlib
from pathlib import Path

import httpx

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("build_tracks", HERE / "build_tracks.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)
DATA, TRACKS = bt.DATA, bt.TRACKS
LIST_URL = "https://data.moa.gov.tw/api/FileToJson.ashx?DataId={}&DataTable=OpenDataList"
ID_RANGE = range(400, 600)
MAX_KMZ = 5 * 1024 * 1024
COORDS = re.compile(r"<coordinates>([^<]{1,2000000})</coordinates>")


def main() -> None:
    c = httpx.Client(timeout=60, headers=bt.UA, follow_redirects=False, max_redirects=3)
    forest = {t["id"]: t for t in json.loads((DATA / "forest_trails.json").read_text(encoding="utf-8"))["trails"]}
    print("1/3 找出各步道的軌跡檔")
    files = {}
    for i in ID_RANGE:
        try:
            j = c.get(LIST_URL.format(i)).json()
        except (httpx.HTTPError, ValueError):
            continue
        if isinstance(j, list) and j and (m := re.match(r"(\d+)_", j[0].get("FileName") or "")):
            tid = f"{int(m.group(1)):03d}"
            if tid in forest and str(j[0].get("FileUrl", "")).startswith("https://data.moa.gov.tw/"):
                files[tid] = j[0]["FileUrl"]
        time.sleep(0.2)
    print(f"  {len(files)} 條步道有官方軌跡")

    print("2/3 下載 KMZ、解析座標")
    segs_by: dict[str, list] = {}
    for tid, url in files.items():
        try:
            raw = b""
            # 邊下載邊算大小，超過上限就放棄；平台會 302 轉到同站的實際檔案（2026-12 起），轉址後仍須是 https://data.moa.gov.tw
            with c.stream("GET", url, follow_redirects=True) as r:
                if r.status_code != 200 or r.url.host != "data.moa.gov.tw" or r.url.scheme != "https":
                    continue
                for chunk in r.iter_bytes():
                    raw += chunk
                    if len(raw) > MAX_KMZ:
                        break
            if len(raw) > MAX_KMZ:
                continue
            if raw[:2] == b"PK":
                z = zipfile.ZipFile(io.BytesIO(raw))
                name = next((n for n in z.namelist() if n.lower().endswith(".kml")), None)
                if not name or z.getinfo(name).file_size > 20 * MAX_KMZ:   # 防壓縮炸彈
                    continue
                raw = z.read(name)
            text = raw.decode("utf-8", "replace")
        except (httpx.HTTPError, zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError, ValueError) as e:
            print(f"  {tid}: {type(e).__name__}")
            continue
        segs = []
        for block in COORDS.findall(text):
            pts = []
            for tok in block.split():
                parts = tok.split(",")
                try:
                    lon, lat = float(parts[0]), float(parts[1])
                except (ValueError, IndexError):
                    continue
                if 21.5 < lat < 26.5 and 118 < lon < 122.5:
                    pts.append((lat, lon))
            if len(pts) >= 2:
                segs.append(pts)
        if segs:
            segs_by[tid] = bt.stitch(segs)
        time.sleep(0.3)
    print(f"  解析成功 {len(segs_by)} 條")

    print("3/3 海拔、爬升、GPX")
    out_dir = Path(tempfile.mkdtemp(prefix="ft-"))   # 先寫到暫存資料夾，全部成功才換上去
    flat, spans = [], []
    for tid, segs in segs_by.items():
        rs = [bt.resample(s, bt.SAMPLE_M) for s in segs]
        spans.append((tid, len(flat), rs))
        flat += [p for s in rs for p in s]
    elev = bt.elevations(flat)
    out = {}
    for tid, i0, rs in spans:
        i, up, down, segs3 = i0, 0.0, 0.0, []
        for s in rs:
            e = elev[i:i + len(s)]
            i += len(s)
            u, d = bt.climb(e)
            up, down = up + u, down + d
            segs3.append([(la, lo, z) for (la, lo), z in zip(s, e)])
        dist = sum(bt.hav(a, b) for s in segs_by[tid] for a, b in zip(s, s[1:]))
        vals = [p[2] for s in segs3 for p in s if p[2] is not None]
        fname = f"ft-{tid}.gpx"
        name = forest[tid]["name"]
        bt.write_gpx(out_dir / fname, name, segs3, [], 0, "relation")
        # 官方軌跡不是 OSM：把 metadata 的 OSM 連結換成林業署資料來源
        g = (out_dir / fname).read_text(encoding="utf-8")
        g = re.sub(r'<copyright author="OpenStreetMap contributors">.*?</copyright>',
                   '<copyright author="農業部林業及自然保育署"><license>https://data.gov.tw/license</license></copyright>', g)
        g = re.sub(r'<link href="https://www\.openstreetmap\.org/relation/0"><text>[^<]*</text></link>',
                   '<link href="https://data.gov.tw/dataset/71520"><text>林業保育署自然步道（政府資料開放授權條款第 1 版）</text></link>', g)
        g = g.replace("軌跡：© OpenStreetMap contributors（ODbL）。", "軌跡：農業部林業及自然保育署開放資料。")
        (out_dir / fname).write_text(g, encoding="utf-8")
        out[tid] = {"file": fname, "distance_km": round(dist / 1000, 2), "ascent_m": round(up), "descent_m": round(down),
                    "max_ele_m": round(max(vals)) if vals else None, "min_ele_m": round(min(vals)) if vals else None,
                    "segments": len(segs3)}
        print(f"  {tid} {name}: {dist / 1000:.2f} km ↑{up:.0f} ↓{down:.0f}")
    meta = {
        "source": "軌跡：農業部林業及自然保育署「林業保育署所轄自然步道軌跡圖」開放資料（政府資料開放授權條款第 1 版）；海拔：SRTM 30 m",
        "note": "官方軌跡約 2020 年製作，路線可能已改道；距離為軌跡總長（可能含支線），上升下降為估算。",
        "built_at": time.strftime("%Y-%m-%d"),
        "tracks": out,
    }
    for old in TRACKS.glob("ft-*.gpx"):
        old.unlink()
    for f in out_dir.glob("ft-*.gpx"):
        shutil.move(str(f), TRACKS / f.name)
    shutil.rmtree(out_dir, ignore_errors=True)
    (DATA / "forest_tracks.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成：{len(out)} 條官方軌跡")


if __name__ == "__main__":
    main()
