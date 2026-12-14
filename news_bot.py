import difflib
import email.utils
import html
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import timedelta, timezone

import requests

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

# 국가·언어별 구글 뉴스 RSS 설정
EDITIONS = {
    "KR": "hl=ko&gl=KR&ceid=KR:ko",       # 한국어 (국내)
    "US": "hl=en-US&gl=US&ceid=US:en",   # 영어 (미국·글로벌 주요 외신)
    "GB": "hl=en-GB&gl=GB&ceid=GB:en",   # 영어 (영국·유럽)
    "JP": "hl=ja&gl=JP&ceid=JP:ja",      # 일본어
}

# - 한글 키워드만 적으면 자동 KR, 영문 키워드만 적으면 자동 US
# - 특정 국가를 직접 지정하려면 ("키워드", "국가코드") 형태로 작성
KEYWORDS = [
    "국방과학연구소", "자폭드론", "antidrone", "LJDAM", "소형무인기", "첫마을IC", "요격드론", "대드론", 
    ("LJDAM", "KR"),
    ("antidrone", "KR"),
]

# 국내·해외 공통 제외어 (영어 대소문자 무시)
GLOBAL_EXCLUDES = [
    "모집", "할인", "이벤트", "포토", "인사", "부고",
    "sponsored", "giveaway", "discount", "coupon",
]

CACHE_FILE = "sent_news.json"
SIMILARITY_THRESHOLD = 0.65
FIRST_RUN_SEND_LIMIT = 1
KST = timezone(timedelta(hours=9))


def parse_keyword_entry(entry):
    if isinstance(entry, tuple):
        keyword, edition = entry
        return keyword, edition.upper()
    edition = "KR" if re.search(r"[가-힣]", entry) else "US"
    return entry, edition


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
    new_lower = new_title.lower()
    for old_title in seen_titles[-200:]:
        ratio = difflib.SequenceMatcher(None, new_lower, old_title.lower()).ratio()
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


def fetch_google_news(keyword, edition="KR"):
    query = urllib.parse.quote(f"{keyword} when:1d")
    edition_param = EDITIONS.get(edition, EDITIONS["KR"])
    rss_url = f"https://news.google.com/rss/search?q={query}&{edition_param}"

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

    for entry in KEYWORDS:
        kw, edition = parse_keyword_entry(entry)
        try:
            articles = fetch_google_news(kw, edition)
        except Exception as e:
            print(f"[{edition}:{kw}] RSS 수집 실패: {e}")
            continue

        sent_count = 0
        for art in articles:
            title = art["title"]
            link = art["link"]
            source = art["source"]

            if not link or link in sent_links:
                continue
            title_lower = title.lower()
            if any(ex.lower() in title_lower for ex in GLOBAL_EXCLUDES):
                continue
            if is_similar_title(title, sent_titles):
                sent_links.add(link)
                cache["links"].append(link)
                updated = True
                continue

            should_send = (not is_first_run) or (sent_count < FIRST_RUN_SEND_LIMIT)
            if should_send:
                pub_str = art["pub_dt"].strftime("%m/%d %H:%M") if art["pub_dt"] else ""
                meta = " · ".join(filter(None, [source, pub_str]))
                msg = (
                    f"<b>[{html.escape(edition)} | {html.escape(kw)}]</b>\n"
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
