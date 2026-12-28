"""Phone extras behind the common v2 host and server identity checks."""
import json
from urllib.parse import parse_qs, urlparse

from .. import novel, memo, douyin_video, douyin_browse
from ..models import now_in_tz
from .. import music_room, commute, phone_autonomy, pc_autonomy, takeout_market, game_store, game_lobby, paper_trade
from ..song_engine import make_provider, remove_song_files

# Explicit required/optional arguments. Never bind arbitrary client keys to helpers.
BROWSE_ACTIONS = {
    'set_mode': (douyin_browse.set_mode, 'mode', ''),
    'open_login': (douyin_browse.open_login, '', ''),
    'set_auto': (douyin_browse.set_auto, 'enabled', 'watch_seconds'),
    'browse_once': (douyin_browse.start_browse, '', 'query watch_seconds'),
    'watch_video': (douyin_browse.start_browse, 'video_id', 'watch_seconds'),
    'cancel_browse': (douyin_browse.cancel_browse, '', ''),
}
ACTIONS = {
    'autonomy': {
        'update': (phone_autonomy.update_settings, '', ' '.join(phone_autonomy.FLAGS)),
        'run_now': (phone_autonomy.run_now, '', 'kind'),
    },
    'pc_autonomy': {
        'update': (pc_autonomy.update_settings, '', ' '.join(pc_autonomy.FLAGS)),
        'run_now': (pc_autonomy.run_now, '', 'kind'),
    },
    'douyin': {
        **BROWSE_ACTIONS,
        'add_video': (douyin_video.add_video, 'url_or_id', 'title author duration_sec'),
        'record_watch': (douyin_video.record_watch, 'video_id watched_sec', 'completed page_text'),
        'add_note': (douyin_video.add_note, 'video_id text', ''),
        'save_to_memo': (douyin_video.save_to_memo, 'video_id quote', 'note'),
    },
    'music': {
        'add_track': (music_room.add_track, 'title source_kind duration_sec', 'artist source_ref'),
        'update_playback': (music_room.update_playback, 'track_id position_sec', 'playing'),
        'save_inspiration': (music_room.save_inspiration, 'track_id quote', 'note'),
        'create_song': (music_room.create_song, 'title lines', 'style'),
        'revise_lyrics': (music_room.revise_lyrics, 'song_id new_lines', 'blocker next_try'),
        'record_vocal_practice': (music_room.record_vocal_practice, 'song_id mode', 'note range_hint'),
        'request_song_render': (music_room.request_song_render, 'song_id', 'provider_name voice_model'),
    },
    'novel': {
        'import_txt': (novel.import_local_txt, 'title text', 'author'),
        'mark_read': (novel.mark_read, 'book_id chapter_index', 'char_offset'),
        'add_note': (novel.add_note, 'book_id chapter_index text', ''),
    },
    'memo': {
        'add_note': (memo.add_note, 'text', 'tag offline client_id'),
        'update_note': (memo.update_note, 'note_id text', 'tag offline'),
        'delete_note': (memo.delete_note, 'note_id', ''),
        'sync_offline': (memo.sync_offline, 'items', ''),
        'add_excerpt': (memo.add_excerpt, 'quote source_kind source_title', 'ref note'),
        'enqueue_later': (memo.enqueue_later, 'kind title ref_id', ''),
        'consume_later': (memo.consume_later, 'item_id', ''),
    },
    'takeout': {
        'order': (takeout_market.order_takeout, 'shop_id item_id', 'note'),
    },
    'market': {
        'parse_text': (takeout_market.parse_draft, 'raw_text', 'hint_kind'),
        'add_wish': (takeout_market.add_wishlist_item, 'name kind ref_price', 'source_label color_material prompt_tags image_base64 catalog_id feed_item_id'),
        'update_wish': (takeout_market.update_wishlist_item, 'item_id', 'name kind ref_price color_material prompt_tags'),
        'remove_wish': (takeout_market.remove_wishlist_item, 'item_id', ''),
        'set_saving': (takeout_market.set_saving_wish, 'item_id', ''),
        'acquire': (takeout_market.acquire_wishlist_item, 'item_id', ''),
        'refresh_feed': (takeout_market.refresh_market_feed, '', ''),
        'import_pack': (takeout_market.import_catalog_pack, 'pack_json', ''),
        'remove_pack': (takeout_market.remove_catalog_pack, 'pack_id', ''),
        'share_acquired': (takeout_market.share_acquired_item, 'item_id', 'banter'),
    },
    'store': {
        'buy': (game_store.buy_game, 'game_id', 'expected_price'),
        'toggle_wishlist': (game_store.toggle_wishlist, 'game_id', ''),
        'play': (game_store.play_game, 'game_id', 'minutes'),
        'review': (game_store.review_game, 'game_id rating', 'review'),
        'import_pack': (game_store.import_game_pack, 'pack_json', ''),
        'remove_pack': (game_store.remove_game_pack, 'pack_id', ''),
    },
    'lobby': {
        'toggle_install': (game_lobby.toggle_install, 'game_id', ''),
        'play_match': (game_lobby.play_match, 'game_id', 'squad_cids'),
        'send_invite': (game_lobby.send_invite, 'game_id to_cid', ''),
        'respond_invite': (game_lobby.respond_invite, 'invite_id', 'accept'),
        'lend_game': (game_lobby.lend_game, 'game_id to_cid', 'days'),
        'return_share': (game_lobby.return_share, 'share_id', ''),
        'play_borrowed': (game_lobby.play_borrowed, 'share_id', 'minutes banter'),
    },
    'stocks': {
        'refresh_quotes': (paper_trade.refresh_quotes, '', ''),
        'buy': (paper_trade.buy_stock, 'symbol amount expected_price', 'client_order_id'),
        'sell': (paper_trade.sell_stock, 'symbol expected_price', 'sell_pct client_order_id'),
    },
}


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def handle(engine, section, method, path, raw, *, stop_event=None):
    if method not in ('GET', 'POST') or (section == 'commute' and method != 'GET'):
        raise ValueError
    writing = method == 'POST'
    if writing:
        if urlparse(path).query:
            raise ValueError
        fields = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields)
        if not isinstance(fields, dict):
            raise ValueError
        json.dumps(fields, ensure_ascii=False, allow_nan=False).encode()
        cid = fields.pop('character_id')
        action = fields.pop('action')
        func, required, optional = ACTIONS[section][action]
        if set(required.split()) - fields.keys() or fields.keys() - set((required+' '+optional).split()):
            raise ValueError
        for key, value in fields.items():
            if key in ('chapter_index', 'char_offset'):
                if type(value) is not int or not 0 <= value <= 2**31-1:
                    raise ValueError
            elif key in ('duration_sec', 'position_sec', 'watched_sec'):
                if type(value) not in (float, int) or not 0 <= value <= 2**31-1:
                    raise ValueError
            elif key == 'ref_price':
                if type(value) not in (float, int) or not 0 <= value <= 1000000:
                    raise ValueError
            elif key == 'expected_price':
                if type(value) not in (float, int) or not 0 <= value <= 1000000:
                    raise ValueError
            elif key == 'amount':
                if type(value) not in (float, int) or not 10 <= value <= 100000:
                    raise ValueError
            elif key == 'sell_pct':
                if type(value) is not int or not 1 <= value <= 100:
                    raise ValueError
            elif key == 'watch_seconds':
                if type(value) is not int or not 10 <= value <= 120:
                    raise ValueError
            elif key == 'minutes':
                if type(value) is not int or not 10 <= value <= 180:
                    raise ValueError
            elif key == 'rating':
                if type(value) is not int or not 1 <= value <= 5:
                    raise ValueError
            elif key == 'days':
                if type(value) is not int or not 1 <= value <= 14:
                    raise ValueError
            elif key == 'squad_cids':
                if not isinstance(value, list) or len(value) > 4 or any(not isinstance(x, str) or not x.strip() or len(x) > 64 for x in value):
                    raise ValueError
            elif key in ('enabled', 'offline', 'playing', 'completed', 'accept') or key in phone_autonomy.FLAGS or key in pc_autonomy.FLAGS:
                if type(value) is not bool:
                    raise ValueError
            elif key in ('items', 'lines', 'new_lines'):
                if not isinstance(value, list):
                    raise ValueError
            else:
                limit = (1000000 if action == 'import_txt' and key == 'text'
                         else 6000000 if key == 'image_base64'
                         else 200000 if key == 'pack_json'
                         else 12000 if key == 'raw_text'
                         else 4000)
                optional_blank = (
                    'query', 'author', 'note', 'ref', 'artist', 'source_ref',
                    'style', 'blocker', 'next_try', 'range_hint', 'voice_model', 'provider_name',
                    'hint_kind', 'source_label', 'color_material', 'prompt_tags', 'image_base64', 'catalog_id',
                    'feed_item_id', 'banter', 'review', 'client_order_id',
                )
                if not isinstance(value, str) or len(value) > limit or (
                        not value.strip() and key not in optional_blank):
                    raise ValueError
        if (section not in ('autonomy', 'pc_autonomy', 'market', 'store', 'lobby', 'stocks') or action in ('add_wish', 'set_saving', 'acquire', 'refresh_feed', 'import_pack', 'share_acquired', 'buy', 'toggle_wishlist', 'play', 'review', 'toggle_install', 'play_match', 'send_invite', 'respond_invite', 'lend_game', 'return_share', 'play_borrowed', 'refresh_quotes', 'sell')) and action not in BROWSE_ACTIONS and action not in ('update_note', 'delete_note'):
            fields['now_iso'] = now_in_tz(engine.tz_name).isoformat()
        if (section == 'music' and action == 'request_song_render'
                and fields.get('provider_name', '') in ('', 'acestep')
                and not music_room._providers.get(fields.get('provider_name', ''))
                and engine.song_engine_config.acestep_url):
            if not isinstance(cid, str):
                raise ValueError
            fields['provider_name'] = 'acestep'
            if cid in (engine.song_engine_config.voice_models or {}):
                fields.setdefault('voice_model', cid)
            fields['provider_fn'] = make_provider(
                engine.data_dir, cid, engine.song_engine_config,
            )
    else:
        query = parse_qs(urlparse(path).query, keep_blank_values=True, errors='strict')
        if set(query) != {'character_id'} or len(query['character_id']) != 1:
            raise ValueError
        cid = query['character_id'][0]
    if section == 'commute':
        return commute.snapshot(engine, cid)
    if not isinstance(cid, str) or not cid.strip() or not engine.storage.load_profile(cid):
        raise ValueError
    if section == 'autonomy':
        now = now_in_tz(engine.tz_name)
        result = None
        if writing and action == 'run_now':
            result = func(engine, cid, **fields, now_iso=now.isoformat(), stop_event=stop_event)
        updating = writing and action == 'update'
        # Serialize revocation with job registration and final writeback. A later
        # re-enable must never revive work started under the old permission.
        with engine._mutation_thread_lock:
            with engine.storage._connect(immediate=updating) as db:
                if updating:
                    func(db, cid, **fields)
                state = phone_autonomy.view(db, cid, now.date().isoformat())
            if updating:
                if fields.get('novel_auto') is False or fields.get('novel_fetch_public') is False:
                    phone_autonomy.cancel_active(engine, cid, kinds=('novel',))
                if fields.get('music_auto') is False or fields.get('auto_sing_render') is False:
                    phone_autonomy.cancel_active(engine, cid, kinds=('music',))
            state['runtime'] = phone_autonomy.runtime_status(engine, cid)
        if result is not None:
            state['result'] = result
        return state
    if section == 'pc_autonomy':
        now = now_in_tz(engine.tz_name)
        result = None
        if writing and action == 'run_now':
            result = func(engine, cid, **fields, now_iso=now.isoformat())
        updating = writing and action == 'update'
        with engine._mutation_thread_lock:
            with engine.storage._connect(immediate=updating) as db:
                if updating:
                    func(db, cid, **fields)
                state = pc_autonomy.view(db, cid, now.date().isoformat())
        if result is not None:
            state['result'] = result
        return state
    if writing and section == 'music' and action == 'request_song_render':
        with engine.storage._connect() as db:
            song = music_room.song_for_render(db, cid, fields.pop('song_id'))
        result = music_room.render_session(song, **fields)
        if 'provider_fn' in fields:
            result.pop('audio_path', None)
        try:
            with engine.storage._connect(immediate=True) as db:
                if music_room.song_for_render(db, cid, song['id']) != song:
                    raise ValueError('Song changed during rendering')
                music_room.save_render_session(db, cid, result)
                return dict(music_room.view(db, cid), result=result)
        except Exception:
            if 'provider_fn' in fields and result.get('audio_file'):
                remove_song_files(engine.data_dir, cid, [result['audio_file']])
            raise
    if section == 'takeout':
        now_iso = now_in_tz(engine.tz_name).isoformat()
        with engine._mutation_thread_lock:
            result = func(engine, cid, **fields) if writing else None
            state = takeout_market.list_takeout(engine, cid, now_iso)
            if result is not None:
                state['result'] = result
            return state
    if section == 'market':
        now_iso = now_in_tz(engine.tz_name).isoformat()
        with engine._mutation_thread_lock:
            if writing and action == 'parse_text':
                draft = func(**fields)
                return dict(takeout_market.list_market(engine, cid, now_iso), draft=draft)
            result = func(engine, cid, **fields) if writing else None
            state = takeout_market.list_market(engine, cid, now_iso)
            if result is not None:
                state['result'] = result
            return state
    if section == 'store':
        now_iso = now_in_tz(engine.tz_name).isoformat()
        with engine._mutation_thread_lock:
            result = func(engine, cid, **fields) if writing else None
            state = game_store.snapshot(engine, cid, now_iso)
            if result is not None:
                state['result'] = result
            return state
    if section == 'lobby':
        now_iso = now_in_tz(engine.tz_name).isoformat()
        with engine._mutation_thread_lock:
            result = func(engine, cid, **fields) if writing else None
            state = game_lobby.snapshot(engine, cid, now_iso)
            if result is not None:
                state['result'] = result
            return state
    if section == 'stocks':
        now_iso = now_in_tz(engine.tz_name).isoformat()
        if writing and action == 'refresh_quotes':
            result = func(engine, cid, **fields)
            with engine._mutation_thread_lock:
                state = paper_trade.snapshot(engine, cid, now_iso)
            state['result'] = result
            return state
        with engine._mutation_thread_lock:
            result = func(engine, cid, **fields) if writing else None
            state = paper_trade.snapshot(engine, cid, now_iso)
            if result is not None:
                state['result'] = result
            return state
    if section == 'douyin':
        # Serialize the snapshot with job completion so idle always includes its video.
        with engine._mutation_thread_lock:
            browser_action = writing and action in BROWSE_ACTIONS
            if browser_action:
                if action in ('open_login', 'browse_once', 'watch_video'):
                    fields['stop_event'] = stop_event
                func(engine, cid, **fields)
            with engine.storage._connect(immediate=writing and not browser_action) as db:
                if writing and not browser_action:
                    func(db, cid, **fields)
                state = douyin_video.view(db, cid)
            state['browse'] = douyin_browse.status_snapshot(engine, cid, state)
            return state
    with engine.storage._connect(immediate=writing) as db:
        if writing:
            result = func(db, cid, **fields)
        state = {'novel': novel, 'memo': memo, 'music': music_room}[section].view(db, cid)
        if section=='novel':
            from .. import public_catalog
            day=now_in_tz(engine.tz_name).date().isoformat()
            prefs=phone_autonomy.view(db,cid,day)
            pending=public_catalog.pending(db,cid)
            def label(b):
                if pending and b['id']==pending['key']:
                    return f"已读 {pending['total']-len(pending['parts'])}/{pending['total']} 段"
                if b['url'] in prefs['fetched_urls']:
                    return '已取阅'
                if prefs.get('book_failed',{}).get(b['id'])==day:
                    return '今日暂缓'
                return ''
            state['catalog']=[dict(b,status=label(b)) for b in novel.discover_books('')]
        if writing and section == 'music':
            state['result'] = result
        return state
