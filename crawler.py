import os, json, smtplib, requests
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from google import genai
from google.genai import types
from pydantic import BaseModel

KST = timezone(timedelta(hours=9))
TODAY_STR = datetime.now(KST).strftime("%Y-%m-%d")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GMAIL_USER = os.environ.get("GMAIL_USER")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD")
RECEIVER_EMAIL = os.environ.get("RECEIVER_EMAIL", GMAIL_USER)

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

SEARCH_KEYWORDS = ["생활지원사", "채용", "요양보호사", "사회복지사", "간호조무사", "전담사회복지사", "돌봄", "구인"]

class JobInfo(BaseModel):
    is_relevant_job: bool
    category: str
    start_date: str
    end_date: str
    doc_result_date: str
    final_result_date: str
    join_date: str

def load_json(filepath, default):
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    return default

def save_json(filepath, data):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def is_past_date(date_str, offset_days=0):
    if not date_str:
        return False
    try:
        target = datetime.strptime(date_str, "%Y-%m-%d").date() + timedelta(days=offset_days)
        return datetime.now(KST).date() > target
    except ValueError:
        return False

def analyze_post_with_ai(title, post_url):
    fallback_cat = "생활지원사" if "생활지원사" in title else "기타"
    empty = {
        "is_relevant_job": True,
        "category": fallback_cat,
        "start_date": "", "end_date": "",
        "doc_result_date": "", "final_result_date": "", "join_date": ""
    }
    if not client:
        return empty

    try:
        res = requests.get(post_url, headers=HEADERS, timeout=12)
        res.encoding = res.apparent_encoding
        soup = BeautifulSoup(res.text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer"]):
            tag.decompose()
        body_text = soup.get_text(separator="\n", strip=True)[:5000]

        prompt = f"""
        다음은 노인복지시설 홈페이지 게시글('{title}')의 본문과 이미지입니다.
        1. is_relevant_job: 노인복지 관련 인력 채용(생활지원사, 요양보호사, 사회복지사, 간호조무사, 방문요양, 돌봄인력, 조리원, 운전원 등) 공고면 true, 단순 행사/입찰/교육/홍보글이면 false.
        2. category: '생활지원사'(또는 전담사회복지사) 채용이면 "생활지원사", 그 외 요양보호사 등 유사·기타 직종 채용이면 "기타".
        3. 아래 5개 일정을 'YYYY-MM-DD' 형식으로 추출하되, 본문이나 이미지에서 명확히 확인되지 않는 항목은 추측하지 말고 반드시 빈 문자열("")로 반환하세요. (연도 생략 시 {datetime.now(KST).year}년 적용)
           - start_date: 채용공고 시작일
           - end_date: 채용공고 마감일
           - doc_result_date: 서류발표일
           - final_result_date: 최종발표일
           - join_date: 입사일(근무시작일)

        [본문]
        {body_text}
        """
        contents = [prompt]
        img_count = 0
        for img in soup.find_all("img"):
            if img_count >= 2:
                break
            src = img.get("src")
            if not src or any(s in src.lower() for s in ["icon", "logo", "btn", "blank", "common"]):
                continue
            try:
                img_res = requests.get(urljoin(post_url, src), headers=HEADERS, timeout=8)
                if img_res.status_code == 200 and len(img_res.content) > 15000:
                    mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
                    if mime in ["image/jpeg", "image/png", "image/webp"]:
                        contents.append(types.Part.from_bytes(data=img_res.content, mime_type=mime))
                        img_count += 1
            except Exception:
                continue

        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=JobInfo,
                temperature=0.0,
            ),
        )
        return json.loads(response.text)
    except Exception as e:
        print(f"[AI 분석 건너뜀] {post_url}: {e}")
        return empty

def crawl_center(center):
    target_url = center.get("notice_url") or center.get("homepage")
    if not target_url or not target_url.startswith("http"):
        return []
    found = []
    try:
        res = requests.get(target_url, headers=HEADERS, timeout=10)
        res.encoding = res.apparent_encoding
        soup = BeautifulSoup(res.text, "html.parser")
        for a in soup.find_all("a", href=True):
            title = a.get_text(" ", strip=True)
            if len(title) >= 4 and any(kw in title for kw in SEARCH_KEYWORDS):
                post_url = urljoin(target_url, a["href"])
                if post_url.startswith("http"):
                    found.append({"title": title, "url": post_url})
    except Exception:
        pass
    return list({p["url"]: p for p in found}.values())

def send_email(new_items):
    if not (GMAIL_USER and GMAIL_APP_PASSWORD and new_items):
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"[노인복지 채용알림] {TODAY_STR} 신규 공고 {len(new_items)}건"
    msg["From"] = GMAIL_USER
    msg["To"] = RECEIVER_EMAIL

    rows = ""
    for item in new_items:
        badge_color = "#1d4ed8" if item["category"] == "생활지원사" else "#475569"
        rows += f"""
        <tr>
            <td style="border:1px solid #ddd;padding:8px;"><span style="background:{badge_color};color:#fff;padding:2px 6px;border-radius:4px;font-size:12px;">{item['category']}</span></td>
            <td style="border:1px solid #ddd;padding:8px;">{item['center_name']}<br><small>({item['address']})</small></td>
            <td style="border:1px solid #ddd;padding:8px;"><a href="{item['url']}">{item['title']}</a></td>
            <td style="border:1px solid #ddd;padding:8px;">{item['start_date']} ~ {item['end_date']}</td>
            <td style="border:1px solid #ddd;padding:8px;">서류: {item['doc_result_date']}<br>최종: {item['final_result_date']}</td>
            <td style="border:1px solid #ddd;padding:8px;">{item['join_date']}</td>
        </tr>
        """
    html = f"""
    <html><body style="font-family:sans-serif;">
        <h3>📅 {TODAY_STR} 신규 노인복지 채용공고 알림 ({len(new_items)}건)</h3>
        <table style="border-collapse:collapse;width:100%;font-size:13px;">
            <thead><tr style="background:#f1f5f9;">
                <th style="border:1px solid #ddd;padding:8px;">분류</th>
                <th style="border:1px solid #ddd;padding:8px;">기관명 (위치)</th>
                <th style="border:1px solid #ddd;padding:8px;">공고 제목</th>
                <th style="border:1px solid #ddd;padding:8px;">접수기간</th>
                <th style="border:1px solid #ddd;padding:8px;">발표일</th>
                <th style="border:1px solid #ddd;padding:8px;">입사일</th>
            </tr></thead>
            <tbody>{rows}</tbody>
        </table>
    </body></html>
    """
    msg.attach(MIMEText(html, "html"))
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_USER, RECEIVER_EMAIL, msg.as_string())
        print(f"✅ 이메일 발송 완료 ({len(new_items)}건)")
    except Exception as e:
        print(f"❌ 이메일 발송 실패: {e}")

def main():
    centers = load_json("centers.json", [])
    existing = load_json("data.json", {"updated_at": "", "centers": {}})
    saved_centers = existing.get("centers", {})
    new_notifications = []

    for center in centers:
        c_name = center["name"]
        if c_name not in saved_centers:
            saved_centers[c_name] = {
                "name": c_name,
                "type": center.get("type", ""),
                "homepage": center.get("homepage", ""),
                "address": center.get("address", ""),
                "jobs": []
            }
        else:
            saved_centers[c_name]["homepage"] = center.get("homepage", "")

        valid_jobs, existing_urls = [], set()
        for job in saved_centers[c_name]["jobs"]:
            if job.get("join_date") and is_past_date(job["join_date"]):
                continue
            if not job.get("join_date") and job.get("end_date") and is_past_date(job["end_date"], 30):
                continue
            valid_jobs.append(job)
            existing_urls.add(job["url"])

        for post in crawl_center(center):
            if post["url"] in existing_urls:
                continue
            info = analyze_post_with_ai(post["title"], post["url"])
            if not info.get("is_relevant_job", True):
                continue
            if info.get("join_date") and is_past_date(info["join_date"]):
                continue

            entry = {
                "category": info.get("category", "기타"),
                "title": post["title"],
                "start_date": info.get("start_date", ""),
                "end_date": info.get("end_date", ""),
                "doc_result_date": info.get("doc_result_date", ""),
                "final_result_date": info.get("final_result_date", ""),
                "join_date": info.get("join_date", ""),
                "url": post["url"]
            }
            valid_jobs.append(entry)
            existing_urls.add(post["url"])
            new_notifications.append({"center_name": c_name, "address": center["address"], **entry})

        saved_centers[c_name]["jobs"] = valid_jobs

    save_json("data.json", {
        "updated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
        "centers": saved_centers
    })
    send_email(new_notifications)

if __name__ == "__main__":
    main()
