import os, json, time, smtplib, requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse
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

# 403 차단 우회를 위한 일반 크롬 브라우저 전체 헤더
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

SEARCH_KEYWORDS = ["생활지원사", "사회복지사", "전담사회복지사", "노인맞춤돌봄", "맞춤돌봄", "채용", "구인", "모집"]
BOARD_MENU_KEYWORDS = ["채용정보", "채용공고", "채용안내", "인재채용", "구인공고", "직원채용", "알림마당", "소통공간", "공지사항"]
IGNORE_TITLE_WORDS = ["등급신청", "비용안내", "이용안내", "절차안내", "교육안내", "자원봉사", "후원", "입찰", "시설소개", "오시는길", "개인정보", "이메일무단", "로그인", "회원가입", "기업특강"]
IGNORE_URL_WORDS = ["login", "join", "member", "mypage", "rss", "sitemap", "privacy", "policy", "intro", "about", "map", "location"]

MAX_AI_CALLS_PER_RUN = 40

class JobInfo(BaseModel):
    is_relevant_job: bool
    category: str
    start_date: str
    end_date: str
    doc_result_date: str
    final_result_date: str
    join_date: str

def log(msg):
    print(msg, flush=True)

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

def fetch_page(url, timeout=8):
    session = requests.Session()
    parsed = urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}/"
    headers = dict(BROWSER_HEADERS)
    headers["Referer"] = base_url

    # 1차 시도: 기본 브라우저 헤더
    res = session.get(url, headers=headers, timeout=timeout)
    # 403 차단 시 메인 페이지 먼저 방문해 쿠키를 받은 뒤 재시도
    if res.status_code == 403:
        session.get(base_url, headers=headers, timeout=timeout)
        time.sleep(0.5)
        res = session.get(url, headers=headers, timeout=timeout)
    res.encoding = res.apparent_encoding
    return res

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
        res = fetch_page(post_url, timeout=8)
        soup = BeautifulSoup(res.text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer"]):
            tag.decompose()
        body_text = soup.get_text(separator="\n", strip=True)[:4000]
    except Exception:
        return empty

    prompt = f"""
    다음은 노인복지시설/종합사회복지관 홈페이지 게시글('{title}')의 본문과 이미지입니다.
    1. is_relevant_job: 인력 채용(생활지원사, 사회복지사, 전담사회복지사, 요양보호사, 간호조무사, 방문요양, 돌봄인력, 조리원, 운전원 등) 공고나 합격자 발표글이면 true, 단순 행사/특강/입찰/교육/홍보/이용안내/게시판메뉴제목이면 false.
    2. category:
       - '생활지원사' 채용(또는 생활지원사 합격자 발표)이면 반드시 "생활지원사"
       - '사회복지사', '전담사회복지사' 및 그 외 직종 채용(또는 발표)이면 반드시 "기타"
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
        if img_count >= 1:
            break
        src = img.get("src")
        if not src or any(s in src.lower() for s in ["icon", "logo", "btn", "blank", "common", "banner"]):
            continue
        try:
            img_res = requests.get(urljoin(post_url, src), headers=BROWSER_HEADERS, timeout=5)
            if img_res.status_code == 200 and len(img_res.content) > 20000:
                mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
                if mime in ["image/jpeg", "image/png", "image/webp"]:
                    contents.append(types.Part.from_bytes(data=img_res.content, mime_type=mime))
                    img_count += 1
        except Exception:
            continue

    for attempt in range(2):
        try:
            time.sleep(4.2)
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
            err_str = str(e)
            if "429" in err_str:
                log(f"⏳ 분당 호출 한도 대기 (30초): {title[:20]}...")
                time.sleep(30)
            elif "503" in err_str:
                log(f"⏳ 서버 일시 혼잡 대기 (10초): {title[:20]}...")
                time.sleep(10)
            else:
                log(f"[AI 분석 건너뜀] {title[:25]}: {e}")
                break

    return empty

def extract_posts_from_page(url, base_domain):
    posts, board_links = [], []
    try:
        res = fetch_page(url, timeout=8)
        if res.status_code >= 400:
            log(f"⚠️ 접속 제한 ({res.status_code}): {url}")
            return posts, board_links
        soup = BeautifulSoup(res.text, "html.parser")
        for a in soup.find_all("a", href=True):
            title = a.get_text(" ", strip=True)
            clean_title = title.replace(" ", "")
            post_url = urljoin(url, a["href"])
            lower_url = post_url.lower()

            if not post_url.startswith("http") or "/guide/" in lower_url:
                continue
            if urlparse(post_url).netloc != base_domain:
                continue
            if any(bad_u in lower_url for bad_u in IGNORE_URL_WORDS):
                continue

            if any(menu == clean_title or (len(clean_title) <= 8 and menu in clean_title) for menu in BOARD_MENU_KEYWORDS):
                board_links.append(post_url)
                continue

            if len(title) < 8 or len(title) > 90:
                continue
            if any(bad in clean_title for bad in IGNORE_TITLE_WORDS):
                continue
            if any(kw in title for kw in SEARCH_KEYWORDS):
                posts.append({"title": title, "url": post_url})
    except Exception as e:
        log(f"⚠️ 접속 오류: {url} ({e})")
    return posts, list(dict.fromkeys(board_links))

def crawl_center(center):
    notice_url = center.get("notice_url") or ""
    homepage = center.get("homepage") or ""
    target_url = notice_url if notice_url.startswith("http") else homepage
    if not target_url.startswith("http"):
        return center["name"], []

    base_domain = urlparse(target_url).netloc
    found, board_links = extract_posts_from_page(target_url, base_domain)

    if notice_url == homepage or not notice_url:
        for b_url in board_links[:2]:
            if b_url != target_url:
                sub_posts, _ = extract_posts_from_page(b_url, base_domain)
                found.extend(sub_posts)

    unique = list({p["url"]: p for p in found}.values())[:10]
    return center["name"], unique

def build_table_rows(items):
    rows = ""
    for item in items:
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
    return rows

def send_email(new_items):
    if not (GMAIL_USER and GMAIL_APP_PASSWORD and new_items):
        return

    main_items = [i for i in new_items if i.get("category") == "생활지원사"]
    etc_items = [i for i in new_items if i.get("category") != "생활지원사"]
    main_count = len(main_items)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"[노인복지 채용알림] {TODAY_STR} 신규 공고 {main_count}건"
    msg["From"] = GMAIL_USER
    msg["To"] = RECEIVER_EMAIL

    table_header = """
    <table style="border-collapse:collapse;width:100%;font-size:13px;margin-top:8px;">
        <thead><tr style="background:#f1f5f9;">
            <th style="border:1px solid #ddd;padding:8px;">분류</th>
            <th style="border:1px solid #ddd;padding:8px;">기관명 (위치)</th>
            <th style="border:1px solid #ddd;padding:8px;">공고 제목</th>
            <th style="border:1px solid #ddd;padding:8px;">접수기간</th>
            <th style="border:1px solid #ddd;padding:8px;">발표일</th>
            <th style="border:1px solid #ddd;padding:8px;">입사일</th>
        </tr></thead>
        <tbody>
    """

    if main_items:
        main_section = f"<h4 style='margin:16px 0 4px;color:#1d4ed8;'>📌 생활지원사 ({main_count}건)</h4>" + table_header + build_table_rows(main_items) + "</tbody></table>"
    else:
        main_section = "<h4 style='margin:16px 0 4px;color:#1d4ed8;'>📌 생활지원사 (0건)</h4><p style='font-size:13px;color:#64748b;'>신규 생활지원사 채용공고가 없습니다.</p>"

    etc_section = ""
    if etc_items:
        etc_section = f"""
        <details style="margin-top:20px;border:1px solid #e2e8f0;border-radius:6px;padding:10px;background:#f8fafc;">
            <summary style="font-weight:bold;color:#475569;cursor:pointer;font-size:14px;">📂 기타 직종 - 사회복지사 등 ({len(etc_items)}건) - 클릭하여 펼치기/접기</summary>
            {table_header}{build_table_rows(etc_items)}</tbody></table>
        </details>
        """

    html = f"""
    <html><body style="font-family:sans-serif;color:#1e293b;">
        <h3>📅 {TODAY_STR} 성북구 복지관 신규 채용공고 알림 (생활지원사 {main_count}건)</h3>
        {main_section}
        {etc_section}
    </body></html>
    """
    msg.attach(MIMEText(html, "html"))
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_USER, RECEIVER_EMAIL, msg.as_string())
        log(f"✅ 이메일 발송 완료 (생활지원사 {main_count}건 / 기타 {len(etc_items)}건)")
    except Exception as e:
        log(f"❌ 이메일 발송 실패: {e}")

def main():
    centers = load_json("centers.json", [])
    existing = load_json("data.json", {"updated_at": "", "centers": {}})
    saved_centers = existing.get("centers", {})
    new_notifications = []

    crawled_map = {}
    active_centers = [c for c in centers if (c.get("notice_url") or c.get("homepage") or "").startswith("http")]
    log(f"🚀 총 {len(active_centers)}개 성북구 복지관 스캔 시작...")

    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {executor.submit(crawl_center, c): c for c in active_centers}
        for future in as_completed(futures):
            c_name, posts = future.result()
            crawled_map[c_name] = posts
            log(f" - {c_name}: 후보 {len(posts)}건 발견")

    total_candidates = sum(len(v) for v in crawled_map.values())
    log(f"🔍 스캔 완료! 후보 {total_candidates}건 중 최대 {MAX_AI_CALLS_PER_RUN}건 AI 분석 진행...")

    ai_calls = 0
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

        for post in crawled_map.get(c_name, []):
            if post["url"] in existing_urls:
                continue
            if ai_calls >= MAX_AI_CALLS_PER_RUN:
                continue

            ai_calls += 1
            log(f"[{ai_calls}/{MAX_AI_CALLS_PER_RUN}] 🤖 분석 중: {c_name} - {post['title'][:30]}")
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
    log(f"💾 data.json 저장 완료 (신규 공고 {len(new_notifications)}건)")
    send_email(new_notifications)

if __name__ == "__main__":
    main()
