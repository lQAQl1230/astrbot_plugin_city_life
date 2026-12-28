"""Private reactions based on observed dynamics, without sending track or persona."""
import math
from urllib.parse import urlencode
from . import video_feedback


def decide(persona, taste, valence, calmness, dynamics, familiar):
    """根据明确提供的偏好与状态，确定性判断是否喜欢、是否留下印象。"""
    if not isinstance(persona, str):
        persona = ""

    quiet_words = ("喜静", "安静", "内向", "慢热", "沉稳", "温和", "冷静", "细腻", "内敛", "含蓄", "温柔")
    lively_words = ("活泼", "外向", "热情", "好动", "开朗", "热闹", "好奇", "调皮", "元气", "跳脱", "爱玩")

    is_quiet = any(word in persona for word in quiet_words)
    is_lively = any(word in persona for word in lively_words)

    if taste not in ("calm", "neutral", "bright"):
        taste = "neutral"

    if dynamics not in ('steady', 'varied'):
        raise ValueError('missing evidence')
    if not all(type(x) in (int,float) and math.isfinite(x) and 0<=x<=100 for x in (valence,calmness)):
        raise ValueError('invalid mood')
    direction = 1 if dynamics=='varied' else -1
    character = int(is_lively)-int(is_quiet)
    preference = {'calm':-1,'bright':1,'neutral':0}[taste]
    # A restless or low mood favours steadier output.
    state = -1 if calmness<40 or valence<40 else int(valence>=60)
    score = direction*(character + 2*preference + 2*state) + int(familiar)
    like = score>0
    # Salience and preference deliberately use different evidence.
    striking = abs(score)>=3 or (state and character and state!=character)
    remember = bool(striking or (familiar and like) or (like and abs(valence-50)>=20))
    return like, remember


def reaction(engine,cid,profile,prefs,song,kind):
    host=getattr(engine,"_digital_host",engine)
    view=getattr(host,"_local_peer_views",{}).get(cid,host)
    if getattr(view,'social_cid',None)!=cid:
        raise ValueError('identity')
    hint=video_feedback._local(view.emotion_engine_url,'/mood_prompt_hint?'+urlencode(dict(character_id=cid)))
    if hint.get('enabled') is not True or hint.get('character_id')!=cid:
        raise ValueError('disabled')
    axes=hint['axes']
    return decide(profile.persona_summary,prefs.get('taste','neutral'),axes['valence'],
                  axes['calmness'],kind,song in prefs.get('liked',[]))


def feedback(kind,liked):
    subject = '这段声音起伏明显' if kind=='varied' else '这段声音比较平稳'
    if liked:
        return subject+'，挺合我现在的心情。', 'valence','up'
    return subject+'，今天不太合我的心情，却让我印象很深。','valence','down'
