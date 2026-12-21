import os
import json
import time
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

st.set_page_config(page_title="SEO Command Center", page_icon="🚀", layout="wide")

st.markdown("""
<style>
    .block-container { padding-top: 1.5rem; padding-bottom: 2rem; max-width: 1200px; }
    .hero-banner {
        background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%);
        color: white;
        padding: 1.5rem 2rem;
        border-radius: 14px;
        margin-bottom: 1.5rem;
        box-shadow: 0 4px 14px rgba(0,0,0,0.12);
    }
    .hero-banner h1 { margin: 0; font-size: 1.8rem; color: #ffffff; }
    .hero-banner p { margin: 0.3rem 0 0; color: #cbd5e1; font-size: 0.95rem; }
</style>
""", unsafe_allow_html=True)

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
    col_l, col_m, col_r = st.columns([1, 1.4, 1])
    with col_m:
        st.markdown("<div class='hero-banner'><h1>🔐 SEO Command Center</h1><p>Apne automated WordPress SEO agent ko monitor aur manage karein</p></div>", unsafe_allow_html=True)
        pwd = st.text_input("Panel Password", type="password", placeholder="Password daalein...")
        if st.button("Unlock Panel", type="primary", use_container_width=True):
            if pwd == PANEL_PASSWORD:
                st.session_state["authenticated"] = True
                st.rerun()
            else:
                st.error("Galat password! Dubara try karein.")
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


def check_gemini():
    models = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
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
                return True, f"Working ({m})"
            if r.status_code in (429, 503, 404):
                continue
            return False, f"HTTP {r.status_code}"
        except Exception:
            continue
    return False, "AI server temporarily busy (503/404) — agent khud retry karega"


def check_wordpress(site):
    try:
        base = site["wp_url"].rstrip("/")
        token = base64.b64encode(f"{site['wp_user']}:{site['wp_app_pass']}".encode()).decode()
        headers = {
            "Authorization": f"Basic {token}",
            "X-WP-Auth": token,
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0",
        }
        me_r = requests.get(f"{base}/wp-json/wp/v2/users/me", headers=headers, timeout=20)
        if me_r.status_code != 200:
            return False, f"Login Failed (HTTP {me_r.status_code}) — Application Password check karein"
        user_name = me_r.json().get("name", site["wp_user"])

        r = requests.get(f"{base}/wp-json/wp/v2/posts?per_page=1&status=publish", headers=headers, timeout=20)
        if r.status_code != 200:
            return False, f"Posts read error (HTTP {r.status_code})"
        posts = r.json()
        if posts and "meta" in posts[0] and "rank_math_title" in posts[0]["meta"]:
            return True, f"Login OK ({user_name}) + Rank Math Active"
        return True, f"Login OK ({user_name}), par Rank Math snippet check karein"
    except Exception as e:
        return False, str(e)[:140]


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
            return True, f"{clicks} clicks | {impr} impr (7d)", clicks, impr
        return True, "Connected (0 clicks in 7d)", 0, 0
    except Exception as e:
        return False, str(e)[:140], 0, 0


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
            return True, f"0 users on {hostname} (Property total: {tot_u})", users, sessions
        return True, f"{users} users | {sessions} sessions (7d)", users, sessions
    except Exception as e:
        return False, str(e)[:140], 0, 0


sites, sites_sha, gh_sync_err = load_sites()

st.markdown(f"""
<div class="hero-banner">
    <h1>🚀 WordPress SEO Command Center</h1>
    <p>Auto SEO Agent + 3-Day Auto Blog + Weekly PDF &nbsp;|&nbsp; Active Websites: <b>{len(sites)}</b> &nbsp;|&nbsp; Repo: <code>{GITHUB_REPO}</code></p>
</div>
""", unsafe_allow_html=True)

if gh_sync_err:
    st.warning(f"⚠️ GitHub Sync Warning: `{gh_sync_err}`")

tab1, tab2, tab3 = st.tabs(["🩺 Health & Traffic Overview", "📋 Daily Work Report", "🌐 Websites & Controls"])

with tab1:
    c_btn, c_info = st.columns([1.2, 3])
    with c_btn:
        run_check = st.button("🔄 Check All Connections Now", type="primary", use_container_width=True)
    with c_info:
        st.caption("Live check karein ki AI, WordPress Login, GSC aur GA4 sab 100% connected hain ya nahi.")

    if run_check:
        with st.spinner("Sabhi connections aur traffic check ho rahe hain..."):
            ok_g, msg_g = check_gemini()
            site_results = []
            tot_clicks, tot_impr, tot_users = 0, 0, 0
            for s in sites:
                ok_wp, msg_wp = check_wordpress(s)
                ok_gsc, msg_gsc, cl, im = check_gsc(s)
                ok_ga, msg_ga, us, se = check_ga4(s)
                tot_clicks += cl
                tot_impr += im
                tot_users += us
                site_results.append((s, ok_wp, msg_wp, ok_gsc, msg_gsc, ok_ga, msg_ga))

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("🤖 Gemini AI", "Online ✅" if ok_g else "Issue ⚠️")
        k2.metric("🌐 Total Websites", f"{len(sites)} Active")
        k3.metric("👆 7d Google Clicks", f"{tot_clicks:,}", f"{tot_impr:,} impressions")
        k4.metric("👥 7d GA4 Users", f"{tot_users:,}")

        if ok_g:
            st.success(f"🤖 **Gemini AI Status:** {msg_g}")
        else:
            st.error(f"🤖 **Gemini AI Status:** {msg_g}")

        st.markdown("### 🌐 Website-wise Connection Status")
        for s, ok_wp, msg_wp, ok_gsc, msg_gsc, ok_ga, msg_ga in site_results:
            with st.container(border=True):
                st.markdown(f"#### {s['name']} — [`{s['wp_url']}`]({s['wp_url']})")
                c1, c2, c3 = st.columns(3)
                with c1:
                    if ok_wp:
                        st.success(f"**WordPress Login**\n\n{msg_wp}")
                    else:
                        st.error(f"**WordPress Login**\n\n{msg_wp}")
                with c2:
                    if ok_gsc:
                        st.success(f"**Search Console**\n\n{msg_gsc}")
                    else:
                        st.error(f"**Search Console**\n\n{msg_gsc}")
                with c3:
                    if ok_ga:
                        st.success(f"**GA4 Analytics**\n\n{msg_ga}")
                    else:
                        st.error(f"**GA4 Analytics**\n\n{msg_ga}")
    else:
        st.info("👆 Upar **Check All Connections Now** button dabayein!")

with tab2:
    st.subheader("📋 Daily Agent Work Summary")
    logs_r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/logs", headers=GH_HEADERS, timeout=20)
    if logs_r.status_code == 200:
        files = sorted(
            [f["name"] for f in logs_r.json() if f["name"].startswith("actions_") and f["name"].endswith(".json")],
            reverse=True,
        )
        if files:
            selected_file = st.selectbox("📅 Date Chunein:", files)
            raw_log, _ = gh_get_file(f"logs/{selected_file}")
            if raw_log:
                log_data = json.loads(raw_log)
                for s_name, acts in log_data.get("sites", {}).items():
                    blogs = [a for a in acts if a.get("type") == "blog_published"]
                    links = [a for a in acts if a.get("type") == "internal_links_added"]
                    meta_updates = [a for a in acts if a.get("type") == "seo_meta_updated"]
                    alt_fixes = [a for a in acts if a.get("type") == "alt_text_fixed"]
                    broken_items = [a for a in acts if a.get("type") == "broken_links_found"]
                    warnings = [a for a in acts if a.get("type") in ("warning", "error")]

                    with st.container(border=True):
                        st.markdown(f"### 🌐 {s_name}")
                        m1, m2, m3, m4, m5 = st.columns(5)
                        m1.metric("📝 Blogs Published", len(blogs))
                        m2.metric("✍️ Meta Updated", len(meta_updates))
                        m3.metric("🔗 Internal Links", len(links))
                        m4.metric("🖼️ Alt Text Fixed", len(alt_fixes))
                        m5.metric("⚠️ Warnings", len(warnings))

                        if blogs:
                            st.success("📝 **New SEO Blog Published:**")
                            for b in blogs:
                                st.write(f"- **{b.get('post_title')}** (Keyword: `{b.get('focus_keyword')}`) → [Open Post]({b.get('url')})")

                        if links:
                            st.info("🔗 **Internal Links Added:**")
                            for lk in links:
                                st.write(f"- {lk.get('post_title')} → [View]({lk.get('url')})")

                        if meta_updates:
                            st.markdown("**✅ SEO Title & Meta Updated:**")
                            st.dataframe(
                                [
                                    {
                                        "Post": m.get("post_title", "")[:45],
                                        "Reason": m.get("reason", ""),
                                        "New SEO Title": m.get("new_seo_title", ""),
                                        "New Meta Description": m.get("new_meta_description", ""),
                                    }
                                    for m in meta_updates
                                ],
                                use_container_width=True,
                                hide_index=True,
                            )

                        if alt_fixes:
                            st.markdown("**🖼️ Image Alt Texts Added:**")
                            st.dataframe(
                                [{"Media ID": a.get("media_id"), "Added Alt Text": a.get("alt_text")} for a in alt_fixes],
                                use_container_width=True,
                                hide_index=True,
                            )

                        if broken_items:
                            st.warning("🔗 **Broken Links Mile Hain:**")
                            for b in broken_items:
                                for lnk in b.get("links", []):
                                    st.write(f"- Post: {lnk.get('post')} → Broken: `{lnk.get('broken_url')}` ({lnk.get('status')})")

                        if warnings:
                            with st.expander(f"⚠️ {len(warnings)} Warning(s) Dekhein"):
                                for w in warnings:
                                    detail = w.get("detail", "")
                                    if "401" in detail or "rest_cannot_edit" in detail:
                                        st.error("🔑 **WordPress Edit Permission Error (401):** `SITES_CONFIG` mein 24-akshar wala Application Password check karein.")
                                    elif "503" in detail:
                                        st.warning("⏳ **AI Server Busy (503):** Gemini temporary busy tha — agle run mein retry ho jayega.")
                                    else:
                                        st.write(f"- {detail}")
        else:
            st.info("Abhi tak koi daily log file nahi mili.")
    else:
        st.info("Abhi `logs/` folder nahi mila.")

with tab3:
    c_left, c_right = st.columns([1.2, 1])

    with c_left:
        st.subheader("🌐 Connected Websites")
        for idx, s in enumerate(sites):
            with st.container(border=True):
                col_a, col_b = st.columns([4, 1])
                with col_a:
                    st.markdown(f"**{idx+1}. {s['name']}** — `{s['wp_url']}`")
                    st.caption(f"User: `{s['wp_user']}` | GSC: `{s['gsc_url']}` | GA4: `{s['ga4_property_id']}`")
                with col_b:
                    if st.button("🗑️ Remove", key=f"del_{idx}", use_container_width=True):
                        if len(sites) <= 1:
                            st.warning("Kam se kam 1 website zaroori hai.")
                        else:
                            try:
                                new_sites = [item for i, item in enumerate(sites) if i != idx]
                                save_sites(new_sites, sha=sites_sha, sync_secret=True)
                                st.success(f"{s['name']} remove ho gaya!")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Remove failed: {e}")

        with st.expander("➕ Nayi WordPress Website Add Karein"):
            st.caption("Nayi site par bhi pehle Rank Math, WPCode snippet aur Application Password bana lein.")
            with st.form("add_site_form"):
                n_name = st.text_input("Website Name (e.g. My Blog)")
                n_url = st.text_input("WordPress URL (e.g. https://example.com)")
                n_user = st.text_input("WordPress Username / Email")
                n_pass = st.text_input("WordPress Application Password", type="password")
                n_gsc = st.text_input("GSC URL (e.g. sc-domain:example.com ya https://example.com/)")
                n_ga4 = st.text_input("GA4 Property ID (numbers)")
                submitted = st.form_submit_button("✅ Save Website", type="primary")
                if submitted:
                    if not all([n_name, n_url, n_user, n_pass, n_gsc, n_ga4]):
                        st.error("Saare boxes bharein.")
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
                            save_sites(sites, sha=sites_sha, sync_secret=True)
                            st.success(f"{n_name} add ho gaya!")
                            st.rerun()
                        except Exception as e:
                            st.error(f"Save failed: {e}")

    with c_right:
        st.subheader("⚡ Manual Run Controls")
        with st.container(border=True):
            if st.button("🚀 Run Daily SEO Agent Now", type="primary", use_container_width=True):
                r = requests.post(
                    f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/daily_seo.yml/dispatches",
                    headers=GH_HEADERS,
                    json={"ref": "main"},
                    timeout=20,
                )
                if r.status_code == 204:
                    st.success("Daily SEO Agent chalu ho gaya hai! 1 minute baad Daily Work Report dekhein.")
                else:
                    st.error(f"Error: {r.status_code}")

            if st.button("📄 Send Weekly PDF Report Now", use_container_width=True):
                r = requests.post(
                    f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/weekly_report.yml/dispatches",
                    headers=GH_HEADERS,
                    json={"ref": "main"},
                    timeout=20,
                )
                if r.status_code == 204:
                    st.success("Weekly PDF Report start ho gayi hai! 1 minute mein Gmail check karein.")
                else:
                    st.error(f"Error: {r.status_code}")

        st.subheader("🕒 Recent Runs")
        runs_r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/actions/runs?per_page=6", headers=GH_HEADERS, timeout=20)
        if runs_r.status_code == 200:
            for run in runs_r.json().get("workflow_runs", []):
                icon = "✅" if run.get("conclusion") == "success" else ("🟡" if run.get("status") != "completed" else "❌")
                st.write(f"{icon} **{run['name']}** (#{run['run_number']}) — `{run.get('conclusion') or run['status']}`")
