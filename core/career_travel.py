"""职业、贷款、梦想与长途旅行的领域规则。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from math import asin, cos, isfinite, radians, sin, sqrt
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from .models import DEFAULT_DAILY_ALLOWANCE as DEFAULT_DAILY_ALLOWANCE
from .weather import decode_wmo


def _positive_amount(amount: float) -> float:
    """校验金额并保留到分。"""
    if not isfinite(amount) or round(amount, 2) <= 0:
        raise ValueError("金额须至少为一分")
    return round(amount, 2)


@dataclass(frozen=True)
class BankLoan:
    debt: float = 0.0
    daily_rate: float = 0.0005
    credit_limit: float = 8000.0
    interest_at: str = ""
    due_at: str = ""

    def __post_init__(self) -> None:
        if any(
            not isfinite(value) or value < 0
            for value in (self.debt, self.daily_rate, self.credit_limit)
        ):
            raise ValueError("贷款金额、利率和额度须为非负有限数值")

    def accrue_interest(self, now_dt: datetime) -> BankLoan:
        """每满 24 小时复利计息，同一时点重复调用不会重复计息。"""
        if not self.debt or not self.interest_at:
            return replace(self, interest_at=now_dt.isoformat())
        start = datetime.fromisoformat(self.interest_at)
        days = (now_dt - start).days
        if days <= 0:
            return self
        debt = self.debt
        for _ in range(days):
            debt = round(debt * (1 + self.daily_rate), 2)
        return replace(
            self, debt=debt,
            interest_at=(start + timedelta(days=days)).isoformat(),
        )

    def borrow(
        self, amount: float, now_dt: datetime,
    ) -> tuple[BankLoan, float]:
        """返回更新后的贷款和钱包入账金额。"""
        amount = _positive_amount(amount)
        loan = self.accrue_interest(now_dt)
        debt = round(loan.debt + amount, 2)
        if debt > loan.credit_limit:
            raise ValueError("借款超出剩余信用额度")
        due_at = loan.due_at or (now_dt + timedelta(days=7)).isoformat()
        return replace(loan, debt=debt, due_at=due_at), amount

    def repay(self, amount: float, now_dt: datetime) -> tuple[BankLoan, float]:
        """返回更新后的贷款和钱包扣款金额，最多偿清欠款。"""
        amount = _positive_amount(amount)
        loan = self.accrue_interest(now_dt)
        payment = min(amount, loan.debt)
        debt = round(loan.debt - payment, 2)
        due_at = loan.due_at if debt else ""
        return replace(loan, debt=debt, due_at=due_at), -payment

    def overdue(self, now_dt: datetime) -> bool:
        """判断是否仍有到期未还的欠款。"""
        return bool(
            self.debt and self.due_at
            and now_dt >= datetime.fromisoformat(self.due_at)
        )

    def summary(self, balance: float, now_dt: datetime) -> dict[str, object]:
        """汇总当前负担并给出状态与心情提示。"""
        loan = self.accrue_interest(now_dt)
        hints = []
        if balance < 0:
            hints.append("钱包出现赤字，角色为日常开销感到焦虑")
        if loan.debt:
            status = "贷款逾期" if loan.overdue(now_dt) else "贷款待还"
            hints.append(f"{status}（{loan.debt:.2f} 元），角色感到还款压力")
        return {
            "balance": balance,
            "debt": loan.debt,
            "available_credit": max(
                0.0, round(loan.credit_limit - loan.debt, 2),
            ),
            "overdue": loan.overdue(now_dt),
            "hints": hints,
        }


@dataclass(frozen=True)
class Job:
    name: str
    hourly_rate: float
    hours: int
    weekly: bool = False
    activity_hint: str = ""
    scene_hint_en: str = ""


JOB_CATALOG = {
    "bookseller": Job(
        "独立书屋管理员", 20, 8, weekly=True,
        activity_hint="给新到的书贴标、整理书架，替来客挑一本合适的书",
        scene_hint_en="independent bookshop with wooden shelves and a handwritten staff picks display",
    ),
    "barista": Job(
        "精品咖啡师", 22, 8, weekly=True,
        activity_hint="称豆磨粉、调试萃取，为来客做一杯手冲咖啡",
        scene_hint_en="specialty coffee bar with a grinder, pour-over kettle and ceramic cups",
    ),
    "florist": Job(
        "花艺工作室助理", 23, 8, weekly=True,
        activity_hint="修剪花枝、搭配季节花材，包好预约的花束",
        scene_hint_en="floral studio with buckets of seasonal flowers and wrapping paper",
    ),
    "office": Job(
        "行政文员", 24, 8, weekly=True,
        activity_hint="整理报销单据、更新台账，准备下午会议的资料",
        scene_hint_en="administrative office desk with receipts, a ledger and meeting folders",
    ),
    "vet_nurse": Job(
        "宠物医院护理员", 26, 8, weekly=True,
        activity_hint="给候诊宠物称重，安抚紧张的小狗并准备诊室",
        scene_hint_en="veterinary exam room with a pet scale, folded towels and a small dog",
    ),
    "museum_guide": Job(
        "美术馆讲解员", 27, 8, weekly=True,
        activity_hint="带观众走过展厅，讲解画作的构图与背后故事",
        scene_hint_en="quiet art gallery with framed paintings and a small guided group",
    ),
    "baker": Job(
        "烘焙甜点师", 28, 8, weekly=True,
        activity_hint="给蛋糕抹奶油，把刚出炉的挞摆进展示柜",
        scene_hint_en="pastry kitchen with cooling racks, fruit tarts and a glass display case",
    ),
    "chef_assist": Job(
        "私房菜帮厨", 29, 8, weekly=True,
        activity_hint="洗切当季食材，给即将上桌的菜分盘",
        scene_hint_en="small restaurant kitchen with chopped vegetables and ceramic plates",
    ),
    "media_editor": Job(
        "新媒体视频剪辑", 31, 8, weekly=True,
        activity_hint="从素材中挑出好镜头，对齐配乐并校对字幕",
        scene_hint_en="video editing desk with a timeline, headphones and preview monitor",
    ),
    "designer": Job(
        "平面视觉设计师", 34, 8, weekly=True,
        activity_hint="调整海报版式和字距，检查打样的颜色",
        scene_hint_en="design studio with poster proofs, color swatches and a graphics tablet",
    ),
    "programmer": Job(
        "软件开发工程师", 45, 8, weekly=True,
        activity_hint="实现功能、复查同事的代码，跑一遍自动化测试",
        scene_hint_en="software office with a code editor and test results on two monitors",
    ),
    "shop": Job("便利店理货", 14, 3),
    "delivery": Job("同城闪送", 16, 2),
    "market": Job("文创市集帮工", 18, 4),
    "photo_assist": Job("约拍灯光助理", 21, 3),
    "street_busker": Job("咖啡店驻唱替班", 22, 3),
    "tutor": Job("晚间答疑家教", 25, 2),
}


@dataclass(frozen=True)
class DreamTrack:
    name: str
    weekly_rate: float


DREAM_TRACKS = {
    "writer": DreamTrack("连载专栏作家", 380),
    "artisan": DreamTrack("手作陶艺主理人", 420),
    "singer": DreamTrack("歌姬 / 独立音乐人", 450),
    "illustrator": DreamTrack("自由插画师", 460),
    "streamer": DreamTrack("治愈系电台主播", 480),
    "cafe_owner": DreamTrack("咖啡甜品主理人", 500),
    "idol": DreamTrack("元气舞台偶像", 520),
    "entrepreneur": DreamTrack("创业企业家", 700),
}
DEFAULT_CHARACTER_JOBS = {
    "dafeiyu": "programmer", "hajimi": "media_editor",
    "gpt": "museum_guide", "mang": "bookseller",
}


def default_job_for_character(character_id: str) -> str:
    return DEFAULT_CHARACTER_JOBS.get(character_id, "office")


DEFAULT_DREAM_TRACKS = {
    "hajimi": "singer",
    "dafeiyu": "cafe_owner",
    "gpt": "writer",
    "mang": "writer",
}
BREAKTHROUGH_RATES = (0.55, 0.28, 0.12, 0.05)


def _clamp(value: float, lower: float, upper: float) -> float:
    if not isfinite(value):
        raise ValueError("数值须为有限数字")
    return min(upper, max(lower, value))


def interview_probability(
    hourly_rate: float, experience_hours: float = 0.0, effort: float = 0.0,
) -> float:
    """按岗位薪资、出勤经验和练习时数估算录取机会。"""
    if not isfinite(hourly_rate):
        raise ValueError("时薪须为有限数字")
    base = max(0.52, 0.85 - (hourly_rate - 20) * 0.022)
    base -= max(0.0, hourly_rate - 35) * 0.0135
    bonus = _clamp(experience_hours / 1000, 0, 0.06) + _clamp(effort / 500, 0, 0.04)
    return _clamp(base + bonus, 0.18, 0.92)


def _custom_job(data: dict) -> Job:
    weekly = bool(data.get("weekly", True))
    low, high = (18.0, 55.0) if weekly else (10.0, 35.0)
    name = data["name"].strip()
    if not name:
        raise ValueError("自定义岗位名称不能为空")
    return Job(
        name, _clamp(float(data["hourly_rate"]), low, high),
        8 if weekly else int(_clamp(float(data.get("hours", 3)), 1, 6)),
        weekly, data.get("activity_hint", ""), data.get("scene_hint_en", ""),
    )


def week_start(now_dt: datetime) -> str:
    """用周一日期标识结算周期。"""
    return (now_dt.date() - timedelta(days=now_dt.weekday())).isoformat()


@dataclass(frozen=True)
class CareerState:
    job_id: str = "office"
    dream_track: str = "writer"
    dream_tier: int = 0
    effort: float = 0.0
    ambition: float = 0.5
    satisfaction: float = 0.7
    fatigue: float = 0.0
    work_week: str = ""
    last_shift_date: str = ""
    pending_weekly_wage: float = 0.0
    worked_hours: int = 0
    last_settled_week: str = ""
    last_weekly_decision: str = ""
    last_weekly_wage: float = 0.0
    last_weekly_dream_payout: float = 0.0
    last_weekly_repayment: float = 0.0
    last_weekly_hours: int = 0
    custom_jobs: dict[str, dict] = field(default_factory=dict)
    custom_dream_name: str = ""
    custom_dream_rate: float = 0.0
    last_interview: dict[str, object] | None = None
    job_selected: bool = False

    def __post_init__(self) -> None:
        if self.custom_jobs:
            jobs = {key: asdict(_custom_job(data)) for key, data in self.custom_jobs.items()}
            object.__setattr__(self, "custom_jobs", jobs)
        if self.custom_dream_name:
            rate = _clamp(self.custom_dream_rate, 250.0, 900.0)
            object.__setattr__(self, "custom_dream_rate", rate)

    def resolve_job(self, job_id: str) -> Job:
        """从内置目录或角色自己的岗位中查找。"""
        if job_id in JOB_CATALOG:
            return JOB_CATALOG[job_id]
        return Job(**self.custom_jobs[job_id])

    def dream_info(self) -> DreamTrack:
        """读取当前梦想的名称和每级周收入。"""
        if self.dream_track == "custom" and self.custom_dream_name:
            return DreamTrack(self.custom_dream_name, self.custom_dream_rate)
        return DREAM_TRACKS[self.dream_track]

    def apply_for_job(
        self, job_id: str, roll: float, now_dt: datetime, custom_job: dict | None = None,
    ) -> tuple[CareerState, bool, dict]:
        """面试通过后切换长工，保留本周的出勤与工资。"""
        if not 0 <= roll < 1:
            raise ValueError("面试随机数须在 0 至 1 之间")
        if custom_job is not None and (not job_id or job_id in JOB_CATALOG):
            raise ValueError("自定义岗位须使用独立标识")
        job = _custom_job(custom_job) if custom_job is not None else self.resolve_job(job_id)
        if not job.weekly:
            raise ValueError("兼职岗位无需参加长工面试")
        probability = interview_probability(job.hourly_rate, self.worked_hours, self.effort)
        passed = roll < probability
        reason = (
            "面试官合上笔记本，笑着递来下周的排班表。"
            if passed else "面试官翻了翻试做记录，轻声说岗位还需要更熟练的人，随后送你到了门口。"
        )
        interview = {
            "job_id": job_id, "job_name": job.name, "hourly_rate": job.hourly_rate,
            "passed": passed, "probability": probability, "reason": reason,
            "at": now_dt.isoformat(),
        }
        state = replace(self, last_interview=interview.copy())
        if passed:
            week = week_start(now_dt)
            if state.work_week and state.work_week != week:
                state = replace(
                    state, pending_weekly_wage=0.0, worked_hours=0, last_shift_date="",
                )
            jobs = state.custom_jobs
            if custom_job is not None:
                jobs = {**jobs, job_id: asdict(job)}
            state = replace(state, job_id=job_id, work_week=week, custom_jobs=jobs, job_selected=True)
        return state, passed, interview

    @classmethod
    def for_character(
        cls, character_id: str, now_dt: datetime | None = None,
    ) -> CareerState:
        """按角色选定初始梦想。"""
        track = DEFAULT_DREAM_TRACKS.get(character_id, "writer")
        return cls(dream_track=track, work_week=week_start(now_dt) if now_dt else "")

    def switch_dream(self, track_id: str) -> CareerState:
        """更换赛道时从新赛道的初始等级开始。"""
        if track_id not in DREAM_TRACKS and not (
            track_id == "custom" and self.custom_dream_name
        ):
            raise ValueError("未知的梦想赛道")
        if track_id == self.dream_track:
            return self
        return replace(self, dream_track=track_id, dream_tier=0, effort=0.0)

    def practice(self, hours: float) -> CareerState:
        """记录练习时数，提高下次突破的机会。"""
        if not isfinite(hours) or hours <= 0:
            raise ValueError("练习时数须大于零")
        return replace(self, effort=self.effort + hours)

    def breakthrough_probability(self, stake: float = 0.0) -> float:
        """计算突破概率，练习和投入的合计加成最多四个百分点。"""
        if not isfinite(stake) or stake < 0:
            raise ValueError("梦想投入须为非负有限金额")
        if self.dream_tier == len(BREAKTHROUGH_RATES):
            return 0.0
        bonus = min(self.effort / 2500, 0.02) + min(stake / 25000, 0.02)
        return BREAKTHROUGH_RATES[self.dream_tier] + bonus

    def attempt_dream(
        self, stake: float, roll: float,
    ) -> tuple[CareerState, float, bool]:
        """使用调用方提供的随机数判定突破，并返回实际投入扣款。"""
        if not 0 <= roll < 1 or self.dream_tier == len(BREAKTHROUGH_RATES):
            raise ValueError("随机数无效或梦想已达到最高等级")
        stake = _positive_amount(stake)
        success = roll < self.breakthrough_probability(stake)
        state = replace(
            self, dream_tier=self.dream_tier + int(success), effort=0.0,
        )
        return state, -stake, success

    def dream_payout(self) -> float:
        """按已达等级计算一周的业务或演出收入。"""
        return self.dream_info().weekly_rate * self.dream_tier

    def record_shift(
        self, started_at: datetime, finished_at: datetime,
        *, job_id: str | None = None, wake_hour: int | None = None,
    ) -> tuple[CareerState, float]:
        """登记已完成的整班工作，返回状态和兼职即付金额。"""
        job_id = job_id or self.job_id
        job = self.resolve_job(job_id)
        if finished_at < started_at + timedelta(hours=job.hours):
            raise ValueError("班次尚未完成")
        wage = round(job.hours * job.hourly_rate, 2)
        if not job.weekly:
            return self, wage
        hour = 9 if wake_hour is None else wake_hour
        day = started_at.date().isoformat()
        week = week_start(started_at)
        if not 0 <= hour <= 15:
            raise ValueError("长工班次须在当天结束")
        shift_start = started_at.replace(
            hour=hour, minute=0, second=0, microsecond=0,
        )
        if (
            job_id != self.job_id or started_at.weekday() >= 5
            or started_at != shift_start
        ):
            raise ValueError("长工须按当前岗位的工作日班次出勤")
        if day <= self.last_shift_date or week <= self.last_settled_week:
            return self, 0.0
        if self.work_week and self.work_week != week:
            raise ValueError("请先结算上一周的工资")
        return replace(
            self, work_week=week, last_shift_date=day,
            pending_weekly_wage=round(self.pending_weekly_wage + wage, 2),
            worked_hours=self.worked_hours + job.hours,
        ), 0.0

    def _debt_requires_switch(self, debt: float) -> bool:
        return debt >= 1000 and self.resolve_job(self.job_id).hourly_rate < 32

    def _weekly_decision(self, debt: float) -> str:
        if debt <= 500 and self.ambition >= 0.8 and self.dream_tier:
            return "focus_dream"
        if self.satisfaction < 0.4 or self.fatigue >= 0.8:
            return "switch"
        if self._debt_requires_switch(debt):
            return "switch"
        return "stay"

    def settle_week(
        self, now_dt: datetime, balance: float, loan: BankLoan, *,
        manual: bool = False, auto_repay: bool = True,
        safe_balance: float = 100.0,
    ) -> tuple[CareerState, BankLoan] | None:
        """计算本次结算，返回供存储层一次提交的职业和贷款状态。"""
        week = week_start(now_dt)
        sunday_cutoff = now_dt.weekday() == 6 and now_dt.hour >= 20
        # 无出勤的角色也可领取上一周的梦想收入。
        previous_week = week_start(now_dt - timedelta(days=7))
        period = self.work_week
        if not period:
            period = week
            if not (manual or sunday_cutoff) and self.last_settled_week:
                period = previous_week
        if period <= self.last_settled_week or period > week:
            return None
        if period == week and not (manual or sunday_cutoff):
            return None
        if not isfinite(safe_balance) or safe_balance < 0:
            raise ValueError("安全余额须为非负有限金额")
        loan = loan.accrue_interest(now_dt)
        dream = self.dream_payout()
        wage = self.pending_weekly_wage
        payment = 0.0
        if auto_repay and loan.overdue(now_dt):
            affordable = round(balance + wage + dream - safe_balance, 2)
            budget = round((wage + dream) * 0.25, 2)
            payment = max(0.0, min(affordable, budget, loan.debt))
            if payment:
                loan, _ = loan.repay(payment, now_dt)
        decision = self._weekly_decision(loan.debt)
        job_id = self.job_id
        if decision == "switch":
            weekly_jobs = [key for key, job in JOB_CATALOG.items() if job.weekly]
            if self._debt_requires_switch(loan.debt):
                job_id = max(
                    (key for key in weekly_jobs if key != self.job_id),
                    key=lambda key: JOB_CATALOG[key].hourly_rate,
                )
            else:
                # 按目录顺序换到下一份长工，末尾回到第一份。
                current = weekly_jobs.index(job_id) if job_id in weekly_jobs else -1
                job_id = weekly_jobs[(current + 1) % len(weekly_jobs)]
        return replace(
            self, job_id=job_id, job_selected=self.job_selected or decision == "switch", work_week="", pending_weekly_wage=0.0,
            worked_hours=0, last_settled_week=period,
            last_weekly_decision=decision, last_weekly_wage=wage,
            last_weekly_dream_payout=dream, last_weekly_repayment=payment,
            last_weekly_hours=self.worked_hours,
        ), loan


@dataclass(frozen=True)
class TravelRoute:
    cost: float
    real_hours: float

    @property
    def transit_hours(self) -> float:
        return round(self.real_hours / 3.0, 2)


@dataclass(frozen=True)
class Destination:
    name: str
    country: str
    routes: dict[str, TravelRoute]
    weather: str
    attraction: str
    souvenir: str
    scene_hint_en: str = ""


TRAVEL_DESTINATIONS = {
    "jingdezhen": Destination(
        "景德镇", "中国", {"train": TravelRoute(120, 2)},
        "春夏多雨，入秋转凉", "陶溪川", "手绘瓷杯",
        "historic porcelain town with kilns, ceramic workshops and old lanes",
    ),
    "hangzhou": Destination(
        "杭州", "中国", {"train": TravelRoute(260, 6)},
        "春季多雨，夏季湿热", "西湖", "龙井茶",
        "lakeside gardens, willow-lined paths and distant mountain views",
    ),
    "chengdu": Destination(
        "成都", "中国",
        {"train": TravelRoute(480, 12), "flight": TravelRoute(950, 3)},
        "多云湿润", "宽窄巷子", "川味调料",
        "historic lane district with teahouses, courtyards and Sichuan street life",
    ),
    "harbin": Destination(
        "哈尔滨", "中国",
        {"train": TravelRoute(560, 18), "flight": TravelRoute(1400, 4.5)},
        "冬季严寒多雪，夏季凉爽", "中央大街", "俄式套娃",
        "snowy northern city avenue with historic European-style facades",
    ),
    "urumqi": Destination(
        "乌鲁木齐", "中国",
        {"train": TravelRoute(680, 21), "flight": TravelRoute(1850, 6)},
        "晴朗干燥，昼夜温差大", "新疆国际大巴扎", "葡萄干",
        "mountain-ringed city with a lively bazaar and broad open skies",
    ),
    "bangkok": Destination(
        "曼谷", "泰国", {"flight": TravelRoute(1600, 4.5)},
        "常年炎热，雨季常有骤雨", "大皇宫", "泰式手工香皂",
        "ornate riverside temples, tropical greenery and bustling urban streets",
    ),
    "tokyo": Destination(
        "东京", "日本", {"flight": TravelRoute(2400, 4)},
        "夏季湿热，冬季偏干", "浅草寺", "和果子",
        "historic temple gates amid a dense modern city skyline",
    ),
    "paris": Destination(
        "巴黎", "法国", {"flight": TravelRoute(4600, 13)},
        "温和，常有阵雨", "卢浮宫", "博物馆明信片",
        "historic riverside boulevards, stone landmarks and elegant city streets",
    ),
    "new_york": Destination(
        "纽约", "美国", {"flight": TravelRoute(6200, 24)},
        "四季分明，冬季常有寒潮", "中央公园", "城市纪念徽章",
        "urban park paths framed by a dramatic high-rise skyline",
    ),
}

_PRESET_COORDINATES = {
    "jingdezhen": (29.2687, 117.1784, "cn"),
    "hangzhou": (30.2741, 120.1551, "cn"),
    "chengdu": (30.5728, 104.0668, "cn"),
    "harbin": (45.8038, 126.5350, "cn"),
    "urumqi": (43.8256, 87.6168, "cn"),
    "bangkok": (13.7563, 100.5018, "th"),
    "tokyo": (35.6762, 139.6503, "jp"),
    "paris": (48.8566, 2.3522, "fr"),
    "new_york": (40.7128, -74.0060, "us"),
}
_DOMESTIC_HUB_NAMES = {
    "北京", "上海", "广州", "深圳", "成都", "杭州", "西安", "重庆", "武汉",
    "南京", "长沙", "昆明", "厦门", "青岛", "海口", "三亚", "天津", "哈尔滨",
    "乌鲁木齐", "景德镇", "首都国际机场", "大兴国际机场", "浦东国际机场",
    "虹桥国际机场", "白云国际机场", "宝安国际机场", "天府国际机场",
    "双流国际机场", "萧山国际机场", "咸阳国际机场",
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """计算两组经纬度之间的球面距离。"""
    first, second = radians(lat1), radians(lat2)
    chord = sin((second - first) / 2) ** 2
    chord += cos(first) * cos(second) * sin(radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * asin(sqrt(min(1.0, max(0.0, chord))))


def _travel_json(url: str):
    request = Request(url, headers={"User-Agent": "AstrBot-CityLife/1.0"})
    with urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def _destination_weather(lat: float, lon: float) -> str:
    params = urlencode({
        "latitude": lat, "longitude": lon, "timezone": "auto",
        "current": "weather_code", "daily": "temperature_2m_min,temperature_2m_max",
        "forecast_days": 1,
    })
    data = _travel_json(f"https://api.open-meteo.com/v1/forecast?{params}")
    condition, _ = decode_wmo(data["current"]["weather_code"])
    low = data["daily"]["temperature_2m_min"][0]
    high = data["daily"]["temperature_2m_max"][0]
    return f"{condition} {low:.0f}~{high:.0f}°C"


def _weather_text(weather_fn, lat: float, lon: float) -> str:
    try:
        return weather_fn(lat, lon) or ""
    except Exception:
        return ""


def resolve_world_destination(
    query: str, origin_lat: float, origin_lon: float, *,
    origin_country: str = "中国", http_fn=None, weather_fn=None,
    live_preset_weather: bool = False,
) -> dict:
    """查询目的地。注入函数分别接收 URL 或经纬度，本方法执行同步查询。"""
    query = query.strip()
    if not query:
        raise ValueError("目的地不能为空")
    for destination_id, preset in TRAVEL_DESTINATIONS.items():
        if query.casefold() in {destination_id, preset.name}:
            lat, lon, code = _PRESET_COORDINATES[destination_id]
            data = asdict(preset)
            weather = ""
            if weather_fn is not None or live_preset_weather:
                weather = _weather_text(weather_fn or _destination_weather, lat, lon)
            return {
                **data, "destination_id": destination_id, "lat": lat, "lon": lon,
                "country_code": code, "is_domestic": code == "cn",
                "distance_km": haversine_km(origin_lat, origin_lon, lat, lon),
                "weather": weather or preset.weather, "weather_is_live": bool(weather),
            }
    params = urlencode({
        "q": query, "format": "jsonv2", "limit": 1, "addressdetails": 1,
        "accept-language": "zh-CN,en",
    })
    try:
        matches = (http_fn or _travel_json)(
            f"https://nominatim.openstreetmap.org/search?{params}",
        )
        if not matches:
            raise ValueError("未找到这个目的地，请试试城市全名")
        match = matches[0]
        lat, lon = float(match["lat"]), float(match["lon"])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("目的地坐标无效")
        address = match.get("address") or {}
        code = (address.get("country_code") or "").lower()
        country = address.get("country") or ""
        name = (match.get("name") or match.get("display_name") or query).split(",", 1)[0].strip()
    except (OSError, LookupError, AttributeError, TypeError) as exc:
        raise ValueError("暂时无法查询目的地，请稍后再试") from exc
    domestic = code == "cn" or country in {"中国", "China"}
    if not code and not country and {query, name} & _DOMESTIC_HUB_NAMES:
        domestic = True
    if domestic:
        country = country or "中国"
        code = code or "cn"
    distance_km = haversine_km(origin_lat, origin_lon, lat, lon)
    distance = max(120.0, distance_km)
    flight_cost = (620.0 if domestic else 1350.0) + distance * (0.62 if domestic else 0.70)
    routes = {
        "flight": {
            "real_hours": round(max(2.0, distance / 780.0 + 2.5), 2),
            "cost": float(round(_clamp(flight_cost, 650.0, 9500.0), 0)),
        },
    }
    if domestic:
        routes["train"] = {
            "real_hours": round(max(1.5, distance / 190.0 + 1.0), 2),
            "cost": float(round(_clamp(80.0 + distance * 0.45, 90.0, 1400.0), 0)),
        }
    weather = _weather_text(weather_fn or _destination_weather, lat, lon)
    return {
        "destination_id": f"world:{lat:.6f},{lon:.6f}", "name": name,
        "country": country, "country_code": code, "lat": lat, "lon": lon,
        "is_domestic": domestic, "distance_km": distance_km, "routes": routes,
        "weather": weather or "晴朗微风", "weather_is_live": bool(weather),
        "attraction": "", "souvenir": "",
        "scene_hint_en": _synthesise_scene_hint(country, name),
    }


@dataclass(frozen=True)
class TravelTrip:
    trip_id: str
    character_id: str
    companions: tuple[str, ...]
    destination_id: str
    mode: str
    departure_at: str
    arrival_at: str
    return_at: str
    completed_at: str
    visit_days: int
    transit_hours: float
    fare_per_leg: float
    local_weather: str
    attraction: str
    souvenir: str
    status: str = "traveling"
    destination_name: str = ""
    destination_country: str = ""
    scene_hint_en: str = ""

    @property
    def participants(self) -> tuple[str, ...]:
        return (self.character_id, *self.companions)

    @property
    def total_fare(self) -> float:
        return round(2 * self.fare_per_leg * len(self.participants), 2)

    def advance(self, now_dt: datetime) -> TravelTrip:
        """按实际经过的时间推进，支持一次跨过多个阶段。"""
        for cutoff, status in (
            (self.completed_at, "completed"),
            (self.return_at, "returning"),
            (self.arrival_at, "visiting"),
        ):
            if now_dt >= datetime.fromisoformat(cutoff):
                return replace(self, status=status)
        return replace(self, status="traveling")


def create_trip(
    character_id: str, destination_id: str, mode: str, departure_at: datetime,
    *, companions: list[str] | None = None, visit_days: int = 2,
    local_weather: str | None = None,
) -> TravelTrip:
    """创建独立的往返行程，将同伴纳入同一趟旅行。"""
    destination = TRAVEL_DESTINATIONS.get(destination_id)
    return _build_trip(
        character_id, destination_id, destination, mode, departure_at,
        companions, visit_days, local_weather,
    )


def create_open_trip(
    character_id: str, destination_data: Destination | dict | str, mode: str,
    departure_at: datetime, *, companions: list[str] | None = None,
    visit_days: int = 2, scene_hint_en: str = "",
) -> TravelTrip:
    """从预设或已查询的目的地预订往返行程。"""
    if isinstance(destination_data, str):
        destination_data = TRAVEL_DESTINATIONS[destination_data]
    if isinstance(destination_data, Destination):
        data = asdict(destination_data)
    else:
        data = destination_data
    name, country = data["name"], data["country"]
    preset_id = next(
        (key for key, preset in TRAVEL_DESTINATIONS.items() if preset.name == name
         and preset.country == country),
        "",
    )
    destination_id = data.get("destination_id") or preset_id
    if not destination_id:
        raise ValueError("目的地缺少标识")
    domestic = data.get(
        "is_domestic",
        country in {"中国", "China"} or data.get("country_code", "").lower() == "cn",
    )
    if mode in {"train", "train_station"} and not domestic:
        raise ValueError("火车站仅限国内行程，出国请选择机场")
    routes = {
        key: route if isinstance(route, TravelRoute) else TravelRoute(**route)
        for key, route in data["routes"].items()
    }
    destination = Destination(
        name, country, routes, data.get("weather", "晴朗微风"),
        data.get("attraction", ""), data.get("souvenir", ""),
        scene_hint_en or data.get("scene_hint_en", "") or _synthesise_scene_hint(country, name),
    )
    trip = _build_trip(
        character_id, destination_id, destination, mode, departure_at,
        companions, visit_days, None,
    )
    return replace(
        trip, destination_name=name, destination_country=country,
        scene_hint_en=destination.scene_hint_en,
    )


def _synthesise_scene_hint(country: str, name: str) -> str:
    """为非预设目的地提供不含本地文字的通用英文景观标签。"""
    del country, name
    return "open-world destination with scenic local landmarks and urban streets"


def _build_trip(
    character_id: str, destination_id: str, destination: Destination | None,
    mode: str, departure_at: datetime, companions: list[str] | None,
    visit_days: int, local_weather: str | None,
) -> TravelTrip:
    if type(visit_days) is not int or not 1 <= visit_days <= 3:
        raise ValueError("目的地停留须为 1 至 3 天")
    group = tuple(dict.fromkeys(companions or ()))
    if not character_id or not all(group):
        raise ValueError("角色标识不能为空")
    group = tuple(member for member in group if member != character_id)
    mode = {"airport": "flight", "train_station": "train"}.get(mode, mode)
    if destination is None or mode not in destination.routes:
        raise ValueError("目的地不支持该交通方式")
    route = destination.routes[mode]
    transit = timedelta(hours=route.transit_hours)
    arrival = departure_at + transit
    returning = arrival + timedelta(days=visit_days)
    return TravelTrip(
        uuid4().hex, character_id, group, destination_id, mode,
        departure_at.isoformat(), arrival.isoformat(), returning.isoformat(),
        (returning + transit).isoformat(), visit_days, route.transit_hours,
        route.cost, local_weather or destination.weather,
        destination.attraction, destination.souvenir,
    )
