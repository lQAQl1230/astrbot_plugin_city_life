import re


def reaction(thought):
    if not isinstance(thought, str) or not thought.strip():
        return "neutral"

    text = thought.strip()

    # Remove quoted text so emotions attributed to quoted speakers do not count.
    text = re.sub(r'“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|"[^"]*"|\'[^\']*\'', "", text)
    text = re.sub(r"\s+", "", text)

    if re.search(r"他说|她说|有人说|台词|如果|假如|假设|并不|未必|其实不|但是|却|一边|又有点|[？?]",text):
        return "neutral"

    patterns = {
        "joy": r"(?:我|本人)(?:觉得|感到|感觉|看得|听得|有点|很|特别|真的|挺|蛮|十分|非常)*(?:开心|高兴|快乐|愉快|幸福|兴奋|满足|感动)",
        "sad": r"(?:我|本人)(?:觉得|感到|感觉|有点|很|特别|真的|挺|蛮|十分|非常)*(?:难过|伤心|悲伤|失落|遗憾|沮丧|心疼|难受)",
        "curious": r"(?:我|本人)(?:觉得|感到|感觉|有点|很|特别|真的|挺|蛮|十分|非常)*(?:好奇|疑惑|好想知道|想了解|想弄明白|想知道)",
        "calm": r"(?:我|本人)(?:觉得|感到|感觉|有点|很|特别|真的|挺|蛮|十分|非常)*(?:平静|放松|安心|安宁|舒适|心情平和)",
    }

    negation = re.compile(r"(?:不|没|无|并非|不是|未|谈不上|算不上|毫不)")
    matches = []

    for label, pattern in patterns.items():
        for match in re.finditer(pattern, text):
            if match.start() and text[match.start()-1] not in "，。！、；,;!：:":
                continue
            prefix = text[max(0, match.start() - 4):match.start()]
            if not negation.search(prefix):
                matches.append(label)
                break

    distinct = set(matches)
    return next(iter(distinct)) if len(distinct) == 1 else "neutral"
