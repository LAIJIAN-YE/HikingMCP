# 山屋缺額網頁（公開版）的容器映像檔，用於 Render「Deploy an existing image」。
# 建置：docker build -t hiking-web .
# 本機測試：docker run --rm -p 10000:10000 -e PORT=10000 hiking-web

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # 公開模式：關閉全站共用的缺額通知
    HIKING_PUBLIC=1 \
    # Render 前面有代理，用 X-Forwarded-For 最右邊的 IP 做頻率限制
    HIKING_TRUST_PROXY=1 \
    # 免費方案沒有永久硬碟：資料放 /tmp，重啟會消失
    HIKING_DATA_DIR=/tmp/hikingmcp \
    # 資料時間、申請階段判斷用台灣時間
    TZ=Asia/Taipei \
    PORT=10000

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . && rm -rf /root/.cache

# 不用 root 執行
RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 10000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"10000\")}/healthz', timeout=4)"

CMD ["hiking-web"]
