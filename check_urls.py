import os, json, smtplib, requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

KST = timezone(timedelta(hours=9))
TODAY_STR = datetime.now(KST).strftime("%Y-%m-%d")
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

GMAIL_USER = os.environ.get("GMAIL_USER")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD")
RECEIVER_EMAIL = os.environ.get("RECEIVER_EMAIL", GMAIL_USER)

def check_url(center):
    url = center.get("notice_url") or center.get("homepage") or ""
    if not url.startswith("http"):
        return center["name"], "NO_URL", url
    try:
        res = requests.get(url, headers=HEADERS, timeout=8, allow_redirects=True)
        if res.status_code < 400:
            return center["name"], "OK", url
        return center["name"], f"HTTP_{res.status_code}", url
    except Exception:
        return center["name"], "ERROR", url

def send_report(broken_list, total_checked):
    if not (GMAIL_USER and GMAIL_APP_PASSWORD):
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"[노인복지 채용알림] {TODAY_STR} 반기별 URL 점검 결과 (오류 {len(broken_list)}건)"
    msg["From"] = GMAIL_USER
    msg["To"] = RECEIVER_EMAIL

    rows = "".join(
        f"<tr><td style='border:1px solid #ddd;padding:6px;'>{name}</td>"
        f"<td style='border:1px solid #ddd;padding:6px;'>{status}</td>"
        f"<td style='border:1px solid #ddd;padding:6px;'><a href='{url}'>{url}</a></td></tr>"
        for name, status, url in broken_list
    )
    html = f"""
    <html><body style="font-family:sans-serif;">
      <h3>🔧 {TODAY_STR} 반기별 기관 URL 점검 리포트</h3>
      <p>점검 대상: <strong>{total_checked}개 기관</strong> / 접속 오류(비정상): <strong>{len(broken_list)}건</strong></p>
      <p style="font-size:12px;color:#64748b;">오류가 발생한 기관은 centers.json에서 <code>url_ok: false</code>로 표시되어 크롤링 시 자동으로 건너뜁니다.</p>
      <table style="border-collapse:collapse;width:100%;font-size:13px;">
        <thead><tr style="background:#f1f5f9;">
          <th style="border:1px solid #ddd;padding:6px;">기관명</th>
          <th style="border:1px solid #ddd;padding:6px;">상태</th>
          <th style="border:1px solid #ddd;padding:6px;">기존 URL</th>
        </tr></thead>
        <tbody>{rows or "<tr><td colspan='3' style='padding:10px;text-align:center;'>모든 URL이 정상입니다.</td></tr>"}</tbody>
      </table>
    </body></html>
    """
    msg.attach(MIMEText(html, "html"))
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_USER, RECEIVER_EMAIL, msg.as_string())
        print(f"✅ URL 점검 리포트 이메일 발송 완료 (오류 {len(broken_list)}건)")
    except Exception as e:
        print(f"❌ 이메일 발송 실패: {e}")

def main():
    with open("centers.json", "r", encoding="utf-8") as f:
        centers = json.load(f)

    active = [c for c in centers if (c.get("notice_url") or c.get("homepage") or "").startswith("http")]
    results = {}
    broken_list = []

    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = {executor.submit(check_url, c): c for c in active}
        for future in as_completed(futures):
            name, status, url = future.result()
            results[name] = status
            if status != "OK":
                broken_list.append((name, status, url))

    for c in centers:
        if c["name"] in results:
            c["url_ok"] = (results[c["name"]] == "OK")

    with open("centers.json", "w", encoding="utf-8") as f:
        json.dump(centers, f, ensure_ascii=False, indent=2)

    print(f"💾 점검 완료: 총 {len(active)}곳 중 오류 {len(broken_list)}건")
    send_report(broken_list, len(active))

if __name__ == "__main__":
    main()
