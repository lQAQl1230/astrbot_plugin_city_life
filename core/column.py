"""Private, local writing practice. Only the scheduler can advance a manuscript."""
from copy import deepcopy
from random import Random

from .pc_clock import checkpoint
from . import desktop, materials, column_ai, portfolio

ACTIONS = ("column_on","column_off","column_reset")
# Each exercise offers several edits. The practice count chooses a new technique.
LESSONS = (
    ("动作", "用动作代替评价，让画面动起来。"),
    ("声音", "用声音代替笼统的感受，写出现场的节奏。"),
    ("特写", "从全景缩小到一处细节。"),
)
SCENES = {
    "sound": ("琴房门外","有人在练琴。",
              ("指尖一抬，最后一个音追到了门外。","同一个小节响了三遍，第四遍终于没有停顿。","黑键边上留着一枚浅浅的指印。")),
    "art": ("调色碟","我在学画画。",
            ("笔尖碰到清水，蓝色慢慢散开。","画笔在玻璃杯沿轻轻磕了两下。","纸角那层薄蓝里浮着一粒没化开的颜料。")),
    "book": ("书页之间","这是本好书。",
             ("我把书翻回第一页，又读了一次开头。","书页沙沙响，隔壁的水壶也开了。","书签的红线压在最后一个句号上。")),
    "cat": ("矮墙上的猫","猫很可爱。",
            ("它把爪子收进胸口，只留尾巴在墙外晃。","先是瓦片轻响，接着传来一声短短的喵。","耳尖那撮白毛比胡须还亮。")),
    "night": ("仰望夜空","夜色很美。",
              ("我挪了挪椅子，让屋檐把那颗星还给我。","楼下最后一辆车开远了，夜空安静下来。","玻璃上那粒亮点和天上的星重叠了。")),
    "sea": ("海岸线","海很辽阔。",
            ("浪尖越过脚面，又卷着细沙退回去。","海水灌进石缝，低低地响了一声。","小贝壳的凹槽里还盛着一滴海水。")),
    "rain": ("雨停以前","下雨的街道很安静。",
             ("雨点沿着伞骨滑下来，落进鞋尖前的小水洼。",
              "雨落在遮阳棚上，嗒，嗒，盖住了巷口的脚步声。",
              "车窗上两颗水珠挨得很近，中间隔着一盏红灯。")),
    "window": ("窗前一角","窗边的光很好看。",
               ("风把窗帘掀起一角，光跟着爬上了书脊。",
                "窗扣轻轻响了两声，光斑在桌上抖了一下。",
                "窗框的影子刚好把杯口分成两个月牙。")),
    "street": ("街角小店","街边的小店很热闹。",
               ("店员刚推开玻璃门，排队的人就往前挪了半步。",
                "门铃叮了一声，里面有人喊，面包刚出炉。",
                "橱窗起了一层雾，只剩一个指尖画的小圆圈。")),
    "mix": ("耳机里的一场雨","这段混音很舒服。",
            ("我把雨声推高一点，琴音就退到了窗外。",
             "低音拖着长长的尾巴，雨点在空拍里落下。",
             "两段琴声之间，藏着一滴迟到的雨。")),
    "garden": ("花房的一枝花","小店的花很漂亮。",
               ("我把最后一枝花斜插进去，花束终于站稳了。",
                "剪刀咔嚓一响，落下的叶子擦过了牛皮纸。",
                "纸绳打了两个结，一片花瓣刚好搭在上面。")),
}


def source(state,plan,cid,day,text=""):
    log=state.get("column",{})
    options={"window":"虚构练笔 · 窗边","street":"虚构练笔 · 街角"}
    if "雨" in (plan.weather_summary or ""):
        options["rain"]="城市天气 · 雨"
    delivery=(state.get("pc",{}).get("garden") or {}).get("last_delivery")
    if delivery:
        options["garden"]="模拟花房 · "+delivery["day"]+" 交单"
    draft=state.get("studio",{}).get("draft")
    if draft:
        options["mix"]="混音草稿 · "+draft["day"]
    key,label=portfolio.select(options,text,log,Random(cid+day))
    return dict(scene=key,source=label,inspired=day)


def revise(old, day):
    state=deepcopy(old)
    if day<=state.get("saved",""):
        return state
    pending=state.pop("pending",None)
    if pending:
        i=pending["lesson"]
        pending.update(revision=SCENES[pending["scene"]][2][i],edited=day,
                       feedback=LESSONS[i][1])
        state["entries"]=(state.get("entries",[])+[pending])[-3:]
        state["practice"]=state.get("practice",0)+1
    else:
        material=state.pop("material")
        key=material["scene"]
        i=state.get("practice",0)%len(LESSONS)
        state["pending"]=dict(material,day=day,title=SCENES[key][0],
                              original=SCENES[key][1],lesson=i,skill=LESSONS[i][0])
    state.update(saved=day,progress=0)
    state.pop("pause",None)
    return state


def update(state,action):
    if action=="forget":
        state.pop("column",None)
    elif action in ACTIONS:
        log=dict(state.get("column",{}))
        if action=="column_reset":
            log={k:log[k] for k in ("enabled","day") if k in log}
        else:
            log["enabled"]=action=="column_on"
        state["column"]=log
        if action!="column_on" and (state.get("task") or {}).get("column"):
            state["task"]=None


def option(engine,cid,state,now,task):
    log=state.get("column",{})
    if state.get("writing_scope"):
        if not column_ai.ready(engine,cid,state) or state.get("writing_day","")>=now.date().isoformat():
            return ""
    elif log.get("pending",{}).get("ai"):
        return ""
    if not desktop.eligible(engine,cid,state,now,task,feature="column"):
        return ""
    text=(getattr(engine.storage.load_profile(cid),"persona_summary","") or "")+" "+state.get("interests","")
    if any(x in text for x in ("讨厌写作","不喜欢写作","不想写作","不爱写作")):
        return ""
    return "study" if log.get("pending") else "write"


def begin(engine,cid,state,task,now,choice):
    mode=option(engine,cid,state,now,task)
    if not mode or choice and choice!=mode:
        return
    log=dict(state["column"])
    if not choice:
        text=(getattr(engine.storage.load_profile(cid),"persona_summary","") or "")+" "+state.get("interests","")
        likes=any(x in text for x in ("阅读","文学","写作","小说","散文","专栏","诗歌"))
        chance=.10+.32*likes+.18*bool(log.get("pending") or log.get("progress"))
        if Random(cid+task["block_key"]+"column").random()>=chance:
            return
    day=now.date().isoformat()
    if mode=="write" and not log.get("material"):
        manual=bool(state.get("materials",{}).get("write"))
        profile=getattr(engine.storage.load_profile(cid),"persona_summary","") or ""
        row=materials.take(engine,cid,state,"write",now)
        log["material"]=(materials.writing(row,day) if row else
                         source(state,engine.get_current_block(cid,now)[0],cid,day,profile+" "+state.get("interests","")))
        log["material"]["autonomous"]=not (row and manual)
    log["day"]=day
    log.pop("pause",None)
    state["column"]=log
    if state.get("writing_scope"):
        task["writing_model"]=state["writing_scope"]
    task.update(activity=mode,column=True,checkpoint=task["started_at"])


def advance(state,task,stamp,now):
    log=dict(state["column"])
    if task.get("writing_job"):
        if stamp-task["writing_at"]>=60:
            state["task"]=None
            state["column"]=dict(log,progress=0)
        return
    elapsed=checkpoint(state,task,stamp,day=log.get("day"),now=now)
    if not elapsed:
        return
    log["progress"]=log.get("progress",0)+elapsed
    if log["progress"]>=180:
        if task.get("writing_model"):
            column_ai.reserve(state,task,stamp,log)
        else:
            log=revise(log,log["day"])
            state["task"]=None
    state["column"]=log


def interrupted(state,old,action):
    if not (old or {}).get("column") or (state.get("task") or {}).get("column"):
        return
    log=state.get("column",{})
    if log.get("material") or (log.get("pending") and log.get("saved")!=log.get("day")):
        why={"stop":"手动暂停","column_off":"已关闭专栏","disable":"数字生活已关闭",
             "offline":"切换离线模式"}.get(action,"空闲结束或会话中断")
        state["column"]=dict(log,pause=why)


def view(state):
    log=state.get("column",{})
    active=bool((state.get("task") or {}).get("column"))
    return dict(growth=portfolio.summary(log),enabled=bool(log.get("enabled")),active=active,
                progress=log.get("progress",0),practice=log.get("practice",0),
                pending=log.get("pending"),entries=log.get("entries",[]),
                pause=log.get("pause",""),material=log.get("material"))

