# 爬蟲專用帳號登入設定（pinglunyong2@gmail.com）

Google 地圖對「未登入」只顯示約 5 則評論、不能依最新排序。
讓爬蟲帶著專用帳號的登入狀態（cookies），就能抓到最新評論、看到新 1 星的內文。

> ⚠️ 只用這個專用帳號，不要用營運部或個人帳號：自動抓取違反 Google 條款，帳號有被要求驗證或停用的風險。

## 1. 用獨立的 Chrome 設定檔登入
- Chrome 右上角頭像 →「新增」建立一個設定檔（例如命名「評論爬蟲」）。
- 在這個設定檔登入 **pinglunyong2@gmail.com**，打開 https://www.google.com/maps 確認右上角是這個帳號。

## 2. 匯出 cookies
- 在這個設定檔安裝擴充功能 **Cookie-Editor**（Chrome 線上應用程式商店）。
- 停在 https://www.google.com/maps 頁面 → 點 Cookie-Editor →「Export」→「JSON」（會複製到剪貼簿）。

## 3. 存成 GitHub Secret
- repo → Settings → Secrets and variables → Actions → New repository secret
- Name：`GMAPS_COOKIES`
- Secret：貼上剛剛複製的 JSON → Add secret
- ⚠️ 這串等於帳號的登入鑰匙：只貼在這裡，不要貼進對話、檔案或 LINE。

## 4. 之後的注意
- **不要在那個設定檔按「登出」**，登出會讓 cookies 立刻失效；用完直接關掉設定檔視窗即可。
- Actions 紀錄出現「❌ 有設定 GMAPS_COOKIES 但沒有登入成功」時 → 回到第 2–3 步重新匯出、覆蓋 secret。
- Google 若寄「偵測到異常登入」給 pinglunyong2，到該信箱確認是本人即可。
