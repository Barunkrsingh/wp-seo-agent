import os
import json
import glob
import smtplib
import requests
from urllib.parse import urlparse
from datetime import datetime, timedelta
from email.message import EmailMessage
from fpdf import FPDF
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from google.analytics.data_v1beta import BetaAnalyticsDataClient
from google.analytics.data_v1beta.types import (
    DateRange,
    Metric,
    FilterExpression,
    FilterExpressionList,
    Filter,
    RunReportRequest,
)

SITES_CONFIG = json.loads(os.environ["SITES_CONFIG"])
GOOGLE_OAUTH_INFO = json.loads(os.environ["GOOGLE_OAUTH_JSON"])
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
GMAIL_USER = os.environ["GMAIL_USER"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]
REPORT_EMAIL = os.environ["REPORT_EMAIL"]

os.makedirs("reports", exist_ok=True)


def get_google_creds():
    return Credentials(
        token=None,
        refresh_token=GOOGLE_OAUTH_INFO["refresh_token"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=GOOGLE_OAUTH_INFO["client_id"],
        client_secret=GOOGLE_OAUTH_INFO["client_secret"],
    )


def safe_str(text):
    return str(text).encode("latin-1", "replace").decode("latin-1")


def get_gsc_metrics(site):
    service = build("searchconsole", "v1", credentials=get_google_creds())

    end_curr = datetime.utcnow() - timedelta(days=3)
    start_curr = end_curr - timedelta(days=6)
    end_prev = start_curr - timedelta(days=1)
    start_prev = end_prev - timedelta(days=6)

    def query_totals(s, e):
        res = service.searchanalytics().query(
            siteUrl=site["gsc_url"],
            body={"startDate": s.strftime("%Y-%m-%d"), "endDate": e.strftime("%Y-%m-%d")}
        ).execute()
        rows = res.get("rows", [])
        if not rows:
            return {"clicks": 0, "impressions": 0, "ctr": 0.0, "position": 0.0}
        r = rows[0]
        return {
            "clicks": int(r.get("clicks", 0)),
            "impressions": int(r.get("impressions", 0)),
            "ctr": round(r.get("ctr", 0) * 100, 2),
            "position": round(r.get("position", 0), 1)
        }

    curr = query_totals(start_curr, end_curr)
    prev = query_totals(start_prev, end_prev)

    top_queries_res = service.searchanalytics().query(
        siteUrl=site["gsc_url"],
        body={
            "startDate": start_curr.strftime("%Y-%m-%d"),
            "endDate": end_curr.strftime("%Y-%m-%d"),
            "dimensions": ["query"],
            "rowLimit": 5
        }
    ).execute()
    top_queries = [
        {"query": r["keys"][0], "clicks": int(r["clicks"]), "impr": int(r["impressions"])}
        for r in top_queries_res.get("rows", [])
    ]

    return {
        "period": f"{start_curr.strftime('%d %b')} - {end_curr.strftime('%d %b')}",
        "current": curr,
        "previous": prev,
        "top_queries": top_queries
    }


def get_ga4_metrics(site):
    client = BetaAnalyticsDataClient(credentials=get_google_creds())
    prop = f"properties/{site['ga4_property_id']}"
    hostname = urlparse(site["wp_url"]).netloc.replace("www.", "")

    host_filter = FilterExpression(
        filter=Filter(
            field_name="hostName",
            string_filter=Filter.StringFilter(
                match_type=Filter.StringFilter.MatchType.CONTAINS,
                value=hostname
            )
        )
    )

    organic_filter = FilterExpression(
        filter=Filter(
            field_name="sessionDefaultChannelGroup",
            string_filter=Filter.StringFilter(value="Organic Search")
        )
    )

    def run_ga(start_days_ago, end_days_ago):
        req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date=f"{start_days_ago}daysAgo", end_date=f"{end_days_ago}daysAgo")],
            dimension_filter=host_filter,
            metrics=[
                Metric(name="activeUsers"),
                Metric(name="sessions"),
                Metric(name="screenPageViews")
            ]
        )
        res = client.run_report(req)
        if not res.rows:
            return {"users": 0, "sessions": 0, "pageviews": 0}
        return {
            "users": sum(int(r.metric_values[0].value) for r in res.rows),
            "sessions": sum(int(r.metric_values[1].value) for r in res.rows),
            "pageviews": sum(int(r.metric_values[2].value) for r in res.rows),
        }

    def run_organic(start_days_ago, end_days_ago):
        req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date=f"{start_days_ago}daysAgo", end_date=f"{end_days_ago}daysAgo")],
            dimension_filter=FilterExpression(
                and_group=FilterExpressionList(expressions=[host_filter, organic_filter])
            ),
            metrics=[Metric(name="sessions")]
        )
        res = client.run_report(req)
        return sum(int(r.metric_values[0].value) for r in res.rows) if res.rows else 0

    curr = run_ga(7, 1)
    prev = run_ga(14, 8)
    curr["organic_sessions"] = run_organic(7, 1)
    prev["organic_sessions"] = run_organic(14, 8)
    return {"current": curr, "previous": prev}


def load_weekly_actions(site_name):
    cutoff = datetime.utcnow() - timedelta(days=7)
    actions = []
    for path in sorted(glob.glob("logs/actions_*.json")):
        date_part = os.path.basename(path).replace("actions_", "").replace(".json", "")
        try:
            dt = datetime.strptime(date_part, "%Y-%m-%d")
        except ValueError:
            continue
        if dt >= cutoff:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                for act in data.get("sites", {}).get(site_name, []):
                    act["date"] = date_part
                    actions.append(act)
    return actions


def get_ai_summary(site_name, gsc, ga4, actions):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    prompt = f"""
Summarize this weekly SEO report for '{site_name}' in 4 crisp, practical bullet points (clear simple English).
Mention traffic/click growth or decline, what the agent did, and 1 priority focus for next week.
GSC: {json.dumps(gsc)}
GA4: {json.dumps(ga4)}
Agent Actions Count: {len(actions)}
"""
    try:
        r = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=30)
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception:
        return "Summary unavailable this week."


def pct_change(curr, prev):
    if prev == 0:
        return "+100%" if curr > 0 else "0%"
    diff = ((curr - prev) / prev) * 100
    sign = "+" if diff >= 0 else ""
    return f"{sign}{diff:.1f}%"


def build_pdf(report_data, pdf_path):
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    use_unicode = os.path.exists(font_path)
    if use_unicode:
        pdf.add_font("DejaVu", "", font_path)
        pdf.add_font("DejaVu", "B", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
        font_family = "DejaVu"
    else:
        font_family = "Helvetica"

    def txt(s):
        return str(s) if use_unicode else safe_str(s)

    pdf.add_page()
    pdf.set_font(font_family, "B", 18)
    pdf.cell(0, 12, txt("Weekly Automated SEO Performance Report"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(font_family, "", 10)
    pdf.cell(0, 7, txt(f"Generated on: {datetime.utcnow().strftime('%d %B %Y')} (UTC)"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    for site_rep in report_data:
        pdf.set_fill_color(235, 243, 255)
        pdf.set_font(font_family, "B", 14)
        pdf.cell(0, 10, txt(f"Website: {site_rep['name']} ({site_rep['url']})"), fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)

        gsc = site_rep["gsc"]
        ga4 = site_rep["ga4"]
        c_gsc, p_gsc = gsc["current"], gsc["previous"]
        c_ga, p_ga = ga4["current"], ga4["previous"]

        pdf.set_font(font_family, "B", 11)
        pdf.cell(0, 8, txt(f"1. Google Search Console ({gsc['period']} vs Previous 7 Days)"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(font_family, "", 10)
        pdf.cell(0, 6, txt(f"- Total Clicks: {c_gsc['clicks']} (Prev: {p_gsc['clicks']} | Growth: {pct_change(c_gsc['clicks'], p_gsc['clicks'])})"), new_x="LMARGIN", new_y="NEXT")
        pdf.cell(0, 6, txt(f"- Impressions: {c_gsc['impressions']} (Prev: {p_gsc['impressions']} | Growth: {pct_change(c_gsc['impressions'], p_gsc['impressions'])})"), new_x="LMARGIN", new_y="NEXT")
        pdf.cell(0, 6, txt(f"- Avg CTR: {c_gsc['ctr']}% (Prev: {p_gsc['ctr']}%) | Avg Position: {c_gsc['position']} (Prev: {p_gsc['position']})"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)

        pdf.set_font(font_family, "B", 11)
        pdf.cell(0, 8, txt("2. Google Analytics 4 (Last 7 Days vs Previous 7 Days)"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(font_family, "", 10)
        pdf.cell(0, 6, txt(f"- Active Users: {c_ga['users']} (Prev: {p_ga['users']} | {pct_change(c_ga['users'], p_ga['users'])})"), new_x="LMARGIN", new_y="NEXT")
        pdf.cell(0, 6, txt(f"- Total Sessions: {c_ga['sessions']} | Organic Search Sessions: {c_ga['organic_sessions']} (Prev: {p_ga['organic_sessions']})"), new_x="LMARGIN", new_y="NEXT")
        pdf.cell(0, 6, txt(f"- Pageviews: {c_ga['pageviews']} (Prev: {p_ga['pageviews']})"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)

        if gsc["top_queries"]:
            pdf.set_font(font_family, "B", 11)
            pdf.cell(0, 8, txt("3. Top Search Keywords This Week"), new_x="LMARGIN", new_y="NEXT")
            pdf.set_font(font_family, "", 9)
            for q in gsc["top_queries"]:
                pdf.cell(0, 6, txt(f"  * {q['query']} -> {q['clicks']} clicks, {q['impr']} impressions"), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(2)

        pdf.set_font(font_family, "B", 11)
        pdf.cell(0, 8, txt(f"4. SEO Agent Work Log ({len(site_rep['actions'])} actions this week)"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(font_family, "", 9)
        if not site_rep["actions"]:
            pdf.cell(0, 6, txt("  * No changes required this week."), new_x="LMARGIN", new_y="NEXT")
        else:
            for act in site_rep["actions"][:15]:
                atype = act.get("type", "")
                if atype == "seo_meta_updated":
                    line = f"[{act['date']}] Optimized Meta/Title: {act.get('post_title', '')[:50]} ({act.get('reason', '')})"
                elif atype == "alt_text_fixed":
                    line = f"[{act['date']}] Added Alt Text (Media #{act.get('media_id')}): {act.get('alt_text', '')[:55]}"
                elif atype == "broken_links_found":
                    line = f"[{act['date']}] Found {act.get('count')} broken link(s)"
                else:
                    line = f"[{act['date']}] {atype}: {act.get('detail', '')[:70]}"
                pdf.multi_cell(0, 5, txt(f"  * {line}"))
        pdf.ln(2)

        pdf.set_font(font_family, "B", 11)
        pdf.cell(0, 8, txt("5. AI Weekly Insights & Next Week Focus"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(font_family, "", 9)
        pdf.multi_cell(0, 5, txt(site_rep["ai_summary"]))
        pdf.ln(6)

    pdf.output(pdf_path)


def send_email(pdf_path):
    msg = EmailMessage()
    msg["Subject"] = f"Weekly SEO Report - {datetime.utcnow().strftime('%d %b %Y')}"
    msg["From"] = GMAIL_USER
    msg["To"] = REPORT_EMAIL
    msg.set_content("Namaste! Is email ke saath aapki dono WordPress websites ki Weekly SEO Performance PDF Report attached hai.")

    with open(pdf_path, "rb") as f:
        msg.add_attachment(f.read(), maintype="application", subtype="pdf", filename=os.path.basename(pdf_path))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        smtp.send_message(msg)


def main():
    report_data = []
    for site in SITES_CONFIG:
        gsc = get_gsc_metrics(site)
        ga4 = get_ga4_metrics(site)
        actions = load_weekly_actions(site["name"])
        ai_summary = get_ai_summary(site["name"], gsc, ga4, actions)
        report_data.append({
            "name": site["name"],
            "url": site["wp_url"],
            "gsc": gsc,
            "ga4": ga4,
            "actions": actions,
            "ai_summary": ai_summary
        })

    pdf_path = f"reports/weekly_seo_report_{datetime.utcnow().strftime('%Y-%m-%d')}.pdf"
    build_pdf(report_data, pdf_path)
    send_email(pdf_path)
    print(f"Report generated and emailed: {pdf_path}")


if __name__ == "__main__":
    main()
