import json, requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
JOB_BOARD_WORDS = ["채용정보", "채용공고", "채용안내", "인재채용", "구인공고", "직원채용", "채용"]
SUB_MENU_WORDS = ["알림마당", "소통공간", "커뮤니티", "기관소식", "복지관소식", "공지사항"]

with open("centers.json", "r", encoding="utf-8") as f:
    centers = json.load(f)

active = [c for c in centers if (c.get("homepage") or "").startswith("http")]
print(f"🚀 검색 차단 없이 {len(active)}곳 홈페이지에서 채용게시판 메뉴를 직접 탐색합니다 (약 1~2분 소요)...\n")

def get_links(url, domain):
    links = []
    try:
        res = requests.get(url, headers=HEADERS, timeout=6)
        res.encoding = res.apparent_encoding
        soup = BeautifulSoup(res.text, "html.parser")
        for a in soup.find_all("a", href=True):
            text = a.get_text(" ", strip=True).replace(" ", "")
            href = urljoin(url, a["href"])
            if href.startswith("http") and urlparse(href).netloc == domain:
                links.append((text, href))
    except Exception:
        pass
    return links

def find_board_for_center(center):
    hp = center["homepage"]
    if center.get("notice_url") and center["notice_url"] != hp:
        return center["name"], center["notice_url"], False

    domain = urlparse(hp).netloc
    top_links = get_links(hp, domain)

    # 1단계: 메인 메뉴에 바로 '채용정보/채용공고/채용' 링크가 있는 경우
    for text, href in top_links:
        if len(text) <= 10 and any(w in text for w in JOB_BOARD_WORDS) and href.rstrip("/") != hp.rstrip("/"):
            return center["name"], href, True

    # 2단계: '알림마당/소통공간/공지사항' 등 중간 메뉴 안쪽으로 1번 더 들어가서 '채용' 게시판 찾기
    sub_candidates = []
    for text, href in top_links:
        if len(text) <= 10 and any(w in text for w in SUB_MENU_WORDS) and href.rstrip("/") != hp.rstrip("/"):
            sub_candidates.append(href)

    for sub_url in list(dict.fromkeys(sub_candidates))[:3]:
        sub_links = get_links(sub_url, domain)
        for text, href in sub_links:
            if len(text) <= 10 and any(w in text for w in JOB_BOARD_WORDS) and href.rstrip("/") != sub_url.rstrip("/"):
                return center["name"], href, True

    # 채용 전용 메뉴가 없으면 공지사항 메뉴라도 연결
    if sub_candidates:
        return center["name"], sub_candidates[0], True

    return center["name"], hp, False

updated_map = {}
done_count = 0
found_count = 0

with ThreadPoolExecutor(max_workers=20) as executor:
    futures = {executor.submit(find_board_for_center, c): c for c in active}
    for future in as_completed(futures):
        done_count += 1
        name, board_url, is_new = future.result()
        updated_map[name] = board_url
        if is_new:
            found_count += 1
            print(f"[{done_count}/{len(active)}] ✅ {name} -> {board_url}")
        elif done_count % 50 == 0:
            print(f"⏳ 진행 중... ({done_count}/{len(active)}곳 확인 완료)")

for c in centers:
    if c["name"] in updated_map:
        c["notice_url"] = updated_map[c["name"]]

with open("centers.json", "w", encoding="utf-8") as f:
    json.dump(centers, f, ensure_ascii=False, indent=2)

print(f"\n🎉 완료! 총 {found_count}개 기관의 채용·공지 게시판 URL을 추가로 연결했습니다.")
