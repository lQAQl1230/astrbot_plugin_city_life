def choose(keys, persona, interests, recent, cursor, learned=None):
    """按零起点 cursor 选题，每第4次探索；无合法页面时抛出 ValueError。"""
    topics = {
        "ocean": ("海洋","鲸","海豚","大海","潜水"),
        "art": ("绘画","水彩","美术","画画","插画"),
        "music": ("音乐","唱歌","钢琴","吉他","乐器"),
        "book": ("文学","读书","阅读","小说","诗歌"),
        "cat": ("猫", "宠物", "动物", "养宠", "喵"),
        "moon": ("月球", "月亮", "月面", "赏月", "天文", "宇宙", "太空"),
        "mars": ("火星", "探测", "航天", "天文", "宇宙", "太空"),
        "python": ("python", "编程", "代码", "程序", "自动化", "技术"),
        "html": ("html", "网页", "前端", "网站", "编程", "技术"),
    }
    pages = [key for key in keys if key in topics]
    if not pages:
        raise ValueError("keys 中没有支持的页面")
    if not isinstance(cursor, int) or isinstance(cursor, bool):
        raise ValueError("cursor 必须是整数")
    history = [key for key in recent if key in topics]
    candidates = [
        key for key in pages if not history or key != history[-1]
    ] or pages
    offset = cursor % len(candidates)
    candidates = candidates[offset:] + candidates[:offset]
    if (cursor + 1) % 4 == 0:
        last_seen = {key: index for index, key in enumerate(history)}
        selected = min(candidates, key=lambda key: last_seen.get(key, -1))
        return selected, "本轮探索，优先了解近期较少阅读的主题"

    manual = (interests or "").casefold()
    character = (persona or "").casefold()

    def score(key):
        words = topics[key]
        return (
            sum(word in manual for word in words),
            sum(word in character for word in words) + (learned or {}).get(key,0),
        )

    selected = max(candidates, key=score)
    manual_score, persona_score = score(selected)
    if manual_score:
        reason = "优先选择与手动兴趣相关的主题"
    elif (learned or {}).get(selected,0):
        reason = "参考近期收藏与跨日回访"
    elif persona_score:
        reason = "选择与人格关键词相关的主题"
    else:
        reason = "按轮换顺序选择主题"
    return selected, reason
