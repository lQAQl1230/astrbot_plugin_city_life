"""Buckshot Roulette 4.1.1 sidecar. Only read the embedded pack, never rewrite it."""
from __future__ import annotations

import hashlib
import io
import os
import re
import struct
import subprocess
import tempfile
from pathlib import Path

TARGET = "res://scripts/DealerIntelligence.gd"
_STEAM_EXE = Path("steamapps/common/Buckshot Roulette/Buckshot Roulette_windows/Buckshot Roulette.exe")
DEFAULT_EXE = Path("E:/SteamLibrary") / _STEAM_EXE
PUBLIC_FIELDS = (
    "health_player", "health_dealer", "max_health", "live_count", "blank_count",
    "known_shell", "dealer_items", "player_items", "has_adrenaline", "player_cuffed",
    "barrel_sawed_off", "damage", "endless", "using_medicine", "allowed_actions",
)
_HEADER = struct.Struct("<4sIIIIIQ64xI")
_ENTRY = struct.Struct("<QQ16sI")


def _steam_root():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except (ImportError, OSError, TypeError, ValueError):
        return None


def _steam_libraries():
    for root in (_steam_root(), Path(os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam"):
        if not root:
            continue
        yield root
        try:
            vdf = (root / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        # Modern "path" fields and legacy numbered entries. Ignore numeric app sizes.
        for value in re.findall(r'"(?:path|\d+)"\s*"([^"]+)"', vdf, re.I):
            library = Path(value.replace("\\\\", "\\"))
            if library.is_absolute():
                yield library
    for drive in "CDEFGHIJK":
        yield Path(f"{drive}:/SteamLibrary")
        yield Path(f"{drive}:/Program Files (x86)/Steam")


def find_exe():
    override = os.getenv("CITY_BUCKSHOT_EXE", "").strip().strip('"')
    if override and Path(override).is_file():
        return Path(override)
    for library in _steam_libraries():
        exe = library / _STEAM_EXE
        if exe.is_file():
            return exe
    return DEFAULT_EXE
_VERSION = (b"GDPC", 2, 4, 1, 1, 0)


def build_pck_v2(files: dict[str, bytes]) -> bytes:
    table, payload = bytearray(), bytearray()
    for name, content in files.items():
        if not name or "\0" in name:
            raise ValueError("Invalid PCK path")
        path = name.encode("utf-8")
        path += bytes(4 - len(path) % 4)
        payload.extend(bytes(-len(payload) % 16))
        table.extend(struct.pack("<I", len(path)) + path)
        table.extend(_ENTRY.pack(len(payload), len(content), hashlib.md5(content).digest(), 0))
        payload.extend(content)
    table.extend(bytes(-(_HEADER.size + len(table)) % 16))
    return _HEADER.pack(*_VERSION, _HEADER.size + len(table), len(files)) + table + payload


pack_gdpc = build_pck_v2


def _read(stream, n):
    data = stream.read(n)
    if len(data) != n:
        raise ValueError("Truncated PCK")
    return data


def _index(stream, end):
    *version, base, count = _HEADER.unpack(_read(stream, _HEADER.size))
    if tuple(version) != _VERSION or not stream.tell() <= base <= end:
        raise ValueError("Expected unencrypted GDPC v2 for Godot 4.1.1")
    rows = {}
    for _ in range(count):
        n, = struct.unpack("<I", _read(stream, 4))
        if not 0 < n <= 65536 or stream.tell() + n + _ENTRY.size > base:
            raise ValueError("Invalid PCK directory")
        name = _read(stream, n).rstrip(b"\0").decode("utf-8")
        offset, size, digest, flags = _ENTRY.unpack(_read(stream, _ENTRY.size))
        if flags or base + offset + size > end or name in rows:
            raise ValueError("Invalid PCK entry")
        rows[name] = base + offset, size, digest
    return rows


def _content(stream, row):
    pos, size, digest = row
    stream.seek(pos)
    data = _read(stream, size)
    if hashlib.md5(data).digest() != digest:
        raise ValueError("PCK checksum mismatch")
    return data


def parse_gdpc(blob: bytes) -> dict[str, bytes]:
    stream = io.BytesIO(blob)
    return {name: _content(stream, row) for name, row in _index(stream, len(blob)).items()}


def extract_from_exe(exe_path, target_rel=TARGET) -> str:
    with Path(exe_path).open("rb") as stream:
        end = stream.seek(0, os.SEEK_END) - 12
        if end < 0:
            raise ValueError("Missing embedded PCK")
        stream.seek(end)
        n, magic = struct.unpack("<Q4s", _read(stream, 12))
        if magic != b"GDPC" or not _HEADER.size <= n <= end:
            raise ValueError("Invalid embedded PCK footer")
        stream.seek(end - n)
        rows = _index(stream, end)
        row = rows.get(target_rel) or rows.get("res://" + target_rel.removeprefix("res://"))
        if not row or row[1] > 4 * 1024 * 1024:
            raise ValueError("Missing or oversized GDScript")
        return _content(stream, row).decode("utf-8-sig")


# The stock pickup code resolves duplicate names to the dealer's own copy.
# Only advertise steals that the original animation can actually perform.
_HOOK = '''
	var pet_action = await _pet_decide(usingAdrenaline, ch)
	if pet_action.begins_with("shoot:"):
		dealerTarget = pet_action.get_slice(":", 1)
		mainLoopFinished = true
	elif pet_action != "":
		dealerWantsToUse = pet_action.get_slice(":", 1)
		match dealerWantsToUse:
			"magnifying glass":
				knownShell = shellSpawner.sequenceArray[0]
				dealerKnowsShell = true
				dealerTarget = "player" if knownShell == "live" else "self"
			"handsaw":
				usingHandsaw = true
				roundManager.barrelSawedOff = true
				roundManager.currentShotgunDamage = 2
			"handcuffs":
				roundManager.playerCuffed = true
			"beer":
				shellEject_dealer.FadeOutShell()
				dealerKnowsShell = false
				knownShell = ""
				dealerTarget = ""
			"burner phone":
				var pet_index = randi_range(1, shellSpawner.sequenceArray.size() - 1)
				if pet_index == 8: pet_index -= 1
				sequenceArray_knownShell[pet_index] = true
			"inverter":
				knownShell = "live"
				dealerKnowsShell = true
				shellSpawner.sequenceArray[0] = "live"
				dealerTarget = "player"
			"cigarettes":
				hasCigs = false
			"expired medicine":
				usingMedicine = true
	else:
'''

_HTTP = '''
const PET_API = "http://127.0.0.1:8765/api/v2/real-game/"
var _pet_server = ""

func _pet_request(url, payload = null):
	var req = HTTPRequest.new()
	add_child(req)
	req.timeout = 18.0 if payload != null else 1.0
	req.max_redirects = 0
	req.body_size_limit = 131072
	var err
	if payload == null:
		err = req.request(url)
	else:
		var headers = PackedStringArray(["Content-Type: application/json", "X-CityLife-Server-Id: " + _pet_server])
		err = req.request(url, headers, HTTPClient.METHOD_POST, JSON.stringify(payload))
	if err != OK:
		req.queue_free()
		return {}
	var response = await req.request_completed
	req.queue_free()
	if response[0] != HTTPRequest.RESULT_SUCCESS or response[1] != 200: return {}
	var obj = JSON.parse_string(response[3].get_string_from_utf8())
	if typeof(obj) != TYPE_DICTIONARY: return {}
	var data = obj.get("data", obj)
	return data if typeof(data) == TYPE_DICTIONARY else {}

'''

_HELPERS = _HTTP + '''
const PET_URL = "http://127.0.0.1:8765/api/v2/real-game/buckshot/"
var _pet_cid = ""
var _pet_finished = false
var _pet_match = ""
var _pet_known = ""
var _pet_busy = false
var _pet_turn_checking = false
var _pet_ticket = 0
var _pet_escape = false


func _pet_reset_match():
	_pet_turn_checking = false
	_pet_ticket += 1
	_pet_busy = false
	_pet_finished = false
	_pet_known = ""
	_pet_match = str(Time.get_unix_time_from_system()) + "-" + str(Time.get_ticks_usec())
	_pet_event_async("match_reset", {})

func _pet_round_start():
	_pet_event("round_start", {
		"live_count": shellSpawner.sequenceArray.count("live"),
		"blank_count": shellSpawner.sequenceArray.count("blank"),
		"max_health": roundManager.roundArray[0].startingHealth if roundManager.roundArray.size() > 0 else max(0, roundManager.health_player)
	})

func _pet_ensure_session():
	var root_bridge = get_node_or_null("/root/PetGameBridge")
	var generation = root_bridge._escape_generation if root_bridge else 0
	var state = await _pet_request(PET_API + "state")
	if root_bridge and generation != root_bridge._escape_generation: return {}
	if root_bridge: _pet_escape = root_bridge._escape_active
	if state.get("server_id", "") == "": return {}
	_pet_server = str(state.server_id)
	_pet_cid = str(state.get("dealer_cid", "gpt"))
	return state

func _pet_dual(state):
	return not _pet_escape and state.get("takeover", false) and state.get("match_mode", "") == "pet_vs_pet"

func _pet_is_ai_vs_ai():
	return _pet_dual(await _pet_ensure_session())

func _pet_can_use(item, total, shell):
	var hp = roundManager.health_opponent
	var hurt = hp < roundManager.roundArray[0].startingHealth
	match item:
		"magnifying glass": return shell == "" and total > 1
		"cigarettes": return hurt
		"expired medicine": return hurt and hp > 1 and not usingMedicine and not inv_dealerside.has("cigarettes")
		"beer": return total > 1 and shell != "live"
		"handcuffs": return total > 1 and not roundManager.playerCuffed
		"handsaw": return not roundManager.barrelSawedOff and shell != "blank"
		"burner phone": return total > 2
		"inverter": return shell == "blank"
	return false

func _pet_snapshot(has_adrenaline, nodes):
	var visible_items = []
	for child in nodes:
		if child.get_child(0) is PickupIndicator and child.get_child(1).isPlayerSide:
			visible_items.append(child.get_child(1).itemName)
	var shell = knownShell if dealerKnowsShell else ""
	var total = shellSpawner.sequenceArray.size()
	var actions = ["shoot:player", "shoot:self"]
	for item in inv_dealerside:
		if _pet_can_use(item, total, shell) and not actions.has("use:" + item):
			actions.append("use:" + item)
	if has_adrenaline:
		for item in inv_playerside:
			if not inv_dealerside.has(item) and _pet_can_use(item, total, shell) and not actions.has("steal:" + item):
				actions.append("steal:" + item)
	return {
		"health_player": roundManager.health_player,
		"health_dealer": roundManager.health_opponent,
		"max_health": roundManager.roundArray[0].startingHealth,
		"live_count": shellSpawner.sequenceArray.count("live"),
		"blank_count": shellSpawner.sequenceArray.count("blank"),
		"known_shell": shell,
		"dealer_items": inv_dealerside.duplicate(),
		"player_items": visible_items,
		"has_adrenaline": has_adrenaline,
		"player_cuffed": roundManager.playerCuffed,
		"barrel_sawed_off": roundManager.barrelSawedOff,
		"damage": roundManager.currentShotgunDamage,
		"endless": roundManager.endless,
		"using_medicine": usingMedicine,
		"allowed_actions": actions
	}

func _pet_decide(has_adrenaline, nodes):
	var ticket = _pet_ticket
	var state = await _pet_ensure_session()
	var bridge = get_node_or_null("/root/PetGameBridge")
	if _pet_escape or _pet_server == "" or not state.get("takeover", false):
		if bridge: bridge.hide_bubble()
		return ""
	var dealer_cid = str(state.get("dealer_cid", "gpt"))
	var dealer_name = str(state.get("dealer_name", "桌宠"))
	if bridge: bridge.show_thinking(dealer_cid, dealer_name)
	var snapshot = _pet_snapshot(has_adrenaline, nodes)
	var answer = await _pet_request(PET_URL + "decide", snapshot)
	var action = answer.get("action", "")
	if ticket != _pet_ticket or _pet_escape or answer.get("mode", "") != "pet" or not snapshot.allowed_actions.has(action):
		if bridge: bridge.hide_bubble()
		return ""
	_pet_cid = str(answer.get("dealer_cid", dealer_cid))
	if bridge:
		var speech = str(answer.get("speech", "")).strip_edges()
		if speech != "":
			bridge.show_speech(_pet_cid, str(answer.get("dealer_name", dealer_name)), speech, str(answer.get("thought", "")), 7.5)
		else:
			bridge.hide_bubble()
	return action

func _pet_event(kind, extra):
	if _pet_match == "": _pet_reset_match()
	_pet_event_async(kind, extra)

func _pet_event_async(kind, extra):
	var bridge = get_node_or_null("/root/PetGameBridge")
	var turn = bridge.turn if bridge else -1
	extra["event"] = kind
	extra["match_id"] = _pet_match
	extra["health_player"] = max(0, roundManager.health_player)
	extra["health_dealer"] = max(0, roundManager.health_opponent)
	var state = await _pet_ensure_session()
	if state.is_empty() or extra.match_id != _pet_match: return
	extra["dealer_cid"] = state.dealer_cid
	var answer = await _pet_request(PET_URL + "event", extra)
	if kind in ["match_reset", "round_start"]: return
	if kind == "result" and not answer.get("ok", false):
		await get_tree().create_timer(0.35).timeout
		if not (await _pet_ensure_session()).is_empty():
			answer = await _pet_request(PET_URL + "event", extra)
	if extra.match_id != _pet_match: return
	var speech = str(answer.get("speech", "")).strip_edges()
	if bridge and speech != "" and bridge.turn == turn:
		if kind == "result": bridge.turn += 1
		bridge.show_speech(str(answer.get("dealer_cid", extra["dealer_cid"])), str(answer.get("dealer_name", "桌宠")), speech, "", 6.0)

func _pet_result():
	if _pet_match == "": _pet_reset_match()
	if _pet_finished: return
	if roundManager.health_player > 0 and roundManager.health_opponent > 0: return
	_pet_finished = true
	_pet_event("result", {"result": "win" if roundManager.health_player == 0 else "loss"})

func _pet_shot(who, shell):
	_pet_known = ""
	_pet_event("shot", {"target": who, "shell": shell})
	_pet_result()

func _pet_player_shot(who, shell):
	_pet_known = ""
	_pet_event("player_shot", {"target": who, "shell": shell})
	_pet_result()

func _pet_player_item(item):
	if item == "beer": _pet_known = ""
	if item == "inverter" and _pet_known != "":
		_pet_known = "blank" if _pet_known == "live" else "live"
	_pet_event("player_item", {"item": item})

func _pet_player_snapshot(items):
	var total = shellSpawner.sequenceArray.size()
	var live = shellSpawner.sequenceArray.count("live")
	var shell = _pet_known
	if total == 1: shell = "live" if live == 1 else "blank"
	var hp = roundManager.health_player
	var maximum = roundManager.roundArray[0].startingHealth
	var actions = ["shoot:dealer", "shoot:self"]
	var ours = []
	var theirs = []
	for node in itemManager.itemSpawnParent.get_children():
		if node.is_queued_for_deletion() or node.get_child_count() < 2 or not node.get_child(0) is PickupIndicator: continue
		var branch = node.get_child(1)
		var item = branch.itemName
		if not branch.isPlayerSide:
			theirs.append(item)
			continue
		ours.append(item)
		if branch.interactionInvalid or items.has(item): continue
		match item:
			"magnifying glass":
				if shell != "": continue
			"cigarettes", "expired medicine":
				if hp >= maximum: continue
			"handcuffs":
				if roundManager.dealerCuffed: continue
			"handsaw":
				if roundManager.barrelSawedOff: continue
			"burner phone":
				if total <= 2: continue
			"beer", "inverter": pass
			_: continue
		items[item] = node
		actions.append("use:" + item)
	return {"seat": "player", "health_player": hp, "health_dealer": roundManager.health_opponent,
		"max_health": maximum, "live_count": live, "blank_count": total - live, "known_shell": shell,
		"player_items": ours, "dealer_items": theirs, "allowed_actions": actions,
		"barrel_sawed_off": roundManager.barrelSawedOff, "damage": roundManager.currentShotgunDamage}

func _pet_release():
	_pet_turn_checking = false
	_pet_ticket += 1
	_pet_busy = false
	var bridge = get_node_or_null("/root/PetGameBridge")
	if bridge: bridge.player.hide_bubble()
	itemManager.interaction.EnablePermissions(false)

func _pet_watch(ticket):
	while _pet_busy and ticket == _pet_ticket:
		await get_tree().create_timer(0.25, false).timeout
		if ticket != _pet_ticket: return
		var active = await _pet_is_ai_vs_ai()
		if ticket == _pet_ticket and not active:
			_pet_release()
			return

func _pet_turn_ready():
	return (not _pet_busy and not _pet_finished and not _pet_escape and not _pet_turn_checking
		and roundManager.deskUI_shotgun.visible and not itemManager.interaction.stealing
		and shellSpawner.sequenceArray.size() > 0)

func _pet_run_player_turn():
	if not _pet_turn_ready(): return
	_pet_turn_checking = true
	var check_ticket = _pet_ticket
	var state = await _pet_ensure_session()
	if check_ticket != _pet_ticket: return
	_pet_turn_checking = false
	if not _pet_dual(state) or not _pet_turn_ready(): return
	var items = {}
	var snapshot = _pet_player_snapshot(items)
	_pet_busy = true
	_pet_ticket += 1
	var ticket = _pet_ticket
	itemManager.interaction.DisablePermissions()
	var bridge = get_node_or_null("/root/PetGameBridge")
	if bridge: bridge.player.show_thinking(state.player_cid, state.player_name)
	_pet_watch(ticket)
	var answer = await _pet_request(PET_URL + "decide", snapshot)
	if ticket != _pet_ticket: return
	var action = answer.get("action", "")
	if answer.get("mode") != "pet" or not snapshot.allowed_actions.has(action):
		_pet_release()
		return
	if bridge:
		var speech = str(answer.get("speech", "")).strip_edges()
		if speech != "":
			bridge.player.show_speech(answer.player_cid, answer.player_name, speech, answer.get("thought", ""), 7.5)
		else:
			bridge.player.hide_bubble()
	if action.begins_with("use:"):
		var item = action.get_slice(":", 1)
		var node = items.get(item)
		if not is_instance_valid(node) or node.is_queued_for_deletion() or not node.get_child(1).isPlayerSide:
			_pet_release()
			return
		_pet_busy = false
		_pet_ticket += 1
		itemManager.interaction.PickupItemFromTable(node, item)
		return
	_pet_busy = false
	_pet_ticket += 1
	var shot_ticket = _pet_ticket
	shotgunShooting.GrabShotgun()
	shotgunShooting.btnParent_shootingChoice.hide()
	shotgunShooting.decisionText.SetUI(false)
	await get_tree().create_timer(0.5, false).timeout
	if not (await _pet_is_ai_vs_ai()) or shot_ticket != _pet_ticket:
		shotgunShooting.btnParent_shootingChoice.show()
		shotgunShooting.decisionText.SetUI(true)
		roundManager.cursor.SetCursor(true, true)
		if roundManager.cursor.controller_active: shotgunShooting.btn_you.grab_focus()
		return
	shotgunShooting.Shoot(action.get_slice(":", 1))
'''


def patch_dealer_script(source: str) -> str:
    source = source.replace("\r\n", "\n")
    if "_pet_decide" in source or source.count("func DealerChoice():") != 1:
        raise ValueError("Unsupported DealerChoice script")
    anchor = source.index("inv_playerside.append(", source.index("func DealerChoice():"))
    start = source.index("\tfor i in range(itemManager.itemArray_dealer.size()):", anchor)
    end = source.index('\tif (dealerWantsToUse != ""):', start)
    original = source[start:end]
    if "CoinFlip()" not in original or "magnifying glass" not in original:
        raise ValueError("Unrecognized dealer item scan")
    fallback = "".join("\t" + line for line in original.splitlines(keepends=True))
    source = source[:start] + _HOOK + fallback + source[end:]
    # Both lethal branches can transfer control to DeathManager before EndDealerTurn.
    for marker, call in (
        ('\t\tdeath.Kill("dealer", false, true)', "_pet_shot(who, currentRoundInChamber)"),
        ('\t\tawait(death.Kill("player", false, false))', "_pet_shot(who, currentRoundInChamber)"),
        ('\t#EJECTING SHELLS', 'if currentRoundInChamber == "blank": _pet_shot(who, currentRoundInChamber)'),
        ('\tif (outOfHealth):\n', None),
    ):
        if source.count(marker) != 1:
            raise ValueError("Unrecognized dealer settlement")
        replacement = (marker + "\t\t_pet_result()\n" if call is None else
                       marker[:len(marker) - len(marker.lstrip())] + call + "\n" + marker)
        source = source.replace(marker, replacement)
    return source + _HELPERS


make_patch = patch_dealer_script



_AUTO_GRAB = '''
var _pet_grab_ticket = 0
var _pet_grabbing = false

func _pet_grab_ready():
	# Stock LerpItem clamps the position but leaves moving true after placement.
	return not _pet_grabbing and interaction_intake.interactionAllowed and (not moving or elapsed >= lerpDuration)

func _pet_auto_grab():
	if not _pet_grab_ready(): return
	_pet_grabbing = true
	await _pet_grab_once()
	_pet_grabbing = false

func _pet_grab_once():
	_pet_grab_ticket += 1
	var ticket = _pet_grab_ticket
	if not (await roundManager.dealerAI._pet_is_ai_vs_ai()): return
	await get_tree().create_timer(0.65, false).timeout
	if not (await roundManager.dealerAI._pet_is_ai_vs_ai()): return
	if ticket != _pet_grab_ticket or not interaction_intake.interactionAllowed: return
	var before = numberOfItemsGrabbed
	GrabItem()
	# The scripted scare resumes intake on its own. Full grids use the stock return animation.
	if before == numberOfItemsGrabbed or numberOfOccupiedGrids >= 8: return
	var held = activeItem
	await get_tree().create_timer(lerpDuration + 0.25, false).timeout
	if not (await roundManager.dealerAI._pet_is_ai_vs_ai()): return
	if ticket != _pet_grab_ticket or not is_instance_valid(held) or held != activeItem: return
	var slot = gridOccupiedArray.find(false)
	if slot >= 0: PlaceDownItem(slot)
'''


def _replace_once(source, anchor, replacement):
    if source.count(anchor) != 1:
        raise ValueError(f"Unsupported Buckshot script near {anchor!r}")
    return source.replace(anchor, replacement)


def _patch_support(name, source):
    source = source.replace("\r\n", "\n")
    if name == "ShotgunShooting":
        call = "roundManager.dealerAI._pet_player_shot(who, currentRoundInChamber)"
        anchor = '\t\tawait(death.Kill("player", false, true))'
        source = _replace_once(source, anchor, "\t\t" + call + "\n" + anchor)
        anchor = '\tif (currentRoundInChamber == "blank" && who == "self"): '
        # Both blank branches and a live dealer hit pass here before any early return.
        anchor = anchor.rstrip() + " \n\t\tplayerCanGoAgain = true"
        return _replace_once(source, anchor, '\tif not playerDied: ' + call + "\n" + anchor)
    if name == "RoundManager":
        for anchor, call in (
            ("func MainBatchSetup(dealerEnterAtStart : bool):", "_pet_reset_match()"),
            ("func LoadShells():", "_pet_round_start()"),
            ("func OutOfHealth(who : String):", "_pet_result()"),
        ):
            source = _replace_once(source, anchor, anchor + "\n\tdealerAI." + call)
        source = _replace_once(source, "func SetupDeskUI():", "func SetupDeskUI(auto_play = true):")
        anchor = "\tcontroller.previousFocus = deskUI_shotgun"
        return _replace_once(source, anchor, anchor + "\n\tif auto_play: dealerAI._pet_run_player_turn()")
    if name == "ItemInteraction":
        anchor = "func InteractWith(itemName : String):"
        source = _replace_once(source, anchor, anchor + "\n\tdealerIntelligence._pet_player_item(itemName)")
        anchor = "await get_tree().create_timer(length + .2, false).timeout"
        source = _replace_once(source, anchor, anchor +
                               "\n\t\t\tdealerIntelligence._pet_known = roundManager.shellSpawner.sequenceArray[0]")
        source = _replace_once(source, "func EnablePermissions():", "func EnablePermissions(auto_play = true):")
        anchor = "\troundManager.SetupDeskUI()"
        return _replace_once(source, anchor, "\troundManager.SetupDeskUI(auto_play)")
    if name == "ItemManager":
        anchor = "interaction_intake.interactionAllowed = true"
        if source.count(anchor) != 3:
            raise ValueError("Unrecognized item intake")
        source = "".join(line + (line.split(anchor)[0] + "_pet_auto_grab()\n" if line.strip() == anchor else "")
                         for line in source.splitlines(keepends=True))
        anchor = "func PlaceDownItem(gridIndex : int):"
        return _replace_once(source, anchor, anchor + "\n\t_pet_grab_ticket += 1") + _AUTO_GRAB
    raise ValueError(name)


_SUPPORT = ("ShotgunShooting", "ItemInteraction", "RoundManager", "ItemManager")


def _patched_files(exe_path):
    files = {TARGET: patch_dealer_script(extract_from_exe(exe_path)).encode()}
    for name in _SUPPORT:
        path = f"res://scripts/{name}.gd"
        files[path] = _patch_support(name, extract_from_exe(exe_path, path)).encode()
    return files


_CONFIG = b'[autoload]\nPetGameBridge="*user://pet_buckshot_boot.gd"\n'
_BOOT = ('''extends Node
var mounted = false
var revision = 0
var turn = 0
var layer = CanvasLayer.new()
var card = PanelContainer.new()
var title = Label.new()
var headline = Label.new()
var detail = Label.new()
var fade: Tween
var style = StyleBoxFlat.new()
const THEMES = {
	"dafeiyu": [Color("#12131a"), Color("#f2f3f7"), Color("#4d6bfe")],
	"gpt": [Color("#161424"), Color("#f4f1ff"), Color("#b695ff")],
	"hajimi": [Color("#171226"), Color("#f6f1ff"), Color("#9a6aff")],
	"mang": [Color("#1f1714"), Color("#fff4ec"), Color("#d97757")]
}

var player
var left_side = false

func _init(left = false):
	left_side = left
	if not left_side: _mount()

func _ready():
	if not left_side:
		_mount()
		player = get_script().new(true)
		add_child(player)
		if mounted and DisplayServer.get_name() != "headless": _auto_loop()
	layer.layer = 128
	add_child(layer)
	layer.add_child(card)
	card.hide()
	style.set_border_width_all(2)
	style.set_corner_radius_all(14)
	style.set_content_margin_all(16)
	card.add_theme_stylebox_override("panel", style)
	var rows = VBoxContainer.new()
	card.add_child(rows)
	var font = SystemFont.new()
	font.font_names = PackedStringArray(["Microsoft YaHei UI", "Microsoft YaHei", "SimHei", "Segoe UI"])
	for label in [title, headline, detail]:
		rows.add_child(label)
		label.add_theme_font_override("font", font)
		label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	title.add_theme_font_size_override("font_size", 13)
	headline.add_theme_font_size_override("font_size", 17)
	detail.add_theme_font_size_override("font_size", 12)
	for control in [card, rows, title, headline, detail]:
		control.mouse_filter = Control.MOUSE_FILTER_IGNORE
	get_viewport().size_changed.connect(_layout)
	card.minimum_size_changed.connect(_layout)
	_layout()

func _layout():
	var viewport_width = get_viewport().get_visible_rect().size.x
	var width = clampf((viewport_width - 60.0) / 2.0, 32.0, 440.0)
	card.size = Vector2(width, 0)
	card.position = Vector2(24 if left_side else viewport_width - width - 24, 20)

func show_thinking(dealer_cid: String, dealer_name: String):
	turn += 1
	show_speech(dealer_cid, dealer_name, "正在端详牌桌、算这一枪……", "", 19.0)

func hide_bubble():
	turn += 1
	revision += 1
	if fade: fade.kill()
	card.hide()

func show_speech(dealer_cid: String, dealer_name: String, speech: String, thought: String = "", duration: float = 7.0):
	revision += 1
	var ticket = revision
	var colors = THEMES.get(dealer_cid, THEMES["gpt"])
	style.bg_color = Color(colors[0], 0.92)
	style.border_color = colors[2]
	title.add_theme_color_override("font_color", colors[2])
	headline.add_theme_color_override("font_color", colors[1])
	detail.add_theme_color_override("font_color", Color(colors[1], 0.65))
	title.text = "● " + dealer_name
	headline.text = speech
	detail.text = thought
	detail.visible = not thought.is_empty()
	card.show()
	_layout()
	if fade: fade.kill()
	card.modulate.a = 0.0
	fade = create_tween()
	fade.tween_property(card, "modulate:a", 1.0, 0.16)
	await get_tree().create_timer(duration).timeout
	if ticket != revision: return
	fade.kill()
	fade = create_tween()
	fade.tween_property(card, "modulate:a", 0.0, 0.2)
	await fade.finished
	if ticket == revision:
		card.hide()

''' + _HTTP + '''
var _escape_active = false
var _escape_generation = 0
var _stopping = false
var _signing_waiver = false
const PET_NAMES = {"dafeiyu": "feiyu", "hajimi": "hajimi", "gpt": "gpt", "mang": "mang"}

func _scene_nodes():
	var scene = get_tree().current_scene
	if not is_instance_valid(scene): return []
	return [scene] + scene.find_children("*", "", true, false)

func _input(event):
	if left_side or not (event is InputEventKey): return
	if not event.pressed or event.echo or event.keycode != KEY_ESCAPE: return
	_escape_generation += 1
	_escape_active = true
	hide_bubble()
	player.hide_bubble()
	for node in _scene_nodes():
		if node.has_method("_pet_release"):
			node._pet_escape = true
			if node._pet_busy:
				node._pet_release()
			else:
				node._pet_ticket += 1
				node._pet_turn_checking = false
		if node.has_method("_pet_auto_grab"): node._pet_grab_ticket += 1
	_stop_takeover()

func _read_state():
	var state = await _pet_request(PET_API + "state")
	if state.get("server_id", "") == "": return {}
	_pet_server = str(state.server_id)
	return state

func _stop_takeover():
	if _stopping: return
	_stopping = true
	if _pet_server == "": await _read_state()
	if _pet_server != "":
		var result = await _pet_request(PET_API + "action", {"action": "toggle_takeover", "value": false})
		if result.get("takeover") == false: _escape_active = false
	_stopping = false

func _auto_allowed(state):
	return not _escape_active and not state.get("auto_settling", false) and not state.get("auto_close_pending", false) and state.get("takeover", false) == true and state.get("match_mode", "") == "pet_vs_pet"

func _auto_loop():
	while is_inside_tree():
		await get_tree().create_timer(1.0, false).timeout
		var generation = _escape_generation
		var state = await _read_state()
		if generation != _escape_generation or _stopping or state.is_empty(): continue
		if _escape_active:
			if state.get("takeover") == false: _escape_active = false
			else: _stop_takeover()
			continue
		if state.get("auto_close_pending", false) == true:
			if state.get("auto_game_pid", 0) != OS.get_process_id(): continue
			await get_tree().create_timer(4.0).timeout
			if _escape_active or generation != _escape_generation: continue
			state = await _read_state()
			if not _escape_active and generation == _escape_generation and state.get("auto_close_pending", false) == true and state.get("auto_game_pid", 0) == OS.get_process_id():
				get_tree().quit()
				return
			continue
		if not _auto_allowed(state): continue
		for node in _scene_nodes():
			if is_instance_valid(node) and node.get_script() != null:
				_advance(node, state)

func _once(node, key):
	if node.has_meta(key): return false
	node.set_meta(key, true)
	return true

func _can_sign(node):
	return is_instance_valid(node) and node.is_inside_tree() and node.btnParent_signature.visible and node.intbranches.size() > 0 and node.intbranches[0].interactionAllowed

func _sign(node, cid):
	var generation = _escape_generation
	var short_name = PET_NAMES.get(cid, "pet")
	# Resume a partially typed waiver after control was returned.
	if "markerIndex" in node:
		for i in range(node.markerIndex): node.GetInput("", "backspace")
	for ch in short_name:
		if _escape_active or generation != _escape_generation or not _can_sign(node): return
		node.GetInput(ch, "")
		if _escape_active: return
		await get_tree().create_timer(0.12, false).timeout
	var state = await _read_state()
	if generation != _escape_generation or not _auto_allowed(state) or state.get("player_cid", "") != cid: return
	if _can_sign(node) and _once(node, &"_pet_signed"): node.GetInput("", "enter")

func _advance(node, state):
	if not _auto_allowed(state): return
	if node.has_method("SkipIntro") and node.has_method("Start"):
		if node.currentScreen != "main": return
		if node.viewing_intro:
			if _once(node, &"_pet_intro"): node.SkipIntro()
		elif node.assigningFocus and _once(node, &"_pet_started"): node.Start()
	elif node.has_method("Interaction_BathroomDoor") and node.has_method("Interaction_BackroomDoor"):
		if node.intbranch_bathroomdoor.interactionAllowed and _once(node, &"_pet_bathroom"):
			node.Interaction_BathroomDoor()
		elif node.intbranch_backroomdoor.interactionAllowed and _once(node, &"_pet_backroom"):
			node.Interaction_BackroomDoor()
	elif node.has_method("PickUpWaiver") and node.has_method("GetInput"):
		if node.intrbranch_waiver.interactionAllowed and _once(node, &"_pet_waiver"):
			node.PickUpWaiver()
		elif not _signing_waiver and not node.has_meta(&"_pet_signed") and _can_sign(node):
			_signing_waiver = true
			await _sign(node, state.get("player_cid", ""))
			_signing_waiver = false
	elif node.has_method("_pet_auto_grab"):
		if node._pet_grab_ready(): node._pet_auto_grab()
	elif node.has_method("_pet_run_player_turn"):
		node._pet_escape = false
		if node._pet_turn_ready(): node._pet_run_player_turn()
	elif node.has_method("Response") and "btnParent_doubleor" in node:
		if node.btnParent_doubleor.visible and node.intbranch_no.interactionAllowed and _once(node, &"_pet_cashout"):
			node.Response(false)
	elif node.has_method("OpenLatch") and node.has_method("OpenLid"):
		if node.intbranch_L.interactionAllowed and _once(node, &"_pet_left"): node.OpenLatch("L")
		elif node.intbranch_R.interactionAllowed and _once(node, &"_pet_right"): node.OpenLatch("R")
		elif node.intbranch_lid.interactionAllowed and _once(node, &"_pet_lid"): node.OpenLid()
	elif node.has_method("ExitGame") and "waitingForInput" in node:
		if node.waitingForInput and _once(node, &"_pet_exit"):
			node.waitingForInput = false
			node.ExitGame()
	elif node.has_method("Fly") and node.has_method("Button_Retry"):
		if node.intbranch_heavendoor.interactionAllowed and _once(node, &"_pet_fly"): node.Fly()
		elif node.buttonArray.size() > 0 and node.buttonArray[0].isActive and _once(node, &"_pet_retry"):
			node.Button_Retry()

func _mount():
	if not mounted:
		mounted = ProjectSettings.load_resource_pack("user://pet_buckshot_patch.pck", true)
''').encode("utf-8")


def _paths(exe_path):
    app = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    app /= "Godot/app_userdata/Buckshot Roulette"
    return app / "pet_buckshot_patch.pck", app / "pet_buckshot_boot.gd", Path(exe_path).parent / "override.cfg"


def _owns_config(cfg):
    return cfg.is_file() and cfg.read_bytes().replace(b"\r\n", b"\n").strip() == _CONFIG.strip()


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(content)
        finally:
            tmp.close()
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def install_mod(exe_path=DEFAULT_EXE):
    patch, boot, cfg = _paths(exe_path)
    if cfg.exists() and not _owns_config(cfg):
        raise ValueError("已有其他 override.cfg，已保留原配置")
    contents = {patch: build_pck_v2(_patched_files(exe_path)), boot: _BOOT, cfg: _CONFIG}
    previous = {}
    try:
        for path, data in contents.items():
            before = path.read_bytes() if path.exists() else None
            if before != data:
                _write(path, data)
                previous[path] = before
    except OSError:
        for path, before in reversed(previous.items()):
            if before is None:
                path.unlink(missing_ok=True)
            else:
                _write(path, before)
        raise
    return str(patch)


def uninstall_mod(exe_path=DEFAULT_EXE):
    patch, boot, cfg = _paths(exe_path)
    if _owns_config(cfg):
        cfg.unlink()
    elif cfg.is_file() and b"PetGameBridge" in cfg.read_bytes():
        raise ValueError("override.cfg 已被修改，请先检查 PetGameBridge")
    for path in (boot, patch):
        path.unlink(missing_ok=True)


def mod_status(exe_path=DEFAULT_EXE):
    patch, boot, cfg = _paths(exe_path)
    installed = False
    try:
        if _owns_config(cfg) and boot.read_bytes() == _BOOT and patch.stat().st_size < 8_000_000:
            files = parse_gdpc(patch.read_bytes())
            installed = b"_pet_run_player_turn" in files.get(TARGET, b"") and all(
                f"res://scripts/{name}.gd" in files for name in _SUPPORT)
    except (OSError, ValueError):
        pass
    return dict(installed=installed, exe=str(exe_path), override=cfg.is_file(), patch=str(patch))


def spawn_game(exe_path=DEFAULT_EXE):
    exe = Path(exe_path).resolve()
    install_mod(exe)
    return subprocess.Popen([str(exe)], cwd=str(exe.parent))


def launch_game(exe_path=DEFAULT_EXE):
    return spawn_game(exe_path).pid
