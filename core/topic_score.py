def topic_score(key, title):
    """基础匹配后的二次消歧。返回 0 表示拒绝，正分表示标题证据强度。"""
    import re

    if not isinstance(key, str) or not isinstance(title, str):
        return 0

    text = " ".join(title.casefold().split())
    if not text:
        return 0

    def has(words):
        return any(word in text for word in words)

    # 无法从标题区分真实题材与虚构内容时保守拒绝。
    if has((
        "电影", "影视", "看完", "剧情", "悬疑", "惊悚", "片段剪辑", "大结局", "影评", "电视剧", "短剧", "预告片", "混剪",
        "游戏", "实况", "通关", "手游", "网游", "我的世界",
        "minecraft", "原神", "崩坏", "王者荣耀", "模拟器",
        "同人", "动画", "动漫", "ai生成", "ai 生成",
    )):
        return 0

    if key in ("cat", "mars", "moon", "ocean") and re.search(
            r"[《「](猫科动物|猫科|火星|月球|鲸鱼)[》」]|(一口气|几分钟|分钟看|影解|片名)", text):
        return 0

    rules = {
        "cat": (
            ("猫科", "狮子", "老虎", "猎豹", "雪豹", "花豹",
             "美洲豹", "美洲狮", "猞猁", "东北虎", "华南虎"),
            ("纪录片", "野生", "自然", "科普", "生态", "猛兽", "狮子", "老虎", "雪豹", "猎豹", "猞猁", "进化", "物种",
             "栖息", "捕猎", "保护", "习性"),
        ),
        "moon": (
            ("月球", "月面", "登月", "探月", "嫦娥"),
            ("科普", "天文", "科学", "纪录片", "探测", "任务",
             "地质", "陨石坑", "采样", "月壤", "航天"),
        ),
        "mars": (
            ("火星",),
            ("科普", "天文", "科学", "纪录片", "探测", "地质",
             "大气", "毅力号", "好奇号", "祝融号", "航天"),
        ),
        "ocean": (
            ("鲸", "海豚"),
            ("纪录片", "科普", "海洋", "生态", "野生", "保护",
             "迁徙", "习性", "觅食", "哺乳动物"),
        ),
        "python": (
            ("python",),
            ("编程", "代码", "教程", "语法", "开发", "入门",
             "函数", "爬虫", "自动化", "数据分析", "programming"),
        ),
        "html": (
            ("html","超文本"),
            ("前端", "网页", "标签", "教程", "代码", "开发",
             "入门", "语义化", "表单", "css"),
        ),
        "music": (
            ("钢琴", "piano"),
            ("弹唱", "弹奏", "曲谱", "教学", "演奏", "独奏", "合奏", "音乐会", "演奏会",
             "奏鸣曲", "协奏曲", "练习曲", "夜曲", "即兴曲",
             "前奏曲", "圆舞曲", "recital", "performance"),
        ),
        "art": (
            ("水彩", "watercolor", "watercolour"),
            ("绘制", "手绘", "步骤", "入门", "绘画", "画法", "教程", "技法", "写生", "示范",
             "过程", "调色", "湿画", "风景", "花卉", "painting"),
        ),
        "book": (
            ("古典小说", "古典文学", "红楼梦", "西游记", "水浒",
             "三国演义", "儒林外史", "聊斋志异", "金瓶梅",
             "傲慢与偏见", "简爱", "呼啸山庄", "悲惨世界",
             "战争与和平", "安娜卡列尼娜", "堂吉诃德"),
            ("解读", "解析", "赏析", "精读", "细读", "导读",
             "文学", "人物分析", "书评", "原著", "解说"),
        ),
    }
    rule = rules.get(key)
    if rule is None:
        return 0

    # 防止 Pythonic、HTMLish 等字符串制造技术关键词证据。
    if key == "python" or (key == "html" and "超文本" not in text):
        pattern = r"(?<![a-z0-9_])" + key + r"(?:[235](?:\.\d+)*)?(?![a-z0-9_])"
        if not re.search(pattern, text):
            return 0

    exclusions = {
        "cat": ("猫科男友", "猫科女友"),
        "moon": ("月球陨落", "独行月球", "月球叛军"),
        "mars": ("火星救援", "火星异变", "火星情报局", "火星文"),
        "ocean": ("鲸落字体", "鲸鱼座", "鲸鱼钱包", "蓝鲸挑战"),
        "python": ("蟒蛇", "巨蟒", "蒙提", "monty"),
        "html": (),
        "music": ("钢琴烤漆", "钢琴漆", "钢琴键盘膜"),
        "art": ("水彩滤镜", "水彩壁纸", "水彩字体"),
        "book": ("有声小说", "听书", "广播剧"),
    }
    if has(exclusions[key]):
        return 0

    subjects, evidence = rule
    if not has(subjects):
        return 0

    evidence_count = sum(word in text for word in evidence)
    return 10 + min(evidence_count, 5) if evidence_count else 0
