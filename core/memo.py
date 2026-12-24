"""Local notes and verified excerpts. Writes share the caller's transaction."""
import json
from uuid import uuid4

KEY = 'memo:v1:'


def view(db, cid):
    row = db.execute('SELECT value FROM meta WHERE key=?', (KEY+cid,)).fetchone()
    return json.loads(row['value'] if isinstance(row, dict) else row[0]) if row else {
        'notes': [], 'excerpts': [], 'read_later': []}


def _save(db, cid, state):
    db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',
               (KEY+cid, json.dumps(state, ensure_ascii=False)))


def clear_all(db, cid):
    db.execute('DELETE FROM meta WHERE key=?', (KEY+cid,))


def _required(value, limit=4000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError('内容为空或过长')
    return value


def _merge(notes, text, tag, offline, client_id, at):
    _required(text)
    _required(tag, 128)
    if client_id != '':
        _required(client_id, 128)
    if type(offline) is not bool or not isinstance(at, str) or len(at) > 64:
        raise ValueError('无效的离线记录')
    old = notes.get(client_id)
    if old and old.get('client_id') != client_id:
        raise ValueError('记录标识冲突')
    if old and (old['text'], old['tag'], old['offline']) == (text, tag, offline):
        return old
    key = client_id or uuid4().hex
    notes[key] = dict(id=key, text=text, tag=tag, offline=offline, client_id=client_id, at=at)
    return notes[key]


def add_note(db, cid, text, tag='日常', offline=False, client_id='', now_iso=''):
    s = view(db, cid)
    notes = {x['id']: x for x in s['notes']}
    item = _merge(notes, text, tag, offline, client_id, now_iso)
    s['notes'] = list(notes.values())
    _save(db, cid, s)
    return item


def update_note(db, cid, note_id, **changes):
    s = view(db, cid)
    item = next((x for x in s['notes'] if x['id'] == note_id), None)
    if not item:
        raise ValueError('随手记不存在')
    for key in ('text', 'tag'):
        if key in changes:
            item[key] = _required(changes[key], 128 if key == 'tag' else 4000)
    if 'offline' in changes:
        if type(changes['offline']) is not bool:
            raise ValueError('无效离线状态')
        item['offline'] = changes['offline']
    _save(db, cid, s)
    return item


def delete_note(db, cid, note_id):
    s = view(db, cid)
    s['notes'] = [x for x in s['notes'] if x['id'] != note_id]
    _save(db, cid, s)


def sync_offline(db, cid, items, now_iso=''):
    if not isinstance(items, list):
        raise ValueError('离线记录应为数组')
    s = view(db, cid)
    notes = {x['id']: x for x in s['notes']}
    for x in items:
        if not isinstance(x, dict):
            raise ValueError('无效的离线记录')
        _merge(notes, x.get('text'), x.get('tag', '日常'), False,
               _required(x.get('client_id'), 128), x.get('at', now_iso))
    if list(notes.values()) != s['notes']:
        s['notes'] = list(notes.values())
        _save(db, cid, s)
    return s


def add_excerpt(db, cid, quote, source_kind, source_title, ref='', note='', now_iso=''):
    _required(quote)
    _required(source_kind, 64)
    if source_kind.strip().casefold() == 'douyin':
        from . import douyin_video
        item = douyin_video.require_watched(douyin_video.view(db, cid), ref)
        source_kind, source_title = 'douyin', item['title']
    if source_kind == 'novel':
        from . import novel
        shelf = novel.view(db, cid)
        ch = shelf['chapters'].get(ref)
        if not ch or quote not in ch['text']:
            raise ValueError('摘抄未在已缓存原文中找到')
        source_title = shelf['books'][ref.rsplit(':', 1)[0]]['title']
    s = view(db, cid)
    item = dict(id=uuid4().hex, quote=quote, source_kind=source_kind,
                source_title=source_title, ref=ref, note=note, at=now_iso)
    s['excerpts'].append(item)
    _save(db, cid, s)
    return item


def enqueue_later(db, cid, kind, title, ref_id, now_iso=''):
    s = view(db, cid)
    for x in s['read_later']:
        if x['kind'] == kind and x['ref_id'] == ref_id:
            return x
    item = dict(id=uuid4().hex, kind=kind, title=title, ref_id=ref_id, at=now_iso, consumed=False)
    s['read_later'].append(item)
    _save(db, cid, s)
    return item


def consume_later(db, cid, item_id, now_iso=''):
    s = view(db, cid)
    item = next((x for x in s['read_later'] if x['id'] == item_id), None)
    if not item:
        raise ValueError('队列条目不存在')
    if not item['consumed']:
        item.update(consumed=True, consumed_at=now_iso)
        _save(db, cid, s)
    return item


def inspiration_items(db, cid):
    s = view(db, cid)
    return s['excerpts'] + [dict(x, source_kind='memo') for x in s['notes']]
