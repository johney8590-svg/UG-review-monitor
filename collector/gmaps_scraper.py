"""
免費 · 無金鑰的 Google 地圖評論爬蟲（Playwright 無頭瀏覽器）
------------------------------------------------------------
給 google_reviews.py 當「沒有 OUTSCRAPER_API_KEY 時」的後備抓取器。
不需要任何 API 金鑰，在 GitHub Actions 內跑 chromium 直接讀 Google 地圖。

回傳格式與 Outscraper 版一致：
    scrape_place(query) -> (rating, reviews_count, [reviews], place_id)
    reviews 每筆：{stars, text, author, ts(epoch)}

⚠️ 注意：直接爬 Google 地圖本質上較脆弱——版面改版、機房 IP 被要求驗證、
   單店暫時抓不到都可能發生。本模組對單店失敗採「跳過不中斷」，
   讓其餘門市照常更新。逐店錯誤會印在 log。
"""
import re
import time
import datetime
import urllib.parse

_CN_NUM = {"一": 1, "兩": 2, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_int(s):
    """把『3』或中文『三』『兩』轉成數字；抓不到回 1。"""
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s in _CN_NUM:
        return _CN_NUM[s]
    return 1


def _rel_to_ts(text):
    """把 Google 的相對時間（中文）換成大約的 epoch 秒。抓不到回 0。"""
    if not text:
        return 0
    now = datetime.datetime.now()
    t = text.strip()
    if "剛剛" in t or "秒" in t:
        return int(now.timestamp())
    m = re.search(r"(\d+|[一兩二三四五六七八九十]+)\s*(分鐘|小時|天|週|周|個月|月|年)", t)
    if not m:
        if "昨天" in t:
            return int((now - datetime.timedelta(days=1)).timestamp())
        return 0
    n = _cn_int(m.group(1))
    unit = m.group(2)
    delta = {
        "分鐘": datetime.timedelta(minutes=n),
        "小時": datetime.timedelta(hours=n),
        "天": datetime.timedelta(days=n),
        "週": datetime.timedelta(weeks=n),
        "周": datetime.timedelta(weeks=n),
        "個月": datetime.timedelta(days=30 * n),
        "月": datetime.timedelta(days=30 * n),
        "年": datetime.timedelta(days=365 * n),
    }.get(unit, datetime.timedelta())
    return int((now - delta).timestamp())


def _stars_from_label(label):
    """從 aria-label（如『5 顆星』『評分 4.0』）抽出星數整數。"""
    if not label:
        return 0
    m = re.search(r"(\d+(?:\.\d+)?)", label)
    return int(round(float(m.group(1)))) if m else 0


_PW = {}  # 每個行程重用同一個瀏覽器，省去每店重開 chromium


_SAMESITE = {"no_restriction": "None", "none": "None", "lax": "Lax", "strict": "Strict"}


def _load_login_cookies():
    """從環境變數 GMAPS_COOKIES 讀爬蟲專用 Google 帳號的登入 cookies。
    支援 Cookie-Editor 匯出的 JSON 陣列，或 Playwright storage_state（{"cookies":[...]}）。"""
    import json, os
    raw = os.environ.get("GMAPS_COOKIES", "").strip()
    if not raw:
        return []
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get("cookies", [])
    out = []
    for c in data:
        dom = c.get("domain") or ""
        if "google." not in dom:
            continue
        ck = {"name": c["name"], "value": c["value"], "domain": dom, "path": c.get("path") or "/",
              "secure": bool(c.get("secure")), "httpOnly": bool(c.get("httpOnly"))}
        exp = c.get("expirationDate", c.get("expires"))
        if exp and exp > 0:
            ck["expires"] = int(exp)
        ss = _SAMESITE.get(str(c.get("sameSite", "")).lower())
        if ss:
            ck["sameSite"] = ss
            if ss == "None":
                ck["secure"] = True
        out.append(ck)
    return out


def _browser_ctx():
    if "ctx" not in _PW:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True, args=[
            "--no-sandbox", "--disable-blink-features=AutomationControlled",
        ])
        ctx = browser.new_context(
            locale="zh-TW", timezone_id="Asia/Taipei",
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"),
            viewport={"width": 1280, "height": 1600},
        )
        ctx.add_cookies([
            {"name": "CONSENT", "value": "YES+", "domain": ".google.com", "path": "/"},
            {"name": "SOCS", "value": "CAESHAgBEhJnd3NfMjAyNDA", "domain": ".google.com", "path": "/"},
        ])
        login = _load_login_cookies()
        if login:
            try:
                ctx.add_cookies(login)
                _PW["has_login"] = True
            except Exception as e:
                print(f"⚠ 登入 cookies 格式有誤，改用未登入模式：{str(e)[:120]}", flush=True)
        # 不載入圖片/字型，加快速度
        ctx.route("**/*", lambda r: r.abort()
                  if r.request.resource_type in ("image", "font", "media") else r.continue_())
        _PW.update(pw=pw, browser=browser, ctx=ctx)
    return _PW["ctx"]


def _debug_dump(page, query):
    """SCRAPE_DEBUG=1 時，把失敗頁面截圖與帳號狀態存到 debug/，方便判斷是否被登出。"""
    import os, pathlib
    if not os.environ.get("SCRAPE_DEBUG"):
        return
    d = pathlib.Path("debug"); d.mkdir(exist_ok=True)
    safe = re.sub(r"[^\w]", "_", query)[:40]
    try:
        page.screenshot(path=str(d / f"{safe}.png"), full_page=False)
        acct = page.evaluate("""() => [...document.querySelectorAll('a[aria-label],button[aria-label]')]
            .map(e => e.getAttribute('aria-label')).filter(t => /帳戶|Account|登入|Sign in/.test(t)).slice(0,5)""")
        limited = page.evaluate("() => document.body.innerText.includes('只顯示部分內容')")
        sort_btns = page.evaluate("""() => [...document.querySelectorAll('button')].filter(b => /排序/.test(b.getAttribute('aria-label')||b.innerText)).map(b => (b.getAttribute('aria-label')||'') + '|' + b.innerText.trim()).slice(0,5)""")
        print(f"    🔎 帳號元素={acct} 部分內容檢視={limited} 排序按鈕={sort_btns}", flush=True)
    except Exception as e:
        print(f"    🔎 debug 失敗：{e}", flush=True)


_GRAB_JS = r"""() => {
  return [...document.querySelectorAll('div.jftiEf')].map(c => {
    const q = sel => c.querySelector(sel);
    const all = c.innerText || '';
    const starEl = q('span.kvMYJc, [role="img"][aria-label*="星"]');
    const replyBox = q('.CDe7pd');
    let reply = '', replyDate = '';
    if (replyBox) {
      reply = (replyBox.querySelector('.wiI7pd')?.innerText || '').trim();
      replyDate = (replyBox.querySelector('.DZSIDd')?.innerText || '').trim();
    }
    if (!reply) {   // 備援：用文字切
      const m = all.match(/業主回應\s*([^\n]*)\n+([\s\S]+)$/);
      if (m) { replyDate = m[1].trim(); reply = m[2].trim(); }
    }
    const textEl = [...c.querySelectorAll('span.wiI7pd')].find(e => !replyBox || !replyBox.contains(e));
    const info = (q('.RfnDt')?.innerText || '');
    const sub = {};
    for (const m of all.matchAll(/(餐點|服務|氣氛)：\s*(\d)/g)) sub[m[1]] = +m[2];
    const dateTxt = (q('span.rsqaWe, .xRkPPb')?.innerText || '').trim();
    return {
      id: c.getAttribute('data-review-id'),
      author: (q('.d4r55')?.innerText || '').trim() || '匿名',
      starLabel: starEl ? starEl.getAttribute('aria-label') : '',
      text: (textEl?.innerText || '').trim(),
      dateTxt,
      edited: /編輯/.test(dateTxt),
      reply, replyDate,
      guide: /在地嚮導/.test(info),
      rvCount: +((info.match(/([\d,]+)\s*則評論/) || [])[1] || '0').replace(/,/g, ''),
      sub,
    };
  });
}"""


def _grab_cards(page):
    """把目前頁面上看得到的評論卡片一次抓成 dict（含業主回覆、評論者資訊、細項評分、照片數）。"""
    out = []
    # 只展開評論卡片裡的「更多」；頁面最下方的「顯示更多」會跳出登入視窗，不能點
    n = page.evaluate("""() => { const b = [...document.querySelectorAll(
        'div.jftiEf button.w8nwRe, div.jftiEf button[aria-label="顯示更多"]')]; b.forEach(x => { try { x.click(); } catch (e) {} }); return b.length; }""")
    if n:
        page.wait_for_timeout(700)
    for r in page.evaluate(_GRAB_JS):
        date_txt = re.sub(r"^上次編輯：", "", r.pop("dateTxt") or "")
        r["stars"] = _stars_from_label(r.pop("starLabel") or "")
        r["ts"] = _rel_to_ts(date_txt) if date_txt else 0
        r["replyDate"] = re.sub(r"^業主回應\s*", "", r.get("replyDate") or "")
        out.append(r)
    return out


def scrape_place(query, limit=20, headless=True):
    r = scrape_place_full(query, limit)
    return r["rating"], r["total"], r["reviews"], r["place_id"]


def scrape_place_full(query, limit=20):
    """爬單一商家（未登入的「部分內容」檢視）：
    星等、總評論數、各星級評論數（用來偵測新 1 星）、看得到的幾則評論。
    ⚠ Google 未登入只給少量評論、不能排序最新，所以「新負評」靠各星級數量的變化偵測。"""
    rating, total, reviews, place_id, hist, cid = None, 0, [], None, {}, None
    topics, overview_cards, gname = [], [], ""
    page = _browser_ctx().new_page()
    page.set_default_timeout(12000)
    try:
        url = ("https://www.google.com/maps/search/"
               + urllib.parse.quote(query) + "?hl=zh-TW&gl=TW")
        page.goto(url, wait_until="domcontentloaded")
        # 等商家頁或搜尋清單其一出現
        page.wait_for_selector('h1, div[role="feed"]', timeout=15000)
        if page.query_selector('div[role="feed"]') and not page.query_selector('button[role="tab"]'):
            first = page.query_selector('div[role="feed"] a[href*="/maps/place/"]')
            if first:
                first.click()
        page.wait_for_selector('button[role="tab"]', timeout=15000)

        m = re.search(r"!1s(0x[0-9a-fA-F]+:0x([0-9a-fA-F]+))", page.url)
        if m:
            place_id = m.group(1)
            cid = str(int(m.group(2), 16))

        # 未登入時右上角有「登入」連結（ServiceLogin）；有登入就沒有
        # 未登入的特徵：右上角有「登入」按鈕、或頁面顯示「只顯示部分內容」
        signin_btn = page.evaluate("""() => [...document.querySelectorAll('a,button')].some(e =>
            /^(登入|Sign in)$/.test((e.getAttribute('aria-label') || e.innerText || '').trim()))""")
        limited = page.evaluate("() => document.body.innerText.includes('只顯示部分內容')")
        logged_in = bool(_PW.get("has_login")) and not signin_btn and not limited
        _PW["logged_in"] = logged_in

        # 各星級評論數：aria-label 形如「1 星級、44 則評論」
        for el in page.query_selector_all('[aria-label*="星級、"]'):
            mh = re.search(r"(\d)\s*星級、\s*([\d,]+)\s*則", el.get_attribute("aria-label") or "")
            if mh:
                hist[int(mh.group(1))] = int(mh.group(2).replace(",", ""))

        for sel in ['div.fontDisplayLarge', 'div.F7nice span[aria-hidden="true"]']:
            el = page.query_selector(sel)
            if el:
                mm = re.search(r"\d+(?:\.\d+)?", el.inner_text() or "")
                if mm:
                    rating = float(mm.group(0))
                    break
        # 總評論數：F7nice 區塊裡的「(1,234)」或 aria-label「1,234 則評論」
        for el in page.query_selector_all('div.F7nice span[aria-label], button[aria-label*="則評論"]'):
            mt = re.search(r"([\d,]+)\s*則評論", el.get_attribute("aria-label") or "")
            if mt:
                total = int(mt.group(1).replace(",", ""))
                break
        if not total:
            mt = re.search(r"\(([\d,]+)\)", (page.query_selector('div.F7nice') or page).inner_text())
            if mt:
                total = int(mt.group(1).replace(",", ""))

        try:
            gname = (page.inner_text("h1", timeout=3000) or "").strip()
        except Exception:
            gname = ""
        # 先抓「總覽」頁看得到的評論（跟「評論」分頁的不完全一樣，兩邊合併能多拿幾則）與評論常見主題
        seen = set()
        try:
            overview_cards = _grab_cards(page)
            topics = page.evaluate("""() => [...document.querySelectorAll('[role="radio"][aria-label]')]
                .map(e => (e.getAttribute('aria-label') || '').match(/有\\s*([\\d,]+)\\s*則評論提到(.+)/))
                .filter(Boolean).map(m => ({t: m[2].trim(), n: parseInt(m[1].replace(/,/g, ''))})).filter(x => !['但','也','都','很'].includes(x.t))""")
        except Exception:
            overview_cards = []

        # 「評論」分頁（用 innerText 完全等於「評論」，避免點到別的 tab）
        tab = page.locator('button[role="tab"]', has_text=re.compile(r"^\s*評論\s*$"))
        if tab.count():
            tab.first.click()
        page.wait_for_selector('div.jftiEf', timeout=15000)

        # 有登入才能「依最新排序」與載入更多評論
        if logged_in:
            for attempt in range(2):   # 偶爾選單慢出現，重試一次
                try:
                    page.click('button[aria-label="排序評論"], button[aria-label*="排序"]')
                    page.wait_for_selector('[role="menuitemradio"]', timeout=8000)
                    page.locator('[role="menuitemradio"]', has_text="最新").first.click()
                    page.wait_for_timeout(2200)
                    break
                except Exception as e:
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(1500)
                    if attempt:
                        print(f"    ⚠ 「{query}」排序最新失敗：{str(e)[:80]}", flush=True)
                        _debug_dump(page, query)

        # 需要更多才捲動（未登入時 Google 只給約 5 則，捲了也沒用）
        for _ in range(3 if logged_in else 0):
            if len(page.query_selector_all('div.jftiEf')) >= limit:
                break
            try:
                page.eval_on_selector('div.jftiEf', "el => { let p = el.parentElement;"
                                      " while (p && p.scrollHeight <= p.clientHeight) p = p.parentElement;"
                                      " if (p) p.scrollTo(0, p.scrollHeight); }")
            except Exception:
                page.mouse.wheel(0, 4000)
            page.wait_for_timeout(1500)

        for r in overview_cards + _grab_cards(page):
            key = r.get("id") or (r["author"], r["stars"], r["text"][:60])
            if key in seen:
                continue
            seen.add(key)
            reviews.append(r)
            if len(reviews) >= limit + len(overview_cards):
                break
    except Exception as e:
        print(f"  ⚠️ 抓「{query}」失敗：{str(e)[:120]}", flush=True)
    finally:
        page.close()

    reviews.sort(key=lambda r: r["ts"], reverse=True)
    if hist and not total:
        total = sum(hist.values())
    if total == 0 and reviews:
        total = len(reviews)
    return {"rating": rating, "total": total, "reviews": reviews,
            "place_id": place_id or query, "hist": hist, "cid": cid, "topics": topics, "gname": gname,
            "logged_in": bool(_PW.get("logged_in"))}


if __name__ == "__main__":
    import sys
    q = sys.argv[1] if len(sys.argv) > 1 else "UG信義永吉店 台北市信義區"
    r, n, revs, pid = scrape_place(q, limit=10)
    print(f"rating={r} total={n} place_id={pid} 抓到 {len(revs)} 則")
    for x in revs[:5]:
        print(" ", x["stars"], "★", x["author"], "|", x["text"][:40])
