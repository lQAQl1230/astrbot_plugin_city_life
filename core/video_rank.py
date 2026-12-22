import re
import unicodedata


_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")

_EXCLUDED_TERMS = (
    "广告",
    "推广",
    "赞助",
    "恰饭",
    "商务合作",
    "带货",
    "购物",
    "下单",
    "优惠券",
    "抽奖",
    "微信",
    "公众号",
    "私信",
    "加群",
    "加我",
    "联系方式",
    "引流",
    "课程",
    "培训",
    "赚钱",
    "兼职",
    "博彩",
    "赌博",
    "色情",
    "成人",
    "裸聊",
    "成人视频",
    "av女优",
    "sex",
    "porn",
)


def rank(rows, words, seen):
    if not isinstance(rows, list):
        return []

    try:
        seen_ids = {str(item).strip() for item in seen}
    except TypeError:
        seen_ids = set()

    normalized_words = []
    for word in words if isinstance(words, (list, tuple, set)) else ():
        if not isinstance(word, str):
            continue
        normalized = unicodedata.normalize("NFKC", word).strip().casefold()
        if normalized and normalized not in normalized_words:
            normalized_words.append(normalized)

    candidates = []
    checked = 0

    for row in rows:
        if checked >= 30:
            break
        checked += 1

        if not isinstance(row, dict):
            continue

        bvid = row.get("bvid")
        title = row.get("title")
        seconds = row.get("seconds")

        if not isinstance(bvid, str):
            continue
        bvid = bvid.strip()
        if not _BVID_RE.fullmatch(bvid) or bvid in seen_ids:
            continue

        if not isinstance(title, str):
            continue
        title = unicodedata.normalize("NFKC", title).strip()
        if not title or len(title)>120 or not title.isprintable() or any(x in title for x in ("<",">","://","加V","引流","NSFW")):
            continue

        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            continue
        if type(seconds) is not int or not 30 <= seconds <= 1200:
            continue

        normalized_title = title.casefold()
        if any(term in normalized_title for term in _EXCLUDED_TERMS):
            continue

        matched_words = [
            word for word in normalized_words
            if word in normalized_title
        ]
        if not matched_words:
            continue

        seen_ids.add(bvid)

        candidates.append(
            (
                -len(matched_words),
                abs(seconds - 180),
                bvid,
                {
                    "bvid": bvid,
                    "title": title,
                    "seconds": seconds,
                },
            )
        )

    candidates.sort(key=lambda item: item[:3])
    return [item[3] for item in candidates]
