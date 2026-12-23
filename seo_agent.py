import os
import io
import json
import time
import base64
import socket
import textwrap
import requests
import urllib3.util.connection as urllib3_cn
from datetime import datetime, timedelta
from urllib.parse import urlparse, quote
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

urllib3_cn.allowed_gai_family = lambda: socket.AF_INET

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
SITES_CONFIG = json.loads(os.environ["SITES_CONFIG"])
GOOGLE_OAUTH_INFO = json.loads(os.environ["GOOGLE_OAUTH_JSON"])

LOG_DIR = "logs"
HISTORY_FILE = os.path.join(LOG_DIR, "history.json")
INDEXING_FILE = os.path.join(LOG_DIR, "indexing_status.json")
os.makedirs(LOG_DIR, exist_ok=True)

SPAM_TERMS = ["casino", "gambling", "betting", "poker", "slot", "flexepin", "jackpot", "roulette", "pokies", "sportsbook"]
_CACHED_GEMINI_MODELS = None


def is_spam_topic(text, brand_context="", forbidden_str=""):
    t = (text or "").lower()
    b = (brand_context or "").lower()
    extra_forbidden = [w.strip().lower() for w in (forbidden_str or "").split(",") if len(w.strip()) > 2]
    for term in SPAM_TERMS + extra_forbidden:
        if term in t and term not in b:
            return True
    return False


def clean_err(err):
    return str(err).replace(GEMINI_API_KEY, "***")


def get_google_creds():
    return Credentials(
        token=None,
        refresh_token=GOOGLE_OAUTH_INFO["refresh_token"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=GOOGLE_OAUTH_INFO["client_id"],
        client_secret=GOOGLE_OAUTH_INFO["client_secret"],
    )


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def wp_headers(site):
    token = base64.b64encode(f"{site['wp_user']}:{site['wp_app_pass']}".encode()).decode()
    return {
        "Authorization": f"Basic {token}",
        "X-WP-Auth": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }


def get_available_gemini_models():
    global _CACHED_GEMINI_MODELS
    if _CACHED_GEMINI_MODELS is not None:
        return _CACHED_GEMINI_MODELS
    found = []
    try:
        r = requests.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": GEMINI_API_KEY},
            timeout=15,
        )
        if r.ok:
            for m in r.json().get("models", []):
                name = m.get("name", "").replace("models/", "")
                methods = m.get("supportedGenerationMethods", [])
                low = name.lower()
                if "generateContent" in methods and ("flash" in low or "gemma" in low) and not any(
                    bad in low for bad in ("image", "tts", "audio", "embedding", "robotics")
                ):
                    found.append(name)
    except Exception:
        pass
    ordered = []
    for m in [GEMINI_MODEL, "gemini-3.5-flash-lite"] + found:
        if m and m not in ordered:
            ordered.append(m)
    _CACHED_GEMINI_MODELS = ordered[:5]
    return _CACHED_GEMINI_MODELS


def call_gemini(prompt):
    models_to_try = get_available_gemini_models()
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY
    }
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"}
    }
    last_err = None
    for model in models_to_try:
        for wait_sec in (3, 6, 10):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            resp = requests.post(url, headers=headers, json=payload, timeout=60)
            if resp.ok:
                text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(text)
                if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                    parsed = parsed[0]
                return parsed
            last_err = f"Gemini HTTP {resp.status_code} ({model}): {resp.text[:250]}"
            if resp.status_code in (429, 500, 503):
                time.sleep(wait_sec)
                continue
            break
    raise RuntimeError(last_err)


def get_site_brand_context(site):
    parts = [f"Website Name: {site['name']}", f"URL: {site['wp_url']}"]

    bp = site.get("brand_profile")
    if isinstance(bp, dict) and bp.get("what_we_do"):
        country = bp.get("location_country", "")
        address = bp.get("business_address", "")
        parts.append(
            "SAVED BRAND MEMORY (Primary Source of Truth):\n"
            f"- Business Description: {bp.get('what_we_do', '')}\n"
            f"- Business Address: {address}\n"
            f"- Target Country / Geo-SEO Market: {country}\n"
            f"- Target Audience: {bp.get('target_audience', '')}\n"
            f"- Core Services / Products: {bp.get('core_services', '')}\n"
            f"- Allowed Blog Topics: {bp.get('allowed_topics', '')}\n"
            f"- Forbidden / Off-Topic Niches: {bp.get('forbidden_topics', '')}"
        )
        return "\n".join(parts), bp.get("forbidden_topics", ""), country

    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    try:
        info = requests.get(f"{base}/wp-json", headers=headers, timeout=15)
        if info.ok:
            j = info.json()
            if j.get("name"):
                parts.append(f"Site Title: {j['name']}")
            if j.get("description"):
                parts.append(f"Tagline: {j['description']}")
    except Exception:
        pass

    try:
        home = requests.get(base, headers={"User-Agent": headers["User-Agent"]}, timeout=20)
        if home.ok:
            soup = BeautifulSoup(home.text, "html.parser")
            footer = soup.find("footer")
            footer_txt = " ".join(footer.get_text(" ", strip=True).split())[:600] if footer else ""
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            if soup.title:
                parts.append(f"Homepage Title: {soup.title.get_text(strip=True)}")
            meta_desc = soup.find("meta", attrs={"name": "description"})
            if meta_desc and meta_desc.get("content"):
                parts.append(f"Homepage Meta: {meta_desc['content']}")
            home_text = " ".join(soup.get_text(" ", strip=True).split())[:1200]
            if home_text:
                parts.append(f"Homepage Content: {home_text}")
            if footer_txt:
                parts.append(f"Footer & Address Info: {footer_txt}")
    except Exception:
        pass

    try:
        pr = requests.get(f"{base}/wp-json/wp/v2/pages?per_page=15&status=publish", headers=headers, timeout=20)
        if pr.ok:
            priority_keys = ("contact", "about", "home", "service", "location")
            pages = sorted(
                pr.json(),
                key=lambda p: 0 if any(k in p.get("slug", "").lower() for k in priority_keys) else 1
            )
            for pg in pages[:5]:
                ptitle = BeautifulSoup(pg["title"]["rendered"], "html.parser").get_text(strip=True)
                ptext = " ".join(BeautifulSoup(pg["content"]["rendered"], "html.parser").get_text(" ", strip=True).split())[:700]
                if ptext:
                    parts.append(f"Page ({ptitle}): {ptext}")
    except Exception:
        pass

    return "\n".join(parts), "", ""


def create_fallback_banner(title, site_name, focus_keyword):
    w, h = 1200, 630
    img = Image.new("RGB", (w, h), "#0f172a")
    draw = ImageDraw.Draw(img)

    for y in range(h):
        r = int(15 + (y / h) * 15)
        g = int(23 + (y / h) * 35)
        b = int(42 + (y / h) * 85)
        draw.line([(0, y), (w, y)], fill=(r, g, b))

    draw.ellipse([900, -120, 1340, 320], fill="#1d4ed8")
    draw.ellipse([-140, 420, 260, 820], fill="#0369a1")

    font_bold_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    font_reg_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    if os.path.exists(font_bold_path):
        f_title = ImageFont.truetype(font_bold_path, 48)
        f_badge = ImageFont.truetype(font_bold_path, 24)
        f_sub = ImageFont.truetype(font_reg_path, 26)
    else:
        f_title = ImageFont.load_default()
        f_badge = ImageFont.load_default()
        f_sub = ImageFont.load_default()

    draw.rounded_rectangle([70, 65, 420, 115], radius=24, fill="#2563eb")
    draw.text((95, 76), site_name.upper()[:22], fill="#ffffff", font=f_badge)

    wrapped = textwrap.wrap(title, width=30)[:4]
    y_pos = 165
    for line in wrapped:
        draw.text((70, y_pos), line, fill="#f8fafc", font=f_title)
        y_pos += 68

    kw_text = f"Topic: {focus_keyword[:38]}"
    draw.rounded_rectangle([70, 510, 680, 562], radius=12, fill="#1e293b", outline="#38bdf8", width=2)
    draw.text((92, 521), kw_text, fill="#38bdf8", font=f_sub)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "image/png", "png"


def fetch_openverse_photo(search_query):
    try:
        headers = {"User-Agent": "RankPulseSEOAgent/1.0"}
        url = f"https://api.openverse.org/v1/images/?q={quote(search_query)}&page_size=6"
        r = requests.get(url, headers=headers, timeout=20)
        if not r.ok:
            return None, None, None
        for item in r.json().get("results", []):
            img_url = item.get("url")
            if not img_url:
                continue
            try:
                ir = requests.get(img_url, headers=headers, timeout=20)
                ctype = ir.headers.get("content-type", "").lower()
                if ir.ok and ctype.startswith("image/") and "svg" not in ctype and len(ir.content) > 15000:
                    mime = ctype.split(";")[0]
                    ext = "png" if "png" in mime else "jpg"
                    return ir.content, mime, ext
            except Exception:
                continue
    except Exception:
        pass
    return None, None, None


def generate_and_upload_image(site, title, slug, focus_keyword, photo_search_query, image_prompt):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    img_bytes, mime_type, ext = fetch_openverse_photo(photo_search_query)

    if not img_bytes:
        for img_model in ["gemini-2.5-flash-image", "gemini-2.0-flash-preview-image-generation"]:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{img_model}:generateContent"
                r = requests.post(
                    url,
                    headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
                    json={
                        "contents": [{"parts": [{"text": f"Create a clean, modern, text-free editorial blog featured illustration for: {image_prompt}"}]}],
                        "generationConfig": {"responseModalities": ["IMAGE"]}
                    },
                    timeout=45,
                )
                if r.ok:
                    parts = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
                    for p in parts:
                        if "inlineData" in p:
                            img_bytes = base64.b64decode(p["inlineData"]["data"])
                            mime_type = p["inlineData"].get("mimeType", "image/png")
                            ext = "jpg" if "jpeg" in mime_type else "png"
                            break
                if img_bytes:
                    break
            except Exception:
                pass

    if not img_bytes:
        img_bytes, mime_type, ext = create_fallback_banner(title, site["name"], focus_keyword)

    media_headers = {
        "Authorization": headers["Authorization"],
        "X-WP-Auth": headers["X-WP-Auth"],
        "User-Agent": headers["User-Agent"],
        "Content-Disposition": f'attachment; filename="{slug[:45]}.{ext}"',
        "Content-Type": mime_type,
    }
    up = requests.post(f"{base}/wp-json/wp/v2/media", headers=media_headers, data=img_bytes, timeout=35)
    if up.status_code not in (200, 201):
        return None, None

    media_obj = up.json()
    media_id = media_obj.get("id")
    media_url = media_obj.get("source_url")

    alt_text = f"{focus_keyword} - {title}"[:115]
    requests.post(
        f"{base}/wp-json/wp/v2/media/{media_id}",
        headers=headers,
        json={"alt_text": alt_text, "title": title},
        timeout=20,
    )
    return media_id, media_url


def get_or_create_tags(site, tag_names):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    tag_ids = []
    for name in tag_names[:4]:
        name = str(name).strip()
        if not name:
            continue
        try:
            sr = requests.get(f"{base}/wp-json/wp/v2/tags?search={quote(name)}", headers=headers, timeout=15)
            if sr.status_code == 200:
                exact = [t["id"] for t in sr.json() if t["name"].lower() == name.lower()]
                if exact:
                    tag_ids.append(exact[0])
                    continue
            cr = requests.post(f"{base}/wp-json/wp/v2/tags", headers=headers, json={"name": name}, timeout=15)
            if cr.status_code in (200, 201):
                tag_ids.append(cr.json()["id"])
            elif cr.status_code == 400 and "term_exists" in cr.text:
                tid = cr.json().get("data", {}).get("term_id")
                if tid:
                    tag_ids.append(tid)
        except Exception:
            pass
    return tag_ids


def get_gsc_queries(site, limit=30):
    service = build("searchconsole", "v1", credentials=get_google_creds())
    end_date = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    start_date = (datetime.utcnow() - timedelta(days=31)).strftime("%Y-%m-%d")
    res = service.searchanalytics().query(
        siteUrl=site["gsc_url"],
        body={"startDate": start_date, "endDate": end_date, "dimensions": ["query"], "rowLimit": limit}
    ).execute()
    return [
        {
            "query": r["keys"][0],
            "clicks": int(r.get("clicks", 0)),
            "impressions": int(r.get("impressions", 0)),
            "position": round(r.get("position", 0), 1),
        }
        for r in res.get("rows", [])
    ]


def refresh_keyword_strategy_15d(site, posts, brand_context, forbidden_str, country, history, actions):
    site_key = site["name"]
    site_hist = history.setdefault(site_key, {})
    now = datetime.utcnow()

    last_refresh = site_hist.get("last_kw_refresh_at")
    queue = site_hist.get("target_keyword_queue", [])
    if last_refresh and (now - datetime.fromisoformat(last_refresh)).days < 15 and len(queue) >= 3:
        return

    try:
        gsc_q = [q for q in get_gsc_queries(site, limit=50) if not is_spam_topic(q["query"], brand_context, forbidden_str)]
    except Exception:
        gsc_q = []

    ranking_winners = [q["query"] for q in gsc_q if q["clicks"] > 0 or q["position"] <= 20][:15]
    site_hist["winning_keywords"] = ranking_winners

    existing_titles = [BeautifulSoup(p["title"]["rendered"], "html.parser").get_text() for p in posts[:30]]
    used_kws = site_hist.get("used_blog_keywords", [])

    prompt = f"""
You are a Geo-Targeted SEO Keyword Strategist for '{site["name"]}' ({site["wp_url"]}).
Brand Identity & Address:
{brand_context[:1800]}

Target Country: {country or 'Infer from website address'}
Keywords Already Ranking (KEEP & BUILD ON THESE): {json.dumps(ranking_winners)}
Already Used Keywords (DO NOT repeat): {json.dumps(used_kws[-30:])}
Existing Blog Titles (DO NOT duplicate): {json.dumps(existing_titles)}

Task: Generate 30 fresh, high-intent, low-competition long-tail SEO keywords specifically searched by people in {country or 'the website local market'} that match this business's core services.
Return STRICT JSON: {{"keywords": ["keyword 1", "keyword 2", ...]}}
"""
    try:
        res = call_gemini(prompt)
        new_kws = [
            k.strip() for k in res.get("keywords", [])
            if isinstance(k, str) and len(k.strip()) > 4 and not is_spam_topic(k, brand_context, forbidden_str)
            and k.strip().lower() not in [u.lower() for u in used_kws]
        ]
        if new_kws:
            site_hist["target_keyword_queue"] = new_kws[:30]
            site_hist["last_kw_refresh_at"] = now.isoformat()
            actions.append({
                "type": "keyword_strategy_refreshed",
                "detail": f"Kept {len(ranking_winners)} ranking keywords & queued {len(new_kws[:30])} new {country or 'local'} keywords"
            })
    except Exception as e:
        actions.append({"type": "warning", "detail": f"Keyword strategy refresh skipped: {clean_err(e)}"})


def get_gsc_page_metrics_map(site):
    service = build("searchconsole", "v1", credentials=get_google_creds())
    end_date = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    start_date = (datetime.utcnow() - timedelta(days=17)).strftime("%Y-%m-%d")
    res = service.searchanalytics().query(
        siteUrl=site["gsc_url"],
        body={"startDate": start_date, "endDate": end_date, "dimensions": ["page"], "rowLimit": 60}
    ).execute()
    out = {}
    for row in res.get("rows", []):
        out[row["keys"][0]] = {
            "impressions": row.get("impressions", 0),
            "clicks": row.get("clicks", 0),
            "ctr": round(row.get("ctr", 0) * 100, 2),
            "position": round(row.get("position", 0), 1),
        }
    return out


def get_gsc_opportunity_pages(site):
    service = build("searchconsole", "v1", credentials=get_google_creds())
    end_date = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    start_date = (datetime.utcnow() - timedelta(days=31)).strftime("%Y-%m-%d")
    res = service.searchanalytics().query(
        siteUrl=site["gsc_url"],
        body={"startDate": start_date, "endDate": end_date, "dimensions": ["page"], "rowLimit": 50}
    ).execute()
    opps = []
    for row in res.get("rows", []):
        impressions = row.get("impressions", 0)
        ctr = row.get("ctr", 0)
        pos = row.get("position", 0)
        if impressions >= 25 and (ctr < 0.035 or (8 <= pos <= 25)):
            opps.append({
                "url": row["keys"][0],
                "impressions": impressions,
                "clicks": row.get("clicks", 0),
                "ctr": round(ctr * 100, 2),
                "position": round(pos, 1)
            })
    return sorted(opps, key=lambda x: x["impressions"], reverse=True)


def get_gsc_top_query_for_page(site, page_url):
    service = build("searchconsole", "v1", credentials=get_google_creds())
    end_date = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    start_date = (datetime.utcnow() - timedelta(days=31)).strftime("%Y-%m-%d")
    body = {
        "startDate": start_date,
        "endDate": end_date,
        "dimensions": ["query"],
        "dimensionFilterGroups": [{
            "filters": [{"dimension": "page", "operator": "equals", "expression": page_url}]
        }],
        "rowLimit": 5
    }
    res = service.searchanalytics().query(siteUrl=site["gsc_url"], body=body).execute()
    return [r["keys"][0] for r in res.get("rows", [])]


def self_audit_and_heal(site, posts, brand_context, forbidden_str, actions):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    healed_count = 0

    for p in posts[:8]:
        if healed_count >= 2:
            break
        title_text = BeautifulSoup(p["title"]["rendered"], "html.parser").get_text()
        if is_spam_topic(title_text + " " + p["link"], brand_context, forbidden_str):
            continue

        raw_html = p["content"]["rendered"]
        meta = p.get("meta", {})
        updates = {}
        fixes_done = []

        if not p.get("featured_media"):
            kw = meta.get("rank_math_focus_keyword") or title_text[:40]
            mid, _ = generate_and_upload_image(site, title_text, p["slug"], kw, kw, title_text)
            if mid:
                updates["featured_media"] = mid
                fixes_done.append("Added missing featured image")

        if base not in raw_html:
            updates["content"] = raw_html + f'\n<p>Explore more or book with <a href="{base}/">{site["name"]}</a> (<a href="{base}/contact/">Contact Us</a>).</p>'
            fixes_done.append("Added missing website CTA link")

        if updates:
            r = requests.post(f"{base}/wp-json/wp/v2/posts/{p['id']}", headers=headers, json=updates, timeout=30)
            if r.status_code == 200:
                healed_count += 1
                actions.append({
                    "type": "self_healed",
                    "post_title": title_text,
                    "url": p["link"],
                    "detail": ", ".join(fixes_done)
                })


def inspect_gsc_sitemaps_and_indexing(site, posts, brand_context, forbidden_str, indexing_store, actions):
    base = site["wp_url"].rstrip("/")
    site_key = site["name"]
    service = build("searchconsole", "v1", credentials=get_google_creds())

    sitemaps_list = []
    try:
        sm_res = service.sitemaps().list(siteUrl=site["gsc_url"]).execute()
        for sm in sm_res.get("sitemap", []):
            sitemaps_list.append({
                "path": sm.get("path", ""),
                "last_submitted": (sm.get("lastSubmitted") or "")[:10],
                "errors": int(sm.get("errors", 0)),
                "warnings": int(sm.get("warnings", 0)),
            })
    except Exception as e:
        actions.append({"type": "warning", "detail": f"Sitemap check skipped: {clean_err(e)}"})

    urls_to_check = [f"{base}/", f"{base}/blog/", f"{base}/about/", f"{base}/contact/"]
    for p in posts[:12]:
        title_text = BeautifulSoup(p["title"]["rendered"], "html.parser").get_text()
        if not is_spam_topic(title_text + " " + p["link"], brand_context, forbidden_str):
            if p["link"] not in urls_to_check:
                urls_to_check.append(p["link"])

    try:
        pr = requests.get(f"{base}/wp-json/wp/v2/pages?per_page=10&status=publish", headers=wp_headers(site), timeout=15)
        if pr.ok:
            for pg in pr.json():
                if pg.get("link") and pg["link"] not in urls_to_check:
                    urls_to_check.append(pg["link"])
    except Exception:
        pass

    prev_site = indexing_store.get(site_key, {})
    prev_map = {u["url"]: u for u in prev_site.get("urls", []) if isinstance(u, dict) and "url" in u}
    urls_sorted = sorted(urls_to_check, key=lambda u: prev_map.get(u, {}).get("checked_at", ""))
    now_iso = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")

    for u in urls_sorted[:8]:
        try:
            res = service.urlInspection().index().inspect(
                body={"inspectionUrl": u, "siteUrl": site["gsc_url"]}
            ).execute()
            idx_res = res.get("inspectionResult", {}).get("indexStatusResult", {})
            verdict = idx_res.get("verdict", "UNKNOWN")
            state = idx_res.get("coverageState", verdict)
            last_crawl = (idx_res.get("lastCrawlTime") or "")[:10]
            prev_map[u] = {
                "url": u,
                "indexed": verdict == "PASS",
                "verdict": verdict,
                "state": state,
                "last_crawl": last_crawl,
                "checked_at": now_iso,
            }
            time.sleep(0.3)
        except Exception as e:
            actions.append({"type": "warning", "detail": f"URL inspect error ({u}): {clean_err(e)}"})

    all_records = list(prev_map.values())
    failed_urls = [r for r in all_records if not r.get("indexed")]

    indexing_store[site_key] = {
        "gsc_url": site["gsc_url"],
        "updated_at": now_iso,
        "sitemaps": sitemaps_list,
        "urls": all_records,
    }

    if failed_urls:
        actions.append({
            "type": "gsc_unindexed_detected",
            "count": len(failed_urls),
            "detail": f"{len(failed_urls)} URL(s) need manual Request Indexing in GSC (see Indexing & Sitemaps tab)"
        })


def evaluate_past_optimizations(site, history, actions):
    site_key = site["name"]
    site_hist = history.get(site_key, {})
    now = datetime.utcnow()
    try:
        metrics_map = get_gsc_page_metrics_map(site)
    except Exception:
        return

    winning = site_hist.setdefault("winning_examples", [])
    for pid, rec in list(site_hist.items()):
        if not pid.isdigit() or not isinstance(rec, dict):
            continue
        if rec.get("outcome") != "pending":
            continue
        upd_at = rec.get("updated_at")
        page_url = rec.get("url")
        if not upd_at or not page_url:
            continue
        if (now - datetime.fromisoformat(upd_at)).days < 15:
            continue
        curr = metrics_map.get(page_url)
        if not curr:
            continue
        base_ctr = rec.get("baseline_ctr", 0)
        base_pos = rec.get("baseline_pos", 99)
        if curr["ctr"] > base_ctr or curr["position"] < base_pos:
            rec["outcome"] = "improved"
            if rec.get("seo_title") and rec["seo_title"] not in winning:
                winning.append(rec["seo_title"])
                site_hist["winning_examples"] = winning[-5:]
            actions.append({
                "type": "seo_learned_win",
                "post_title": rec.get("seo_title", ""),
                "detail": f"Kept winner (CTR {base_ctr}% -> {curr['ctr']}%, Pos {base_pos} -> {curr['position']})"
            })
        else:
            rec["outcome"] = "needs_retry"


def optimize_posts(site, brand_context, forbidden_str, country, history, actions):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    site_key = site["name"]
    history.setdefault(site_key, {})

    r = requests.get(f"{base}/wp-json/wp/v2/posts?per_page=25&status=publish", headers=headers, timeout=25)
    if r.status_code != 200:
        actions.append({"type": "error", "detail": f"Failed fetching posts: HTTP {r.status_code}"})
        return None
    posts = r.json()

    evaluate_past_optimizations(site, history, actions)

    slug_map = {p["slug"]: p for p in posts}
    updated_count = 0
    attempts = 0
    now = datetime.utcnow()
    winning_examples = history[site_key].get("winning_examples", [])

    try:
        opp_pages = get_gsc_opportunity_pages(site)
    except Exception as e:
        opp_pages = []
        actions.append({"type": "warning", "detail": f"GSC query skipped: {clean_err(e)}"})

    candidates = []
    for item in opp_pages:
        slug = urlparse(item["url"]).path.strip("/").split("/")[-1]
        if slug in slug_map:
            reason = f"Page-2 Boost (Pos {item['position']})" if item["position"] >= 8 else f"Low CTR ({item['ctr']}%)"
            candidates.append((slug_map[slug], reason, item["url"], item["ctr"], item["position"]))

    for p in posts:
        meta = p.get("meta", {})
        if not meta.get("rank_math_title") or not meta.get("rank_math_description"):
            if all(c[0]["id"] != p["id"] for c in candidates):
                candidates.append((p, "Missing SEO Title/Description", p["link"], 0.0, 99.0))

    for post, reason, page_url, base_ctr, base_pos in candidates:
        if updated_count >= 2 or attempts >= 3:
            break

        title_text = BeautifulSoup(post["title"]["rendered"], "html.parser").get_text()
        if is_spam_topic(title_text + " " + post["link"], brand_context, forbidden_str):
            continue

        post_id_str = str(post["id"])
        last_rec = history[site_key].get(post_id_str)
        if isinstance(last_rec, str):
            last_dt = datetime.fromisoformat(last_rec)
            if (now - last_dt).days < 15:
                continue
        elif isinstance(last_rec, dict):
            if last_rec.get("outcome") != "needs_retry" and last_rec.get("updated_at"):
                last_dt = datetime.fromisoformat(last_rec["updated_at"])
                if (now - last_dt).days < 15:
                    continue
            if last_rec.get("outcome") == "needs_retry":
                reason = "15-Day Keyword Refresh (Replacing non-ranking title/keyword)"

        attempts += 1
        queries = []
        try:
            queries = [q for q in get_gsc_top_query_for_page(site, page_url) if not is_spam_topic(q, brand_context, forbidden_str)]
        except Exception:
            pass

        content_text = BeautifulSoup(post["content"]["rendered"], "html.parser").get_text()[:1800]

        prompt = f"""
You are an expert Geo-Targeted SEO specialist for this website:
{brand_context[:1600]}

Target Country Market: {country or 'Infer from website address/domain'}
Optimize the SEO metadata for this WordPress post to rank higher and attract organic traffic specifically from {country or 'the website local market'}.
Post Title: {title_text}
Target Search Queries from Google Search Console: {queries}
Reason: {reason}
Winning Title Styles That Previously Worked On This Site: {winning_examples}
Content Excerpt: {content_text}

Return STRICT JSON with keys:
- "seo_title": compelling SEO title localized for target country (max 58 characters, primary keyword first)
- "seo_description": persuasive meta description with CTA (135-155 characters)
- "focus_keyword": primary 2-4 word keyword
"""
        try:
            ai_res = call_gemini(prompt)
            seo_title = ai_res["seo_title"][:60]
            seo_desc = ai_res["seo_description"][:160]
            focus_kw = ai_res["focus_keyword"][:60]

            upd = requests.post(
                f"{base}/wp-json/wp/v2/posts/{post['id']}",
                headers=headers,
                json={
                    "excerpt": seo_desc,
                    "meta": {
                        "rank_math_title": seo_title,
                        "rank_math_description": seo_desc,
                        "rank_math_focus_keyword": focus_kw
                    }
                },
                timeout=25
            )
            if upd.status_code == 200:
                history[site_key][post_id_str] = {
                    "updated_at": now.isoformat(),
                    "url": post["link"],
                    "seo_title": seo_title,
                    "baseline_ctr": base_ctr,
                    "baseline_pos": base_pos,
                    "outcome": "pending",
                }
                updated_count += 1
                actions.append({
                    "type": "seo_meta_updated",
                    "post_title": title_text,
                    "url": post["link"],
                    "reason": reason,
                    "new_seo_title": seo_title,
                    "new_meta_description": seo_desc
                })
            else:
                actions.append({"type": "warning", "detail": f"Post {post['id']} update HTTP {upd.status_code}: {upd.text[:150]}"})
            time.sleep(2)
        except Exception as e:
            actions.append({"type": "warning", "detail": f"Gemini/Update failed for post {post['id']}: {clean_err(e)}"})

    return posts


def add_internal_links(site, posts, brand_context, forbidden_str, history, actions):
    if not posts or len(posts) < 3:
        return
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    site_key = site["name"]
    linked_list = history[site_key].setdefault("internal_linked_posts", [])
    domain = urlparse(site["wp_url"]).netloc.replace("www.", "")

    clean_posts = [
        p for p in posts
        if not is_spam_topic(BeautifulSoup(p["title"]["rendered"], "html.parser").get_text() + " " + p["link"], brand_context, forbidden_str)
    ]

    other_posts_info = [
        {"title": BeautifulSoup(p["title"]["rendered"], "html.parser").get_text(), "url": p["link"]}
        for p in clean_posts[:15]
    ]

    for post in clean_posts:
        pid = str(post["id"])
        if pid in linked_list:
            continue
        raw_html = post["content"]["rendered"]
        soup = BeautifulSoup(raw_html, "html.parser")
        existing_internal = [a for a in soup.find_all("a", href=True) if domain in a["href"]]
        if len(existing_internal) >= 2:
            linked_list.append(pid)
            continue

        title_text = BeautifulSoup(post["title"]["rendered"], "html.parser").get_text()
        choices = [op for op in other_posts_info if op["url"] != post["link"]][:8]
        if not choices:
            break
        prompt = f"""
You are an SEO internal linking expert.
Current Post Title: {title_text}
Current Post Excerpt: {soup.get_text()[:900]}
Available Related Posts on the same website: {json.dumps(choices)}

Pick the 2 most relevant related posts and write ONE short, natural HTML paragraph (<p>...</p>) recommending them as helpful further reading with natural anchor text.
Return STRICT JSON: {{"should_add": true, "html_paragraph": "<p>...</p>"}} (set should_add false if none are relevant).
"""
        try:
            res = call_gemini(prompt)
            if res.get("should_add") and res.get("html_paragraph"):
                updated_html = raw_html + "\n" + res["html_paragraph"]
                upd = requests.post(
                    f"{base}/wp-json/wp/v2/posts/{post['id']}",
                    headers=headers,
                    json={"content": updated_html},
                    timeout=25
                )
                if upd.status_code == 200:
                    linked_list.append(pid)
                    actions.append({
                        "type": "internal_links_added",
                        "post_title": title_text,
                        "url": post["link"]
                    })
                else:
                    actions.append({"type": "warning", "detail": f"Internal link HTTP {upd.status_code} for post {post['id']}"})
            break
        except Exception as e:
            actions.append({"type": "warning", "detail": f"Internal link failed for post {post['id']}: {clean_err(e)}"})
            break


def validate_blog_quality(blog, brand_context, forbidden_str):
    issues = []
    kw = blog.get("focus_keyword", "").lower().strip()
    html = blog.get("html_content", "")
    text_only = BeautifulSoup(html, "html.parser").get_text()
    if is_spam_topic(blog.get("title", "") + " " + kw + " " + blog.get("slug", ""), brand_context, forbidden_str):
        issues.append("CRITICAL: Topic is off-topic/forbidden. Replace with a topic strictly matching the Saved Brand Memory!")
    if kw and kw not in blog.get("title", "").lower():
        issues.append("Focus keyword missing from title")
    if kw and kw not in text_only.lower():
        issues.append("Focus keyword missing from article body")
    if "<h2" not in html.lower():
        issues.append("Missing <h2> subheadings")
    if "<h1" in html.lower():
        issues.append("Remove <h1> from body content (WordPress Title is already the H1; use <h2> and <h3>)")
    if len(text_only.split()) < 550:
        issues.append("Article is shorter than 550 words")
    return issues


def publish_daily_blog_post(site, posts, brand_context, forbidden_str, country, history, actions):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    site_key = site["name"]
    now = datetime.utcnow()
    today_str = now.strftime("%Y-%m-%d")

    last_blog = history[site_key].get("last_blog_post_at", "")
    if last_blog[:10] == today_str:
        return

    clean_posts = [
        p for p in posts
        if not is_spam_topic(BeautifulSoup(p["title"]["rendered"], "html.parser").get_text() + " " + p["link"], brand_context, forbidden_str)
    ]

    existing_template = ""
    for cp in clean_posts:
        if cp.get("template"):
            existing_template = cp["template"]
            break

    existing_titles = [BeautifulSoup(p["title"]["rendered"], "html.parser").get_text() for p in clean_posts[:25]]
    existing_links = [
        {"title": BeautifulSoup(p["title"]["rendered"], "html.parser").get_text(), "url": p["link"]}
        for p in clean_posts[:10]
    ]

    cat_r = requests.get(f"{base}/wp-json/wp/v2/categories?per_page=20", headers=headers, timeout=20)
    categories = [
        {"id": c["id"], "name": c["name"]}
        for c in (cat_r.json() if cat_r.status_code == 200 else [])
        if not is_spam_topic(c["name"], brand_context, forbidden_str)
    ]

    kw_queue = history[site_key].get("target_keyword_queue", [])
    queued_kw = kw_queue.pop(0) if kw_queue else ""

    gsc_queries = []
    try:
        gsc_queries = [q for q in get_gsc_queries(site, limit=25) if not is_spam_topic(q["query"], brand_context, forbidden_str)]
    except Exception:
        pass

    winning_examples = history[site_key].get("winning_examples", [])

    prompt = f"""
You are an expert Geo-Targeted SEO strategist & content writer for '{site["name"]}' ({base}).

PRIMARY BRAND IDENTITY & ADDRESS (Read carefully — ALL SEO & content MUST target this exact business & country):
{brand_context}

Target Country / Market: {country or 'Infer from the website address and domain'}
Priority Target Keyword For Today's Blog (use this if provided): "{queued_kw}"
Existing Clean Categories: {json.dumps(categories)}
Existing Clean Post Titles (DO NOT duplicate): {json.dumps(existing_titles)}
Top Clean Google Search Console Queries: {json.dumps(gsc_queries)}
Existing Posts for Internal Linking: {json.dumps(existing_links)}
Winning Title Styles on This Site: {json.dumps(winning_examples)}

Strict Country-Focused & On-Page SEO Rules:
1. Write today's blog strictly aligned with the Brand Identity and targeting Google searchers in {country or 'the website address country'}.
2. Use local spelling, local currency, local examples, and country-specific terminology (e.g., if Australia, use Australian English, AUD, Australian context).
3. NEVER write about forbidden or unrelated topics (like casino, gambling, betting, slots, crypto scams).
4. Include the exact Focus Keyword in: the Blog Title, the URL Slug, the SEO Title, the Meta Description, the very first <p> paragraph, and at least one <h2> subheading.
5. Do NOT use <h1> inside html_content (WordPress renders Title as H1). Use clean <h2>, <h3>, <p>, <ul><li>, and a helpful FAQ section at the bottom. Write 900-1200 words.
6. MUST include a natural link to the main website ({base}/) and its Contact/Booking page ({base}/contact/), PLUS up to 2 internal <a href="..."> links to existing clean posts listed above.
7. Do NOT invent fake statistics or guarantees.

Return STRICT JSON with keys:
- "title": engaging SEO blog title containing the focus keyword (50-65 chars)
- "slug": url-friendly-slug-containing-focus-keyword
- "category_id": best matching integer category id from Existing Clean Categories (or null)
- "tags": array of 3 relevant SEO tag strings (first tag = focus_keyword)
- "seo_title": Rank Math SEO title starting with focus keyword (max 58 chars)
- "seo_description": persuasive meta description with focus keyword & CTA (135-155 chars)
- "focus_keyword": primary 2-5 word keyword
- "photo_search_query": 2-4 simple English words for searching a real stock photograph matching this post
- "image_prompt": short English visual description for editorial illustration fallback (no text)
- "html_content": full HTML article body
"""
    try:
        blog = call_gemini(prompt)
        issues = validate_blog_quality(blog, brand_context, forbidden_str)
        if issues:
            fix_prompt = f"""
Fix the following issues in this JSON blog article strictly following the Brand Identity & Target Country ({country}):
Brand Identity: {brand_context[:1500]}
Issues: {issues}
Original JSON: {json.dumps(blog)}
Return complete corrected JSON with the exact same keys.
"""
            blog = call_gemini(fix_prompt)

        focus_kw = blog["focus_keyword"][:60]
        if is_spam_topic(blog["title"] + " " + focus_kw + " " + blog["slug"], brand_context, forbidden_str):
            actions.append({"type": "warning", "detail": f"Blocked off-topic blog draft: {blog['title']}"})
            return

        media_id, media_url = generate_and_upload_image(
            site,
            blog["title"],
            blog["slug"],
            focus_kw,
            blog.get("photo_search_query", focus_kw),
            blog.get("image_prompt", blog["title"])
        )

        html_body = blog["html_content"]
        if media_url:
            alt_safe = f"{focus_kw} - {blog['title']}".replace('"', '')[:115]
            img_block = f'<figure class="wp-block-image"><img src="{media_url}" alt="{alt_safe}" /></figure>\n'
            first_p_end = html_body.find("</p>")
            if first_p_end != -1:
                html_body = html_body[:first_p_end + 4] + "\n" + img_block + html_body[first_p_end + 4:]
            else:
                html_body = img_block + html_body

        if base not in html_body:
            html_body += f'\n<p>Need expert guidance? Visit <a href="{base}/">{site["name"]}</a> or <a href="{base}/contact/">get in touch with our team</a> today.</p>'

        tag_ids = get_or_create_tags(site, blog.get("tags", [focus_kw]))

        payload = {
            "title": blog["title"],
            "slug": blog["slug"],
            "excerpt": blog["seo_description"][:160],
            "content": html_body,
            "status": "publish",
            "meta": {
                "rank_math_title": blog["seo_title"][:60],
                "rank_math_description": blog["seo_description"][:160],
                "rank_math_focus_keyword": focus_kw,
            }
        }
        if existing_template:
            payload["template"] = existing_template
        if media_id:
            payload["featured_media"] = media_id
        if tag_ids:
            payload["tags"] = tag_ids
        valid_cat_ids = {c["id"] for c in categories}
        if blog.get("category_id") in valid_cat_ids:
            payload["categories"] = [blog["category_id"]]

        pub = requests.post(f"{base}/wp-json/wp/v2/posts", headers=headers, json=payload, timeout=45)
        if pub.status_code in (200, 201):
            created = pub.json()
            history[site_key]["last_blog_post_at"] = now.isoformat()
            used_kws = history[site_key].setdefault("used_blog_keywords", [])
            used_kws.append(focus_kw)
            history[site_key]["used_blog_keywords"] = used_kws[-60:]
            actions.append({
                "type": "blog_published",
                "post_title": blog["title"],
                "url": created.get("link", ""),
                "focus_keyword": focus_kw,
                "has_image": bool(media_id)
            })
        else:
            actions.append({"type": "warning", "detail": f"Auto blog publish HTTP {pub.status_code}: {pub.text[:180]}"})
    except Exception as e:
        actions.append({"type": "warning", "detail": f"Auto blog generation failed: {clean_err(e)}"})


def optimize_missing_alt_texts(site, actions):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    r = requests.get(f"{base}/wp-json/wp/v2/media?per_page=20", headers=headers, timeout=25)
    if r.status_code != 200:
        return
    media_items = r.json()
    fixed = 0
    for m in media_items:
        if fixed >= 4:
            break
        if m.get("media_type") == "image" and not m.get("alt_text", "").strip():
            title = BeautifulSoup(m.get("title", {}).get("rendered", ""), "html.parser").get_text()
            filename = m.get("source_url", "").split("/")[-1]
            prompt = f"""
Generate a concise, descriptive, SEO-friendly image ALT text (max 100 characters) for an image.
Image title: {title}
Filename: {filename}
Return STRICT JSON: {{"alt_text": "..."}}
"""
            try:
                res = call_gemini(prompt)
                alt = res["alt_text"][:110]
                upd = requests.post(
                    f"{base}/wp-json/wp/v2/media/{m['id']}",
                    headers=headers,
                    json={"alt_text": alt},
                    timeout=20
                )
                if upd.status_code == 200:
                    fixed += 1
                    actions.append({"type": "alt_text_fixed", "media_id": m["id"], "alt_text": alt})
                else:
                    actions.append({"type": "warning", "detail": f"Alt text HTTP {upd.status_code} for media {m['id']}"})
                time.sleep(1.5)
            except Exception as e:
                actions.append({"type": "warning", "detail": f"Alt text failed for media {m['id']}: {clean_err(e)}"})
                break


def check_broken_links(site, actions):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    r = requests.get(f"{base}/wp-json/wp/v2/posts?per_page=5&status=publish", headers=headers, timeout=20)
    if r.status_code != 200:
        return
    broken = []
    for p in r.json():
        soup = BeautifulSoup(p["content"]["rendered"], "html.parser")
        for a in soup.find_all("a", href=True)[:10]:
            href = a["href"]
            if href.startswith("http"):
                try:
                    lr = requests.head(href, allow_redirects=True, timeout=8)
                    if lr.status_code >= 400 and lr.status_code != 403:
                        broken.append({"post": p["link"], "broken_url": href, "status": lr.status_code})
                except Exception:
                    broken.append({"post": p["link"], "broken_url": href, "status": "timeout/error"})
    if broken:
        actions.append({"type": "broken_links_found", "count": len(broken), "links": broken[:5]})


def main():
    today_str = datetime.utcnow().strftime("%Y-%m-%d")
    history = load_json(HISTORY_FILE, {})
    indexing_store = load_json(INDEXING_FILE, {})

    log_path = os.path.join(LOG_DIR, f"actions_{today_str}.json")
    daily_log = load_json(log_path, {"date": today_str, "sites": {}})

    for site in SITES_CONFIG:
        site_actions = daily_log["sites"].get(site["name"], [])
        print(f"Running 5x/Day Self-Healing SEO Agent for: {site['name']}")
        try:
            brand_context, forbidden_str, country = get_site_brand_context(site)
            posts = optimize_posts(site, brand_context, forbidden_str, country, history, site_actions)
            if posts is not None:
                refresh_keyword_strategy_15d(site, posts, brand_context, forbidden_str, country, history, site_actions)
                self_audit_and_heal(site, posts, brand_context, forbidden_str, site_actions)
                add_internal_links(site, posts, brand_context, forbidden_str, history, site_actions)
                publish_daily_blog_post(site, posts, brand_context, forbidden_str, country, history, site_actions)
                optimize_missing_alt_texts(site, site_actions)
                check_broken_links(site, site_actions)
                inspect_gsc_sitemaps_and_indexing(site, posts, brand_context, forbidden_str, indexing_store, site_actions)
        except Exception as e:
            site_actions.append({"type": "error", "detail": f"Site error: {clean_err(e)}"})
        daily_log["sites"][site["name"]] = site_actions

    save_json(HISTORY_FILE, history)
    save_json(INDEXING_FILE, indexing_store)
    save_json(log_path, daily_log)
    print(f"Saved daily log to {log_path} and indexing status to {INDEXING_FILE}")


if __name__ == "__main__":
    main()
