"""
UG 門市 Google 商家評論抓取（Outscraper）
------------------------------------------------
產出 dashboard.json 的 stores / gReviews 兩段，並用「每日快照相減」算出今日★變化。

設計重點：
- 門市用「白名單 place_id」比對，不靠店名（避免誤抓同名或他人商家）。
- 金鑰只從環境變數讀（GitHub Action 的 OUTSCRAPER_API_KEY Secret），不寫進檔案。
- 每天存一份快照到 docs/data/snapshots/<日期>.json，隔天相減得到 dRating / 新增評論數。

整合方式：在你現有的 collect.py 結尾呼叫 collect_google()，把回傳的兩段塞進 dashboard.json。
"""
import os, json, datetime, pathlib, urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[1]
SNAP_DIR = ROOT / "docs" / "data" / "snapshots"
STORES_CFG = ROOT / "config" / "stores.json"
NEG_THRESHOLD = 2  # ★ <= 2 視為負評


def _load_stores():
    """讀白名單門市：[{name, place_id}]"""
    with open(STORES_CFG, encoding="utf-8") as f:
        stores = json.load(f)["stores"]
    today = datetime.date.today().isoformat()
    # 尚未開幕的店（openDate 在未來）先不抓，開幕當天自動加入
    # 已歇業（closed）的店不抓
    return [s for s in stores if not s.get("closed") and (not s.get("openDate") or s["openDate"] <= today)]


def _fetch_outscraper(query, limit):
    """付費路徑：有 OUTSCRAPER_API_KEY 時走 Outscraper（最穩、可抓多則）。"""
    api_key = os.environ["OUTSCRAPER_API_KEY"]
    from outscraper import ApiClient  # pip install outscraper
    client = ApiClient(api_key=api_key)
    res = client.google_maps_reviews([query], reviews_limit=limit, language="zh-TW")
    if not res:
        return None, 0, [], None
    place = res[0]
    reviews = []
    for r in place.get("reviews_data", []) or []:
        reviews.append({
            "stars": int(r.get("review_rating") or 0),
            "text": (r.get("review_text") or "").strip(),
            "author": r.get("author_title") or "匿名",
            "ts": int(r.get("review_timestamp") or 0),
        })
    return place.get("rating"), place.get("reviews"), reviews, place.get("place_id") or query


def _iso_to_ts(s):
    """ISO8601（Places API 的 publishTime，含 Z）→ epoch 秒。抓不到回 0。"""
    if not s:
        return 0
    try:
        return int(datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


def _fetch_places_api(query, limit):
    """
    官方路徑：Google Places API (New) — Text Search 一次拿到
    rating + userRatingCount（正確的總評論數）+ 最多 5 則真實評論。
    金鑰從環境變數 GOOGLE_MAPS_API_KEY 讀（GitHub Secret），用 urllib 不加相依。
    計費落在 Google 每月 $200 抵用額度內（68 店/天約 2000 次/月）。
    """
    import urllib.request
    import urllib.error
    api_key = os.environ["GOOGLE_MAPS_API_KEY"]
    body = json.dumps({
        "textQuery": query,
        "languageCode": "zh-TW",
        "regionCode": "TW",
        "maxResultCount": 1,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://places.googleapis.com/v1/places:searchText",
        data=body, method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            # 只要這些欄位，控制計費 SKU
            "X-Goog-FieldMask": ("places.id,places.displayName,places.rating,"
                                 "places.userRatingCount,places.reviews"),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Places API {e.code}: {e.read().decode('utf-8')[:300]}")

    places = data.get("places") or []
    if not places:
        return None, 0, [], None
    p = places[0]
    reviews = []
    for r in (p.get("reviews") or []):
        txt = (r.get("text") or {}).get("text") or (r.get("originalText") or {}).get("text") or ""
        reviews.append({
            "stars": int(round(r.get("rating") or 0)),
            "text": txt.strip(),
            "author": (r.get("authorAttribution") or {}).get("displayName") or "匿名",
            "ts": _iso_to_ts(r.get("publishTime")),
        })
    return p.get("rating"), p.get("userRatingCount") or 0, reviews, p.get("id")


def fetch_reviews(query, limit=50):
    """
    抓單一商家評論。query 可為 Google place_id、店名或地址。
    回傳 (rating, reviews_count, [reviews], resolved_place_id)。
    來源自動切換（依序）：
      - 有設 GOOGLE_MAPS_API_KEY  → 走官方 Places API（評論數最準，建議）
      - 有設 OUTSCRAPER_API_KEY   → 走 Outscraper（付費、含完整評論內文）
      - 都沒設                    → 走免費無金鑰的 Playwright 爬蟲（gmaps_scraper，較脆弱）
    """
    errors = []
    if os.environ.get("GOOGLE_MAPS_API_KEY") and not _DEAD.get("places"):
        try:
            return _fetch_places_api(query, limit)
        except Exception as e:
            errors.append(e)
            if " 403" in str(e) or " 400" in str(e):  # 金鑰/權限問題 → 本次後續店家都不再試
                _DEAD["places"] = True
                print(f"    ⚠ Places API 無法使用，改用下一個來源：{str(e)[:120]}", flush=True)
    if os.environ.get("OUTSCRAPER_API_KEY") and not _DEAD.get("outscraper"):
        try:
            return _fetch_outscraper(query, limit)
        except Exception as e:
            errors.append(e)
            if " 401" in str(e) or " 402" in str(e) or " 403" in str(e):
                _DEAD["outscraper"] = True
    try:
        from gmaps_scraper import scrape_place        # 以 script 方式跑（collector/ 在 sys.path）
    except ImportError:
        from collector.gmaps_scraper import scrape_place
    return scrape_place(query, limit=min(limit, 20))


_DEAD = {}  # 本次執行中已確認失效的來源


def _today():
    return datetime.date.today().isoformat()


def _read_snapshot(day):
    p = SNAP_DIR / f"{day}.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def _write_snapshot(day, data):
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    (SNAP_DIR / f"{day}.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _rel_date(ts):
    if not ts:
        return ""
    days = (datetime.date.today() - datetime.date.fromtimestamp(ts)).days
    return {0: "今天", 1: "昨天"}.get(days, f"{days} 天前")


def _norm(n):
    return (n or "").replace(" ", "").replace("UG", "").replace("店", "")


RUN_META = {}   # 這次執行的狀態（給儀表板顯示資料新鮮度）


def _scrape_one(query):
    try:
        from gmaps_scraper import scrape_place_full
    except ImportError:
        from collector.gmaps_scraper import scrape_place_full
    try:
        res = scrape_place_full(query, limit=20)
        if os.environ.get("SCRAPE_DEBUG"):
            print("DEBUG", json.dumps({"topics": res.get("topics"), "n": len(res["reviews"]),
                                       "reviews": res["reviews"][:8]}, ensure_ascii=False)[:3500], flush=True)
        return query, res
    except Exception as e:
        return query, RuntimeError(str(e))


def _prefetch_scraper(stores):
    """沒有任何金鑰時（免費爬蟲），用多個行程同時抓，69 店從 ~50 分鐘縮到 ~12 分鐘。"""
    if os.environ.get("GOOGLE_MAPS_API_KEY") or os.environ.get("OUTSCRAPER_API_KEY"):
        return {}
    from concurrent.futures import ProcessPoolExecutor
    queries = [s.get("place_id") or s.get("query") or s["name"] for s in stores]
    workers = int(os.environ.get("SCRAPE_WORKERS", "4"))
    print(f"▶ 免費爬蟲：{len(queries)} 店，{workers} 個同時抓", flush=True)
    out = {}
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for n, (q, res) in enumerate(ex.map(_scrape_one, queries), 1):
            out[q] = res
            if n % 10 == 0:
                print(f"  …已完成 {n}/{len(queries)}", flush=True)
    ok = [r for r in out.values() if isinstance(r, dict)]
    li = sum(1 for r in ok if r.get("logged_in"))
    RUN_META.update(loggedIn=li, source="scraper")
    if os.environ.get("GMAPS_COOKIES"):
        if li:
            print(f"✅ 以爬蟲帳號登入：{li}/{len(ok)} 店為登入狀態（可抓最新評論）", flush=True)
        else:
            print("❌ 有設定 GMAPS_COOKIES 但沒有登入成功（Google 已讓這組 cookies 失效），本次以未登入模式抓取", flush=True)
    return out


def collect_google():
    today = _today()
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    prev = _read_snapshot(yesterday)

    stores_out, reviews_out, snapshot = [], [], {}

    all_stores = _load_stores()
    only = [x.strip() for x in os.environ.get("SCRAPE_ONLY", "").split(",") if x.strip()]
    if only:   # 除錯：只抓指定門市，且不寫回資料
        all_stores = [s for s in all_stores if any(o in s["name"] for o in only)]
    prefetched = _prefetch_scraper(all_stores)
    other_names = {_norm(x["name"]) for x in json.load(open(STORES_CFG, encoding="utf-8"))["stores"]}
    hists = {}
    for i, s in enumerate(all_stores, 1):
        name = s["name"]
        query = s.get("place_id") or s.get("query") or name  # place_id 最精準，其次搜尋詞
        print(f"[{i}/{len(all_stores)}] 抓取 {name} …", flush=True)
        try:
            if query in prefetched:
                res = prefetched[query]
                if isinstance(res, Exception):
                    raise res
                # 防呆：Google 搜尋結果若落到「另一家 UG 門市」，整筆丟掉，避免評論掛錯店
                gname = _norm(res.get("gname"))
                if gname and gname != _norm(name) and gname in other_names:
                    raise RuntimeError(f"搜尋結果是另一家門市「{res.get('gname')}」，略過")
                rating, count, reviews, pid = res["rating"], res["total"], res["reviews"], res["place_id"]
                hists[name] = {"hist": res.get("hist") or {}, "cid": res.get("cid"), "topics": res.get("topics") or []}
            else:
                rating, count, reviews, pid = fetch_reviews(query)
        except Exception as e:
            print(f"    ⚠️ {name} 失敗，跳過：{e}", flush=True)
            continue
        if rating is None:
            print(f"    ⚠️ {name} 查無結果，跳過", flush=True)
            continue
        key = query  # 用穩定字串當快照 key，確保跨天相減一致（爬蟲的 place_id 可能不穩）
        print(f"    ✓ {rating}★ / {count} 則，抓到 {len(reviews)} 則評論", flush=True)

        snapshot[key] = {"rating": rating, "reviews": count}

        # 今日★變化 / 新增評論：與昨日快照相減
        prev_s = prev.get(key, {})
        d_rating = round(rating - prev_s.get("rating", rating), 2)
        # 新增評論需有「有效的昨日基準」才算；昨日缺值或為 0（新店、或前一天抓取失敗）
        # 一律記 0，避免把整個歷史總數誤算成今日暴增。
        prev_reviews = prev_s.get("reviews") or 0
        new_today = max(count - prev_reviews, 0) if prev_reviews else 0
        neg_count = sum(1 for r in reviews if 0 < r["stars"] <= NEG_THRESHOLD)

        h = (hists.get(name) or {}).get("hist") or {}
        stores_out.append({
            "name": name, "rating": rating, "reviews": count,
            "dRating": d_rating, "newToday": new_today, "neg": neg_count,
            "zone": s.get("zone", ""), "type": s.get("type", ""), "supervisor": s.get("supervisor", ""),
            "hist": {str(k): v for k, v in h.items()},   # 各星級累計評論數（輔導分析用）
            "topics": (hists.get(name) or {}).get("topics") or [],   # Google 整理的「評論常提到」主題
        })

        for r in reviews:
            if not r["text"] and not (0 < r["stars"] <= 2):
                continue   # 只評星沒寫字的好評略過；1–2★ 就算沒寫字也要留，才知道誰給了負評
            reviews_out.append({
                "store": name, "stars": r["stars"], "date": _rel_date(r["ts"]),
                "author": r["author"], "text": r["text"] or "（只給星等，未留文字）", "ts": r["ts"],
                "id": r.get("id"),
                # 詳細欄位（爬蟲才有；None 代表這則不是用新版爬蟲抓的，狀態未知）
                "reply": r.get("reply"), "replyDate": r.get("replyDate"),
                "guide": r.get("guide"), "rvCount": r.get("rvCount"),
                "sub": r.get("sub"), "edited": r.get("edited"),
            })

    if not snapshot:
        raise RuntimeError("所有門市都抓取失敗，保留上一次資料不覆寫")
    _write_snapshot(today, snapshot)

    # 評論預設最新在前
    reviews_out.sort(key=lambda r: r.get("ts", 0), reverse=True)
    return {"stores": stores_out, "gReviews": reviews_out, "_hists": hists}


def _collect_reviews():
    """來源優先序：GBP（有 refresh token → 抓每一則、含最新 1 星）> Places/Outscraper/Playwright。"""
    if os.environ.get("GBP_REFRESH_TOKEN"):
        print("▶ 使用 Google Business Profile API（抓完整評論）", flush=True)
        try:
            from gbp_reviews import collect_gbp
        except ImportError:
            from collector.gbp_reviews import collect_gbp
        try:
            return collect_gbp()
        except Exception as e:  # token 過期/被撤銷時不要整個排程掛掉
            print(f"⚠ GBP 失敗，改用備援來源：{e}", flush=True)
    return collect_google()


def _tkey(r):
    return f'{r.get("store")}|{r.get("author")}|{(r.get("text") or "")[:60]}'


def _merge_reviews(old, new, keep_days=90):
    """累積保留評論（去重：Google review id 或 店+作者+內文），並記錄 firstSeen（第一次被抓到的時間）。
    新的 1 星不會因為被後面的評論擠下去就從儀表板消失。"""
    now = int(datetime.datetime.now().timestamp())
    merged, by_id, by_txt = [], {}, {}

    def put(r, first_seen):
        prev = (by_id.get(r.get("id")) if r.get("id") else None) or by_txt.get(_tkey(r))
        if prev is not None:
            r["firstSeen"] = min(prev.get("firstSeen", first_seen), first_seen)
            r["ts"] = r.get("ts") or prev.get("ts")
            r["id"] = r.get("id") or prev.get("id")
            if len(prev.get("text") or "") > len(r.get("text") or "") and not (prev.get("text") or "").startswith("（"):
                r["text"] = prev["text"]   # 這次只抓到截斷版，保留之前較完整的內文
            for k in ("reply", "replyDate", "guide", "rvCount", "sub", "edited"):
                if r.get(k) is None and prev.get(k) is not None:
                    r[k] = prev[k]
            merged[merged.index(prev)] = r
        else:
            r["firstSeen"] = first_seen
            merged.append(r)
        if r.get("id"):
            by_id[r["id"]] = r
        by_txt[_tkey(r)] = r

    for r in old:
        put(r, r.get("firstSeen") or r.get("ts") or now)
    for r in new:
        put(r, now)

    cutoff = now - keep_days * 86400
    out = [r for r in merged if max(r.get("ts") or 0, r["firstSeen"]) >= cutoff]
    for r in out:
        r["date"] = _rel_date(r.get("ts") or r["firstSeen"])
    out.sort(key=lambda r: (r.get("ts") or 0, r["firstSeen"]), reverse=True)
    return out


HIST_STATE = ROOT / "docs" / "data" / "star_hist.json"


def _detect_neg_events(hists, old_events, reviews, keep_days=120):
    """比對各店「各星級評論數」與上一次執行，1–2 星數量增加 → 產生新負評事件。
    Google 未登入看不到最新評論內文，但星級數量看得到，所以這是免費又即時的偵測方式。"""
    now = int(datetime.datetime.now().timestamp())
    prev = json.loads(HIST_STATE.read_text(encoding="utf-8")) if HIST_STATE.exists() else {}
    events = [e for e in old_events if now - e.get("detectedAt", 0) < keep_days * 86400]
    state = dict(prev)
    for store, h in hists.items():
        cur = {str(k): v for k, v in (h.get("hist") or {}).items()}
        if not cur:
            continue  # 這次沒抓到星級分布，保留上一次的基準
        base = (prev.get(store) or {}).get("hist") or {}
        if base:
            for star in ("1", "2"):
                d = cur.get(star, 0) - base.get(star, 0)
                if 0 < d <= 5:  # 單次暴增超過 5 則多半是抓取誤差（例如新開幕門市），忽略
                    # 嘗試配對看得到的評論內文（同店、同星、最近 7 天）
                    match = next((r for r in reviews if r["store"] == store and str(r["stars"]) == star
                                  and now - (r.get("ts") or 0) < 7 * 86400), None)
                    events.append({
                        "store": store, "stars": int(star), "count": d, "detectedAt": now,
                        "url": (f"https://www.google.com/maps?cid={h['cid']}" if h.get("cid") else
                                "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(store)),
                        "text": (match or {}).get("text", ""), "author": (match or {}).get("author", ""),
                        "total": cur.get(star, 0),
                    })
                    print(f"🚨 {store} 新增 {d} 則 {star}★", flush=True)
        state[store] = {"hist": cur, "cid": h.get("cid"), "at": now}
    HIST_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    events.sort(key=lambda e: e["detectedAt"], reverse=True)
    return events


KEEP_KEYS = ("stores", "gReviews", "negEvents", "meta", "today")


def merge_into_dashboard():
    """抓取並更新 docs/data/dashboard.json（只保留 Google 評論相關資料）。"""
    dash_path = ROOT / "docs" / "data" / "dashboard.json"
    dash = json.loads(dash_path.read_text(encoding="utf-8")) if dash_path.exists() else {}
    dash = {k: v for k, v in dash.items() if k in KEEP_KEYS}   # 清掉舊的輿情欄位
    old_reviews = dash.get("gReviews") or []
    expected = [s["name"] for s in _load_stores()]
    dash.update(_collect_reviews())
    dash["gReviews"] = _merge_reviews(old_reviews, dash.get("gReviews") or [])
    hists = dash.pop("_hists", None) or {}
    dash["negEvents"] = _detect_neg_events(hists, dash.get("negEvents") or [], dash["gReviews"])
    active = set(expected)
    dash["gReviews"] = [r for r in dash["gReviews"] if r["store"] in active]
    dash["negEvents"] = [e for e in dash["negEvents"] if e["store"] in active]
    got = {s["name"] for s in dash.get("stores") or []}
    now = datetime.datetime.now()
    dash["meta"] = {
        "updatedAt": int(now.timestamp()),
        "loggedIn": RUN_META.get("loggedIn", 0),
        "storesOk": len(got), "storesTotal": len(expected),
        "failed": [n for n in expected if n not in got],
    }
    dash["today"] = now.strftime("%Y年%m月%d日")
    dash_path.write_text(json.dumps(dash, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已更新 {dash_path}")


if __name__ == "__main__":
    merge_into_dashboard()
