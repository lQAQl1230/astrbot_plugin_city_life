import json
import re
import sqlite3
from contextlib import closing


def setup(db, prefix=''):
    db.execute(f'CREATE TABLE IF NOT EXISTS {prefix}review_access(cid TEXT,k TEXT,value TEXT,PRIMARY KEY(cid,k))')
    db.execute(f'CREATE TABLE IF NOT EXISTS {prefix}reactions(cid TEXT,k TEXT,body TEXT,PRIMARY KEY(cid,k))')
    db.execute(f'CREATE TABLE IF NOT EXISTS {prefix}reaction_flags(cid TEXT PRIMARY KEY,echo INTEGER)')


def echo_on(db,cid,prefix=''):
    row=db.execute(f'SELECT echo FROM {prefix}reaction_flags WHERE cid=?',(cid,)).fetchone()
    return bool(row and row[0])


def still_allowed(store,cid,key):
    path=store.db_path.with_name('local_books.sqlite')
    if not path.exists():
        return False
    with closing(sqlite3.connect(path)) as db:
        return echo_on(db,cid) and bool(db.execute('SELECT 1 FROM following WHERE cid=? AND k=? AND enabled=1',(cid,key)).fetchone())


def history(db,cid,prefix=''):
    return {k:json.loads(v) for k,v in db.execute(f'SELECT k,body FROM {prefix}reactions WHERE cid=?',(cid,))}


def weights(records):
    scores={}
    for record in records.values():
        for tag,n in record.get('scores',{}).items():
            scores[tag]=scores.get(tag,0)+n
    return {tag:max(-3,min(3,n)) for tag,n in scores.items() if n}


def save(db,cid,key,record,prefix=''):
    db.execute(f'INSERT OR REPLACE INTO {prefix}reactions VALUES(?,?,?)',(cid,key,json.dumps(record,ensure_ascii=False)))


KEYWORDS={
    "科幻": ("科幻","宇宙","星际","机器人","人工智能","太空","天文","时间旅行"),
    "自然": ("自然","森林","山川","河流","动物","植物","海洋","鲸鱼"),
    "艺术": ("艺术","绘画","音乐","舞蹈","戏剧","雕塑","摄影","书法"),
    "推理": ("推理","侦探","谜案","线索","凶手","证据","悬疑","案件"),
    "日常": ("日常","生活","家庭","朋友","校园","邻居","做饭"),
    "历史": ("历史","古代","朝代","战争","皇帝","王朝","史书"),
    "冒险": ("冒险","探险","旅途","远行","寻宝","荒野","洞穴","航行"),
}


def topics(text):
    return [tag for tag,words in KEYWORDS.items() if any(w in text for w in words)]


def preferences(interests,persona):
    positive=set()
    negative=set()
    for raw in (interests,persona):
        for part in re.split(r'[,，、。；;！\n]|但是|不过|但',str(raw or '')):
            for phrase in re.split(r'(?<!不)(?=喜欢|热爱|讨厌|偏爱|不喜欢|不爱|反感|厌恶|不想看)',part):
                if not phrase:
                    continue
                if phrase.startswith(('讨厌','不喜欢','不爱','反感','厌恶','不想看')):
                    negative.update(topics(phrase))
                else:
                    positive.update(topics(phrase))
    return positive-negative,negative


def react(db,cid,pick,text,prior,likes,avoids):
    key=pick['key']
    rec=prior.get(key,{})
    tags=sorted(topics(text),key=lambda t:-sum(text.count(w) for w in KEYWORDS[t]))[:3]
    hit=next((t for t in tags if t in likes),None)
    miss=next((t for t in tags if t in avoids),None)
    tag=hit or miss or (tags[0] if tags else '')
    word=next((w for w in KEYWORDS.get(tag,()) if w in text),'')
    rating=1 if hit else -1 if miss else 0
    streak=rec.get('streak',0)+1 if rating<0 else 0
    parked=streak>=2 and pick['pos']+1<pick['count']
    scores=rec.setdefault('scores',{})
    if rating:
        scores[tag]=max(-3,min(3,scores.get(tag,0)+rating))
    if parked:
        comment=f'又读到了{word}，这个题材我暂时提不起兴趣。先换本书吧。'
    elif rating<0:
        comment=f'对{word}这段不太感兴趣，先再读一页看看。'
    elif rating:
        comment=f'最吸引我的是写到{word}的这段。'+('想接着读下去。' if pick['pos']+1<pick['count'] else '读完还想找本类似的。')
    else:
        comment=f'这页提到了{word}，我还没想好喜不喜欢。' if word else '先记下这一页，暂时不打分。'
    if rating<0 and not parked and pick['pos']+1==pick['count']:
        comment=f'读完了，关于{word}的部分没太吸引我。'
    rec.update(streak=streak,parked=parked,comment=comment,tag=tag,rating=rating)
    save(db,cid,key,rec,'library_db.')
    if parked:
        db.execute('UPDATE library_db.following SET enabled=0 WHERE cid=? AND k=?',(cid,key))
    return bool(rating>0 and echo_on(db,cid,'library_db.'))
