import os
import io
import json
import time
import base64
import socket
import hashlib
import requests
import pandas as pd
import streamlit as st
import urllib3.util.connection as urllib3_cn
from bs4 import BeautifulSoup
from datetime import datetime, timedelta
from urllib.parse import urlparse, quote
from nacl import encoding, public, secret
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from google.analytics.data_v1beta import BetaAnalyticsDataClient
from google.analytics.data_v1beta.types import (
    DateRange,
    Metric,
    FilterExpression,
    Filter,
    RunReportRequest,
)

urllib3_cn.allowed_gai_family = lambda: socket.AF_INET

st.set_page_config(
    page_title="RankPulse AI — SEO Command Center",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
    html, body, [class*="css"] { font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif; }
    .block-container { padding-top: 1.4rem; padding-bottom: 3rem; max-width: 1280px; }

    section[data-testid="stSidebar"] {
        border-right: 1px solid rgba(148, 163, 184, 0.18);
    }

    .saas-header {
        background: linear-gradient(135deg, #0b1120 0%, #172554 55%, #0369a1 100%);
        border: 1px solid rgba(56, 189, 248, 0.25);
        color: #ffffff;
        padding: 1.5rem 2rem;
        border-radius: 18px;
        margin-bottom: 1.5rem;
        box-shadow: 0 12px 30px rgba(2, 6, 23, 0.18);
    }
    .saas-header-title { font-size: 1.65rem; font-weight: 700; margin: 0; letter-spacing: -0.025em; color: #f8fafc; }
    .saas-header-sub { font-size: 0.92rem; color: #bae6fd; margin-top: 0.35rem; }

    div[data-testid="stMetric"] {
        background: rgba(148, 163, 184, 0.06);
        border: 1px solid rgba(148, 163, 184, 0.2);
        padding: 1rem 1.2rem;
        border-radius: 14px;
    }
    div[data-testid="stMetric"]:hover {
        border-color: rgba(56, 189, 248, 0.5);
    }

    .pill {
        display: inline-flex; align-items: center; gap: 6px;
        padding: 0.28rem 0.72rem; border-radius: 999px;
        font-size: 0.78rem; font-weight: 600; letter-spacing: 0.01em;
    }
    .pill-ok { background: rgba(34, 197, 94, 0.14); color: #16a34a; border: 1px solid rgba(34, 197, 94, 0.35); }
    .pill-err { background: rgba(239, 68, 68, 0.14); color: #dc2626; border: 1px solid rgba(239, 68, 68, 0.35); }

    .status-row {
        display: flex; justify-content: space-between; align-items: center;
        padding: 0.65rem 0.9rem; border-radius: 10px;
        background: rgba(148, 163, 184, 0.05);
        border: 1px solid rgba(148, 163, 184, 0.15);
        margin-bottom: 0.5rem;
    }
    .status-label { font-weight: 600; font-size: 0.88rem; }
    .status-detail { font-size: 0.82rem; opacity: 0.85; margin-top: 0.15rem; }
</style>
""", unsafe_allow_html=True)

COUNTRY_NAMES = {
    "aus": "Australia",
    "ind": "India",
    "usa": "United States",
    "gbr": "United Kingdom",
    "can": "Canada",
    "nzl": "New Zealand",
    "sgp": "Singapore",
    "are": "UAE",
}

PANEL_PASSWORD = st.secrets["PANEL_PASSWORD"].strip()
GITHUB_TOKEN = st.secrets["GITHUB_TOKEN"].strip()
GITHUB_REPO = st.secrets["GITHUB_REPO"].strip()
GEMINI_API_KEY = st.secrets["GEMINI_API_KEY"].strip()
GOOGLE_OAUTH_INFO = json.loads(st.secrets["GOOGLE_OAUTH_JSON"])
INITIAL_SITES = json.loads(st.secrets["SITES_CONFIG"])

GH_HEADERS = {
    "Authorization": f"Bearer {GITHUB_TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

if "authenticated" not in st.session_state:
    st.session_state["authenticated"] = False

if not st.session_state["authenticated"]:
    st.write("")
    st.write("")
    _, col_m, _ = st.columns([1, 1.15, 1])
    with col_m:
        st.markdown(
            "<div class='saas-header'>"
            "<div class='saas-header-title'>⚡ RankPulse AI</div>"
            "<div class='saas-header-sub'>Autonomous WordPress SEO & Analytics Command Center</div>"
            "</div>",
            unsafe_allow_html=True,
        )
        with st.container(border=True):
            st.subheader("Sign in to Workspace")
            pwd = st.text_input("Admin Password", type="password", placeholder="Enter your panel password...")
            if st.button("Sign In →", type="primary", use_container_width=True):
                if pwd == PANEL_PASSWORD:
                    st.session_state["authenticated"] = True
                    st.rerun()
                else:
                    st.error("Invalid password. Please try again.")
    st.stop()


def get_secret_box():
    key = hashlib.sha256(PANEL_PASSWORD.encode("utf-8")).digest()
    return secret.SecretBox(key)


def gh_get_file(path):
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"
    r = requests.get(url, headers=GH_HEADERS, timeout=20)
    if r.status_code == 200:
        data = r.json()
        content = base64.b64decode(data["content"]).decode("utf-8")
        return content, data["sha"]
    return None, None


def gh_put_file(path, text_content, message, sha=None):
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"
    payload = {
        "message": message,
        "content": base64.b64encode(text_content.encode("utf-8")).decode("utf-8"),
    }
    if sha:
        payload["sha"] = sha
    r = requests.put(url, headers=GH_HEADERS, json=payload, timeout=20)
    if not r.ok:
        raise RuntimeError(f"GitHub Contents HTTP {r.status_code}: {r.text[:250]}")


def gh_update_secret(secret_name, secret_value):
    pk_url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/secrets/public-key"
    pk_r = requests.get(pk_url, headers=GH_HEADERS, timeout=20)
    if not pk_r.ok:
        raise RuntimeError(f"GitHub Public Key HTTP {pk_r.status_code}: {pk_r.text[:250]}")
    pk_data = pk_r.json()
    pub_key = public.PublicKey(pk_data["key"].encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(pub_key)
    encrypted = sealed_box.encrypt(secret_value.encode("utf-8"))
    enc_b64 = base64.b64encode(encrypted).decode("utf-8")

    sec_url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/secrets/{secret_name}"
    r = requests.put(
        sec_url,
        headers=GH_HEADERS,
        json={"encrypted_value": enc_b64, "key_id": pk_data["key_id"]},
        timeout=20,
    )
    if not r.ok:
        raise RuntimeError(f"GitHub Secret Update HTTP {r.status_code}: {r.text[:250]}")


def load_sites():
    try:
        enc_content, sha = gh_get_file("config/sites.enc")
        box = get_secret_box()
        if enc_content:
            decrypted = box.decrypt(base64.b64decode(enc_content)).decode("utf-8")
            return json.loads(decrypted), sha, None
        save_sites(INITIAL_SITES, sync_secret=False)
        _, new_sha = gh_get_file("config/sites.enc")
        return INITIAL_SITES, new_sha, None
    except Exception as e:
        return INITIAL_SITES, None, str(e)


def save_sites(sites_list, sync_secret=True):
    box = get_secret_box()
    raw = json.dumps(sites_list, indent=2)
    enc_b64 = base64.b64encode(box.encrypt(raw.encode("utf-8"))).decode("utf-8")
    _, latest_sha = gh_get_file("config/sites.enc")
    gh_put_file("config/sites.enc", enc_b64, "chore: update encrypted sites config", sha=latest_sha)
    if sync_secret:
        gh_update_secret("SITES_CONFIG", raw)


def get_google_creds():
    return Credentials(
        token=None,
        refresh_token=GOOGLE_OAUTH_INFO["refresh_token"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=GOOGLE_OAUTH_INFO["client_id"],
        client_secret=GOOGLE_OAUTH_INFO["client_secret"],
    )


def wp_headers(site):
    token = base64.b64encode(f"{site['wp_user']}:{site['wp_app_pass']}".encode()).decode()
    return {
        "Authorization": f"Basic {token}",
        "X-WP-Auth": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0",
    }


def call_gemini_json(prompt):
    models = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3-flash-preview"]
    last_err = None
    for m in models:
        for wait_s in (3, 6):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
            r = requests.post(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
                },
                timeout=45,
            )
            if r.ok:
                return json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
            last_err = f"HTTP {r.status_code}: {r.text[:200]}"
            if r.status_code in (429, 500, 503):
                time.sleep(wait_s)
                continue
            break
    raise RuntimeError(last_err)


def scan_website_brand(site):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    headers["Cache-Control"] = "no-cache"
    raw_info = [f"Site Name: {site['name']}", f"URL: {base}"]

    try:
        r = requests.get(f"{base}/wp-json?_t={int(time.time())}", headers=headers, timeout=15)
        if r.ok:
            j = r.json()
            raw_info.append(f"WP Title: {j.get('name', '')} | Tagline: {j.get('description', '')}")
    except Exception:
        pass

    try:
        hr = requests.get(base, headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"}, timeout=20)
        if hr.ok:
            soup = BeautifulSoup(hr.text, "html.parser")
            footer = soup.find("footer")
            footer_txt = " ".join(footer.get_text(" ", strip=True).split())[:700] if footer else ""
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            if soup.title:
                raw_info.append(f"Homepage Title: {soup.title.get_text(strip=True)}")
            meta_desc = soup.find("meta", attrs={"name": "description"})
            if meta_desc and meta_desc.get("content"):
                raw_info.append(f"Homepage Meta: {meta_desc['content']}")
            raw_info.append("Homepage Text: " + " ".join(soup.get_text(" ", strip=True).split())[:1300])
            if footer_txt:
                raw_info.append(f"Website Footer & Address: {footer_txt}")
    except Exception:
        pass

    try:
        pr = requests.get(f"{base}/wp-json/wp/v2/pages?per_page=15&status=publish&_t={int(time.time())}", headers=headers, timeout=20)
        if pr.ok:
            priority_keys = ("contact", "about", "home", "service", "location")
            pages = sorted(
                pr.json(),
                key=lambda p: 0 if any(k in p.get("slug", "").lower() for k in priority_keys) else 1,
            )
            for pg in pages[:6]:
                ptitle = BeautifulSoup(pg["title"]["rendered"], "html.parser").get_text(strip=True)
                ptext = " ".join(BeautifulSoup(pg["content"]["rendered"], "html.parser").get_text(" ", strip=True).split())[:700]
                raw_info.append(f"Page ({ptitle}): {ptext}")
    except Exception:
        pass

    try:
        cr = requests.get(f"{base}/wp-json/wp/v2/categories?per_page=20", headers=headers, timeout=15)
        if cr.ok:
            cats = [c["name"] for c in cr.json()]
            raw_info.append(f"Existing Categories: {', '.join(cats)}")
    except Exception:
        pass

    prompt = f"""
Analyze this website's Homepage, Footer, Contact Page, About Page, Services, and Categories carefully.
Pay special attention to the Business Address, Phone Code, Postcode, Domain (.com.au / .in / etc.), and City/Country!
Website Raw Data:
{chr(10).join(raw_info)[:6500]}

Extract a clean, accurate Brand Profile in STRICT JSON object with keys:
- "what_we_do": concise 2-3 sentence summary of what this business actually does
- "business_address": exact physical address / city / postcode / phone location found on website (or "Not listed")
- "location_country": exact target country derived from the address/domain (e.g. "Australia", "India", "United States")
- "target_audience": who this website serves in that country
- "core_services": comma-separated list of core services/products
- "allowed_topics": comma-separated list of ideal local country-targeted SEO blog topics for this business
- "forbidden_topics": comma-separated list of off-topic/spam subjects to strictly avoid (always include Casino, Gambling, Betting, Adult, Crypto Scams)
"""
    out = call_gemini_json(prompt)
    if isinstance(out, list) and out:
        out = out[0]
    return out if isinstance(out, dict) else {}


def fetch_all_wp_posts(site, max_pages=3):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    headers["Cache-Control"] = "no-cache"
    all_posts = []
    ts = int(time.time())
    for page_num in range(1, max_pages + 1):
        r = requests.get(
            f"{base}/wp-json/wp/v2/posts?per_page=40&page={page_num}&status=publish&_t={ts}",
            headers=headers,
            timeout=25,
        )
        if r.status_code != 200:
            break
        batch = r.json()
        if not batch:
            break
        all_posts.extend(batch)
        if len(batch) < 40:
            break
    return all_posts


def scan_posts_for_relevance(site, posts):
    bp = site.get("brand_profile", {})
    brand_summary = bp.get("what_we_do") or f"{site['name']} ({site['wp_url']})"
    core_services = bp.get("core_services", "")
    country = bp.get("location_country", "")
    forbidden = bp.get("forbidden_topics", "Casino, Gambling, Betting, Slots, Unrelated Spam")

    flagged = []
    relevant = []
    for i in range(0, len(posts), 20):
        chunk = posts[i:i + 20]
        payload = [
            {
                "id": p["id"],
                "title": BeautifulSoup(p["title"]["rendered"], "html.parser").get_text(strip=True),
                "slug": p["slug"],
                "excerpt": BeautifulSoup(p["excerpt"]["rendered"], "html.parser").get_text(strip=True)[:140],
            }
            for p in chunk
        ]
        prompt = f"""
You are auditing blog posts for website '{site["name"]}' ({site["wp_url"]}).
Business Identity: {brand_summary}
Country: {country}
Core Services: {core_services}
Forbidden / Off-Topic Niches: {forbidden}

Classify each post below as relevant (true/false) to this website's genuine business.
Flag ANY casino, gambling, betting, pharma, adult, or completely off-topic spam posts as relevant=false.
Posts: {json.dumps(payload)}

Return STRICT JSON:
{{
  "results": [
    {{"id": 123, "relevant": true, "reason": "Matches core niche"}}
  ]
}}
"""
        res = call_gemini_json(prompt)
        items = res if isinstance(res, list) else res.get("results", [])
        res_map = {item["id"]: item for item in items if isinstance(item, dict) and "id" in item}
        for p in chunk:
            r_item = res_map.get(p["id"], {"relevant": True, "reason": "Unchecked"})
            entry = {
                "id": p["id"],
                "title": BeautifulSoup(p["title"]["rendered"], "html.parser").get_text(strip=True),
                "url": p["link"],
                "date": p.get("date", "")[:10],
                "reason": r_item.get("reason", ""),
            }
            if not r_item.get("relevant", True):
                flagged.append(entry)
            else:
                relevant.append(entry)
    return flagged, relevant


def delete_wp_post(site, post_id, permanent=False):
    base = site["wp_url"].rstrip("/")
    headers = wp_headers(site)
    url = f"{base}/wp-json/wp/v2/posts/{post_id}" + ("?force=true" if permanent else "")
    r = requests.delete(url, headers=headers, timeout=25)
    if r.status_code in (200, 202, 204, 410):
        return True, "Deleted"
    if r.status_code == 404 and "rest_post_invalid_id" in r.text:
        return True, "Already deleted in WordPress"
    return False, f"HTTP {r.status_code}: {r.text[:150]}"


def build_blog_tracker_rows(all_logs_by_date, sites_list):
    per_site = {s["name"]: [] for s in sites_list}
    combined = []

    for date_str, log_data in all_logs_by_date:
        sites_dict = log_data.get("sites", {})
        for s in sites_list:
            sname = s["name"]
            acts = sites_dict.get(sname, [])
            blogs = [a for a in acts if a.get("type") == "blog_published"]
            blog_errs = [
                a.get("detail", "")
                for a in acts
                if a.get("type") in ("warning", "error")
                and any(k in a.get("detail", "").lower() for k in ("blog", "failed fetching posts", "site error"))
            ]

            if blogs:
                for b in blogs:
                    row = {
                        "Date": date_str,
                        "Website": sname,
                        "Status": "✅ PASS",
                        "Blog Title": b.get("post_title", "-"),
                        "Blog Link": b.get("url") or "",
                        "Focus Keyword": b.get("focus_keyword", "-"),
                        "Image": "🖼️ Yes" if b.get("has_image") else "No",
                        "Reason / Notes": "Published successfully",
                    }
                    per_site.setdefault(sname, []).append(row)
                    combined.append(row)
            elif blog_errs:
                row = {
                    "Date": date_str,
                    "Website": sname,
                    "Status": "❌ FAILED",
                    "Blog Title": "-",
                    "Blog Link": "",
                    "Focus Keyword": "-",
                    "Image": "-",
                    "Reason / Notes": blog_errs[-1][:140],
                }
                per_site.setdefault(sname, []).append(row)
                combined.append(row)
            else:
                row = {
                    "Date": date_str,
                    "Website": sname,
                    "Status": "⏭️ SKIPPED",
                    "Blog Title": "-",
                    "Blog Link": "",
                    "Focus Keyword": "-",
                    "Image": "-",
                    "Reason / Notes": "No blog published on this day",
                }
                per_site.setdefault(sname, []).append(row)
                combined.append(row)

    return per_site, combined


def flatten_log_rows(log_data):
    date_str = log_data.get("date", "")
    rows = []
    for s_name, acts in log_data.get("sites", {}).items():
        if not acts:
            rows.append({
                "Date": date_str,
                "Website": s_name,
                "Action Type": "No Actions",
                "Post / Media": "-",
                "Keyword / Trigger": "-",
                "SEO Title / Alt Text": "-",
                "Meta Description": "-",
                "URL": "-",
                "Details": "No changes required",
            })
            continue
        for a in acts:
            atype = a.get("type", "info")
            rows.append({
                "Date": date_str,
                "Website": s_name,
                "Action Type": atype.replace("_", " ").title(),
                "Post / Media": a.get("post_title") or (f"Media #{a.get('media_id')}" if a.get("media_id") else "-"),
                "Keyword / Trigger": a.get("focus_keyword") or a.get("reason") or "-",
                "SEO Title / Alt Text": a.get("new_seo_title") or a.get("alt_text") or "-",
                "Meta Description": a.get("new_meta_description") or "-",
                "URL": a.get("url") or "-",
                "Details": a.get("detail") or (f"{a.get('count')} broken links" if a.get("count") else "Completed"),
            })
    return rows


def make_excel_or_csv(rows):
    df = pd.DataFrame(rows) if rows else pd.DataFrame([{"Info": "No actions recorded"}])
    try:
        import openpyxl  # noqa: F401
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="SEO_Agent_Logs")
        return buf.getvalue(), "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    except ImportError:
        return df.to_csv(index=False).encode("utf-8"), "csv", "text/csv"


def check_gemini():
    models = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3-flash-preview"]
    for m in models:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
            r = requests.post(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
                json={"contents": [{"parts": [{"text": "Reply OK"}]}]},
                timeout=20,
            )
            if r.ok:
                return True, f"Operational ({m})"
            if r.status_code in (429, 503, 404):
                continue
            return False, f"HTTP {r.status_code}"
        except Exception:
            continue
    return False, "High demand (503) — auto-retry enabled"


def check_wordpress(site):
    try:
        base = site["wp_url"].rstrip("/")
        headers = wp_headers(site)
        headers["Cache-Control"] = "no-cache"
        me_r = requests.get(f"{base}/wp-json/wp/v2/users/me?_t={int(time.time())}", headers=headers, timeout=20)
        if me_r.status_code != 200:
            return False, f"Auth Failed (HTTP {me_r.status_code}) — check App Password or WPCode"
        user_name = me_r.json().get("name", site["wp_user"])

        r = requests.get(f"{base}/wp-json/wp/v2/posts?per_page=1&status=publish&_t={int(time.time())}", headers=headers, timeout=20)
        if r.status_code != 200:
            return False, f"Posts read error (HTTP {r.status_code})"
        posts = r.json()
        if posts and "meta" in posts[0] and "rank_math_title" in posts[0]["meta"]:
            return True, f"Authenticated ({user_name}) + Rank Math Ready"
        return True, f"Authenticated ({user_name}) — check Rank Math snippet"
    except Exception as e:
        return False, str(e)[:120]


def check_gsc(site):
    try:
        service = build("searchconsole", "v1", credentials=get_google_creds())
        end_d = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
        start_d = (datetime.utcnow() - timedelta(days=9)).strftime("%Y-%m-%d")
        res = service.searchanalytics().query(
            siteUrl=site["gsc_url"],
            body={"startDate": start_d, "endDate": end_d},
        ).execute()
        rows = res.get("rows", [])
        if rows:
            clicks = int(rows[0].get("clicks", 0))
            impr = int(rows[0].get("impressions", 0))
            return True, f"{clicks:,} clicks · {impr:,} impr (7d)", clicks, impr
        return True, "Connected (0 clicks in 7d)", 0, 0
    except Exception as e:
        return False, str(e)[:120], 0, 0


def check_ga4(site):
    try:
        client = BetaAnalyticsDataClient(credentials=get_google_creds())
        hostname = urlparse(site["wp_url"]).netloc.replace("www.", "")
        req = RunReportRequest(
            property=f"properties/{site['ga4_property_id']}",
            date_ranges=[DateRange(start_date="7daysAgo", end_date="1daysAgo")],
            dimension_filter=FilterExpression(
                filter=Filter(
                    field_name="hostName",
                    string_filter=Filter.StringFilter(
                        match_type=Filter.StringFilter.MatchType.CONTAINS,
                        value=hostname,
                    ),
                )
            ),
            metrics=[Metric(name="activeUsers"), Metric(name="sessions")],
        )
        res = client.run_report(req)
        users = sum(int(r.metric_values[0].value) for r in res.rows) if res.rows else 0
        sessions = sum(int(r.metric_values[1].value) for r in res.rows) if res.rows else 0
        if users == 0:
            tot_req = RunReportRequest(
                property=f"properties/{site['ga4_property_id']}",
                date_ranges=[DateRange(start_date="7daysAgo", end_date="1daysAgo")],
                metrics=[Metric(name="activeUsers")],
            )
            tot_res = client.run_report(tot_req)
            tot_u = sum(int(r.metric_values[0].value) for r in tot_res.rows) if tot_res.rows else 0
            return True, f"0 users on {hostname} (Property: {tot_u})", users, sessions
        return True, f"{users:,} users · {sessions:,} sessions (7d)", users, sessions
    except Exception as e:
        return False, str(e)[:120], 0, 0


@st.cache_data(ttl=600)
def fetch_gsc_analytics(site_json):
    site = json.loads(site_json)
    service = build("searchconsole", "v1", credentials=get_google_creds())
    end_d = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    start_7d = (datetime.utcnow() - timedelta(days=9)).strftime("%Y-%m-%d")
    start_14d = (datetime.utcnow() - timedelta(days=16)).strftime("%Y-%m-%d")

    tot = service.searchanalytics().query(
        siteUrl=site["gsc_url"], body={"startDate": start_7d, "endDate": end_d}
    ).execute().get("rows", [])

    daily = service.searchanalytics().query(
        siteUrl=site["gsc_url"],
        body={"startDate": start_14d, "endDate": end_d, "dimensions": ["date"]},
    ).execute().get("rows", [])

    queries = service.searchanalytics().query(
        siteUrl=site["gsc_url"],
        body={"startDate": start_7d, "endDate": end_d, "dimensions": ["query"], "rowLimit": 15},
    ).execute().get("rows", [])

    pages = service.searchanalytics().query(
        siteUrl=site["gsc_url"],
        body={"startDate": start_7d, "endDate": end_d, "dimensions": ["page"], "rowLimit": 15},
    ).execute().get("rows", [])

    countries = service.searchanalytics().query(
        siteUrl=site["gsc_url"],
        body={"startDate": start_7d, "endDate": end_d, "dimensions": ["country"], "rowLimit": 10},
    ).execute().get("rows", [])

    return tot, daily, queries, pages, countries


def render_pill(ok, label_ok="Operational", label_err="Action Needed"):
    if ok:
        return f"<span class='pill pill-ok'>● {label_ok}</span>"
    return f"<span class='pill pill-err'>● {label_err}</span>"


sites, _, gh_sync_err = load_sites()

if "flash_msg" in st.session_state:
    msg = st.session_state.pop("flash_msg")
    st.toast(msg, icon="✅")
    st.success(f"✅ {msg}")

with st.sidebar:
    st.markdown("## ⚡ RankPulse AI")
    st.caption(f"Workspace: `{GITHUB_REPO}`")
    st.divider()

    page = st.radio(
        "Navigation",
        [
            "🩺 Overview & Health",
            "📈 SEO Analytics",
            "🔎 Indexing & Sitemaps",
            "🔍 Brand & Content Scanner",
            "📋 AI Activity Feed",
            "⚙️ Websites & Credentials",
        ],
        label_visibility="collapsed",
    )

    st.divider()
    st.markdown("**Quick Triggers**")
    if st.button("🚀 Run SEO Agent Now", type="primary", use_container_width=True):
        r = requests.post(
            f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/daily_seo.yml/dispatches",
            headers=GH_HEADERS,
            json={"ref": "main"},
            timeout=20,
        )
        if r.status_code == 204:
            st.toast("SEO Agent started!", icon="🚀")
            st.success("Triggered! Check Activity Feed in ~1 min.")
        else:
            st.error(f"Trigger failed: HTTP {r.status_code}")

    if st.button("📄 Send Weekly PDF Report", use_container_width=True):
        r = requests.post(
            f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/weekly_report.yml/dispatches",
            headers=GH_HEADERS,
            json={"ref": "main"},
            timeout=20,
        )
        if r.status_code == 204:
            st.toast("Weekly PDF Report started!", icon="📄")
            st.success("Report triggered! Check inbox in ~1 min.")
        else:
            st.error(f"Trigger failed: HTTP {r.status_code}")

    st.divider()
    st.caption("Schedule: **5x Daily Auto-SEO**")
    st.caption(f"Active Sites: **{len(sites)}**")
    if st.button("🔒 Sign Out", use_container_width=True):
        st.session_state["authenticated"] = False
        st.rerun()

if gh_sync_err:
    st.warning(f"⚠️ GitHub Sync Notice: `{gh_sync_err}`")

# =========================================================
# PAGE 1: OVERVIEW & HEALTH
# =========================================================
if page == "🩺 Overview & Health":
    st.markdown(
        f"<div class='saas-header'>"
        f"<div class='saas-header-title'>Command Overview & System Health</div>"
        f"<div class='saas-header-sub'>5x/day self-healing SEO agent, real-time diagnostics, and organic visibility across {len(sites)} websites</div>"
        f"</div>",
        unsafe_allow_html=True,
    )

    col_act, col_note = st.columns([1.2, 3])
    with col_act:
        run_check = st.button("🔄 Run Live Diagnostics", type="primary", use_container_width=True)
    with col_note:
        st.caption("Tests live connectivity for Gemini AI, WordPress Auth, Rank Math REST Bridge, Search Console, and GA4.")

    if run_check or "health_cache" not in st.session_state:
        with st.spinner("Running live diagnostics across all services..."):
            ok_g, msg_g = check_gemini()
            results = []
            tot_clicks, tot_impr, tot_users = 0, 0, 0
            for s in sites:
                ok_wp, msg_wp = check_wordpress(s)
                ok_gsc, msg_gsc, cl, im = check_gsc(s)
                ok_ga, msg_ga, us, se = check_ga4(s)
                tot_clicks += cl
                tot_impr += im
                tot_users += us
                results.append({
                    "site": s,
                    "wp": (ok_wp, msg_wp),
                    "gsc": (ok_gsc, msg_gsc),
                    "ga": (ok_ga, msg_ga),
                })
            st.session_state["health_cache"] = {
                "gemini": (ok_g, msg_g),
                "results": results,
                "clicks": tot_clicks,
                "impr": tot_impr,
                "users": tot_users,
                "checked_at": datetime.utcnow().strftime("%H:%M:%S UTC"),
            }

    hc = st.session_state["health_cache"]
    ok_g, msg_g = hc["gemini"]

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("AI Engine", "Online" if ok_g else "Busy", msg_g)
    k2.metric("Managed Sites", f"{len(sites)}", "5x/Day Self-Healing")
    k3.metric("7-Day Clicks", f"{hc['clicks']:,}", f"{hc['impr']:,} impressions")
    k4.metric("7-Day GA4 Users", f"{hc['users']:,}", f"Checked {hc['checked_at']}")

    st.write("")
    st.subheader("Service Diagnostics Matrix")
    for item in hc["results"]:
        s = item["site"]
        ok_wp, msg_wp = item["wp"]
        ok_gsc, msg_gsc = item["gsc"]
        ok_ga, msg_ga = item["ga"]
        with st.container(border=True):
            top_l, top_r = st.columns([3, 1])
            with top_l:
                st.markdown(f"### 🌐 {s['name']} &nbsp; [`{s['wp_url']}`]({s['wp_url']})")
            with top_r:
                all_ok = ok_wp and ok_gsc and ok_ga and ok_g
                st.markdown(
                    f"<div style='text-align:right;padding-top:8px'>{render_pill(all_ok, 'All Systems Go', 'Needs Attention')}</div>",
                    unsafe_allow_html=True,
                )

            c1, c2, c3 = st.columns(3)
            with c1:
                st.markdown(
                    f"<div class='status-row'><div><div class='status-label'>WordPress Auth</div>"
                    f"<div class='status-detail'>{msg_wp}</div></div>"
                    f"{render_pill(ok_wp, 'OK', '401/Err')}</div>",
                    unsafe_allow_html=True,
                )
            with c2:
                st.markdown(
                    f"<div class='status-row'><div><div class='status-label'>Search Console</div>"
                    f"<div class='status-detail'>{msg_gsc}</div></div>"
                    f"{render_pill(ok_gsc, 'Synced', 'Error')}</div>",
                    unsafe_allow_html=True,
                )
            with c3:
                st.markdown(
                    f"<div class='status-row'><div><div class='status-label'>GA4 Analytics</div>"
                    f"<div class='status-detail'>{msg_ga}</div></div>"
                    f"{render_pill(ok_ga, 'Synced', 'Error')}</div>",
                    unsafe_allow_html=True,
                )

    st.write("")
    st.subheader("Recent GitHub Actions Runs")
    runs_r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs?per_page=8", headers=GH_HEADERS, timeout=20)
    if runs_r.status_code == 200:
        run_rows = []
        for run in runs_r.json().get("workflow_runs", []):
            status = run.get("conclusion") or run.get("status")
            badge = "✅ Success" if status == "success" else ("🟡 Running" if run.get("status") != "completed" else f"❌ {status}")
            run_rows.append({
                "Workflow": run["name"],
                "Run #": run["run_number"],
                "Status": badge,
                "Triggered At (UTC)": run["created_at"].replace("T", " ").replace("Z", ""),
                "Logs": run["html_url"],
            })
        st.dataframe(
            run_rows,
            use_container_width=True,
            hide_index=True,
            column_config={"Logs": st.column_config.LinkColumn("GitHub Run", display_text="Open ↗")},
        )

# =========================================================
# PAGE 2: SEO ANALYTICS
# =========================================================
elif page == "📈 SEO Analytics":
    st.markdown(
        "<div class='saas-header'>"
        "<div class='saas-header-title'>SEO Performance & Country Analytics</div>"
        "<div class='saas-header-sub'>14-day organic search trends, target country traffic, top keywords, and landing pages</div>"
        "</div>",
        unsafe_allow_html=True,
    )

    c_sel, c_ref = st.columns([3, 1])
    with c_sel:
        selected_name = st.selectbox("Select Website", [s["name"] for s in sites])
    with c_ref:
        st.write("")
        if st.button("🔄 Refresh Data", use_container_width=True):
            st.cache_data.clear()

    site = next(s for s in sites if s["name"] == selected_name)

    try:
        tot, daily, queries, pages, countries = fetch_gsc_analytics(json.dumps(site))
        if tot:
            row = tot[0]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("7-Day Clicks", f"{int(row.get('clicks', 0)):,}")
            m2.metric("7-Day Impressions", f"{int(row.get('impressions', 0)):,}")
            m3.metric("Average CTR", f"{row.get('ctr', 0)*100:.2f}%")
            m4.metric("Average Position", f"#{row.get('position', 0):.1f}")

        if daily:
            st.write("")
            st.subheader("14-Day Organic Clicks & Impressions Trend")
            df_daily = pd.DataFrame([
                {
                    "Date": d["keys"][0],
                    "Clicks": int(d.get("clicks", 0)),
                    "Impressions": int(d.get("impressions", 0)),
                }
                for d in daily
            ]).sort_values("Date")
            ch1, ch2 = st.columns(2)
            with ch1:
                st.caption("Daily Organic Clicks")
                st.area_chart(df_daily.set_index("Date")[["Clicks"]], color="#2563eb", height=240)
            with ch2:
                st.caption("Daily Search Impressions")
                st.area_chart(df_daily.set_index("Date")[["Impressions"]], color="#0ea5e9", height=240)

        st.write("")
        col_q, col_p, col_c = st.columns([1.2, 1.2, 0.9])
        with col_q:
            st.subheader("Top Keywords (7d)")
            if queries:
                max_imp = max(int(q.get("impressions", 1)) for q in queries) or 1
                st.dataframe(
                    [
                        {
                            "Keyword": q["keys"][0],
                            "Clicks": int(q.get("clicks", 0)),
                            "Impressions": int(q.get("impressions", 0)),
                            "Pos": round(q.get("position", 0), 1),
                        }
                        for q in queries
                    ],
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "Impressions": st.column_config.ProgressColumn("Impr", min_value=0, max_value=max_imp, format="%d"),
                        "Pos": st.column_config.NumberColumn("Pos", format="%.1f"),
                    },
                )
            else:
                st.info("No keyword data yet.")

        with col_p:
            st.subheader("Top Pages (7d)")
            if pages:
                st.dataframe(
                    [
                        {
                            "Page": p["keys"][0],
                            "Clicks": int(p.get("clicks", 0)),
                            "CTR %": round(p.get("ctr", 0) * 100, 2),
                        }
                        for p in pages
                    ],
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "Page": st.column_config.LinkColumn("Page", display_text="https?://[^/]+(/.*)"),
                        "CTR %": st.column_config.NumberColumn("CTR", format="%.2f%%"),
                    },
                )
            else:
                st.info("No page data yet.")

        with col_c:
            st.subheader("🌍 Top Countries (7d)")
            if countries:
                st.dataframe(
                    [
                        {
                            "Country": COUNTRY_NAMES.get(c["keys"][0].lower(), c["keys"][0].upper()),
                            "Clicks": int(c.get("clicks", 0)),
                            "Impr": int(c.get("impressions", 0)),
                        }
                        for c in countries
                    ],
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.info("No country data yet.")
    except Exception as e:
        st.error(f"Could not fetch Search Console analytics: {e}")

# =========================================================
# PAGE 3: GSC INDEXING & SITEMAPS
# =========================================================
elif page == "🔎 Indexing & Sitemaps":
    st.markdown(
        "<div class='saas-header'>"
        "<div class='saas-header-title'>GSC Indexing & Sitemap Monitor</div>"
        "<div class='saas-header-sub'>1-click copy any unindexed URL, open Search Console, and submit Request Indexing</div>"
        "</div>",
        unsafe_allow_html=True,
    )

    IGNORE_UTILITY_SLUGS = ("/cart", "/checkout", "/my-account", "/hello-world")
    raw_idx, _ = gh_get_file("logs/indexing_status.json")
    if not raw_idx:
        st.info("No indexing report saved yet. Click **🚀 Run SEO Agent Now** in the sidebar to inspect sitemaps & URLs.")
    else:
        idx_store = json.loads(raw_idx)
        for s in sites:
            s_name = s["name"]
            s_data = idx_store.get(s_name)
            if not s_data:
                continue

            urls = [u for u in s_data.get("urls", []) if not any(bad in u.get("url", "").lower() for bad in IGNORE_UTILITY_SLUGS)]
            failed = [u for u in urls if not u.get("indexed")]
            indexed = [u for u in urls if u.get("indexed")]
            sitemaps = s_data.get("sitemaps", [])
            gsc_res = s_data.get("gsc_url", s["gsc_url"])
            gsc_open_url = f"https://search.google.com/search-console?resource_id={quote(gsc_res, safe='')}"

            with st.container(border=True):
                st.markdown(f"### 🌐 {s_name} (`{gsc_res}`)")
                st.caption(f"Last Checked: {s_data.get('updated_at', '-')}")

                m1, m2, m3, m4 = st.columns(4)
                m1.metric("URLs Inspected", len(urls))
                m2.metric("✅ Indexed on Google", len(indexed))
                m3.metric("🚨 Need Manual Indexing", len(failed))
                m4.metric("🗺️ Sitemaps Found", len(sitemaps))

                if sitemaps:
                    st.markdown("**🗺️ Google Search Console Sitemaps**")
                    st.dataframe(
                        [
                            {
                                "Sitemap URL": sm.get("path"),
                                "Last Submitted": sm.get("last_submitted") or "-",
                                "Errors": sm.get("errors", 0),
                                "Warnings": sm.get("warnings", 0),
                            }
                            for sm in sitemaps
                        ],
                        use_container_width=True,
                        hide_index=True,
                    )
                else:
                    st.warning("No sitemaps listed in GSC yet. Submit `sitemap_index.xml` inside Google Search Console > Sitemaps.")

                if failed:
                    st.error(f"🚨 **{len(failed)} URL(s) Need Manual Request Indexing in GSC** — Click the **📋 Copy** icon on any URL, then click **Open GSC ↗** and paste it in the top search bar!")
                    for u in failed:
                        col_u, col_st, col_btn = st.columns([3.2, 1.6, 1.1])
                        with col_u:
                            st.code(u["url"], language=None)
                        with col_st:
                            st.caption(f"**{u.get('state', 'Not Indexed')}**\nLast crawl: {u.get('last_crawl') or 'Never'}")
                        with col_btn:
                            st.link_button("Open GSC ↗", gsc_open_url, use_container_width=True)

                    failed_rows = [
                        {
                            "URL": u["url"],
                            "Coverage State": u.get("state", "Not Indexed"),
                            "Last Crawl": u.get("last_crawl") or "Never",
                            "Open GSC": gsc_open_url,
                        }
                        for u in failed
                    ]
                    f_bytes, f_ext, f_mime = make_excel_or_csv(failed_rows)
                    st.download_button(
                        label=f"📥 Download Failed Indexing List ({f_ext.upper()})",
                        data=f_bytes,
                        file_name=f"unindexed_urls_{s_name.lower().replace(' ', '_')}.{f_ext}",
                        mime=f_mime,
                    )
                else:
                    st.success("🎉 All inspected SEO URLs are Indexed on Google!")

                with st.expander(f"✅ View {len(indexed)} Indexed URL(s)"):
                    if indexed:
                        st.dataframe(
                            [
                                {
                                    "URL": u["url"],
                                    "Status": u.get("state", "Indexed"),
                                    "Last Crawl": u.get("last_crawl") or "-",
                                }
                                for u in indexed
                            ],
                            use_container_width=True,
                            hide_index=True,
                            column_config={"URL": st.column_config.LinkColumn("Page URL")},
                        )

# =========================================================
# PAGE 4: BRAND & CONTENT SCANNER
# =========================================================
elif page == "🔍 Brand & Content Scanner":
    st.markdown(
        "<div class='saas-header'>"
        "<div class='saas-header-title'>Website Brand, Address & Spam Scanner</div>"
        "<div class='saas-header-sub'>Detect business address & target country for geo-targeted SEO, and remove unrelated posts in one click</div>"
        "</div>",
        unsafe_allow_html=True,
    )

    site_names = [s["name"] for s in sites]
    selected_site_name = st.selectbox("Select Website to Scan", site_names)
    s_idx = site_names.index(selected_site_name)
    site = sites[s_idx]

    with st.container(border=True):
        st.subheader("1️⃣ Website Brand, Address & Country Scanner (AI Memory)")
        st.caption("Scans your Homepage, Footer, Contact Page, About Page & Services to detect your exact country/address for local SEO.")

        if st.button("🔍 Scan Website, Address & Build AI Memory", type="primary"):
            with st.spinner(f"Analyzing {site['wp_url']} homepage, footer & contact pages..."):
                try:
                    scanned = scan_website_brand(site)
                    st.session_state[f"scanned_brand_{s_idx}"] = scanned
                    st.success("Brand & Address analysis complete! Review and click 'Save Brand Memory' below.")
                except Exception as ex:
                    st.error(f"Scan failed: {ex}")

        current_bp = st.session_state.get(f"scanned_brand_{s_idx}") or site.get("brand_profile") or {}
        if current_bp:
            with st.form(f"brand_form_{s_idx}"):
                b_what = st.text_area("What This Website Does (Core Business)", value=current_bp.get("what_we_do", ""), height=90)
                col_b1, col_b2 = st.columns(2)
                with col_b1:
                    b_addr = st.text_input("Detected Business Address", value=current_bp.get("business_address", ""))
                    b_loc = st.text_input("Target Country (Geo-SEO Focus)", value=current_bp.get("location_country", ""))
                    b_serv = st.text_input("Core Services / Products", value=current_bp.get("core_services", ""))
                with col_b2:
                    b_aud = st.text_input("Target Audience", value=current_bp.get("target_audience", ""))
                    b_topics = st.text_input("Allowed Country-Targeted SEO Topics", value=current_bp.get("allowed_topics", ""))
                    b_forb = st.text_input("Forbidden / Spam Topics to Block", value=current_bp.get("forbidden_topics", "Casino, Gambling, Betting, Slots, Crypto Scams"))
                b_pwd = st.text_input("Confirm Panel Password to Save AI Memory", type="password")

                if st.form_submit_button("💾 Save Brand & Country Memory for AI", type="primary"):
                    if b_pwd != PANEL_PASSWORD:
                        st.error("Incorrect Panel Password. Not saved.")
                    else:
                        try:
                            sites[s_idx]["brand_profile"] = {
                                "what_we_do": b_what.strip(),
                                "business_address": b_addr.strip(),
                                "location_country": b_loc.strip(),
                                "target_audience": b_aud.strip(),
                                "core_services": b_serv.strip(),
                                "allowed_topics": b_topics.strip(),
                                "forbidden_topics": b_forb.strip(),
                            }
                            save_sites(sites, sync_secret=True)
                            st.session_state.pop(f"scanned_brand_{s_idx}", None)
                            st.session_state["flash_msg"] = f"Saved Brand & Country Memory ({b_loc}) for '{site['name']}'!"
                            st.rerun()
                        except Exception as ex:
                            st.error(f"Save failed: {ex}")
        else:
            st.info("No Brand Memory saved yet. Click **🔍 Scan Website, Address & Build AI Memory** above!")

    st.write("")

    with st.container(border=True):
        st.subheader("2️⃣ Off-Topic & Spam Blog Post Scanner (Delete from WordPress)")
        st.caption("AI scans your published blog posts against your business identity and flags unrelated posts (like Casino/Spam) for 1-click deletion.")

        if st.button("🧹 Scan All Blog Posts for Relevance", type="primary"):
            with st.spinner(f"Scanning published posts on {site['name']}..."):
                try:
                    all_posts = fetch_all_wp_posts(site, max_pages=3)
                    if not all_posts:
                        st.info("No published posts found (or check WordPress Auth in Overview).")
                    else:
                        flagged, relevant = scan_posts_for_relevance(site, all_posts)
                        st.session_state[f"scan_res_{s_idx}"] = {
                            "flagged": flagged,
                            "relevant": relevant,
                            "total": len(all_posts),
                        }
                except Exception as ex:
                    st.error(f"Post scan failed: {ex}")

        scan_data = st.session_state.get(f"scan_res_{s_idx}")
        if scan_data:
            flagged = scan_data["flagged"]
            relevant = scan_data["relevant"]
            st.write(f"Scanned **{scan_data['total']}** posts → 🚨 **{len(flagged)} Off-Topic / Spam** | ✅ **{len(relevant)} Relevant**")

            if flagged:
                perm_del = st.checkbox("Permanently delete (skip WordPress Trash)", value=False)
                st.markdown("**🚨 Flagged Unrelated / Spam Posts:**")

                selected_ids = []
                for p in flagged:
                    c_chk, c_info, c_btn = st.columns([0.4, 4, 1])
                    with c_chk:
                        if st.checkbox("", key=f"chk_{s_idx}_{p['id']}", value=True):
                            selected_ids.append(p["id"])
                    with c_info:
                        st.markdown(f"**{p['title']}** (`{p['date']}`) — [View ↗]({p['url']})  \n*AI Reason:* {p['reason']}")
                    with c_btn:
                        if st.button("🗑️ Delete", key=f"del_post_{s_idx}_{p['id']}", use_container_width=True):
                            ok, msg = delete_wp_post(site, p["id"], permanent=perm_del)
                            if ok:
                                scan_data["flagged"] = [x for x in scan_data["flagged"] if x["id"] != p["id"]]
                                st.session_state["flash_msg"] = f"Removed '{p['title']}' ({msg})!"
                                st.rerun()
                            else:
                                st.error(f"Delete failed: {msg}")

                if selected_ids:
                    if st.button(f"🗑️ Delete All Selected ({len(selected_ids)} Posts) from WordPress", type="primary"):
                        deleted_cnt = 0
                        for pid in selected_ids:
                            ok, _ = delete_wp_post(site, pid, permanent=perm_del)
                            if ok:
                                deleted_cnt += 1
                        scan_data["flagged"] = [x for x in scan_data["flagged"] if x["id"] not in selected_ids]
                        st.session_state["flash_msg"] = f"Cleaned {deleted_cnt} off-topic post(s) from {site['name']}!"
                        st.rerun()
            else:
                st.success("🎉 Clean! No off-topic or spam blog posts detected.")

            with st.expander(f"✅ View {len(relevant)} Relevant Posts"):
                st.dataframe(
                    [{"Title": r["title"], "Date": r["date"], "URL": r["url"], "AI Note": r["reason"]} for r in relevant],
                    use_container_width=True,
                    hide_index=True,
                    column_config={"URL": st.column_config.LinkColumn("Post", display_text="Open ↗")},
                )

# =========================================================
# PAGE 5: AI ACTIVITY FEED & DAILY BLOG TRACKER
# =========================================================
elif page == "📋 AI Activity Feed":
    st.markdown(
        "<div class='saas-header'>"
        "<div class='saas-header-title'>Daily Blog Tracker & AI Activity Feed</div>"
        "<div class='saas-header-sub'>Track daily blog post Pass/Failed status with links per website and export Excel (.xlsx) in one click</div>"
        "</div>",
        unsafe_allow_html=True,
    )

    logs_r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/logs", headers=GH_HEADERS, timeout=20)
    if logs_r.status_code == 200:
        files = sorted(
            [f["name"] for f in logs_r.json() if f["name"].startswith("actions_") and f["name"].endswith(".json")],
            reverse=True,
        )
        if files:
            all_logs_by_date = []
            for fname in files[:30]:
                r_txt, _ = gh_get_file(f"logs/{fname}")
                if r_txt:
                    dt_str = fname.replace("actions_", "").replace(".json", "")
                    all_logs_by_date.append((dt_str, json.loads(r_txt)))

            # --- SECTION A: DAILY BLOG POST TRACKER (PER WEBSITE) ---
            st.subheader("📅 Daily Blog Post Tracker (Per Website)")
            per_site_tracker, combined_tracker = build_blog_tracker_rows(all_logs_by_date, sites)

            comb_bytes, comb_ext, comb_mime = make_excel_or_csv(combined_tracker)
            st.download_button(
                label=f"📊 Download Combined Daily Blog Tracker ({comb_ext.upper()})",
                data=comb_bytes,
                file_name=f"daily_blog_tracker_all_sites.{comb_ext}",
                mime=comb_mime,
                type="primary",
            )

            for s in sites:
                sname = s["name"]
                s_rows = per_site_tracker.get(sname, [])
                pass_cnt = sum(1 for r in s_rows if "PASS" in r["Status"])
                fail_cnt = sum(1 for r in s_rows if "FAILED" in r["Status"])

                with st.container(border=True):
                    c_h, c_dl = st.columns([3, 1.3])
                    with c_h:
                        st.markdown(f"#### 🌐 {sname} (`{s['wp_url']}`)")
                        st.caption(f"✅ Published Days: **{pass_cnt}** &nbsp;|&nbsp; ❌ Failed Days: **{fail_cnt}** &nbsp;|&nbsp; Tracked Days: **{len(s_rows)}**")
                    with c_dl:
                        sb, se, sm = make_excel_or_csv(s_rows)
                        st.download_button(
                            label=f"📥 Download {sname} ({se.upper()})",
                            data=sb,
                            file_name=f"blog_tracker_{sname.lower().replace(' ', '_')}.{se}",
                            mime=sm,
                            use_container_width=True,
                            key=f"dl_blog_{sname}",
                        )

                    if s_rows:
                        st.dataframe(
                            s_rows,
                            use_container_width=True,
                            hide_index=True,
                            column_config={
                                "Blog Link": st.column_config.LinkColumn("Blog Link", display_text="Open Post ↗"),
                            },
                        )

            st.divider()

            # --- SECTION B: FULL DAILY EXECUTION LOGS ---
            st.subheader("🛠️ Detailed SEO Execution Logs")
            c_date, c_dl1, c_dl2 = st.columns([2, 1.2, 1.2])
            with c_date:
                selected_file = st.selectbox("Select Execution Date", files)

            sel_date = selected_file.replace("actions_", "").replace(".json", "")
            log_data = next((d for dt, d in all_logs_by_date if dt == sel_date), {})
            day_rows = flatten_log_rows(log_data)
            day_bytes, ext, mime = make_excel_or_csv(day_rows)

            with c_dl1:
                st.write("")
                st.download_button(
                    label=f"📥 Download Day Log ({ext.upper()})",
                    data=day_bytes,
                    file_name=f"seo_daily_{log_data.get('date', 'report')}.{ext}",
                    mime=mime,
                    use_container_width=True,
                )

            with c_dl2:
                st.write("")
                all_rows = []
                for _, d in all_logs_by_date:
                    all_rows.extend(flatten_log_rows(d))
                all_bytes, all_ext, all_mime = make_excel_or_csv(all_rows)
                st.download_button(
                    label=f"📊 Download All Logs ({all_ext.upper()})",
                    data=all_bytes,
                    file_name=f"seo_all_days_history.{all_ext}",
                    mime=all_mime,
                    use_container_width=True,
                )

            if log_data:
                for s_name, acts in log_data.get("sites", {}).items():
                    blogs = [a for a in acts if a.get("type") == "blog_published"]
                    links = [a for a in acts if a.get("type") == "internal_links_added"]
                    meta_updates = [a for a in acts if a.get("type") == "seo_meta_updated"]
                    alt_fixes = [a for a in acts if a.get("type") == "alt_text_fixed"]
                    heals = [a for a in acts if a.get("type") == "self_healed"]
                    wins = [a for a in acts if a.get("type") in ("seo_learned_win", "keyword_strategy_refreshed")]
                    broken_items = [a for a in acts if a.get("type") == "broken_links_found"]
                    warnings = [a for a in acts if a.get("type") in ("warning", "error")]

                    with st.container(border=True):
                        st.markdown(f"### 🌐 {s_name}")
                        m1, m2, m3, m4, m5 = st.columns(5)
                        m1.metric("Blogs Published", len(blogs))
                        m2.metric("Meta Optimized", len(meta_updates))
                        m3.metric("Internal Links", len(links))
                        m4.metric("Self-Healed", len(heals) + len(alt_fixes))
                        m5.metric("Warnings", len(warnings))

                        if wins:
                            for w in wins:
                                st.success(f"📈 **AI Optimization & Strategy:** {w.get('post_title', '')} — {w.get('detail')}")

                        if heals:
                            st.info("🩹 **Self-Healing Mistakes Fixed Automatically:**")
                            for h in heals:
                                st.write(f"- **{h.get('post_title')}**: {h.get('detail')} → [View]({h.get('url')})")

                        if blogs:
                            st.markdown("**📝 New SEO Blog Posts Published**")
                            st.dataframe(
                                [
                                    {
                                        "Title": b.get("post_title"),
                                        "Focus Keyword": b.get("focus_keyword"),
                                        "Image": "Featured + In-Post" if b.get("has_image") else "None",
                                        "URL": b.get("url"),
                                    }
                                    for b in blogs
                                ],
                                use_container_width=True,
                                hide_index=True,
                                column_config={"URL": st.column_config.LinkColumn("Post Link", display_text="Open Post ↗")},
                            )

                        if meta_updates:
                            st.markdown("**✍️ On-Page Title & Meta Optimizations**")
                            st.dataframe(
                                [
                                    {
                                        "Post": m.get("post_title", "")[:45],
                                        "Reason": m.get("reason", ""),
                                        "New SEO Title": m.get("new_seo_title", ""),
                                        "New Meta Description": m.get("new_meta_description", ""),
                                        "URL": m.get("url", ""),
                                    }
                                    for m in meta_updates
                                ],
                                use_container_width=True,
                                hide_index=True,
                                column_config={"URL": st.column_config.LinkColumn("Link", display_text="Open ↗")},
                            )

                        if links:
                            st.markdown("**🔗 Contextual Internal Links Added**")
                            for lk in links:
                                st.write(f"- {lk.get('post_title')} → [View Post]({lk.get('url')})")

                        if alt_fixes:
                            st.markdown("**🖼️ Image Alt Texts Generated**")
                            st.dataframe(
                                [{"Media ID": a.get("media_id"), "SEO Alt Text": a.get("alt_text")} for a in alt_fixes],
                                use_container_width=True,
                                hide_index=True,
                            )

                        if broken_items:
                            st.warning("🔗 **Broken Outbound Links Detected**")
                            for b in broken_items:
                                for lnk in b.get("links", []):
                                    st.write(f"- Post: {lnk.get('post')} → Broken: `{lnk.get('broken_url')}` ({lnk.get('status')})")

                        if warnings:
                            with st.expander(f"⚠️ View {len(warnings)} Warning(s)"):
                                for w in warnings:
                                    detail = w.get("detail", "")
                                    if "401" in detail or "rest_cannot_edit" in detail:
                                        st.error("🔑 **WordPress Auth Error (401):** Update the 24-character Application Password in 'Websites & Credentials' and verify WPCode snippet is Active.")
                                    elif "503" in detail:
                                        st.warning("⏳ **AI Capacity Spike (503):** Temporary Gemini load — automatic retry & fallback active.")
                                    else:
                                        st.write(f"- {detail}")
        else:
            st.info("No execution logs found yet. Trigger 'Run SEO Agent Now' from the sidebar.")
    else:
        st.info("Logs folder not found yet.")

# =========================================================
# PAGE 6: WEBSITES & CREDENTIALS
# =========================================================
elif page == "⚙️ Websites & Credentials":
    st.markdown(
        "<div class='saas-header'>"
        "<div class='saas-header-title'>Websites & Credentials Manager</div>"
        "<div class='saas-header-sub'>Securely add, edit, or remove WordPress websites. Panel password confirmation is required for all changes.</div>"
        "</div>",
        unsafe_allow_html=True,
    )

    for idx, s in enumerate(sites):
        with st.container(border=True):
            st.markdown(f"### {idx+1}. {s['name']} — [`{s['wp_url']}`]({s['wp_url']})")
            bp = s.get("brand_profile", {})
            has_mem = f"✅ {bp.get('location_country', 'Saved')}" if isinstance(bp, dict) and bp.get("what_we_do") else "⚠️ Not scanned yet"
            st.caption(
                f"WP User: `{s['wp_user']}`  ·  GSC: `{s['gsc_url']}`  ·  GA4: `{s['ga4_property_id']}`  ·  AI Brand Memory: {has_mem}"
            )

            col_e, col_d = st.columns(2)
            with col_e:
                with st.expander("✏️ Edit Credentials & Settings"):
                    with st.form(f"edit_form_{idx}"):
                        e_name = st.text_input("Website Name", value=s["name"])
                        e_url = st.text_input("WordPress URL", value=s["wp_url"])
                        e_user = st.text_input("WordPress Username / Email", value=s["wp_user"])
                        e_pass = st.text_input(
                            "New Application Password (leave blank to keep current)",
                            type="password",
                            placeholder="Paste 24-character Application Password if updating...",
                        )
                        e_gsc = st.text_input("Search Console URL", value=s["gsc_url"])
                        e_ga4 = st.text_input("GA4 Property ID", value=s["ga4_property_id"])
                        e_confirm = st.text_input("Confirm Panel Password to Save", type="password")
                        save_btn = st.form_submit_button("💾 Save & Sync Changes", type="primary")
                        if save_btn:
                            if e_confirm != PANEL_PASSWORD:
                                st.error("Incorrect Panel Password. Update cancelled.")
                            elif not all([e_name.strip(), e_url.strip(), e_user.strip(), e_gsc.strip(), e_ga4.strip()]):
                                st.error("All fields except New Application Password are required.")
                            else:
                                try:
                                    updated_entry = {
                                        "name": e_name.strip(),
                                        "wp_url": e_url.strip().rstrip("/"),
                                        "wp_user": e_user.strip(),
                                        "wp_app_pass": e_pass.strip() if e_pass.strip() else s["wp_app_pass"],
                                        "gsc_url": e_gsc.strip(),
                                        "ga4_property_id": e_ga4.strip(),
                                    }
                                    if "brand_profile" in s:
                                        updated_entry["brand_profile"] = s["brand_profile"]
                                    sites[idx] = updated_entry
                                    save_sites(sites, sync_secret=True)
                                    st.session_state.pop("health_cache", None)
                                    st.session_state["flash_msg"] = f"Updated '{e_name}' and synced to GitHub Secrets!"
                                    st.rerun()
                                except Exception as ex:
                                    st.error(f"Update failed: {ex}")

            with col_d:
                with st.expander("🗑️ Delete Website"):
                    with st.form(f"del_form_{idx}"):
                        st.warning(f"Confirm permanent removal of **{s['name']}** from automated SEO.")
                        d_confirm = st.text_input("Enter Panel Password to Confirm Delete", type="password")
                        del_btn = st.form_submit_button("Confirm Delete")
                        if del_btn:
                            if d_confirm != PANEL_PASSWORD:
                                st.error("Incorrect Panel Password. Deletion cancelled.")
                            elif len(sites) <= 1:
                                st.warning("At least 1 active website is required.")
                            else:
                                try:
                                    removed_name = s["name"]
                                    new_sites = [item for i, item in enumerate(sites) if i != idx]
                                    save_sites(new_sites, sync_secret=True)
                                    st.session_state.pop("health_cache", None)
                                    st.session_state["flash_msg"] = f"Removed '{removed_name}' and synced to GitHub Secrets!"
                                    st.rerun()
                                except Exception as ex:
                                    st.error(f"Delete failed: {ex}")

    st.write("")
    with st.expander("➕ Add New WordPress Website"):
        st.caption("Before adding, ensure Rank Math SEO, the WPCode REST Bridge snippet, and an Application Password are active on the new site.")
        with st.form("add_site_form"):
            n_name = st.text_input("Website Name (e.g., My Business Blog)")
            n_url = st.text_input("WordPress URL (e.g., https://example.com)")
            n_user = st.text_input("WordPress Username / Email")
            n_pass = st.text_input("WordPress Application Password", type="password")
            n_gsc = st.text_input("Search Console URL (e.g., sc-domain:example.com or https://example.com/)")
            n_ga4 = st.text_input("GA4 Property ID (digits only)")
            n_confirm = st.text_input("Confirm Panel Password to Add Website", type="password")
            submitted = st.form_submit_button("✅ Add Website", type="primary")
            if submitted:
                if n_confirm != PANEL_PASSWORD:
                    st.error("Incorrect Panel Password. Website was NOT added.")
                elif not all([n_name, n_url, n_user, n_pass, n_gsc, n_ga4]):
                    st.error("Please fill in all required fields.")
                else:
                    try:
                        sites.append({
                            "name": n_name.strip(),
                            "wp_url": n_url.strip().rstrip("/"),
                            "wp_user": n_user.strip(),
                            "wp_app_pass": n_pass.strip(),
                            "gsc_url": n_gsc.strip(),
                            "ga4_property_id": n_ga4.strip(),
                        })
                        save_sites(sites, sync_secret=True)
                        st.session_state.pop("health_cache", None)
                        st.session_state["flash_msg"] = f"Added '{n_name}' and synced to GitHub Actions!"
                        st.rerun()
                    except Exception as ex:
                        st.error(f"Save failed: {ex}")
