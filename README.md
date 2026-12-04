# UG Google 評論監測

聯發國際 UG 全門市的 Google 商家評論監測儀表板（只看 Google 評論，原輿情觀測功能已於 2026-12 移除）。

- 儀表板：`docs/index.html`（GitHub Pages）— 篩選（期間／區域／直營加盟／門市／星等／問題分類／關鍵字）、新負評警示、門市負評排行、Excel 匯出；每 5 分鐘自動檢查新資料。
- 資料：`docs/data/dashboard.json`（stores／gReviews／negEvents／meta）、`docs/data/star_hist.json`（各店星級數量基準，用來偵測新負評）。
- 抓取：`collector/google_reviews.py` + `collector/gmaps_scraper.py`（Playwright 免費爬蟲），由 `.github/workflows/scrape.yml` 排程執行。
- 門市清單：`config/stores.json`，以「門店資料表_UG」為準。
- 登入抓取（選用）：見 `collector/LOGIN_SETUP.md`。官方 GBP 管道（選用）：見 `collector/GBP_SETUP.md`。
- 除錯：Actions → `debug-scrape`，可指定門市、輸出截圖，不寫回資料。
