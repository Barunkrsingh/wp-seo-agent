import os
import json
import base64
import socket
import hashlib
import requests
import streamlit as st
import urllib3.util.connection as urllib3_cn
from datetime import datetime, timedelta
from urllib.parse import urlparse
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

st.set_page_config(page_title="WordPress SEO Agent Panel", page_icon="🚀", layout="wide")

# --- Secrets ---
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

# --- Login Gate ---
if "authenticated" not in st.session_state:
    st.session_state["authenticated"] = False

if not st.session_state["authenticated"]:
    st.title("🔐 WordPress SEO Control Panel")
    pwd = st.text_input("Apna Panel Password daalein:", type="password")
    if st.button("Login"):
        if pwd == PANEL_PASSWORD:
            st.session_state["authenticated"] = True
            st.rerun()
        else:
            st.error("Galat password! Dubara try karein.")
    st.stop()


# --- Encryption & GitHub Helpers ---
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
        save_sites(INITIAL_SITES, sha=None, sync_secret=False)
        _, new_sha = gh_get_file("config/sites.enc")
        return INITIAL_SITES, new_sha, None
    except Exception as e:
        return INITIAL_SITES, None, str(e)


def save_sites(sites_list, sha=None, sync_secret=True):
    box = get_secret_box()
    raw = json.dumps(sites_list, indent=2)
    enc_b64 = base64.b64encode(box.encrypt(raw.encode("utf-8"))).decode("utf-8")
    gh_put_file("config/sites.enc", enc_b64, "chore: update encrypted sites config", sha=sha)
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


# --- Health Check Functions ---
def check_gemini():
    try:
        url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
        r = requests.post(
            url,
            headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
            json={"contents": [{"parts": [{"text": "Reply with just: OK"}]}]},
            timeout=20,
        )
        if r.ok:
            return True, "Gemini-3.5-flash-lite API working"
        return False, f"HTTP {r.status_code}: {r.text[:150]}"
    except Exception as e:
        return False, str(e)


def check_wordpress(site):
    try:
        base = site["wp_url"].rstrip("/")
        token = base64.b64encode(f"{site['wp_user']}:{site['wp_app_pass']}".encode()).decode()
        headers = {
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0",
        }
        r = requests.get(f"{base}/wp-json/wp/v2/posts?per_page=1&status=publish", headers=headers, timeout=20)
        if r.status_code != 200:
            return False, f"WP HTTP {r.status_code}"
        posts = r.json()
        if posts and "meta" in posts[0] and "rank_math_title" in posts[0]["meta"]:
            return True, "Connected + Rank Math Bridge Active"
        return True, "Connected (Warning: Rank Math meta field not visible — check WPCode snippet)"
    except Exception as e:
        return False, str(e)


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
            return True, f"Connected (Last 7d: {clicks} clicks, {impr} impressions)"
        return True, "Connected (0 clicks/impr in last 7d)"
    except Exception as e:
        return False, str(e)[:180]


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
        return True, f"Connected (Last 7d: {users} users, {sessions} sessions)"
    except Exception as e:
        return False, str(e)[:180]


# --- Load Current Sites ---
sites, sites_sha, gh_sync_err = load_sites()

st.title("🚀 Automated WordPress SEO Control Panel")
st.caption(f"Connected GitHub Repo: `{GITHUB_REPO}` | Total Websites: **{len(sites)}**")

if gh_sync_err:
    st.warning(f"⚠️ GitHub Sync Warning (Add/Remove ke liye token permissions check karein): `{gh_sync_err}`")

tab1, tab2, tab3 = st.tabs(["🩺 System Health & Status", "🌐 Websites Manager (Add / Remove)", "📋 Daily Logs & Manual Run"])

with tab1:
    st.subheader("Live Connection & API Health Check")
    if st.button("🔄 Check All Connections Now", type="primary"):
        with st.spinner("Sabhi connections check ho rahe hain..."):
            ok_g, msg_g = check_gemini()
            if ok_g:
                st.success(f"🟢 **Gemini AI:** {msg_g}")
            else:
                st.error(f"🔴 **Gemini AI:** {msg_g}")

            st.divider()
            for s in sites:
                st.markdown(f"### 🌐 {s['name']} (`{s['wp_url']}`)")
                c1, c2, c3 = st.columns(3)
                ok_wp, msg_wp = check_wordpress(s)
                ok_gsc, msg_gsc = check_gsc(s)
                ok_ga, msg_ga = check_ga4(s)

                with c1:
                    if ok_wp:
                        st.success(f"🟢 **WordPress:** {msg_wp}")
                    else:
                        st.error(f"🔴 **WordPress:** {msg_wp}")
                with c2:
                    if ok_gsc:
                        st.success(f"🟢 **Search Console:** {msg_gsc}")
                    else:
                        st.error(f"🔴 **Search Console:** {msg_gsc}")
                with c3:
                    if ok_ga:
                        st.success(f"🟢 **GA4 Analytics:** {msg_ga}")
                    else:
                        st.error(f"🔴 **GA4 Analytics:** {msg_ga}")
    else:
        st.info("Upar **Check All Connections Now** button dabakar dekhein ki AI, WordPress, GSC aur GA4 sab sahi chal rahe hain ya nahi.")

with tab2:
    st.subheader("Added WordPress Websites")
    for idx, s in enumerate(sites):
        col_a, col_b = st.columns([4, 1])
        with col_a:
            st.markdown(
                f"**{idx+1}. {s['name']}** — `{s['wp_url']}`  \n"
                f"User: `{s['wp_user']}` | GSC: `{s['gsc_url']}` | GA4 ID: `{s['ga4_property_id']}`"
            )
        with col_b:
            if st.button("🗑️ Remove", key=f"del_{idx}"):
                if len(sites) <= 1:
                    st.warning("Kam se kam 1 website rehna zaroori hai.")
                else:
                    try:
                        new_sites = [item for i, item in enumerate(sites) if i != idx]
                        save_sites(new_sites, sha=sites_sha, sync_secret=True)
                        st.success(f"{s['name']} hata diya gaya aur GitHub Secret update ho gaya!")
                        st.rerun()
                    except Exception as e:
                        st.error(f"Remove failed: {e}")
        st.divider()

    st.subheader("➕ Nayi WordPress Website Add Karein")
    st.caption("Dhyan rahe: Nayi site par bhi Rank Math, WPCode snippet aur Application Password pehle bana lein.")
    with st.form("add_site_form"):
        n_name = st.text_input("Website Name (e.g. My Blog)")
        n_url = st.text_input("WordPress URL (e.g. https://example.com)")
        n_user = st.text_input("WordPress Username / Email")
        n_pass = st.text_input("WordPress Application Password", type="password")
        n_gsc = st.text_input("GSC URL (e.g. sc-domain:example.com ya https://example.com/)")
        n_ga4 = st.text_input("GA4 Property ID (sirf numbers)")
        submitted = st.form_submit_button("✅ Save Website")
        if submitted:
            if not all([n_name, n_url, n_user, n_pass, n_gsc, n_ga4]):
                st.error("Kripya saare boxes bharein.")
            else:
                try:
                    new_site = {
                        "name": n_name.strip(),
                        "wp_url": n_url.strip().rstrip("/"),
                        "wp_user": n_user.strip(),
                        "wp_app_pass": n_pass.strip(),
                        "gsc_url": n_gsc.strip(),
                        "ga4_property_id": n_ga4.strip(),
                    }
                    sites.append(new_site)
                    save_sites(sites, sha=sites_sha, sync_secret=True)
                    st.success(f"{n_name} add ho gaya aur GitHub Actions mein update ho gaya!")
                    st.rerun()
                except Exception as e:
                    st.error(f"Save failed: {e}")

with tab3:
    st.subheader("Manual Controls (Abhi Chalayein)")
    b1, b2 = st.columns(2)
    with b1:
        if st.button("🚀 Run Daily SEO Agent Now"):
            r = requests.post(
                f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/daily_seo.yml/dispatches",
                headers=GH_HEADERS,
                json={"ref": "main"},
                timeout=20,
            )
            if r.status_code == 204:
                st.success("Daily SEO Agent start ho gaya hai! 1 minute baad neeche status refresh karein.")
            else:
                st.error(f"Error: {r.status_code} - {r.text}")
    with b2:
        if st.button("📄 Send Weekly PDF Report Now"):
            r = requests.post(
                f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/weekly_report.yml/dispatches",
                headers=GH_HEADERS,
                json={"ref": "main"},
                timeout=20,
            )
            if r.status_code == 204:
                st.success("Weekly PDF Report start ho gayi hai! 1 minute mein email check karein.")
            else:
                st.error(f"Error: {r.status_code} - {r.text}")

    st.divider()
    st.subheader("Recent Automation Runs (GitHub Actions)")
    runs_r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs?per_page=8", headers=GH_HEADERS, timeout=20)
    if runs_r.status_code == 200:
        for run in runs_r.json().get("workflow_runs", []):
            icon = "✅" if run.get("conclusion") == "success" else ("🟡" if run.get("status") != "completed" else "❌")
            st.write(f"{icon} **{run['name']}** (#{run['run_number']}) — Status: `{run['status']}` | Result: `{run.get('conclusion')}` | Time: `{run['created_at']}`")
    else:
        st.warning(f"Actions runs load nahi hue: HTTP {runs_r.status_code}")

    st.divider()
    st.subheader("Daily SEO Work Logs")
    logs_r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/logs", headers=GH_HEADERS, timeout=20)
    if logs_r.status_code == 200:
        files = sorted(
            [f["name"] for f in logs_r.json() if f["name"].startswith("actions_") and f["name"].endswith(".json")],
            reverse=True,
        )
        if files:
            selected_file = st.selectbox("Date chunein:", files)
            raw_log, _ = gh_get_file(f"logs/{selected_file}")
            if raw_log:
                log_data = json.loads(raw_log)
                for s_name, acts in log_data.get("sites", {}).items():
                    st.markdown(f"#### 🌐 {s_name} ({len(acts)} items)")
                    if not acts:
                        st.write("Koi change ya error nahi.")
                    else:
                        st.json(acts)
        else:
            st.info("Abhi tak koi daily log file nahi mili.")
    else:
        st.info("Logs load nahi hue (ya abhi `logs/` folder nahi bana hai).")
