"""Curated, locally ranked public reading sources."""
import hashlib
import json
import re
import unicodedata
from . import book_reactions

WIKI='https://zh.wikisource.org/wiki/'
PG='https://www.gutenberg.org/cache/epub/'
ROWS=[
 ('shijing','诗经·关雎','佚名','诗歌 艺术 自然 爱情','詩經/關雎'),
 ('taohua','桃花源记','陶渊明','自然 田园 日常','桃花源記'),
 ('renjian','人间词话','王国维','文学 诗歌 艺术','人間詞話'),
 ('shanhai','山海经·南山经','佚名','神话 自然 动物 冒险','山海經/南山經'),
 ('west1','西游记·第一回','吴承恩','冒险 神话 小说','西遊記/第001回'),
 ('west2','西游记·第二回','吴承恩','冒险 神话 小说','西遊記/第002回'),
 ('yueyang','岳阳楼记','范仲淹','历史 自然 山水','岳陽樓記'),
 ('zui','醉翁亭记','欧阳修','日常 自然 山水','醉翁亭記'),
 ('lou','陋室铭','刘禹锡','生活 日常 哲理','陋室銘'),
 ('biao','出师表','诸葛亮','历史 三国 战争','出師表'),
 ('lian','爱莲说','周敦颐','自然 植物 哲理','愛蓮說'),
 ('lan','兰亭集序','王羲之','艺术 书法 日常','蘭亭集序'),
 ('sun','孙子兵法','孙武','历史 战争 策略','23864'),
 ('dao','道德经','老子','哲学 哲理 道家','7337')]
CATALOG=[dict(id=k,title=t,author=a,tags=g,
              source='古腾堡计划' if p.isdigit() else '维基文库',
              url=PG+p+'/pg'+p+'.txt' if p.isdigit() else WIKI+p)
         for k,t,a,g,p in ROWS]


def search(catalog,query):
    if not isinstance(query,str) or len(query)>256:
        raise ValueError('查询过长或格式错误')
    def normalize(text):
        return ''.join(c for c in unicodedata.normalize('NFKC',text).casefold()
                       if not c.isspace() and not unicodedata.category(c).startswith('P'))
    needle=normalize(query)
    return [dict(b) for b in catalog if not needle or any(
        needle in normalize(b[f]) for f in ('title','author','tags','source'))]


def pick(state,cid,interests,persona,day,weights):
    done=set(state['fetched_urls'])
    options=[b for b in CATALOG if b['url'] not in done and
             state.get('book_failed',{}).get(b['id'])!=day]
    if not options:
        return None
    likes,avoids=book_reactions.preferences(interests,persona)
    keys=re.findall(r'[\w]+',interests or '') if isinstance(interests,str) else []
    def rank(b):
        text=b['title']+' '+b['tags']+' '+b['author']
        tags=set(book_reactions.topics(text))
        return (not bool(tags&avoids),b['id']=='west2' and WIKI+'西遊記/第001回' in done,
                sum(k in text for k in keys if k not in avoids),
                len(tags&likes)+sum(weights.get(k,0) for k in tags),
                hashlib.sha256((cid+b['id']).encode()).digest())
    options=[b for b in options if b['id']!='west2' or WIKI+'西遊記/第001回' in done]
    if options:
        b=max(options,key=rank)
        return b['id'],b['title'],b['url']


def pending(db,cid):
    row=db.execute('SELECT value FROM meta WHERE key=?',('reading_queue:'+cid,)).fetchone()
    return json.loads(row[0]) if row else None


def remember(db,cid,item=None):
    key='reading_queue:'+cid
    if item and item['parts']:
        db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',(key,json.dumps(item,ensure_ascii=False)))
    else:
        db.execute('DELETE FROM meta WHERE key=?',(key,))
