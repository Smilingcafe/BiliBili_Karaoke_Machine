# 点歌姬核心业务：点歌管线（弹幕/SC）、排序、冷却、替换与暂停指令。
import logging
import threading
import time
from datetime import datetime, timedelta

from . import db, events
from .db import SongQuestStatus, UserPlatform

log = logging.getLogger("manager")

_song_lock = threading.Lock()
_preserve_create_time = {}  # openId -> datetime（取消后保留排序时间）
_cancel_undo_stack = []     # 弹幕“取消点歌”用于管理端 Ctrl+Z 的短期恢复快照

GUARD_TEXT = ["用户", "总督", "提督", "舰长"]

# 将分组、手动顺序与自动优先级分别存储：分组确定区段，ManualSortOrder 仅确定组内顺序，自动身份与 SC 规则只为未手动排序的歌曲提供默认顺序，避免重复拖拽造成数值越界。
_LEGACY_NORMAL_MANUAL_SCORE_BASE = 10_000_000.0
_LEGACY_NORMAL_MANUAL_SCORE_MIN = 9_000_000.0
_LEGACY_REDUCED_MANUAL_SCORE_BASE = 900_000.0
_LEGACY_REDUCED_MANUAL_SCORE_MIN = 800_000.0
_LEGACY_TOP_SCORE_BASE = 100_000_000.0
_LEGACY_TOP_SCORE_MIN = 99_000_000.0
_LEGACY_BOTTOM_SCORE_BASE = -100_000_000.0
_LEGACY_BOTTOM_SCORE_MIN = -101_000_000.0

# 演唱中不是可拖动分组，但必须继续保持在置顶之前以维持原有播放行为。
_SORT_GROUP_ORDER = {"singing": 0, "top": 1, "sc": 2, "queue": 3, "bottom": 4}


def _field(song: dict, db_key: str, api_key: str):
    # 同时兼容数据库字段和管理端 snake_case 字段。
    return song.get(db_key) if db_key in song else song.get(api_key)


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def get_sort_group(song: dict, cfg: dict) -> str:
    # 返回歌曲所属排序组。
    #
    # 置顶/置底是主播显式指定的独立条，自动置顶 SC 只在该设置开启时进入SC 组。普通用户的身份信息不参与分组，故人工拖拽仍可跨越身份优先级。
    if bool(_field(song, "IsSinging", "is_singing")):
        return "singing"
    if bool(_field(song, "IsManualTop", "is_manual_top")):
        return "top"
    if bool(_field(song, "IsManualBottom", "is_manual_bottom")):
        return "bottom"
    if (bool(_field(song, "IsSuperchat", "is_superchat"))
            and cfg.get("sort_top_superchat")):
        return "sc"
    return "queue"


def _auto_sort_priority(song: dict, cfg: dict) -> float:
    # 计算当前配置下的自动默认优先级，绝不写回数据库。
    group = get_sort_group(song, cfg)
    # 置顶、置底与演唱中由分组排序决定；它们组内默认按创建时间稳定排列。
    if group in ("singing", "top", "bottom"):
        return 0.0

    num = 0.0
    if group == "sc" and cfg.get("sort_superchat_price"):
        num += max(0, _safe_int(_field(song, "SuperchatPrice", "superchat_price"))) * 100
    guard = _safe_int(_field(song, "GuardLevel", "guard_level"))
    if guard == 1 and cfg.get("sort_top_guard_zd"):
        num += 100_000.0
    elif guard == 2 and cfg.get("sort_top_guard_td"):
        num += 10_000.0
    elif guard == 3 and cfg.get("sort_top_guard_jz"):
        num += 1_000.0
    if cfg.get("sort_medal_level") and bool(_field(song, "HasFanMedal", "has_fan_medal")):
        num += max(0, _safe_int(_field(song, "FanMedalLevel", "fan_medal_level"))) * 10
    return num


def _manual_sort_group(song: dict):
    value = _field(song, "ManualSortGroup", "manual_sort_group")
    return (str(value).strip() or None) if value is not None else None


def _manual_sort_order(song: dict, group: str | None = None):
    value = _field(song, "ManualSortOrder", "manual_sort_order")
    if value is None:
        return None
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    # 手动位置只在创建它的分组内生效。SC 自动置顶开关改变时，两个队列不会因恰好相同的序号而相互抢位；重新开启后原分组的手排仍能恢复。
    stored_group = _manual_sort_group(song)
    if group is not None and stored_group not in (None, group):
        return None
    return value


def _sort_timestamp(song: dict) -> str:
    return str(_field(song, "PreservedCreateTime", "preserved_create_time")
               or _field(song, "CreateTime", "create_time") or "")


def _sort_key(song: dict, cfg: dict):
    # 稳定排序键：组 > 手动位置 > 自动身份优先级 > 创建时间。
    group = get_sort_group(song, cfg)
    group_order = _SORT_GROUP_ORDER[group]
    manual_order = _manual_sort_order(song, group)
    # 开启拖动排序后，四个可拖动组中只要存在人工位置，就永远优先于自动身份排序；新加入且尚未手排的歌曲仍按自动规则自然落在其后。
    if cfg.get("custom_sorting") and group != "singing" and manual_order is not None:
        return (group_order, 0, manual_order, 0.0, _sort_timestamp(song),
                _safe_int(_field(song, "DbId", "db_id")))
    # 同内容的 SC 是彼此独立的订单，绝不能再被合并。它们未被主播手排时，按金额从高到低展示；金额相同时按写入时间（再按 DbId）保持先来先到。
    # 手动置顶/置底和组内拖动仍使用上面的分组/人工位置，优先级不被此规则改写。
    if (group in ("sc", "queue")
            and bool(_field(song, "IsSuperchat", "is_superchat"))
            and song.get("_duplicate_sc_content")):
        return (group_order, 1, 0,
                -max(0, _safe_int(_field(song, "SuperchatPrice", "superchat_price"))),
                _sort_timestamp(song), _safe_int(_field(song, "DbId", "db_id")))
    return (group_order, 1, 0, -_auto_sort_priority(song, cfg), _sort_timestamp(song),
            _safe_int(_field(song, "DbId", "db_id")))


def _guard_text(level):
    return GUARD_TEXT[level] if 0 <= int(level or 0) < len(GUARD_TEXT) else "用户"


def _song_key(name):
    # 队列同歌判定键：保留展示用原始歌名，但英文大小写不同视为同一首。
    return str(name or "").strip().casefold()


def get_sort_score(song: dict, cfg: dict) -> float:
    # 提供 API 展示分值；实际排序统一使用 ``_sort_key``，避免展示值影响队列顺序。
    group = get_sort_group(song, cfg)
    group_score = {"singing": 4_000_000.0, "top": 3_000_000.0,
                   "sc": 2_000_000.0, "queue": 1_000_000.0,
                   "bottom": 0.0}[group]
    return group_score + _auto_sort_priority(song, cfg)


def _parse_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _time_ends(stop, time_str):
    try:
        day_start = datetime.fromisoformat(stop.get("day_start_time", "2024-01-01T00:00:00")).time()
        target = datetime.fromisoformat(time_str).time()
        now = datetime.now().time()
    except Exception:
        return False
    if day_start > target:
        if now < day_start:
            return now > target
        return False
    if now > target:
        return now < day_start
    return False


def _check_paid_grade_stop(cfg, guard_level, danmaku=True) -> bool:
    # 返回 True = 应停止（过滤）
    stop = cfg.get("stop_quest_by_paid_grade") or {}
    if not stop:
        return False
    key_map = {0: "normal", 1: "guard_zd", 2: "guard_td", 3: "guard_jz"}
    key = key_map.get(guard_level)
    if not key:
        return False
    if stop.get("switch_mode"):
        return bool(stop.get(f"disable_{key}_switch"))
    if stop.get(f"enable_disable_{key}_time"):
        return _time_ends(stop, stop.get(f"disable_{key}_time", "2024-01-01T00:00:00"))
    return False


def _get_user_last_quest(conn, open_id):
    if not open_id:
        return None
    queue_row = conn.execute(
        "SELECT MAX(_CooldownCreateUtc) AS Utc FROM SongQuests WHERE UserOpenId=? AND Status!=2 AND IsSuperchat=0", (open_id,)).fetchone()
    history_row = db.get_history_conn().execute(
        "SELECT MAX(_CooldownCreateUtc) AS Utc FROM SongQuests WHERE UserOpenId=? AND Status!=2 AND IsSuperchat=0", (open_id,)).fetchone()
    return max((row["Utc"] for row in (queue_row, history_row) if row and row["Utc"] is not None), default=None)


def _get_song_last_quest(conn, song_name):
    # 普通点歌的歌曲冷却只看普通点歌，SC 不影响普通队列。
    queue_row = conn.execute(
        "SELECT MAX(_CooldownCreateUtc) AS Utc FROM SongQuests WHERE SongName COLLATE NOCASE=? AND Status!=2 AND IsSuperchat=0", (song_name,)).fetchone()
    history_row = db.get_history_conn().execute(
        "SELECT MAX(_CooldownCreateUtc) AS Utc FROM SongQuests WHERE SongName COLLATE NOCASE=? AND Status!=2 AND IsSuperchat=0", (song_name,)).fetchone()
    return max((row["Utc"] for row in (queue_row, history_row) if row and row["Utc"] is not None), default=None)


def _cooldown_remaining(last, seconds):
    # UTC 秒值与本地历史显示隔离；没有 UTC 基准的旧记录不猜测时区。
    if last is None or seconds <= 0:
        return 0.0
    elapsed = time.time() - last
    return max(0.0, seconds - elapsed) if elapsed >= 0 else 0.0


def _cooldown_seconds(cfg, key, default):
    # 读取秒制冷却；配置损坏或空值时安全回退。
    try:
        return max(0, int(cfg.get(key, default) or 0))
    except (TypeError, ValueError):
        return int(default)


def user_cooldown_seconds(cfg, guard):
    # 与普通点歌校验共用身份冷却设置，避免悬浮提示与实际准入规则不一致。
    if guard == 1 and cfg.get("cooldown_zd_enable"):
        return _cooldown_seconds(cfg, "cooldown_zd", 10 * 60)
    if guard == 2 and cfg.get("cooldown_td_enable"):
        return _cooldown_seconds(cfg, "cooldown_td", 15 * 60)
    if guard == 3 and cfg.get("cooldown_jz_enable"):
        return _cooldown_seconds(cfg, "cooldown_jz", 25 * 60)
    return _cooldown_seconds(cfg, "cooldown_user", 30 * 60)


def user_cooldown_remaining(conn, cfg, open_id, guard):
    # 复用跨库最近普通点歌查询；取消记录与 SC 不参与用户 CD。
    if not open_id:
        return None
    last = _get_user_last_quest(conn, open_id)
    cooldown = user_cooldown_seconds(cfg, guard)
    return _cooldown_remaining(last, cooldown)


def _user_active_song_count(conn, open_id):
    # 同一用户当前仍在点歌板中的歌曲数（含正在唱、暂离、置顶/置低）。
    if not open_id:
        return 0
    return conn.execute(
        "SELECT COUNT(*) c FROM SongQuests WHERE UserOpenId=? AND Status=0", (open_id,)
    ).fetchone()["c"]


_USER_QUEUE_LIMITS = {
    "normal": ("pred_user_queue_max_normal", "普通用户"),
    "medal": ("pred_user_queue_max_medal", "粉丝牌用户"),
    "jz": ("pred_user_queue_max_jz", "舰长"),
    "td": ("pred_user_queue_max_td", "提督"),
    "zd": ("pred_user_queue_max_zd", "总督"),
}

_blacklist_cleanup_lock = threading.Lock()
_blacklist_last_cleanup = 0.0
_BLACKLIST_CLEANUP_INTERVAL = 60.0


def _user_queue_tier(guard_level, has_fan_medal):
    # 返回个人点歌板上限所属身份；大航海优先于粉丝牌。
    try:
        guard_level = int(guard_level or 0)
    except (TypeError, ValueError):
        guard_level = 0
    if guard_level == 3:
        return "jz"
    if guard_level == 2:
        return "td"
    if guard_level == 1:
        return "zd"
    return "medal" if has_fan_medal else "normal"


def _is_user_queue_full(conn, cfg, open_id, guard_level=0, has_fan_medal=False):
    # 返回 (是否到上限, 当前数, 上限, 身份名称)，0 表示不限制。
    tier = _user_queue_tier(guard_level, has_fan_medal)
    config_key, tier_name = _USER_QUEUE_LIMITS[tier]
    try:
        limit = max(0, int(cfg.get(config_key, 0) or 0))
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0 or not open_id:
        return False, 0, limit, tier_name
    count = _user_active_song_count(conn, open_id)
    return count >= limit, count, limit, tier_name


def _queue_capacity_count(conn, cfg):
    # 总队列上限随独立状态条决定：启用的置顶/置低区不占普通队列。
    clauses = ["Status=0"]
    if cfg.get("style_stage_pin_top", True):
        clauses.append("IsManualTop=0")
    if cfg.get("style_stage_pin_bottom", True):
        clauses.append("IsManualBottom=0")
    return conn.execute("SELECT COUNT(*) c FROM SongQuests WHERE " + " AND ".join(clauses)).fetchone()["c"]


def in_blive_blacklist(conn, open_id) -> bool:
    global _blacklist_last_cleanup
    now_iso = db.now_iso()
    now_mono = time.monotonic()
    if now_mono - _blacklist_last_cleanup >= _BLACKLIST_CLEANUP_INTERVAL:
        with _blacklist_cleanup_lock:
            if now_mono - _blacklist_last_cleanup >= _BLACKLIST_CLEANUP_INTERVAL:
                conn.execute("DELETE FROM BlacklistUsers WHERE EndTime < ?", (now_iso,))
                conn.commit()
                _blacklist_last_cleanup = now_mono
    # 即使物理清理被限频，查询仍排除已过期记录，拦截语义保持即时准确。
    row = conn.execute(
        "SELECT 1 FROM BlacklistUsers "
        "WHERE UserOpenId=? AND UserPlatform=0 AND EndTime>=? LIMIT 1",
        (open_id, now_iso)).fetchone()
    return row is not None


def search_playlist_with_song_name(conn, song_name):
    rows = conn.execute(
        "SELECT DISTINCT pe.* FROM PlaylistEntries pe "
        "LEFT JOIN M2M_PlaylistEntryTag m ON m.PlaylistEntryId=pe.Id "
        "LEFT JOIN PlaylistTags t ON t.Type=m.PlaylistTagType AND t.Value=m.PlaylistTagValue "
        "WHERE pe.SongName=? OR (t.Type=7 AND t.Value=?)",
        (song_name, song_name)).fetchall()
    if not rows:
        rows = conn.execute(
            "SELECT DISTINCT pe.* FROM PlaylistEntries pe "
            "LEFT JOIN M2M_PlaylistEntryTag m ON m.PlaylistEntryId=pe.Id "
            "LEFT JOIN PlaylistTags t ON t.Type=m.PlaylistTagType AND t.Value=m.PlaylistTagValue "
            "WHERE pe.SongName LIKE ? OR (t.Type=7 AND t.Value LIKE ?)",
            (f"%{song_name}%", f"%{song_name}%")).fetchall()
    # 去重（歌名+艺术家）
    seen, out = set(), []
    for r in rows:
        k = (r["SongName"], r["Artist"])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _legacy_manual_rank(song: dict, cfg: dict):
    # 从历史数值排序中提取人工位置；只接受拖拽专用数值段，避免将自动优先级固定为人工顺序。
    try:
        score = float(song.get("CustomSortingScore") or 0)
    except (TypeError, ValueError):
        return None
    group = get_sort_group(song, cfg)
    if group == "top" and _LEGACY_TOP_SCORE_MIN <= score <= _LEGACY_TOP_SCORE_BASE:
        return _LEGACY_TOP_SCORE_BASE - score
    if group == "bottom" and _LEGACY_BOTTOM_SCORE_MIN <= score <= _LEGACY_BOTTOM_SCORE_BASE:
        return _LEGACY_BOTTOM_SCORE_BASE - score
    if group in ("sc", "queue"):
        if _LEGACY_REDUCED_MANUAL_SCORE_MIN <= score <= _LEGACY_REDUCED_MANUAL_SCORE_BASE:
            return _LEGACY_REDUCED_MANUAL_SCORE_BASE - score
        if _LEGACY_NORMAL_MANUAL_SCORE_MIN <= score <= _LEGACY_NORMAL_MANUAL_SCORE_BASE:
            return _LEGACY_NORMAL_MANUAL_SCORE_BASE - score
    return None


def _migrate_legacy_manual_orders(conn, songs: list[dict], cfg: dict) -> bool:
    # 将 ``CustomSortingScore`` 的人工位置写入独立列；仅填充空列，避免覆盖现有拖拽顺序。
    # 清空已处理的数值缓存，避免后续拖拽继续累加数值。
    changed = False
    existing_orders = {}
    candidates = {}
    for song in songs:
        group = get_sort_group(song, cfg)
        if group != "singing":
            order = _manual_sort_order(song, group)
            stored_group = _manual_sort_group(song)
            if order is not None:
                if stored_group is None:
                    conn.execute("UPDATE SongQuests SET ManualSortGroup=? WHERE DbId=?", (group, song["DbId"]))
                    song["ManualSortGroup"] = group
                    changed = True
                existing_orders.setdefault(group, []).append(order)
            elif (rank := _legacy_manual_rank(song, cfg)) is not None:
                candidates.setdefault(group, []).append((rank, _sort_timestamp(song), song["DbId"], song))
        # 清空已处理的数值缓存；排序仅读取分组和手动位置。
        if song.get("CustomSortingScore") not in (None, 0, 0.0):
            conn.execute("UPDATE SongQuests SET CustomSortingScore=0 WHERE DbId=?", (song["DbId"],))
            song["CustomSortingScore"] = 0
            changed = True

    for group, rows in candidates.items():
        start = max(existing_orders.get(group, [-1])) + 1
        for rank, (_, _, _, song) in enumerate(sorted(rows, key=lambda item: item[:3]), start):
            conn.execute("UPDATE SongQuests SET ManualSortOrder=?, ManualSortGroup=? WHERE DbId=?",
                         (rank, group, song["DbId"]))
            song["ManualSortOrder"] = rank
            song["ManualSortGroup"] = group
            changed = True
    return changed


def _active_quests_sorted(conn, cfg):
    rows = conn.execute("SELECT * FROM SongQuests WHERE Status=0").fetchall()
    # 常规写入已合并同歌；仅检测到重复记录时再修复，避免每次轮询额外扫描活动表。
    seen_regular = set()
    has_regular_duplicates = False
    for row in rows:
        if row["IsSuperchat"]:
            continue
        key = _song_key(row["SongName"])
        if key in seen_regular:
            has_regular_duplicates = True
            break
        seen_regular.add(key)
    if has_regular_duplicates:
        # 修复重复记录时按 CreateTime 选择主记录；无重复时跳过额外查询。
        _merge_active_duplicates(conn)
        rows = conn.execute("SELECT * FROM SongQuests WHERE Status=0").fetchall()
    songs = [dict(r) for r in rows]
    # 仅供排序函数使用的临时标记，不落库也不暴露给 API：同名 SC 的价格与先后顺序需要独立比较，而普通歌曲、SC 与普通歌曲之间不再互相查重。
    sc_content_counts = {}
    for song in songs:
        if song.get("IsSuperchat"):
            key = _song_key(song.get("SongName"))
            if key:
                sc_content_counts[key] = sc_content_counts.get(key, 0) + 1
    for song in songs:
        if song.get("IsSuperchat"):
            song["_duplicate_sc_content"] = sc_content_counts.get(_song_key(song.get("SongName")), 0) > 1
    needs_legacy_maintenance = any(
        song.get("CustomSortingScore") not in (None, 0, 0.0)
        or (song.get("ManualSortOrder") is not None and not song.get("ManualSortGroup"))
        or song.get("SongName") is None
        or song.get("SongName") != song.get("SongName").strip()
        for song in songs
    )
    changed = (_migrate_legacy_manual_orders(conn, songs, cfg)
               if needs_legacy_maintenance else False)
    for s in songs:
        name = s.get("SongName")
        if needs_legacy_maintenance and (name is None or name != name.strip()):
            s["SongName"] = name.strip() if name is not None else None
            conn.execute("UPDATE SongQuests SET SongName=? WHERE DbId=?", (s["SongName"], s["DbId"]))
            changed = True
        s["SortGroup"] = get_sort_group(s, cfg)
        # 保留 CurrentScore 是为了兼容管理端 JSON 字段；不再用于任何排序或落库。
        s["CurrentScore"] = get_sort_score(s, cfg)
    songs.sort(key=lambda s: _sort_key(s, cfg))
    if changed:
        conn.commit()
    return songs


def _member_from_row(row):
    # 把当前点歌人提炼为同歌合并时可保留的参与者身份。
    data = dict(row)
    return {
        "open_id": data.get("UserOpenId") or "", "name": data.get("UserName") or "",
        "user_face": data.get("UserFace") or "", "guard_level": int(data.get("GuardLevel") or 0),
        "has_fan_medal": bool(data.get("HasFanMedal")),
        "fan_medal_level": int(data.get("FanMedalLevel") or 0),
        "fan_medal_name": data.get("FanMedalName") or "", "is_superchat": bool(data.get("IsSuperchat")),
        "superchat_price": int(data.get("SuperchatPrice") or 0),
        "event_msg_id": data.get("EventMsgId"),
        "is_halted": bool(data.get("PrimaryIsHalted", data.get("IsHalted"))),
    }


def _replacement_members(row):
    # 读取合并参与者，并将仅含用户名的数组标准化为成员字典。
    data = dict(row)
    members, seen = [], set()
    for item in db.parse_json_list(data.get("ReplacedUsernames")):
        if isinstance(item, dict):
            member = {
                "open_id": str(item.get("open_id") or ""), "name": str(item.get("name") or ""),
                "user_face": str(item.get("user_face") or ""), "guard_level": int(item.get("guard_level") or 0),
                "has_fan_medal": bool(item.get("has_fan_medal")),
                "fan_medal_level": int(item.get("fan_medal_level") or 0),
                "fan_medal_name": str(item.get("fan_medal_name") or ""),
                "is_superchat": bool(item.get("is_superchat")),
                "superchat_price": int(item.get("superchat_price") or 0),
                "event_msg_id": item.get("event_msg_id"), "is_halted": bool(item.get("is_halted")),
            }
        else:  # 旧数据没有 OpenId，取消时以昵称兜底匹配。
            member = {"open_id": "", "name": str(item or ""), "user_face": "", "guard_level": 0,
                      "has_fan_medal": False, "fan_medal_level": 0, "fan_medal_name": "",
                      "is_superchat": False, "superchat_price": 0, "event_msg_id": None, "is_halted": False}
        key = (member["open_id"] or "@name", member["name"])
        if member["name"] and key not in seen:
            seen.add(key)
            members.append(member)
    return members


def _same_member(member, open_id, user_name):
    if open_id and member.get("open_id"):
        return member["open_id"] == open_id
    return bool(user_name and member.get("name") == user_name)


def _append_member(members, member, primary=None):
    if primary and _same_member(primary, member.get("open_id"), member.get("name")):
        return
    if not any(_same_member(old, member.get("open_id"), member.get("name")) for old in members):
        if member.get("name") or member.get("open_id"):
            members.append(member)


def _dump_replacement_members(members):
    # 新格式保留参与者身份，API 仍会输出兼容的纯用户名列表。
    return db.dump_json_list(members)


def _user_has_halted_active_song(conn, open_id):
    if not open_id:
        return False
    if conn.execute(
        "SELECT 1 FROM SongQuests WHERE UserOpenId=? AND Status=0 AND PrimaryIsHalted=1 LIMIT 1", (open_id,)
    ).fetchone() is not None:
        return True
    # 同歌合并后，后来的点歌人存放在 ReplacedUsernames；仍须记住其暂离状态，这样该用户下一首不同歌曲才能同步进入暂离区。
    for row in conn.execute("SELECT ReplacedUsernames FROM SongQuests WHERE Status=0").fetchall():
        if any(member.get("open_id") == open_id and member.get("is_halted")
               for member in _replacement_members(row)):
            return True
    return False


def _set_user_halted(conn, open_id, user_name, halted):
    # 更新主点歌人与同歌合并参与者的暂离状态。
    if not open_id and not user_name:
        return
    if open_id:
        conn.execute("UPDATE SongQuests SET PrimaryIsHalted=? WHERE UserOpenId=? AND Status=0",
                     (1 if halted else 0, open_id))
    for row in conn.execute("SELECT * FROM SongQuests WHERE Status=0").fetchall():
        members = _replacement_members(row)
        changed = False
        for member in members:
            if _same_member(member, open_id, user_name):
                member["is_halted"] = bool(halted)
                changed = True
        # 一首合并歌曲的暂离态由所有参与者共同决定；甲、乙均暂离时，甲回来不能直接把整首歌从暂离区移走，必须等乙也回来。
        primary_halted = bool(row["PrimaryIsHalted"])
        effective_halted = primary_halted or any(m.get("is_halted") for m in members)
        if changed or int(bool(row["IsHalted"])) != int(effective_halted):
            conn.execute("UPDATE SongQuests SET IsHalted=?, ReplacedUsernames=? WHERE DbId=?",
                         (1 if effective_halted else 0, _dump_replacement_members(members), row["DbId"]))
    conn.commit()


def _is_in_independent_pin_lane(song, cfg):
    # 歌曲是否正在启用中的独立置顶/置底条内。
    return ((bool(song.get("IsManualTop")) and cfg.get("style_stage_pin_top", True))
            or (bool(song.get("IsManualBottom")) and cfg.get("style_stage_pin_bottom", True)))


def _cancel_user_active_song(conn, open_id, user_name, target_song_name=None, target_db_id=None, cfg=None):
    # 取消用户最近一首、指定歌名或指定队列项的逻辑点歌。
    #
    # 同歌参与者会逐个移除而不会误删歌曲。``target_db_id`` 仅供按序号取消使用，仍会在下方逐一校验该歌曲是否确实属于当前发言用户。
    # 弹幕客户端有时会把英文大小写或 Unicode 规范化形式原样传回。点歌合并本身已使用 _song_key，因此精确取消也必须沿用同一判定键；“精确”指完整歌名，而不是模糊子串匹配。
    target_key = _song_key(target_song_name) if target_song_name is not None else None
    cfg = cfg or {}
    candidates = []
    for row in conn.execute("SELECT * FROM SongQuests WHERE Status=0").fetchall():
        # 锁定是主播对该条目的删除保护。观众取消点歌会删除整条或从合并成员中移除自己，因此同样必须受保护，不能绕过管理端的“锁定”按钮。
        if row["IsLocked"]:
            continue
        # 独立置顶/置底条是主播固定展示区，观众不应通过普通取消、按歌名或按序号命令移除其中歌曲；管理端的 API 操作不走此函数，不受影响。
        if _is_in_independent_pin_lane(dict(row), cfg):
            continue
        if target_db_id is not None and row["DbId"] != target_db_id:
            continue
        if target_db_id is None and target_key is not None and _song_key(row["SongName"]) != target_key:
            continue
        primary = _member_from_row(row)
        members = _replacement_members(row)
        if _same_member(primary, open_id, user_name):
            candidates.append((row, True, -1, members))
            continue
        for index, member in enumerate(members):
            if _same_member(member, open_id, user_name):
                candidates.append((row, False, index, members))
                break
    if not candidates:
        return False
    row, is_primary, member_index, members = max(
        candidates, key=lambda item: (item[0]["CreateTime"] or "", item[0]["DbId"])
    )
    # 同歌合并时，首位取消会原地提升下一位；仅靠 Status=2 无法恢复被提升前的主点歌人和各参与者的暂离状态。因此在改动前保留整行快照给管理端 Ctrl+Z。
    _cancel_undo_stack.append(dict(row))
    del _cancel_undo_stack[:-20]
    if is_primary and members:
        # 首位取消时提升下一位，CreateTime/排序分不动，因此歌曲位置保持不变。
        promoted = members.pop(0)
        conn.execute(
            "UPDATE SongQuests SET UserOpenId=?, UserName=?, UserFace=?, GuardLevel=?, HasFanMedal=?, "
            "FanMedalLevel=?, FanMedalName=?, IsSuperchat=?, SuperchatPrice=?, EventMsgId=?, IsHalted=?, PrimaryIsHalted=?, "
            "ReplacedUsernames=? WHERE DbId=?",
            (promoted["open_id"], promoted["name"], promoted["user_face"], promoted["guard_level"],
             1 if promoted["has_fan_medal"] else 0, promoted["fan_medal_level"], promoted["fan_medal_name"],
             1 if promoted["is_superchat"] else 0, promoted["superchat_price"], promoted["event_msg_id"],
             1 if (promoted["is_halted"] or any(m.get("is_halted") for m in members)) else 0,
             1 if promoted["is_halted"] else 0, _dump_replacement_members(members), row["DbId"]),
        )
    elif is_primary:
        db.archive_queue_song(conn, row, SongQuestStatus.Cancelled, db.now_iso())
    else:
        members.pop(member_index)
        aggregate_halted = bool(row["PrimaryIsHalted"]) or any(m.get("is_halted") for m in members)
        conn.execute("UPDATE SongQuests SET IsHalted=?, ReplacedUsernames=? WHERE DbId=?",
                     (1 if aggregate_halted else 0, _dump_replacement_members(members), row["DbId"]))
    if open_id:
        _preserve_create_time[open_id] = row["CreateTime"]
    conn.commit()
    log.info(
        "观众取消点歌成功 queue_id=%s user=%s song=%s mode=%s replacement=%s",
        row["DbId"], user_name, row["SongName"],
        "primary" if is_primary else "merged_member", bool(members),
    )
    return True


def _queue_song_id_by_order(conn, cfg, queue_order):
    # 返回舞台/管理端当前数字序号对应的活动歌曲 DbId。
    #
    # 这里刻意复用 API 输出 ``current_queue_order`` 的规则：启用独立置顶/置底状态条时，它们显示为 ▲/▼ 而非数字，因而不参与 ``#序号`` 的计数。这样观众看到的序号与可取消目标严格一致。
    try:
        queue_order = int(queue_order)
    except (TypeError, ValueError):
        return None
    if queue_order < 1:
        return None
    current_order = 0
    for song in _active_quests_sorted(conn, cfg):
        if _is_in_independent_pin_lane(song, cfg):
            continue
        current_order += 1
        if current_order == queue_order:
            return song.get("DbId")
    return None


def undo_last_cancel(conn):
    # 恢复最近一次弹幕取消点歌，保留同歌参与者、暂离和原排序信息。
    while _cancel_undo_stack:
        snapshot = _cancel_undo_stack.pop()
        sid = snapshot.get("DbId")
        if not sid:
            continue
        # 同歌合并时只会替换主点歌人，记录仍在 queue.db；此分支须原地恢复快照，不能误以为每次“取消”都会产生一条历史记录。
        if conn.execute("SELECT 1 FROM SongQuests WHERE DbId=?", (sid,)).fetchone() is not None:
            fields = [key for key in snapshot if key != "DbId"]
            conn.execute("UPDATE SongQuests SET " + ", ".join(f"{key}=?" for key in fields) + " WHERE DbId=?",
                         [snapshot[key] for key in fields] + [sid])
            conn.commit()
            return True
        history = db.get_history_conn()
        row = db._find_song_snapshot(history, snapshot)
        if row is None:
            continue
        restored = db.restore_history_song(row["DbId"], snapshot)
        if restored is not None:
            return True
    return False


def _merge_active_duplicates(conn):
    # 仅合并普通点歌的同名记录，SC 始终保留为独立订单。
    #
    # 旧实现把所有同名记录合并，手动把一条 SC 改成另一条 SC 的内容后，下一次队列刷新会删除其中一条。现在普通歌曲仍维持既有的合并/置顶置底保护逻辑，但 SC 与 SC、SC 与普通歌曲均互不参与内容查重。
    dirty = False
    seen = {}
    rows = conn.execute(
        "SELECT * FROM SongQuests WHERE Status=0 ORDER BY CreateTime ASC"
    ).fetchall()
    for r in rows:
        if r["IsSuperchat"]:
            continue
        key = _song_key(r["SongName"])
        first = seen.get(key)
        if first is None:
            seen[key] = dict(r)
            continue
        primary = _member_from_row(first)
        members = _replacement_members(first)
        for member in [_member_from_row(r)] + _replacement_members(r):
            _append_member(members, member, primary)
        aggregate_halted = bool(first["PrimaryIsHalted"]) or any(m.get("is_halted") for m in members)
        conn.execute("UPDATE SongQuests SET IsHalted=?, ReplacedUsernames=? WHERE DbId=?",
                     (1 if aggregate_halted else 0, _dump_replacement_members(members), first["DbId"]))
        first["IsHalted"] = 1 if aggregate_halted else 0
        first["ReplacedUsernames"] = _dump_replacement_members(members)
        conn.execute("DELETE FROM SongQuests WHERE DbId=?", (r["DbId"],))
        dirty = True
    if dirty:
        conn.commit()


def _merge_into_existing(conn, song_name, open_id, user_name, member=None):
    # 普通点歌同歌名合并（须在 _song_lock 内调用）：
    # 活动队列中英文大小写等价的普通歌 → 保留最早一条的位置，把本次点歌用户加入其用户名之后（ReplacedUsernames，🐮 展示）。参与者同时记录 OpenId，以便各自取消时不误删歌曲。
    # 返回: ("same", None)  同人重复 → 调用方发失败事件("merged", first) 已合并（收到成功提示；无新记录 → 不触发冷却）(None, None)  队列无同歌名 → 走正常点歌流程
    target_key = _song_key(song_name)
    rows = [r for r in conn.execute(
        "SELECT * FROM SongQuests WHERE Status=0 AND IsSuperchat=0 ORDER BY CreateTime ASC"
    ).fetchall()
            if _song_key(r["SongName"]) == target_key]
    if not rows:
        return None, None
    first = rows[0]
    primary = _member_from_row(first)
    members = _replacement_members(first)
    if _same_member(primary, open_id, user_name) or any(
            _same_member(member, open_id, user_name) for member in members):
        return "same", None
    participant = member or {"open_id": open_id, "name": user_name, "user_face": "", "guard_level": 0,
                             "has_fan_medal": False, "fan_medal_level": 0, "fan_medal_name": "",
                             "is_superchat": False, "superchat_price": 0, "event_msg_id": None,
                             "is_halted": False}
    _append_member(members, participant, primary)
    for r in rows[1:]:
        for member in [_member_from_row(r)] + _replacement_members(r):
            _append_member(members, member, primary)
    aggregate_halted = bool(first["PrimaryIsHalted"]) or any(m.get("is_halted") for m in members)
    conn.execute("UPDATE SongQuests SET IsHalted=?, ReplacedUsernames=? WHERE DbId=?",
                 (1 if aggregate_halted else 0, _dump_replacement_members(members), first["DbId"]))
    for r in rows[1:]:
        conn.execute("DELETE FROM SongQuests WHERE DbId=?", (r["DbId"],))
    conn.commit()
    return "merged", first


def _superchat_event_exists(conn, event_id: str) -> bool:
    # 按平台 SC 事件 ID 去重，绝不退回到“按内容去重”。
    #
    # 同一句 SC 可由不同用户、不同金额多次发送；只忽略同一平台事件的网络重放。
    # 同时查询归档记录和 ``ReplacedUsernames``，避免重连后重复写入已处理事件。
    event_id = str(event_id or "").strip()
    if not event_id:
        return False
    for source in (conn, db.get_history_conn()):
        hit = source.execute(
            "SELECT 1 FROM SongQuests WHERE IsSuperchat=1 AND EventMsgId=? LIMIT 1", (event_id,)
        ).fetchone()
        if hit is not None:
            return True
        # 只解析含合并成员的 SC 行，避免正常接收路径扫描整表 JSON。
        rows = source.execute(
            "SELECT ReplacedUsernames FROM SongQuests "
            "WHERE IsSuperchat=1 AND ReplacedUsernames IS NOT NULL"
        ).fetchall()
        for row in rows:
            if any(str(member.get("event_msg_id") or "") == event_id
                   for member in _replacement_members(row)):
                return True
    return False


def get_active_songs(conn, cfg):
    return _active_quests_sorted(conn, cfg)


# ---------- 消息字段规范化（B站原始消息为 snake_case，内部统一为 camelCase） ----------
_DM_MAP = {
    "uid": "uid", "open_id": "openId", "uname": "userName", "uface": "userFace",
    "timestamp": "timestamp", "room_id": "roomId", "room_input": "roomInput", "msg": "msg",
    "fans_medal_level": "fansMedalLevel", "fans_medal_name": "fansMedalName",
    "fans_medal_room_id": "fansMedalRoomId",
    "fans_medal_wearing_status": "fansMedalWearingStatus", "guard_level": "guardLevel",
    "emoji_img_url": "emojiImgUrl", "dm_type": "dmType", "msg_id": "msgId",
}
_SC_MAP = {
    "room_id": "roomId", "uid": "uid", "open_id": "openId", "uname": "userName", "uface": "userFace",
    "message_id": "messageId", "message": "message", "rmb": "rmb", "timestamp": "timeStamp",
    "start_time": "startTime", "end_time": "endTime", "guard_level": "guardLevel",
    "fans_medal_level": "fansMedalLevel", "fans_medal_name": "fansMedalName",
    "fans_medal_wearing_status": "fansMedalWearingStatus", "msg_id": "msgId",
}


def _norm(msg: dict, mapping: dict) -> dict:
    out = dict(msg)
    for src, dst in mapping.items():
        if src in msg and dst not in out:
            out[dst] = msg[src]
    return out


def _room_id_text(value) -> str:
    # 房间号统一为十进制文本，避免整数/字符串表示不同导致同一房间校验失败。
    try:
        number = int(str(value or "").strip())
    except (TypeError, ValueError):
        return ""
    return str(number) if number > 0 else ""


def _fan_medal_state(dm: dict, cfg: dict) -> tuple[int, bool, bool, bool]:
    # 返回粉丝牌等级、是否属于当前房间、是否点亮及当前设置下是否可作为粉丝牌资格。
    level = max(0, _safe_int(dm.get("fansMedalLevel")))
    is_lit = bool(dm.get("fansMedalWearingStatus"))
    belongs_to_current_room = level > 0
    if dm.get("source") == "room":
        medal_room = _room_id_text(dm.get("fansMedalRoomId"))
        current_rooms = {
            _room_id_text(dm.get("roomId")),
            _room_id_text(dm.get("roomInput")),
        }
        current_rooms.discard("")
        # 房间号通道必须同时给出粉丝牌所属房间和当前连接房间，避免其他主播的牌通过资格判定。
        belongs_to_current_room = bool(medal_room and current_rooms and medal_room in current_rooms)
    effective = belongs_to_current_room and (is_lit or not cfg.get("pred_medal_require_lit", True))
    return level, belongs_to_current_room, is_lit, effective


# ---------- 弹幕点歌 ----------
def process_danmaku(dm_raw: dict, cfg: dict):
    dm = _norm(dm_raw, _DM_MAP)
    if dm.get("dmType") != 0:
        return
    open_id = dm.get("openId") or ""
    user_name = dm.get("userName") or ""
    raw_msg = dm.get("msg") or ""
    msg = raw_msg.strip()
    conn = db.get_conn()

    # 暂停指令
    if cfg.get("halt_enable"):
        if raw_msg == cfg.get("halt_on_command"):
            _set_user_halted(conn, open_id, user_name, True)
            return
        if raw_msg == cfg.get("halt_off_command"):
            _set_user_halted(conn, open_id, user_name, False)
            return

    # 取消点歌（同歌合并时只移除当前用户，其他参与者仍保留该歌曲）。
    # 自定义指令统一覆盖普通取消、指定歌名和按序号取消；为空时回退旧默认。
    # 不把“取消点歌回忆”这类正常歌名误判成取消指令。
    cancel_msg = raw_msg.strip()
    cancel_prefix = str(cfg.get("pred_cancel_command") or "取消点歌").strip() or "取消点歌"
    # 点歌前缀开启时，取消命令同样应接受前缀（例如 /取消点歌歌名）。先检查原文本，避免自定义取消指令自身恰好以点歌前缀开头时被错误裁掉。
    prefix = (cfg.get("pred_prefix") or "").strip()
    if not cancel_msg.startswith(cancel_prefix) and prefix:
        prefix_text = prefix + (" " if cfg.get("pred_prefix_need_space") else "")
        if cancel_msg.startswith(prefix_text):
            prefixed_cancel = cancel_msg[len(prefix_text):].strip()
            if prefixed_cancel.startswith(cancel_prefix):
                cancel_msg = prefixed_cancel
    # 支持半角/全角加号及中英文冒号，避免不同输入法导致“取消点歌+歌名”完全没有进入取消分支。没有分隔符的“取消点歌回忆”仍视为普通歌曲名。
    cancel_separators = "+＋:："
    is_plain_cancel = cancel_msg == cancel_prefix
    target_tail = cancel_msg[len(cancel_prefix):].strip() if cancel_msg.startswith(cancel_prefix) else ""
    is_target_cancel = bool(target_tail and target_tail[0] in cancel_separators)
    # 「取消点歌 #12」按当前舞台/管理端的数字序号定位歌曲。支持紧凑写法、加号/冒号分隔和全角 #；只接受完整数字，避免把正常歌名误作序号指令。
    numbered_tail = target_tail.lstrip(cancel_separators).strip()
    target_queue_order = None
    if numbered_tail.startswith(("#", "＃")):
        number_text = numbered_tail[1:].strip()
        if number_text and number_text.isdecimal():
            target_queue_order = int(number_text)
    if target_queue_order is not None:
        target_id = _queue_song_id_by_order(conn, cfg, target_queue_order)
        cancelled = bool(target_id) and _cancel_user_active_song(
            conn, open_id, user_name, target_db_id=target_id, cfg=cfg)
        if cancelled:
            return
        # 不透露该序号实际属于谁；无效序号与非本人点歌统一按无可取消处理。
        events.add_quest_event(user_name, f"#{target_queue_order}", False, "没有可取消的点歌")
        return
    # 直播间常用“/取消点歌歌名”而不是“/取消点歌+歌名”。无分隔符时只要它的完整尾部确实是本人已点的歌才执行取消；否则仍留给正常点歌逻辑，避免“取消点歌回忆”这类歌名被误判。
    is_compact_target = bool(target_tail and not is_target_cancel)
    if is_plain_cancel or is_target_cancel or is_compact_target:
        suffix = target_tail.lstrip(cancel_separators).strip()
        target_song_name = suffix or None
        cancelled = _cancel_user_active_song(conn, open_id, user_name, target_song_name, cfg=cfg)
        if cancelled:
            return
        if is_plain_cancel or is_target_cancel:
            events.add_quest_event(user_name, target_song_name, False, "没有可取消的点歌")
            return

    # 黑名单
    if in_blive_blacklist(conn, open_id):
        events.add_quest_event(user_name, None, False, "黑名单")
        return

    song_name = msg
    prefix = (cfg.get("pred_prefix") or "").strip()
    if prefix:
        text = prefix + (" " if cfg.get("pred_prefix_need_space") else "")
        if not song_name.startswith(text):
            return
        song_name = song_name[len(text):].strip()

    if not song_name:
        events.add_quest_event(user_name, None, False, "歌曲名不能为空")
        return

    if not cfg.get("pred_master"):
        events.add_quest_event(user_name, song_name, False, "停止点歌")
        return

    guard = dm.get("guardLevel") or 0
    if _check_paid_grade_stop(cfg, guard):
        events.add_quest_event(user_name, song_name, False, _guard_text(guard) + "弹幕停止点歌")
        return

    # 资格判定
    passed = False
    medal_level, has_current_room_medal, medal_is_lit, effective_medal = _fan_medal_state(dm, cfg)
    if cfg.get("pred_normal"):
        passed = True
    if not passed and cfg.get("pred_medal") and effective_medal:
        if cfg.get("pred_medal_level_min", 1) == 0 or medal_level >= cfg.get("pred_medal_level_min", 1):
            passed = True
    if not passed and guard > 0:
        if not effective_medal and not cfg.get("pred_guard_skip_medal"):
            reason = "粉丝勋章未点亮" if has_current_room_medal and not medal_is_lit else "未佩戴当前房间粉丝勋章"
            events.add_quest_event(user_name, song_name, False, reason)
            return
        if guard == 3 and cfg.get("pred_guard_jz"):
            passed = True
        elif guard == 2 and cfg.get("pred_guard_td"):
            passed = True
        elif guard == 1 and cfg.get("pred_guard_zd"):
            passed = True
    if not passed:
        if guard == 0 and not has_current_room_medal:
            events.add_quest_event(user_name, song_name, False, "未佩戴当前房间粉丝勋章")
        elif guard == 0 and has_current_room_medal and not medal_is_lit and cfg.get("pred_medal_require_lit", True):
            events.add_quest_event(user_name, song_name, False, "粉丝勋章未点亮")
        elif guard == 0 and effective_medal and medal_level < cfg.get("pred_medal_level_min", 1):
            events.add_quest_event(user_name, song_name, False, f"粉丝勋章未达到 {cfg.get('pred_medal_level_min', 1)} 级")
        elif guard > 0 and not effective_medal and cfg.get("pred_guard_skip_medal"):
            events.add_quest_event(user_name, song_name, False, f"未开启「{_guard_text(guard)}」点歌")
        return

    with _song_lock:
        # 同歌名合并（完全相同的歌名不允许出现第二条）：同人重复 → 拒绝且不计 CD/点歌数；
        # 不同人 → 并入第一条的用户名之后（原位保留），不新建记录
        participant = {
            "open_id": open_id, "name": user_name, "user_face": dm.get("userFace") or "",
            "guard_level": guard, "has_fan_medal": effective_medal,
            "fan_medal_level": medal_level,
            "fan_medal_name": dm.get("fansMedalName") or "", "is_superchat": False,
            "superchat_price": 0, "event_msg_id": dm.get("msgId"),
            "is_halted": bool(cfg.get("halt_sync_new_songs") and _user_has_halted_active_song(conn, open_id)),
        }
        kind, _first = _merge_into_existing(conn, song_name, open_id, user_name, participant)
        if kind == "same":
            events.add_quest_event(user_name, song_name, False, "歌曲已存在")
            return
        if kind == "merged":
            events.add_quest_event(user_name, song_name, True)
            return

        last = _get_user_last_quest(conn, open_id)
        cooldown = user_cooldown_seconds(cfg, guard)
        remaining = _cooldown_remaining(last, cooldown)
        if remaining > 0:
            remain = timedelta(seconds=remaining)
            events.add_quest_event(user_name, song_name, False, f"{_guard_text(guard)}冷却中：{_humanize(remain)}")
            return

        num = _queue_capacity_count(conn, cfg)
        if cfg.get("pred_queue_max", 0) > 0 and num >= cfg.get("pred_queue_max"):
            events.add_quest_event(user_name, song_name, False, "队列已满")
            return
        full, count, limit, tier_name = _is_user_queue_full(
            conn, cfg, open_id, guard, effective_medal
        )
        if full:
            events.add_quest_event(user_name, song_name, False,
                                   f"{tier_name}个人点歌板已达上限（{count}/{limit} 首）")
            return

        song = {
            "EventMsgId": dm.get("msgId"),
            "SongName": song_name,
            "Status": SongQuestStatus.Quested,
            "CreateTime": db.now_iso(),
            "IsSuperchat": False,
            "SuperchatPrice": 0,
            "UserOpenId": open_id,
            "UserPlatform": UserPlatform.BLive,
            "UserName": user_name,
            "UserFace": dm.get("userFace") or "",
            "GuardLevel": guard,
            "HasFanMedal": effective_medal,
            "FanMedalLevel": medal_level,
            "FanMedalName": dm.get("fansMedalName") or "",
            "IsHalted": bool(cfg.get("halt_sync_new_songs") and
                             _user_has_halted_active_song(conn, open_id)),
        }
        if cfg.get("preserve_order_after_cancelled") and open_id and open_id in _preserve_create_time:
            song["PreservedCreateTime"] = _preserve_create_time.pop(open_id)

        song_last = _get_song_last_quest(conn, song_name)
        song_cooldown = _cooldown_seconds(cfg, "cooldown_song", 24 * 60 * 60)
        remaining = _cooldown_remaining(song_last, song_cooldown)
        if remaining > 0:
            remain = timedelta(seconds=remaining)
            events.add_quest_event(user_name, song_name, False, "歌曲冷却中：" + _humanize(remain))
            return
        if cfg.get("pred_use_related_song"):
            matches = search_playlist_with_song_name(conn, song_name)
            if len(matches) == 1 and matches[0]["LastFinishedAt"]:
                last_finish = db.get_history_conn().execute(
                    "SELECT MAX(_CooldownFinishUtc) AS Utc FROM SongQuests WHERE RelatedPlaylistEntryId=? AND Status=1",
                    (matches[0]["Id"],)).fetchone()["Utc"]
                remaining = _cooldown_remaining(last_finish, song_cooldown)
                if remaining > 0:
                    remain = timedelta(seconds=remaining)
                    events.add_quest_event(user_name, song_name, False, "歌曲冷却中：" + _humanize(remain))
                    return

        events.add_quest_event(user_name, song_name, True)
        _insert_song(conn, song)


# ---------- SC 点歌 ----------
def process_superchat(sc_raw: dict, cfg: dict):
    sc = _norm(sc_raw, _SC_MAP)
    open_id = sc.get("openId") or ""
    user_name = sc.get("userName") or ""
    # 保留房间号通道和模拟器提供的身份信息，使 SC 的队列与舞台数据完整。
    try:
        guard = int(sc.get("guardLevel") or 0)
    except (TypeError, ValueError):
        guard = 0
    guard = guard if guard in (1, 2, 3) else 0
    has_fan_medal = bool(sc.get("fansMedalWearingStatus"))
    try:
        fan_medal_level = max(0, int(sc.get("fansMedalLevel") or 0))
    except (TypeError, ValueError):
        fan_medal_level = 0
    fan_medal_name = str(sc.get("fansMedalName") or "") if has_fan_medal else ""
    # 优先读取 Room WebSocket 的 msgId，并接受 messageId 以保持外部调用可用。
    event_id = str(sc.get("msgId") or sc.get("messageId") or "").strip()
    conn = db.get_conn()

    if in_blive_blacklist(conn, open_id):
        events.add_quest_event(user_name, None, False, "黑名单")
        return
    # SC 可由设置单独豁免点歌总开关；SC 自身开关、金额、前缀、队列和个人上限规则仍全部照常执行，绝不等同于无条件放行。
    if not cfg.get("pred_master") and not cfg.get("pred_superchat_ignore_master"):
        return
    if cfg.get("pred_superchat_price_min", 0) > 0 and cfg.get("pred_superchat_price_min") > (sc.get("rmb") or 0):
        return

    song_name = (sc.get("message") or "").strip()
    prefix = (cfg.get("pred_prefix") or "").strip()
    if prefix:
        text = prefix + (" " if cfg.get("pred_prefix_need_space") else "")
        if cfg.get("pred_superchat_prefix") and not song_name.startswith(text):
            return
        if song_name.startswith(text):
            song_name = song_name[len(text):].strip()

    if not song_name:
        events.add_quest_event(user_name, None, False, "歌曲名不能为空")
        return

    if not cfg.get("pred_superchat"):
        events.add_quest_event(user_name, None, False, "未开启「Superchat」点歌")
        return

    with _song_lock:
        if _superchat_event_exists(conn, event_id):
            log.info("忽略重复 SC 事件 event_id=%s user=%s", event_id, user_name)
            return

        # “SC 无视上限”必须成对绕过总队列和个人点歌板上限。此前只跳过pred_queue_max，提督/舰长等仍会在下方被个人上限拒绝，和设置名称及主播预期不一致。
        if not cfg.get("pred_superchat_skip_queue_max"):
            num = _queue_capacity_count(conn, cfg)
            if cfg.get("pred_queue_max", 0) > 0 and num >= cfg.get("pred_queue_max"):
                events.add_quest_event(user_name, song_name, False, "队列已满")
                return
            full, count, limit, tier_name = _is_user_queue_full(
                conn, cfg, open_id, guard, has_fan_medal
            )
            if full:
                events.add_quest_event(user_name, song_name, False,
                                       f"{tier_name}个人点歌板已达上限（{count}/{limit} 首）")
                return

        song = {
            "EventMsgId": event_id or None,
            "SongName": song_name,
            "Status": SongQuestStatus.Quested,
            "CreateTime": db.now_iso(),
            "IsSuperchat": True,
            "SuperchatPrice": int(sc.get("rmb") or 0),
            "UserOpenId": open_id,
            "UserPlatform": UserPlatform.BLive,
            "UserName": user_name,
            "UserFace": sc.get("userFace") or "",
            "GuardLevel": guard,
            "HasFanMedal": has_fan_medal,
            "FanMedalLevel": fan_medal_level,
            "FanMedalName": fan_medal_name,
            "IsHalted": bool(cfg.get("halt_sync_new_songs") and
                             _user_has_halted_active_song(conn, open_id)),
        }

        events.add_quest_event(user_name, song_name, True)
        _insert_song(conn, song)


def _insert_song(conn, song: dict):
    # 直播间 UID 写入可展示的文本字段；此前新记录把 UserId 固定写为 0，管理端虽能识别点歌人却无法提供可靠的“复制点歌人 ID”。OpenId 仍保留为内部身份匹配键，非纯数字来源也不会因转换失败丢失。
    open_id = str(song.get("UserOpenId") or "").strip()
    user_id_text = str(song.get("UserIdText") or song.get("UserId") or open_id or "").strip() or None
    try:
        numeric_user_id = int(user_id_text) if user_id_text and user_id_text.isdecimal() else 0
    except (TypeError, ValueError):
        numeric_user_id = 0
    cursor = conn.execute(
        "INSERT INTO SongQuests (CancelTime, CreateTime, CustomSortingScore, EventMsgId, FanMedalLevel, FanMedalName,"
        " FinishTime, GuardLevel, HasFanMedal, IsHalted, PrimaryIsHalted, IsLocked, IsManualTop, IsMarkedFinished, IsSinging,"
        " IsSuperchat, PreservedCreateTime, RelatedPlaylistEntryId, RelatedPlaylistSuggested, ReplacedUsernames,"
        " SongName, Status, SuperchatPrice, UserFace, UserId, UserIdText, UserName, UserOpenId, UserPlatform)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (None, song["CreateTime"], song.get("CustomSortingScore") or 0, song.get("EventMsgId"),
         song.get("FanMedalLevel") or 0, song.get("FanMedalName"),
         None, song.get("GuardLevel") or 0, 1 if song.get("HasFanMedal") else 0,
         1 if song.get("IsHalted") else 0, 1 if song.get("IsHalted") else 0, 0, 0, 0, 0,
         1 if song.get("IsSuperchat") else 0, song.get("PreservedCreateTime"),
         None, 0, song.get("ReplacedUsernames"),
         song["SongName"], song["Status"], song.get("SuperchatPrice") or 0,
         song.get("UserFace") or "", numeric_user_id, user_id_text, song["UserName"], song["UserOpenId"],
         song.get("UserPlatform") or UserPlatform.BLive))
    conn.execute('UPDATE SongQuests SET _CooldownCreateUtc=? WHERE DbId=?', (time.time(), cursor.lastrowid))
    conn.commit()
    log.info(
        "点歌已写入队列 song=%s user=%s source=%s sc_price=%s guard_level=%s medal=%s halted=%s",
        song["SongName"], song["UserName"],
        "superchat" if song.get("IsSuperchat") else "danmaku",
        song.get("SuperchatPrice") or 0, song.get("GuardLevel") or 0,
        bool(song.get("HasFanMedal")), bool(song.get("IsHalted")),
    )


def _humanize(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    total = max(0, total)
    days, total = divmod(total, 24 * 60 * 60)
    hours, total = divmod(total, 60 * 60)
    minutes, seconds = divmod(total, 60)
    parts = []
    if days:
        parts.append(f"{days}天")
    if hours:
        parts.append(f"{hours}小时")
    if minutes:
        parts.append(f"{minutes}分钟")
    if seconds or not parts:
        parts.append(f"{seconds}秒")
    return "".join(parts)
