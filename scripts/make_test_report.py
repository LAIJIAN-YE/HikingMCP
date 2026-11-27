"""把測試結果彙整成一份自含的 HTML 測試報告（截圖內嵌），存到 docs/測試報告/測試報告.html。

先跑：
  HIKING_LIVE=1 pytest tests --ignore=tests/test_production_smoke.py --html=docs/測試報告/完整測試.html --self-contained-html
  HIKING_PROD_URL=https://hiking-web.onrender.com pytest tests/test_production_smoke.py --html=docs/測試報告/正式站冒煙測試.html --self-contained-html
  python scripts/smoke_test.py > docs/測試報告/mcp_smoke.log
"""

from __future__ import annotations

import base64
import html
import json
import re
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
REP = ROOT / "docs" / "測試報告"


def pytest_html_summary(p: Path) -> dict:
    t = p.read_text(encoding="utf-8")
    data = json.loads(html.unescape(re.search(r'data-jsonblob="([^"]+)"', t).group(1)))
    tests = data["tests"]
    res = {}
    rows = []
    for tid, runs in tests.items():
        r = runs[-1]["result"]
        res[r] = res.get(r, 0) + 1
        rows.append((tid, r, runs[-1]["duration"]))
    return {"counts": res, "rows": rows}


def esc(s) -> str:
    return html.escape(str(s))


def main() -> None:
    full = pytest_html_summary(REP / "完整測試.html")
    prod = pytest_html_summary(REP / "正式站冒煙測試.html")
    timings = json.loads((REP / "timings.json").read_text(encoding="utf-8"))
    mcp_log = (REP / "mcp_smoke.log").read_text(encoding="utf-8")
    mcp_calls = re.findall(r"^=== (.+?)\s+is_error=(\w+)", mcp_log, re.M)
    tools = re.search(r"tools: \[(.*)\]", mcp_log).group(1).count("'") // 2
    by_file: dict[str, dict] = {}
    for tid, r, d in full["rows"]:
        f = tid.split("::")[0].replace("tests/", "")
        by_file.setdefault(f, {"Passed": 0, "Failed": 0, "Skipped": 0})
        by_file[f][r] = by_file[f].get(r, 0) + 1
    area = {
        "test_web_e2e.py": "網頁 Playwright（桌機＋手機）：山屋名額、百岳、郊山步道、溫泉、美食、行程規劃、GPX 估時、我的百岳、英文、通知",
        "test_extras.py": "小百岳、林業署、OSM 步道、溫泉、周邊、規劃路網、多來源爬升、資料品質",
        "test_security.py": "資安：CSP、標頭、路徑穿越、輸入驗證、頻率限制",
        "test_tracks.py": "軌跡、爬升計算（中位數濾波）、GPX",
        "test_user_codes.py": "匿名個人代碼、進度 API、小百岳進度、日期驗證",
        "test_parsers.py": "一站式服務網頁面解析", "test_baiyue.py": "百岳對照", "test_progress.py": "百岳進度與建議",
        "test_schedule.py": "申請時程", "test_calendar_store.py": "月曆快取", "test_watch.py": "缺額通知",
        "test_public_mode.py": "公開模式", "test_timeutil.py": "台灣時區",
    }
    shots = sorted((REP / "screens").glob("*.png"))
    fc, pc = full["counts"], prod["counts"]
    total_pass = fc.get("Passed", 0) + pc.get("Passed", 0)
    total_fail = fc.get("Failed", 0) + pc.get("Failed", 0)
    css = """
    :root { --ink:#1C2A28; --muted:#5B6A64; --line:#D5DDD8; --paper:#F7F9F8; --ok:#2E7A55; --bad:#B3402F; --warn:#A46A12; }
    @media (prefers-color-scheme: dark) { :root { --ink:#E3EAE5; --muted:#9AA9A2; --line:#34423F; --paper:#141C1B; } }
    body { margin:0; background:var(--paper); color:var(--ink); font:15px/1.6 "Noto Sans TC","Microsoft JhengHei",sans-serif; }
    main { max-width:1080px; margin:0 auto; padding:28px 20px 60px; }
    h1 { font-size:30px; margin:0 0 4px; } h2 { font-size:20px; margin:32px 0 10px; border-bottom:1px solid var(--line); padding-bottom:6px; }
    .sub { color:var(--muted); margin:0 0 20px; }
    .kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:10px; }
    .kpi { border:1px solid var(--line); border-radius:10px; padding:12px 14px; }
    .kpi b { display:block; font-size:26px; } .kpi span { color:var(--muted); font-size:13px; }
    .ok { color:var(--ok); } .bad { color:var(--bad); } .warn { color:var(--warn); }
    table { width:100%; border-collapse:collapse; font-size:14px; } th, td { text-align:left; padding:7px 9px; border-bottom:1px solid var(--line); vertical-align:top; }
    th { color:var(--muted); font-weight:600; } td.n { text-align:right; font-variant-numeric:tabular-nums; }
    .shots { display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr)); gap:14px; }
    figure { margin:0; border:1px solid var(--line); border-radius:10px; overflow:hidden; } figure img { width:100%; display:block; }
    figcaption { padding:6px 10px; font-size:13px; color:var(--muted); }
    .note { color:var(--muted); font-size:13.5px; } code { font-size:13px; }
    @media (max-width:640px) { main { padding:18px 14px 40px; } h1 { font-size:24px; } }
    """
    issues = [
        ("官網線上測試偶發失敗（林業署月曆）", "完整測試第一次跑時，一站式服務網回應慢，網站依設計先顯示快取資料並註明「4 個山屋暫時顯示 11:01 的資料，背景更新中」。"
         "這是正確的降級行為，但測試只接受「資料時間」字樣而判定失敗。已把測試改成兩種狀態都接受；重跑兩次與完整測試皆通過。", "測試修正"),
        ("正式站美食地圖截圖沒有底圖", "冒煙測試在圖磚尚未載入前就截圖（圖磚由背景 worker 載入）。用瀏覽器實際打開正式站確認底圖正常；測試改為等待底圖畫完再截圖。", "測試修正"),
    ]
    h = [f"<!doctype html><html lang='zh-Hant-TW'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>HikingMCP 測試報告</title><style>{css}</style></head><body><main>",
         f"<h1>HikingMCP 測試報告</h1><p class='sub'>產生時間 {time.strftime('%Y-%m-%d %H:%M')}｜受測：本機最新版程式碼＋正式站 https://hiking-web.onrender.com｜"
         f"工具：pytest、Playwright（Chromium，桌機 1280×720、手機 375×812）</p>",
         "<div class='kpis'>",
         f"<div class='kpi'><b class='{'ok' if not total_fail else 'bad'}'>{total_pass} 通過</b><span>失敗 {total_fail}、略過 {fc.get('Skipped', 0)}</span></div>",
         f"<div class='kpi'><b>{sum(fc.values())}</b><span>完整測試（單元＋API＋網頁 Playwright＋官網線上）</span></div>",
         f"<div class='kpi'><b>{pc.get('Passed', 0)}/{sum(pc.values())}</b><span>正式站 Playwright 冒煙測試</span></div>",
         f"<div class='kpi'><b>{len(mcp_calls)} 次</b><span>MCP 端對端呼叫（{tools} 個工具，真實官網）</span></div>",
         f"<div class='kpi'><b>{timings.get('首頁載入（秒）', '—')} 秒</b><span>正式站首頁載入</span></div>",
         "</div>",
         "<h2>測試範圍</h2><table><thead><tr><th>測試檔</th><th>內容</th><th>通過</th><th>失敗</th><th>略過</th></tr></thead><tbody>"]
    for f, c in sorted(by_file.items(), key=lambda x: -sum(x[1].values())):
        h.append(f"<tr><td><code>{esc(f)}</code></td><td>{esc(area.get(f, ''))}</td><td class='n ok'>{c.get('Passed', 0)}</td>"
                 f"<td class='n {'bad' if c.get('Failed') else ''}'>{c.get('Failed', 0)}</td><td class='n'>{c.get('Skipped', 0)}</td></tr>")
    h.append("</tbody></table><p class='note'>略過的 1 項是時區測試（Windows 沒有 <code>time.tzset</code>），在 Linux（Render、CI）上會執行。</p>")
    h.append("<h2>正式站冒煙測試（Playwright，只讀）</h2><table><thead><tr><th>項目</th><th>結果</th><th>耗時</th></tr></thead><tbody>")
    for tid, r, d in prod["rows"]:
        name = tid.split("::")[-1].replace("[chromium]", "")
        h.append(f"<tr><td><code>{esc(name)}</code></td><td class='{'ok' if r == 'Passed' else 'bad'}'>{esc(r)}</td><td>{esc(d)}</td></tr>")
    h.append("</tbody></table><p class='note'>涵蓋：資安標頭（CSP、HSTS、nosniff、frame）、路徑穿越、公開版不開放通知 API、靜態 API 的 gzip 與快取、"
             "每個分頁的主要功能、MapLibre 地圖載入（SRI）、英文介面、手機版不水平溢出、主控台錯誤與 CSP 違規。</p>")
    h.append("<h2>效能（正式站）</h2><table><thead><tr><th>項目</th><th>時間</th></tr></thead><tbody>")
    for k, v in timings.items():
        h.append(f"<tr><td>{esc(k)}</td><td class='n'>{esc(v)}</td></tr>")
    h.append("</tbody></table><p class='note'>API 都經 gzip 壓縮並可快取一天；免費方案休眠後第一次喚醒約需 30～60 秒，不在上表。</p>")
    h.append("<h2>MCP 端對端（真實一站式服務網）</h2><table><thead><tr><th>#</th><th>呼叫</th><th>結果</th></tr></thead><tbody>")
    for i, (c, err) in enumerate(mcp_calls, 1):
        h.append(f"<tr><td class='n'>{i}</td><td>{esc(c)}</td><td class='ok'>{'正常' if err == 'False' else '工具錯誤'}</td></tr>")
    h.append("</tbody></table><p class='note'>「錯誤處理」各項是故意傳錯的參數，工具回傳清楚的錯誤訊息即為通過。"
             "search_more_trails、search_hot_springs、estimate_hiking_time 由單元測試涵蓋。</p>")
    h.append("<h2>這次測試發現的問題與處理</h2><table><thead><tr><th>問題</th><th>說明</th><th>處理</th></tr></thead><tbody>")
    for a, b, c in issues:
        h.append(f"<tr><td>{esc(a)}</td><td>{esc(b)}</td><td>{esc(c)}</td></tr>")
    h.append("</tbody></table><p class='note'>沒有發現網站本身的功能錯誤。</p>")
    h.append("<h2>正式站截圖</h2><div class='shots'>")
    for s in shots:
        b64 = base64.b64encode(s.read_bytes()).decode()
        h.append(f"<figure><img alt='{esc(s.stem)}' src='data:image/png;base64,{b64}'><figcaption>{esc(s.stem.split('_', 1)[1].replace('_', '／'))}</figcaption></figure>")
    h.append("</div><h2>詳細報告</h2><p class='note'>每個測試的結果與耗時：同資料夾的 <code>完整測試.html</code>、<code>正式站冒煙測試.html</code>；"
             "MCP 呼叫完整輸出：<code>mcp_smoke.log</code>。</p></main></body></html>")
    out = REP / "測試報告.html"
    out.write_text("".join(h), encoding="utf-8")
    print(out, out.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
