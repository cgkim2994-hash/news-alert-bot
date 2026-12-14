import difflib
import email.utils
import html
import json
import os
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import timedelta, timezone

import requests

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

# 알림 받을 키워드 목록 (개수 제한 없음, 구글 검색 연산자 사용 가능)
KEYWORDS = ["국방과학연구소", "자폭드론", "antidrone", "LJDAM", "소형무인기", "첫마을IC", 
]

# 모든 키워드에 공통 적용할 제외어
GLOBAL_EXCLUDES = ["모집", "할인", "이벤트", "포토", "인사", "부고"]

CACHE_FILE = "sent_news.json"
SIMILARITY_THRESHOLD = 0.65  # 제목 유사도 65% 이상이면 같은 기사(중복)로 간주
FIRST_RUN_SEND_LIMIT = 1     # 첫 실행 시 키워드당 최신 1건만 전송해 알림 폭탄 방지
KST = timezone(timedelta(hours=9))


def load_cache():
    if not os.path.exists(CACHE_FILE):
        return {"links": [], "titles": []}, True
    with open(CACHE_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {
        "links": data.get("links", []),
        "titles": data.get("titles", []),
    }, False


def save_cache(cache):
    trimmed = {
        "links": cache["links"][-1000:],
        "titles": cache["titles"][-500:],
    }
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, ensure_ascii=False, indent=2)


def is_similar_title(new_title, seen_titles):
    for old_title in seen_titles[-200:]:
        ratio = difflib.SequenceMatcher(None, new_title, old_title).ratio()
        if ratio >= SIMILARITY_THRESHOLD:
            return True
    return False


def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    res = requests.post(url, json=payload, timeout=15)
    if not res.ok:
        print(f"[텔레그램 전송 실패] {res.status_code}: {res.text}")
    return res.ok


def fetch_google_news(keyword):
    query = urllib.parse.quote(f"{keyword} when:1d")
    rss_url = (
        f"https://news.google.com/rss/search?q={query}"
        "&hl=ko&gl=KR&ceid=KR:ko"
    )
    res = requests.get(
        rss_url,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=15,
    )
    res.raise_for_status()
    root = ET.fromstring(res.content)

    articles = []
    for item in root.findall("./channel/item"):
        raw_title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        source = (item.findtext("source") or "").strip()
        pub_raw = (item.findtext("pubDate") or "").strip()

        # 구글 뉴스가 제목 끝에 붙이는 ' - 언론사' 제거
        clean_title = raw_title
        if source and clean_title.endswith(f" - {source}"):
            clean_title = clean_title[: -len(f" - {source}")].strip()

        try:
            pub_dt = email.utils.parsedate_to_datetime(pub_raw).astimezone(KST)
        except Exception:
            pub_dt = None

        articles.append(
            {
                "title": clean_title,
                "link": link,
                "source": source,
                "pub_dt": pub_dt,
            }
        )

    # 최신순 정렬
    articles.sort(
        key=lambda x: x["pub_dt"].timestamp() if x["pub_dt"] else 0,
        reverse=True,
    )
    return articles


def main():
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError(
            "환경변수 TELEGRAM_BOT_TOKEN과 TELEGRAM_CHAT_ID를 설정하세요."
        )

    cache, is_first_run = load_cache()
    sent_links = set(cache["links"])
    sent_titles = cache["titles"]
    updated = False

    for kw in KEYWORDS:
        try:
            articles = fetch_google_news(kw)
        except Exception as e:
            print(f"[{kw}] RSS 수집 실패: {e}")
            continue

        sent_count = 0
        for art in articles:
            title = art["title"]
            link = art["link"]
            source = art["source"]

            if not link or link in sent_links:
                continue
            if any(ex in title for ex in GLOBAL_EXCLUDES):
                continue
            if is_similar_title(title, sent_titles):
                sent_links.add(link)
                cache["links"].append(link)
                updated = True
                continue

            # 첫 실행 시에는 기준선 확보를 위해 최신 1건만 전송하고 나머지는 캐시만 기록
            should_send = (not is_first_run) or (sent_count < FIRST_RUN_SEND_LIMIT)
            if should_send:
                pub_str = art["pub_dt"].strftime("%m/%d %H:%M") if art["pub_dt"] else ""
                meta = " · ".join(filter(None, [source, pub_str]))
                msg = (
                    f"<b>[{html.escape(kw)}]</b>\n"
                    f'<a href="{html.escape(link, quote=True)}">{html.escape(title)}</a>'
                )
                if meta:
                    msg += f"\n<i>{html.escape(meta)}</i>"

                if send_telegram(msg):
                    sent_count += 1
                    time.sleep(0.5)

            sent_links.add(link)
            cache["links"].append(link)
            sent_titles.append(title)
            updated = True

    if updated or is_first_run:
        save_cache(cache)
        print(f"완료 (첫 실행: {is_first_run}, 저장된 링크 수: {len(cache['links'])})")


if __name__ == "__main__":
    main()