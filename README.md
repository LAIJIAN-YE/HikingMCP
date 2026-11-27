# HikingMCP：臺灣登山申請查詢

查詢「[臺灣登山申請一站式服務網](https://hike.taiwan.gov.tw/)」公開資料的 MCP server，加上一個看山屋名額的網頁。

- **MCP server**：讓 Claude 查路線開放狀態、要申請哪些許可證、山屋床位、最新公告、各國家公園的申請管道，以及百岳該怎麼申請、你的百岳進度。
- **網頁**（中／英切換）：
  - 山屋名額：用月曆熱圖看玉山、雪霸、太魯閣、林業署每個山屋和營地每天還剩多少名額。
  - 百岳路線：100 座百岳各要申請什麼、走哪條官方路線、沿線住哪些山屋，點山屋直接看缺額。
  - 郊山步道：小百岳 100 座與林業署 117 條自然步道／國家步道，可依縣市、步道分級篩選；小百岳附登頂路線距離、爬升與 GPX，步道附登山口地圖。
  - 野溪溫泉：OpenStreetMap 標記的 95 處野溪溫泉，步行路線（下切／爬升）、來回時間、GPX、安全提醒。
  - 每個登山口：導航會先經過進山前最後一間 7-ELEVEN／全家／萊爾富；「下山順路美食」清單與地圖。
  - GPX 估時：上傳 GPX（只在瀏覽器分析），DIN 33466／Tobler 估時、個人速度係數。
  - 山屋名額可切換單日／一週／整月。
  - 冰品豆花：全台約 1,150 家豆花、剉冰、冰淇淋、傳統甜品店（OpenStreetMap），可依縣市、類型篩選，地圖＋導航。
  - 更多步道：OpenStreetMap 上約 1,900 條具名步道、古道（長度、下切／爬升、體力、時間區間、GPX）。
  - 林業署步道附官方軌跡 GPX（75 條；另 18 條用 OSM 同名步道）；上升依多個來源比對。
  - 百岳：從道路旁登山口到山頂的完整路線（把 OSM 路段接起來），時間以此估算。
  - 時間顯示三個公開公式（DIN 33466、Naismith、體力公里）的區間；可在「GPX 估時」用自己的參考時間校正速度。
  - 我的百岳頁有「百岳／小百岳」分頁；每條路線附 YouTube 熱門影片搜尋連結。
  - 自動偵測手機或電腦：手機顯示精簡清單與底部面板，電腦顯示完整表格；頁首「手機版／電腦版」按鈕可手動切換。
  - 我的百岳：勾選爬過的山，看完成度、各分區進度和下一座建議。
  - 缺額通知：指定山屋、日期、人數，扣掉排隊人數後仍有空位時跳出 Windows 通知（只是提醒，不會代為申請）。

所有功能都是**唯讀查詢**，不會代替你送出申請。申請請到一站式服務網自己操作。

## 安裝

需要 Python 3.11 以上。

```powershell
cd D:\HikingMCP
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## 在 Claude 註冊 MCP server

Claude Code：

```powershell
claude mcp add taiwan-hiking -- D:\HikingMCP\.venv\Scripts\hiking-mcp.exe
```

Claude Desktop：在 `claude_desktop_config.json` 加入：

```json
{
  "mcpServers": {
    "taiwan-hiking": {
      "command": "D:\\HikingMCP\\.venv\\Scripts\\hiking-mcp.exe"
    }
  }
}
```

註冊後可以直接問 Claude，例如「下個月排雲山莊哪幾天還有床位？」、「嘉明湖要申請哪些證？」、「雪霸最近有什麼封路公告？」。

### 工具

| 工具 | 用途 |
|---|---|
| `search_routes` | 搜尋 490 多條受理路線：可否申請、本日開放狀態、需要的許可證、難度等級 |
| `get_route_detail` | 單一路線的官方備註、介紹與申請連結 |
| `list_cabins` | 列出玉山／雪霸／太魯閣／林業署的山屋與營地（含承載量） |
| `get_cabin_availability` | 某山屋某個月每天的剩餘床位／營位、排隊、審核中、已核准人數 |
| `list_day_trip_quotas` | 國家公園單日往返路線的承載量 |
| `get_latest_news` / `get_news_detail` | 最新公告（封路、施工、床位異動、規定變更）與全文 |
| `search_baiyue` | 百岳要申請哪些證、對應的官方路線（含即時開放狀態）、沿線山屋 |
| `search_small_baiyue` | 小百岳：編號、標高、縣市、山頂座標、登頂路線距離／爬升／GPX（都不需申請） |
| `search_popular_trails` | 林業署自然步道與國家步道：長度、海拔、分級 1–6、所需時間、最佳季節、登山口地圖 |
| `search_more_trails` | OpenStreetMap 全台具名步道、古道：長度、上升下降、體力、時間、GPX |
| `search_desserts` | 全台冰品、豆花、傳統甜品店（依縣市、類型） |
| `search_hot_springs` | 野溪溫泉位置、步行路線、時間、GPX，附安全提醒 |
| `estimate_hiking_time` | 用 GPX 或距離＋爬升估算行程時間（DIN 33466），可套個人速度係數 |
| `get_my_baiyue_progress` | 你的百岳完成度、各分區進度、下一座建議（和網頁「我的百岳」共用） |
| `mark_baiyue_climbed` | 記錄或取消爬過某座百岳（只改本機進度檔） |
| `list_national_parks` | 所有國家公園的登山申請規定與管道（含陽明山磺嘴山、墾丁南仁山） |
| `get_permit_guide` | 入園證、入山證、林業署山屋、保護區的申請流程與官方連結 |

### 百岳對照

- 100 座中 94 座對到官方路線，5 座（合歡群峰）通常不需申請，1 座（白姑大山）在一站式服務網找不到入山證路線。
- 百岳清單整理自維基百科「台灣百岳」條目（CC BY-SA 4.0）；山與官方路線、山屋的對照是人工整理（`src/hiking_mcp/baiyue.py`），路線的「可申請／本日開放」是即時資料。

### 小百岳與大眾步道

- 小百岳清單整理自維基百科「台灣小百岳」（CC BY-SA 4.0，引用教育部體育署 i 運動資訊平台）。
- 步道資料來自農業部林業及自然保育署「自然步道基本資料」開放資料（政府資料開放授權條款第 1 版）；登山口座標由 TWD97 TM2 換算為經緯度。
- 小百岳登頂路線：`scripts/build_small_tracks.py` 從 OpenStreetMap 找山頂，沿 OSM 路網算出「最近可開車抵達的道路 → 山頂」的最短步行路徑，海拔用 SRTM 30 m 算爬升，並產生 GPX（`data/tracks/small-<編號>.gpx`）。不一定是最熱門的登山口。
- 英文介面：`scripts/build_en_names.py` 用漢語拼音產生山名、步道名、縣市鄉鎮的英文（`data/en_names.json`），山屋名稱維持官網中文。
- OSM 步道：`scripts/build_osm_trails.py`；林業署官方軌跡：`scripts/build_forest_tracks.py`；百岳登山口路線：`scripts/build_baiyue_approach.py`。
- 海拔：SRTM 30 m（OpenTopoData）；每日上限用完時自動改用 Open-Meteo（Copernicus DEM）。
- 野溪溫泉：`scripts/build_hotsprings.py`；登山口周邊便利商店與美食：`scripts/build_poi.py`（都來自 OpenStreetMap）。
- 美食地圖用 MapLibre GL 4.7.1（jsDelivr，SRI 驗證）與 OpenFreeMap 圖磚；CSP 只放行這兩個來源。
- 不轉載健行筆記等第三方網站的內容（受著作權保護，網站也禁止轉載與嵌入），路線資料都來自開放資料。
- 重新產生資料：`.venv\Scripts\python.exe scripts\build_extra.py`。

### 申請時程

山屋名額上方會顯示各單位的申請規則，點某一天會算出那天的「開放申請、抽籤、截止」日期（`get_booking_dates` 工具也能查）。依各單位申辦須知整理：

| 單位 | 可申請期間 | 分配方式 |
|---|---|---|
| 玉山 | 入園前 2 個月～前 5 天 | 排雲等需抽籤的山屋在前 1 個月抽籤（遇假日順延），之後排隊遞補 |
| 雪霸 | 前 2 個月～前 5 天，每天 07:00–23:00 | 不抽籤，每晚 23:00 依序排床位 |
| 太魯閣 | 前 2 個月～前 5 天 15:00 | 不抽籤，依送件先後；每條路線 10 隊候補 |
| 林業署（嘉明湖、向陽、天池） | 入住前 60 天～前 5 天 | 前 30 天 15:00 抽籤，之後每天 15:00 抽空位 |
| 林業署（檜谷） | 以官網為準 | 前 30 天抽籤，約 15:30 公布 |

### 百岳 A/B/C 分級

依雪霸國家公園管理處「官方版台灣百岳分級」（約 2015 年），用兩份轉載交叉比對；100 座中 99 座一致，西巒大山兩份不同，採 A。國家公園已於 2021 年改用 0～6 級，A/B/C 僅供參考。資料在 `src/hiking_mcp/data/abc_grades.json`。

### 軌跡、距離、爬升、GPX

- `scripts/build_tracks.py` 從 OpenStreetMap 取得登山路線與山頂座標，用 SRTM 30 m 海拔（OpenTopoData）計算距離、累積爬升、下降與最高點，並產生 GPX（含百岳山頂航點），存在 `src/hiking_mcp/data/tracks/`。
- 網頁「百岳路線」每座山會列出經過它的最短路線與 GPX 下載；Claude 可用 `get_peak_track`。
- 數值多為單程估算，誤差可能超過 10%；OSM 上沒有軌跡的路線（例如部分縱走）會標示。
- 授權：軌跡與座標 © OpenStreetMap contributors（ODbL）。上河時間是上河文化的商業資料，不納入。

### 我的百岳進度（匿名個人代碼）

沒有帳號密碼，用「個人代碼」區分使用者：

- 第一次打開「我的百岳」會自動產生一組代碼（例如 `K7QM-3XRP-9TWD`），記在瀏覽器裡。換裝置時在「改用另一組代碼」輸入即可。
- 代碼放在 HTTP 標頭 `X-Hike-Code`，不放網址；伺服器只用代碼的 SHA-256 當檔名（`%LOCALAPPDATA%\HikingMCP\users\`）。
- 防濫用：同一 IP 每小時最多建立 5 組代碼、查錯 20 次；每分鐘最多 120 次讀寫。放在反向代理後面時設 `HIKING_TRUST_PROXY=1`。
- 代碼等於鑰匙：拿到代碼的人就能看、改那份進度。
- Claude：`get_my_baiyue_progress`、`mark_baiyue_climbed` 可帶 `user_code`，或設定環境變數 `HIKING_USER_CODE`；都沒有時用本機預設檔 `baiyue-progress.json`。
- 資料位置可用 `HIKING_DATA_DIR` 改。

## 山屋名額網頁

```powershell
D:\HikingMCP\.venv\Scripts\hiking-web.exe
```

開啟 <http://127.0.0.1:8765>。後端會代為查詢官網（瀏覽器不能直接跨站讀取官網資料），同時最多 4 個查詢。

快取讓重新整理幾乎不用等：
- 瀏覽器記住上次的月曆，重新整理時先顯示，再在背景更新。
- 伺服器端 10 分鐘內直接回傳；超過 10 分鐘（24 小時內）先回傳舊資料、背景重查。快取存在 `%LOCALAPPDATA%\HikingMCP\calendar-cache.json`，重開伺服器不用從零開始（設 `HIKING_NO_DISK_CACHE=1` 可關閉）。
- 官網查不到的宿營地（例如太魯閣「天空營地」，官網本身點了也會出錯）會顯示原因，錯誤結果快取 5 分鐘，不會一直重試。

- 上方切換玉山、雪霸、太魯閣、林業署。
- 格子裡的數字是剩餘名額，顏色代表充足、尚有、快滿、額滿；點格子會顯示排隊、審核中、已核准人數，並附官網明細連結。
- 「申請須知與費用」按鈕會列出該單位的登山須知、申辦規定、收費基準、緊急聯絡資訊等官方頁面。
- 每月 20 日以後預設顯示下個月（月底時本月通常已截止申請）。

## 部署到 Render：用 Docker 映像檔（不需要 Render 存取 GitHub）

1. 在 Docker Hub 建立私人儲存庫 `hiking-web`，並在 Account settings → Personal access tokens 建立權杖（Read & Write）。
2. 在 GitHub 儲存庫 Settings → Secrets and variables → Actions 新增 `DOCKERHUB_USERNAME`、`DOCKERHUB_TOKEN`。
3. 推送到 `main`（或在 Actions 頁手動 Run workflow）：`.github/workflows/docker-image.yml` 會先跑全部離線測試，通過後建置映像檔、推到 Docker Hub，再拉下來實際跑一次確認 `/healthz`、CSP 與公開模式。
4. Render → New → Web Service → Existing Image：填 `docker.io/<帳號>/hiking-web:latest`；私人映像檔要在 Render 新增 Docker Hub 憑證（帳號＋權杖）。方案選 Free、區域選 Singapore、Health Check Path 填 `/healthz`。
5. 之後更新：推送到 `main` 讓 Actions 重建，再到 Render 按 Manual Deploy（或設定 Deploy Hook）。

映像檔已內建公開模式的環境變數（`HIKING_PUBLIC=1`、`HIKING_TRUST_PROXY=1`、`HIKING_DATA_DIR=/tmp/hikingmcp`），以非 root 使用者執行。

## 部署到 Render（公開版）

`render.yaml` 已設定好（免費方案、新加坡機房、健康檢查 `/healthz`）。公開版和本機版的差別：

- `HIKING_PUBLIC=1`：關閉缺額通知（目前是全站共用且依賴 Windows 通知）。
- `HIKING_TRUST_PROXY=1`：用代理轉送的 IP 做頻率限制（取最右邊那一個，無法偽造）。
- 免費方案沒有永久硬碟：「我的百岳」進度、月曆快取在重新部署或閒置休眠後會消失。要長期保存需改用付費硬碟或外部資料庫。

資安措施：CSP（只允許頁面自己的程式）、nosniff、no-referrer、禁止嵌入框架；所有輸入都有白名單或大小限制；代碼只放在標頭、伺服器只存雜湊檔名；API 不快取；錯誤訊息不含伺服器路徑；外部連結只接受一站式服務網的 https 網址。

## 缺額通知

- 在網頁「山屋名額」點任一天，填人數後按「有空位時通知我」；或請 Claude 用 `add_vacancy_watch` 設定。
- `hiking-web` 開著時每 15 分鐘檢查一次（`HIKING_WATCH_INTERVAL` 可改秒數，最少 300）。
- 網頁沒開也想檢查：`hiking-watch` 檢查一次，`hiking-watch --loop` 持續檢查，`hiking-watch --list` 看設定，`hiking-watch --test` 測試系統通知。可以把 `hiking-watch` 加進 Windows 工作排程器。
- 只在「不夠 → 夠」時通知一次；之後被訂走又空出來會再通知。
- 設定存在 `%LOCALAPPDATA%\HikingMCP\watches.json`（`HIKING_WATCH_FILE` 可改位置）。

## 測試

完整的測試案例清單在 [docs/測試腳本.md](docs/測試腳本.md)，一鍵執行：

```powershell
.\scripts\run_all_tests.ps1           # 離線測試
.\scripts\run_all_tests.ps1 -Live     # 加上真實官網與 MCP 端對端測試
.\scripts\run_all_tests.ps1 -Toast    # 加上一則真的 Windows 測試通知
```

個別執行：

```powershell
# 解析器（離線 fixture）+ 網頁 UI（Playwright，API 以假資料攔截）
.\.venv\Scripts\python.exe -m pytest

# 另外查詢真實官網的線上測試
$env:HIKING_LIVE = "1"; .\.venv\Scripts\python.exe -m pytest

# MCP 端對端：以 stdio 啟動 server，對真實官網呼叫每個工具
.\.venv\Scripts\python.exe scripts\smoke_test.py
```

第一次跑 Playwright 測試前要先安裝瀏覽器：`.\.venv\Scripts\python.exe -m playwright install chromium`。

## 運作方式與限制

- 一站式服務網沒有公開 API，是 ASP.NET WebForms 網站。本工具先 GET 取得 `__VIEWSTATE`，再送 postback 查詢，最後解析 HTML。網站改版時解析器可能失效，`tests/fixtures` 裡存有測試用的頁面快照。
- 資料使用依據網站的〈政府網站資料開放宣告〉：可免費再利用，但須註明出處。本工具的回應都附來源網址。
- 陽明山（磺嘴山）和墾丁（南仁山、龍坑）不在一站式服務網受理，只提供規定摘要與官方連結，沒有即時查詢。
- 名額隨時變動，申請前請以官網為準。

## 專案結構

```
src/hiking_mcp/
  parsers.py   HTML 解析（純函式）
  portal.py    一站式服務網查詢客戶端（postback、快取、錯誤處理）
  server.py    MCP server 與工具定義
  web.py       網頁後端（Starlette）與月曆快取
  static/index.html  網頁（山屋名額／百岳路線／郊山步道／我的百岳，中英文，手機／電腦自動切換）
  extras.py    小百岳與林業署步道查詢
  baiyue.py    百岳 → 官方路線、山屋的對照
  progress.py  我的百岳進度與下一座建議
  data/baiyue.json  百岳清單
  parks.py     各國家公園申請管道
  guide.py     許可證種類與申請流程
tests/         解析器、百岳、進度、快取測試，Playwright 網頁測試，HTML fixtures
scripts/smoke_test.py  MCP 端對端測試
```
