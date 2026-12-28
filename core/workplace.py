"""Per-role preferences. Only generated work blocks reserve the home computer."""
from datetime import date
from .career_travel import CareerState, JOB_CATALOG, default_job_for_character
from .models import parse_iso_dt

JOBS=("office","media_editor","designer","programmer")
MODES=("onsite","hybrid","remote")


def remote(job_id, mode, day):
    if job_id not in JOBS or mode not in MODES:
        return False
    weekday=date.fromisoformat(day).weekday()
    return weekday<5 and (mode=="remote" or (mode=="hybrid" and weekday in (1,3)))


def occupation(engine,cid):
    career=engine.storage.load_career_state(cid)
    if not career:
        if cid not in engine.DEFAULT_COMPANION_PROFILES:
            return ""
        career=CareerState.for_character(cid)
    if (career.job_id=="office" and not career.job_selected and not career.custom_jobs
            and not (career.last_interview or {}).get("passed") and career.last_weekly_decision!="switch"):
        return default_job_for_character(cid)
    return career.job_id


def configure(engine,cid,state,arg):
    job=occupation(engine,cid)
    if (job not in JOBS or not isinstance(arg,dict) or arg.get("job")!=job
            or arg.get("mode") not in MODES):
        raise ValueError("occupation changed or unsupported work arrangement")
    state["work_modes"]={**state.get("work_modes",{}),job:arg["mode"]}


def arrange(engine,plan,work,city_map):
    job=work.job_id
    if job not in JOBS:
        return
    prefs=engine.storage.get_setting("digital:v1:"+plan.character_id,{}).get("work_modes",{})
    if not remote(job,prefs.get(job),plan.date):
        return
    home=next((p for p in city_map.pois if p.category=="home"),None)
    if home is None:
        return
    work.poi_id,work.poi_name=home.poi_id,home.name
    work.remote_work=True
    work.activity="居家办公 · "+JOB_CATALOG[job].name+" · "+JOB_CATALOG[job].activity_hint
    work.scene_hint_en="working remotely at a bedroom computer at home, "+{
        "office":"spreadsheet and meeting notes","media_editor":"video timeline and headphones",
        "designer":"poster mockup and drawing tablet","programmer":"code and test results"}[job]


def active(plan,now,tz):
    return next((b for b in plan.blocks if b.remote_work and b.block_kind=="work"
                 and b.status not in ("cancelled","completed")
                 and parse_iso_dt(b.start_at,tz)<=now<parse_iso_dt(b.end_at,tz)),None) if plan else None


def view(engine,cid,state,now):
    job=occupation(engine,cid)
    plan=engine.storage.load_plan(cid,str(now.date()))
    current=active(plan,now,engine.tz_name)
    shift=current or next((b for b in (plan.blocks if plan else [])
                           if b.block_kind=="work" and b.status!="cancelled"),None)
    info=None
    if shift:
        info=dict(remote=shift.remote_work,start=shift.start_at[11:16],end=shift.end_at[11:16],
                  job=JOB_CATALOG[shift.job_id].name if shift.job_id in JOB_CATALOG else "排定岗位",
                  phase="已结束" if shift.status=="completed" or now>=parse_iso_dt(shift.end_at,engine.tz_name)
                  else "待上班" if now<parse_iso_dt(shift.start_at,engine.tz_name) else "工作中")
    return dict(job=job,title=JOB_CATALOG[job].name if job in JOB_CATALOG else ("自定义岗位" if job else "未排定岗位"),
                supported=job in JOBS,mode=state.get("work_modes",{}).get(job,"onsite"),
                occupied=bool(current),shift=info)

