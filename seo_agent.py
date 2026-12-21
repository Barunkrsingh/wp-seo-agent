import os
import json
import time
import base64
import socket
import requests
import urllib3.util.connection as urllib3_cn
from datetime import datetime, timedelta
from urllib.parse import urlparse
from bs4 import BeautifulSoup
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

urllib3_cn.allowed_gai_family = lambda: socket.AF_INET

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
SITES_CONFIG = json.loads(os.environ["SITES_CONFIG"])
GOOGLE_OAUTH_INFO = json.loads(os.environ["GOOGLE_OAUTH_JSON"])

LOG_DIR = "logs"
HISTORY_FILE = os.path.join(LOG_DIR, "history.json")
os.makedirs(LOG_DIR, exist_ok=True)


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


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


def wp_headers(site):
    token = base64.b64encode(f"{site['wp_user']}:{site['wp_app_pass']}".encode()).decode()
    return {
        "Authorization": f"Basic {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }


def call_gemini(prompt):
    models_to_try = [GEMINI_MODEL, "gemini-2.5-flash-lite", "gemini-2.0-flash", "gemini-2.5-flash"]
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
        for attempt in range(2):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            resp = requests.post(url, headers=headers, json=payload, timeout=45)
            if resp.ok:
                text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return json.loads(text)
            last_err = f"Gemini HTTP {resp.status_code} ({model}): {resp.text[:250]}"
            if resp.status_code in (429, 500, 503):
                time.sleep(3)
                continue
            break
    raise RuntimeError(last_err)


def get_gsc_low_ctr_pages(site):
    service = build("searchconsole", "v1", credentials=get_google_creds())
    end_date = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    start_date = (datetime.utcnow() - timedelta(days=31)).strftime("%Y-%m-%d")

    body = {
        "startDate": start_date,
        "endDate": end_date,
        "dimensions": ["page"],
        "rowLimit": 50
    }
    res = service.searchanalytics().query(siteUrl=site["gsc_url"], body=body).execute()
    rows = res.get("rows", [])
    low_ctr = []
    for row in rows:
        impressions = row.get("impressions", 0)
        ctr = row.get("ctr", 0)
        if impressions >= 40 and ctr < 0.03:
            low_ctr.append({
                "url": row["keys"][0],
                "impressions": impressions,
                "clicks": row.get("clicks", 0),
                "ctr": round(ctr * 100, 2),
                "position": round(row.get("position", 0), 1)
            })
    return sorted(low_ctr, key=lambda x: x["impressions"], reverse=True)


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


def optimize_posts(site, history, actions):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    site_key = site["name"]
    history.setdefault(site_key, {})

    r = requests.get(f"{base}/wp-json/wp/v2/posts?per_page=25&status=publish", headers=headers, timeout=25)
    if r.status_code != 200:
        actions.append({"type": "error", "detail": f"Failed fetching posts: HTTP {r.status_code}"})
        return
    posts = r.json()

    slug_map = {p["slug"]: p for p in posts}
    updated_count = 0
    attempts = 0
    now = datetime.utcnow()

    try:
        low_ctr_pages = get_gsc_low_ctr_pages(site)
    except Exception as e:
        low_ctr_pages = []
        actions.append({"type": "warning", "detail": f"GSC query skipped: {clean_err(e)}"})

    candidates = []
    for item in low_ctr_pages:
        slug = urlparse(item["url"]).path.strip("/").split("/")[-1]
        if slug in slug_map:
            candidates.append((slug_map[slug], f"Low CTR ({item['ctr']}%, {int(item['impressions'])} impr)", item["url"]))

    for p in posts:
        meta = p.get("meta", {})
        if not meta.get("rank_math_title") or not meta.get("rank_math_description"):
            if all(c[0]["id"] != p["id"] for c in candidates):
                candidates.append((p, "Missing SEO Title/Description", p["link"]))

    for post, reason, page_url in candidates:
        if updated_count >= 3 or attempts >= 4:
            break

        post_id_str = str(post["id"])
        last_opt = history[site_key].get(post_id_str)
        if last_opt:
            last_dt = datetime.fromisoformat(last_opt)
            if (now - last_dt).days < 14:
                continue

        attempts += 1
        queries = []
        try:
            queries = get_gsc_top_query_for_page(site, page_url)
        except Exception:
            pass

        title_text = BeautifulSoup(post["title"]["rendered"], "html.parser").get_text()
        content_text = BeautifulSoup(post["content"]["rendered"], "html.parser").get_text()[:1800]

        prompt = f"""
You are an expert SEO specialist. Optimize the SEO metadata for this WordPress blog post to improve Google CTR and rankings.
Post Title: {title_text}
Target Search Queries from Google Search Console: {queries}
Reason for Optimization: {reason}
Content Excerpt: {content_text}

Return STRICT JSON with keys:
- "seo_title": compelling, click-worthy SEO title (max 58 characters, include primary keyword naturally)
- "seo_description": persuasive meta description with CTA (130-155 characters)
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
                    "meta": {
                        "rank_math_title": seo_title,
                        "rank_math_description": seo_desc,
                        "rank_math_focus_keyword": focus_kw
                    }
                },
                timeout=25
            )
            if upd.status_code == 200:
                history[site_key][post_id_str] = now.isoformat()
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


def optimize_missing_alt_texts(site, actions):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    r = requests.get(f"{base}/wp-json/wp/v2/media?per_page=20", headers=headers, timeout=25)
    if r.status_code != 200:
        return
    media_items = r.json()
    fixed = 0
    for m in media_items:
        if fixed >= 5:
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
    history = load_history()
    daily_log = {"date": today_str, "sites": {}}

    for site in SITES_CONFIG:
        site_actions = []
        print(f"Running SEO Agent for: {site['name']}")
        try:
            optimize_posts(site, history, site_actions)
            optimize_missing_alt_texts(site, site_actions)
            check_broken_links(site, site_actions)
        except Exception as e:
            site_actions.append({"type": "error", "detail": f"Site error: {clean_err(e)}"})
        daily_log["sites"][site["name"]] = site_actions

    save_history(history)
    log_path = os.path.join(LOG_DIR, f"actions_{today_str}.json")
    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(daily_log, f, indent=2, ensure_ascii=False)
    print(f"Saved daily log to {log_path}")


if __name__ == "__main__":
    main()
