<#
.SYNOPSIS
  執行 HikingMCP 的所有自動化測試（對應 docs\測試腳本.md）。

.DESCRIPTION
  1. 離線測試：解析器、百岳、進度、缺額通知、快取、Playwright 網頁 UI（API 用假資料）
  2. hiking-watch --list
  3. （-Live）網頁線上測試、MCP 端對端測試（20 個工具）、hiking-watch 實際檢查
  4. （-Toast）送一則真的 Windows 測試通知

  所有測試都用暫存的進度檔、通知檔與快取，不會動到你自己的資料；
  背景檢查與系統通知預設關閉（-Toast 那一步除外）。

.EXAMPLE
  .\scripts\run_all_tests.ps1
  .\scripts\run_all_tests.ps1 -Live
  .\scripts\run_all_tests.ps1 -Live -Toast
#>
param(
    [switch]$Live,   # 也跑查詢真實官網的測試
    [switch]$Toast   # 送一則真的 Windows 測試通知
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
$watchExe = Join-Path $root '.venv\Scripts\hiking-watch.exe'
if (-not (Test-Path $py)) { throw "找不到 $py，請先依 README 建立 .venv 並安裝套件。" }

# 暫存資料夾：測試結束後刪除
$tmp = Join-Path $env:TEMP ("hikingmcp-test-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $tmp | Out-Null
$env:HIKING_PROGRESS_FILE = Join-Path $tmp 'progress.json'
$env:HIKING_WATCH_FILE = Join-Path $tmp 'watches.json'
$env:HIKING_DATA_DIR = Join-Path $tmp 'data'
$env:HIKING_NO_DISK_CACHE = '1'
$env:HIKING_NO_WATCH_LOOP = '1'
$env:HIKING_NO_TOAST = '1'
$env:PYTHONIOENCODING = 'utf-8'

$results = [ordered]@{}
function Invoke-Step([string]$name, [scriptblock]$block) {
    Write-Host ""
    Write-Host "=== $name ===" -ForegroundColor Cyan
    & $block
    $ok = ($LASTEXITCODE -eq 0)
    $results[$name] = $ok
    if ($ok) { Write-Host "通過：$name" -ForegroundColor Green } else { Write-Host "失敗：$name（exit $LASTEXITCODE）" -ForegroundColor Red }
}

Push-Location $root
try {
    $env:HIKING_LIVE = ''
    Invoke-Step '離線測試（pytest，含 Playwright 網頁 UI）' {
        & $py -m pytest -q -p no:cacheprovider -W ignore::pytest.PytestRemovedIn10Warning
    }

    Invoke-Step 'hiking-watch --list' { & $watchExe --list }

    if ($Live) {
        $env:HIKING_LIVE = '1'
        Invoke-Step '網頁線上測試（真實官網）' {
            & $py -m pytest -q -p no:cacheprovider -W ignore::pytest.PytestRemovedIn10Warning -k live tests\test_web_e2e.py
        }
        Invoke-Step 'MCP 端對端測試（20 個工具，真實官網）' { & $py scripts\smoke_test.py }
        Invoke-Step 'hiking-watch 實際檢查（雪霸七卡山莊，連跑兩次確認不重複通知）' {
            $day = (Get-Date).AddDays(10).ToString('yyyy-MM-dd')
            & $py -c "from hiking_mcp.watch import WatchStore; WatchStore().add('雪霸', '七卡山莊', ['$day'], need=1)"
            & $watchExe
            & $watchExe
            & $watchExe --list
        }
    }

    if ($Toast) {
        $env:HIKING_NO_TOAST = ''
        Invoke-Step 'Windows 測試通知（請看螢幕右下角）' { & $watchExe --test }
    }
}
finally {
    Pop-Location
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "=== 結果 ===" -ForegroundColor Cyan
foreach ($k in $results.Keys) {
    $mark = if ($results[$k]) { '通過' } else { '失敗' }
    Write-Host ("{0}  {1}" -f $mark, $k)
}
if ($results.Values -contains $false) { exit 1 }
