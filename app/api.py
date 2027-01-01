# 点歌姬 Flask API：snake_case JSON、X-Json-Cache ETag 轮询与 SSE 事件。
import hashlib
import json
import logging
import os
import secrets
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta

from flask import Flask, Response, jsonify, redirect, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from . import db, events, manager
from . import excel as excel_mod
from .config import APP_VERSION, load_config, save_config
from .db import SongQuestStatus, parse_json_list
from .theme_names import (normalize_theme_name, safe_theme_asset_path, safe_theme_directory,
                          same_theme_path, synchronize_theme_metadata, theme_tree_is_link_free)

log = logging.getLogger("api")

# 运行时状态（由 main 注入）
app_holder = None       # StageApp 实例（含 blive 客户端 + reload 方法）
FRONTEND_DIR = None
PORT = 32768

GUARD_TEXT = ["用户", "总督", "提督", "舰长"]


def create_app(frontend_dir, app_instance, version=APP_VERSION):
    global FRONTEND_DIR, app_holder, APP_VERSION
    FRONTEND_DIR = frontend_dir
    app_holder = app_instance
    APP_VERSION = version
    app = Flask(__name__)
    # 独立主题编辑预览使用临时的本机端口。每个会话都有独立服务器，关闭编辑器后会主动 shutdown，避免后台端口和线程残留。
    preview_servers = {}
    preview_servers_lock = threading.Lock()
    # 大历史库统计绝不能占用 Flask 请求线程或 GUI 线程。每次统计使用独立的只读 SQLite 连接；取消时同时设置进度处理器标志并 interrupt 连接，确保用户离开页面后不会继续扫描数据库或保留连接。
    statistics_jobs = {}
    statistics_jobs_lock = threading.Lock()
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
    # 日志降噪：werkzeug 请求日志只保留 WARNING 以上（轮询类接口每秒刷屏）
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    @app.before_request
    def _track_api_request():
        request._stage_request_started = time.perf_counter()
        # 管理 API 和 OBS 共用 Flask 应用，但舞台监听绑定到所有网卡；按 WSGI 实际本地端口隔离管理路由，不能信任 Host 或转发头。
        if _is_stage_listener() and not _stage_route_allowed():
            return fail("not found", 404)
        # 管理接口约定 JSON 对象；拒绝非空的错误正文，避免各路由对列表或 null 调用 .get 后产生 500。
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.is_json and request.get_data(cache=True):
            if not isinstance(request.get_json(silent=True), dict):
                return fail("JSON 请求正文必须是对象", 400)

    def _is_stage_listener():
        if request.environ.get("stage.read_only_preview") is True:
            return True
        try:
            return int(request.environ.get("SERVER_PORT", 0)) == int(getattr(app_holder, "stage_port", 0))
        except (TypeError, ValueError):
            return False

    def _stage_route_allowed():
        if request.method not in ("GET", "HEAD"):
            return False
        if request.path in ("/", "/stage", "/api/stage/config", "/api/song/active",
                            "/api/status/room", "/api/theme", "/api/event"):
            return True
        path = request.path.lstrip("/")
        if path == "stage.html":
            return True
        if path.startswith(("css/", "js/", "font/")):
            return os.path.splitext(path)[1].lower() in {
                ".css", ".js", ".woff", ".woff2", ".ttf", ".otf",
            }
        if path.startswith("theme/"):
            relative = path[len("theme/"):]
            parts = relative.split("/")
            if len(parts) < 2 or any(part in ("", ".", "..") for part in parts):
                return False
            return os.path.splitext(parts[-1])[1].lower() in {
                ".css", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".avif",
                ".svg", ".woff", ".woff2", ".ttf", ".otf",
            }
        return False

    @app.after_request
    def _track_api_response(response):
        # 轮询与 SSE 每秒触发，成功时不记录；写操作和失败请求均保留方法、路径、状态与耗时，定位问题时无需记录请求正文或用户凭据。
        started = getattr(request, "_stage_request_started", None)
        elapsed_ms = int((time.perf_counter() - started) * 1000) if started else -1
        if request.method != "GET" or response.status_code >= 400:
            log.info("API method=%s path=%s status=%s elapsed_ms=%s",
                     request.method, request.path, response.status_code, elapsed_ms)
        return response

    @app.errorhandler(Exception)
    def _unhandled_api_error(exc):
        if isinstance(exc, HTTPException):
            return exc
        log.exception("未处理的 API 异常 method=%s path=%s", request.method, request.path)
        return fail("服务器处理请求时发生异常", 500)

    def get_blive():
        # 当前生效的读取通道（blive_source：openlive 身份码 / room 房间号弹幕）
        return (app_holder.live_client if app_holder is not None and hasattr(app_holder, "live_client")
                else (app_holder.blive if app_holder else None))

    # ---------- ETag 工具（X-Json-Cache 条件请求） ----------
    def etag_of(data):
        return hashlib.md5(data.encode("utf-8")).hexdigest()

    def json_resp(obj, status=200):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        etag = etag_of(body)
        if request.headers.get("X-Json-Cache") == etag:
            return Response(status=304)
        resp = Response(body, status=status, mimetype="application/json")
        resp.headers["X-Json-Cache"] = etag
        resp.headers["Cache-Control"] = "no-cache, no-store"
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    def fail(msg, status=400):
        return jsonify({"message": msg}), status

    def _cancel_statistics_job(job_id):
        # 停止一个统计任务；对已结束或不存在任务保持幂等。
        with statistics_jobs_lock:
            job = statistics_jobs.pop(job_id, None)
        if job is None:
            return False
        job["cancel_event"].set()
        connection = job.get("connection")
        if connection is not None:
            try:
                connection.interrupt()
            except sqlite3.Error:
                pass
        return True

    def _prune_statistics_jobs():
        # 移除客户端未领取的已完成结果，避免长期运行时积累状态。
        expires_before = time.monotonic() - 60
        with statistics_jobs_lock:
            expired = [job_id for job_id, job in statistics_jobs.items()
                       if job.get("finished_at", 0) and job["finished_at"] < expires_before]
        for job_id in expired:
            _cancel_statistics_job(job_id)

    def _safe_int(v, default=0):
        try:
            return int(v)
        except (TypeError, ValueError):
            return default

    def _to_xl_dt(s):
        # ISO 字符串 → datetime（openpyxl 原生日期单元格 + yyyy/mm/dd hh:mm:ss 格式）
        if not s:
            return None
        try:
            return datetime.fromisoformat(s)
        except Exception:
            return None

    # ---------- 歌曲序列化（snake_case） ----------
    _SNAKE_MAP = {
        "DbId": "db_id", "IsLocked": "is_locked", "IsSinging": "is_singing", "IsHalted": "is_halted",
        "EventMsgId": "event_msg_id", "SongName": "song_name", "Status": "status",
        "CreateTime": "create_time", "CancelTime": "cancel_time", "FinishTime": "finish_time",
        "IsSuperchat": "is_superchat", "SuperchatPrice": "superchat_price", "UserId": "user_id",
        "UserOpenId": "user_open_id", "UserPlatform": "user_platform", "UserName": "user_name",
        "UserFace": "user_face", "GuardLevel": "guard_level", "HasFanMedal": "has_fan_medal",
        "FanMedalLevel": "fan_medal_level", "FanMedalName": "fan_medal_name",
        "IsManualTop": "is_manual_top", "IsMarkedFinished": "is_marked_finished",
        "IsManualBottom": "is_manual_bottom",
        "PreservedCreateTime": "preserved_create_time",
        "RelatedPlaylistSuggested": "related_playlist_suggested",
        "ReplacedUsernames": "replaced_usernames", "CustomSortingScore": "custom_sorting_score",
        "ManualSortOrder": "manual_sort_order", "ManualSortGroup": "manual_sort_group",
        "UserIdText": "user_id_text",
    }
    _EXCLUDE_FIELDS = {"RelatedPlaylistEntryId", "PrimaryIsHalted"}

    def song_dict(row, cfg=None, with_score=False, with_candidates=False, record_scope=None,
                  user_quest_counts=None):
        d = {}
        for k, v in dict(row).items():
            if k in _EXCLUDE_FIELDS or str(k).startswith("_"):
                continue
            key = _SNAKE_MAP.get(k, k)
            if v is None:
                continue  # NullValueHandling.Ignore
            if k in ("IsLocked", "IsSinging", "IsHalted", "HasFanMedal", "IsManualTop",
                     "IsMarkedFinished", "IsSuperchat", "IsManualBottom", "RelatedPlaylistSuggested"):
                v = bool(v)
            d[key] = v
        if "replaced_usernames" in d:
            if d["replaced_usernames"] is None:
                del d["replaced_usernames"]
            else:
                raw_replaced = parse_json_list(d["replaced_usernames"])
                d["replaced_usernames"] = [
                    str(item.get("name") or "") if isinstance(item, dict) else str(item)
                    for item in raw_replaced
                    if (item.get("name") if isinstance(item, dict) else item)
                ]
        d["current_score"] = 0
        d["user_quest_count"] = 0
        if record_scope:
            # 两个库各自维护自增 ID；管理端删除/查看历史记录时须携带来源，不能仅凭数字 ID 猜测目标文件。
            d["record_scope"] = record_scope
        if with_score:
            d["current_score"] = manager.get_sort_score(row, cfg)
            # 由服务端确定分组，GUI 仅按这个不可伪造的结果绘制/拖拽。
            d["sort_group"] = manager.get_sort_group(row, cfg)
            if user_quest_counts is None:
                d["user_quest_count"] = _count_user_quests(d.get("user_open_id"))
            else:
                d["user_quest_count"] = user_quest_counts.get(d.get("user_open_id"), 0)
            # 仅活跃队列回传给管理端的恢复快照，不用于舞台展示。IsHalted 是聚合状态，必须同时保存主点歌人与合并参与者的原始暂离信息。
            d["undo_primary_is_halted"] = bool(dict(row).get("PrimaryIsHalted"))
            d["undo_replaced_members"] = dict(row).get("ReplacedUsernames")
        if with_candidates and row["RelatedPlaylistEntryId"]:
            d["related_playlist_entry"] = _playlist_entry_dict(
                db.get_conn().execute("SELECT * FROM PlaylistEntries WHERE Id=?", (row["RelatedPlaylistEntryId"],)).fetchone())
        return d

    def _count_user_quests(open_id):
        if not open_id:
            return 0
        return sum(conn.execute("SELECT COUNT(*) c FROM SongQuests WHERE UserOpenId=?", (open_id,)).fetchone()["c"]
                   for conn in (db.get_conn(), db.get_history_conn()))

    def _count_users_quests(open_ids):
        # 批量取得队列库与历史库中的用户点歌总数。
        result = {open_id: 0 for open_id in open_ids if open_id}
        values = list(result)
        for start in range(0, len(values), 400):
            chunk = values[start:start + 400]
            placeholders = ",".join("?" for _ in chunk)
            for source in (db.get_conn(), db.get_history_conn()):
                rows = source.execute(
                    "SELECT UserOpenId, COUNT(*) c FROM SongQuests "
                    f"WHERE UserOpenId IN ({placeholders}) GROUP BY UserOpenId", chunk
                ).fetchall()
                for row in rows:
                    result[row["UserOpenId"]] = result.get(row["UserOpenId"], 0) + row["c"]
        return result

    def _filtered_song_rows(req):
        # 在活动队列和独立历史库中应用同一组数据页筛选条件。
        sql = "SELECT * FROM SongQuests WHERE 1=1"
        params = []
        if req.get("valid_status") is not None:
            if req["valid_status"]:
                sql += " AND Status IN (%s)" % ",".join("?" * len(req["valid_status"]))
                params += [int(s) for s in req["valid_status"]]
            else:
                return []
        if req.get("song_name"):
            sql += " AND SongName" + ("=?" if req.get("song_name_exact") else " LIKE ?")
            params.append(req["song_name"] if req.get("song_name_exact") else f"%{req['song_name']}%")
        if req.get("user_name"):
            sql += " AND UserName LIKE ?"
            params.append(f"%{req['user_name']}%")
        rows = []
        for scope, conn in (("queue", db.get_conn()), ("history", db.get_history_conn())):
            rows.extend((scope, row) for row in conn.execute(sql, params).fetchall())
        return rows

    def _history_row_for_snapshot(snapshot):
        # 撤销快照携带事件或内容身份，避免跨库数字 ID 碰撞时恢复错误记录。
        identity = snapshot if isinstance(snapshot, dict) else {"db_id": _safe_int(snapshot)}
        return db._find_song_snapshot(db.get_history_conn(), identity)

    def _playlist_entry_dict(row, with_tags=True, tags_by_id=None):
        if row is None:
            return None
        d = {
            "id": row["Id"], "song_name": row["SongName"], "artist": row["Artist"],
            "comment": row["Comment"], "created_at": row["CreatedAt"],
            "last_finished_at": row["LastFinishedAt"],
            "quest_finish_count": row["QuestFinishCount"],
        }
        if with_tags:
            if tags_by_id is None:
                rows = db.get_conn().execute(
                    "SELECT t.Type, t.Value FROM PlaylistTags t JOIN M2M_PlaylistEntryTag m "
                    "ON m.PlaylistTagType=t.Type AND m.PlaylistTagValue=t.Value WHERE m.PlaylistEntryId=?",
                    (d["id"],)).fetchall()
                d["tags"] = [{"type": r["Type"], "value": r["Value"]} for r in rows]
            else:
                d["tags"] = list(tags_by_id.get(d["id"], ()))
        return d

    def _playlist_tags_by_id(conn, entry_ids):
        tags = {entry_id: [] for entry_id in entry_ids if entry_id is not None}
        values = list(tags)
        for start in range(0, len(values), 400):
            chunk = values[start:start + 400]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT m.PlaylistEntryId, t.Type, t.Value FROM PlaylistTags t "
                "JOIN M2M_PlaylistEntryTag m "
                "ON m.PlaylistTagType=t.Type AND m.PlaylistTagValue=t.Value "
                f"WHERE m.PlaylistEntryId IN ({placeholders}) "
                "ORDER BY m.PlaylistEntryId, t.Type, t.Value", chunk
            ).fetchall()
            for row in rows:
                tags[row["PlaylistEntryId"]].append(
                    {"type": row["Type"], "value": row["Value"]})
        return tags

    def _playlist_candidates_by_song(conn, song_names):
        # 等价批量执行歌单精确优先、无精确结果才模糊匹配的候选规则。
        unique_names = list(dict.fromkeys(name for name in song_names if name is not None))
        result = {name: [] for name in unique_names}

        def query(names, exact):
            if not names:
                return {}
            grouped = {name: [] for name in names}
            for start in range(0, len(names), 200):
                chunk = names[start:start + 200]
                values_sql = ",".join("(?,?)" for _ in chunk)
                params = []
                for offset, name in enumerate(chunk):
                    params.extend((start + offset, name))
                operator = "=" if exact else "LIKE"
                rhs = "requested.Name" if exact else "'%' || requested.Name || '%'"
                rows = conn.execute(
                    f"WITH requested(Idx, Name) AS (VALUES {values_sql}) "
                    "SELECT DISTINCT requested.Idx AS RequestIdx, requested.Name AS RequestName, pe.* "
                    "FROM requested JOIN PlaylistEntries pe "
                    "LEFT JOIN M2M_PlaylistEntryTag m ON m.PlaylistEntryId=pe.Id "
                    "LEFT JOIN PlaylistTags t ON t.Type=m.PlaylistTagType AND t.Value=m.PlaylistTagValue "
                    f"WHERE pe.SongName {operator} {rhs} OR (t.Type=7 AND t.Value {operator} {rhs}) "
                    "ORDER BY requested.Idx, pe.Id", params
                ).fetchall()
                for row in rows:
                    grouped[row["RequestName"]].append(row)
            return grouped

        exact_rows = query(unique_names, True)
        fallback_names = [name for name in unique_names if not exact_rows.get(name)]
        fallback_rows = query(fallback_names, False)
        for name in unique_names:
            seen = set()
            for row in exact_rows.get(name) or fallback_rows.get(name) or ():
                key = (row["SongName"], row["Artist"])
                if key in seen:
                    continue
                seen.add(key)
                result[name].append(row)
                if len(result[name]) >= 5:
                    break
        return result

    def _active_songs():
        conn = db.get_conn()
        cfg = load_config()
        songs = manager.get_active_songs(conn, cfg)
        user_counts = _count_users_quests({s.get("UserOpenId") for s in songs})
        candidates_by_song = _playlist_candidates_by_song(
            conn, [s.get("SongName") for s in songs])
        playlist_ids = {
            candidate["Id"]
            for candidates in candidates_by_song.values()
            for candidate in candidates
        }
        tags_by_id = _playlist_tags_by_id(conn, playlist_ids)
        out = []
        queue_order = 0
        for s in songs:
            d = song_dict(s, cfg, with_score=True, user_quest_counts=user_counts)
            # 启用置顶/置底悬浮条后，对应歌曲固定在独立区：既不占普通队列的数量，也不能占用下面滚动队列的序号。关闭悬浮条时则完全恢复为普通队列歌曲（保留其置顶/置底排序属性）。
            is_floating_pin = ((d.get("is_manual_top") and cfg.get("style_stage_pin_top", True))
                               or (d.get("is_manual_bottom") and cfg.get("style_stage_pin_bottom", True)))
            d["counts_toward_queue"] = not is_floating_pin
            if d["counts_toward_queue"]:
                queue_order += 1
                d["current_queue_order"] = queue_order
            else:
                d["current_queue_order"] = 0
            # 关联歌单与候选的自动关联处理。
            candidates = [dict(r) for r in candidates_by_song.get(d["song_name"], ())]
            rel_id = s.get("RelatedPlaylistEntryId")
            # 自动关联：唯一匹配且未建议过 → 落库；无匹配或关联失效 → 清理
            if rel_id is None:
                if len(candidates) == 1 and not s.get("RelatedPlaylistSuggested"):
                    conn.execute("UPDATE SongQuests SET RelatedPlaylistEntryId=?, RelatedPlaylistSuggested=1 WHERE DbId=?",
                                 (candidates[0]["Id"], d["db_id"]))
                    # 保留原有逐条关联写入的提交边界，避免异常中断时改变已落库结果。
                    conn.commit()
                    rel_id = candidates[0]["Id"]
            else:
                if len(candidates) == 0 or all(c["Id"] != rel_id for c in candidates):
                    conn.execute("UPDATE SongQuests SET RelatedPlaylistEntryId=NULL, RelatedPlaylistSuggested=0 WHERE DbId=?",
                                 (d["db_id"],))
                    conn.commit()
                    rel_id = None
            if rel_id:
                related = next((candidate for candidate in candidates
                                if candidate["Id"] == rel_id), None)
                if related is not None:
                    d["related_playlist_entry"] = _playlist_entry_dict(
                        related, tags_by_id=tags_by_id)
            d["candidate_playlist_entries"] = [
                _playlist_entry_dict(r, tags_by_id=tags_by_id) for r in candidates]
            out.append(d)
        finished = db.get_history_conn().execute(
            "SELECT COUNT(*) c FROM SongQuests WHERE IsMarkedFinished=1"
        ).fetchone()["c"]
        return out, finished

    # ================= 队列/歌曲 =================
    @app.route("/api/status/room")
    def status_room():
        if get_blive() and get_blive().is_connected:
            a = get_blive().anchor or {}
            if _is_stage_listener():
                return json_resp({"connected": True, "room_id": a.get("room_id")})
            return json_resp({"connected": True, "room_id": a.get("room_id"), "user_name": a.get("uname"),
                              "user_id": a.get("uid"), "user_face": a.get("uface"),
                              "source": (load_config().get("blive_source") or "openlive")})
        if _is_stage_listener():
            return json_resp({"connected": False, "room_id": load_config().get("room_id")})
        retry = getattr(app_holder, "connection_retry_status", None)
        return json_resp({"connected": False, **(retry() if callable(retry) else {})})

    @app.route("/api/room/reconnect", methods=["POST"])
    def reconnect_room():
        reconnect = getattr(app_holder, "reload_config_in_background", None)
        if not callable(reconnect):
            return fail("连接服务不可用", 503)
        return json_resp({"ok": bool(reconnect(force=True))})

    # ---------- 房间号模式：可选二维码登录 ----------登录态单独保存，不写入或随主题切换，账号会话不会被舞台外观覆盖。
    @app.route("/api/room-login/status")
    def room_login_status():
        client = getattr(app_holder, "danmu", None) if app_holder else None
        # 持久化凭据独立于 WebSocket 连接状态：连接刚断开、启动重连中或客户端尚未创建时，GUI 仍必须能展示并删除本机的隐私凭据。
        from .config import load_room_login_cookies
        saved = load_room_login_cookies()
        status = dict(getattr(client, "login_status", None) or {})
        status.setdefault("logged_in", False)
        status.setdefault("uid", "")
        status.setdefault("persistent", False)
        status["credentials_saved"] = bool(saved.get("SESSDATA"))
        return json_resp(status)

    @app.route("/api/room-login/qrcode", methods=["POST"])
    def room_login_qrcode():
        try:
            from .blive import begin_room_login
            return json_resp(begin_room_login())
        except Exception as exc:
            log.warning("获取房间号登录二维码失败：%s", exc)
            return fail("获取登录二维码失败，请检查网络后重试")

    @app.route("/api/room-login/poll")
    def room_login_poll():
        try:
            from .blive import poll_room_login
            result = poll_room_login(request.args.get("qrcode_key", ""))
            if result.get("status") == "success":
                client = getattr(app_holder, "danmu", None) if app_holder else None
                if not client:
                    return fail("弹幕客户端尚未启动")
                from .config import save_room_login_cookies
                cookies = result.pop("cookies", {})
                save_room_login_cookies(cookies)
                client.set_login_cookies(cookies, persistent=True)
                # 已连接房间需重新握手，才能让服务端按登录身份下发弹幕信息。
                client.disconnect()
                if app_holder:
                    app_holder.reload_config_in_background()
            return json_resp(result)
        except Exception as exc:
            log.warning("轮询房间号登录失败：%s", exc)
            return fail("登录状态查询失败，请重试")

    @app.route("/api/room-login", methods=["DELETE"])
    def room_login_logout():
        client = getattr(app_holder, "danmu", None) if app_holder else None
        from .config import clear_room_login_cookies
        clear_room_login_cookies()
        if client:
            client.clear_login()
            client.disconnect()
            if app_holder:
                app_holder.reload_config_in_background()
        log.info("已删除本机保存的房间号登录凭据")
        return json_resp({"ok": True})

    # 弹幕监视面板数据：两个通道读到的每条原始消息（含守卫/粉丝牌状态）
    @app.route("/api/live/watch")
    def live_watch():
        from app import events
        take = request.args.get("take", default=100, type=int)
        return json_resp({"items": events.get_live_watch(take)})

    @app.route("/api/song/active")
    def song_active():
        songs, finished = _active_songs()
        if _is_stage_listener():
            # 舞台只接收其渲染必需的公开字段，不将用户 OpenID、头像 URL、事件 ID 或管理状态暴露到外网监听。
            stage_fields = {
                "db_id", "song_name", "user_name", "guard_level", "has_fan_medal",
                "fan_medal_level", "fan_medal_name", "is_superchat", "superchat_price",
                "is_singing", "is_halted", "is_manual_top", "is_manual_bottom",
                "replaced_usernames", "current_queue_order", "counts_toward_queue",
            }
            songs = [{key: value for key, value in song.items() if key in stage_fields}
                     | ({"related_playlist_entry": {
                            key: song["related_playlist_entry"][key]
                            for key in ("id", "song_name")
                            if key in song["related_playlist_entry"]
                        }} if isinstance(song.get("related_playlist_entry"), dict) else {})
                     for song in songs]
        return json_resp({"songs": songs, "finished": finished,
                          "queue_total": sum(1 for song in songs if song.get("counts_toward_queue", True))})

    @app.route("/api/song/user-cooldown")
    def song_user_cooldown():
        # 仅管理监听可查询；用队列记录中的用户身份，不按昵称匹配以免串用户。
        song_id = request.args.get("id", type=int)
        conn = db.get_conn()
        song = conn.execute(
            "SELECT UserOpenId, GuardLevel FROM SongQuests WHERE DbId=? AND Status=0",
            (song_id,)).fetchone()
        if song is None:
            return fail("歌曲不在队列中", 404)
        remaining = manager.user_cooldown_remaining(
            conn, load_config(), song["UserOpenId"], song["GuardLevel"])
        return json_resp({"remaining_seconds": remaining})

    @app.route("/api/song/finished-count/reset", methods=["POST"])
    def reset_finished_count():
        # 将队列页的“已唱”会话计数归零，不删除也不改变历史记录状态。
        history = db.get_history_conn()
        changed = history.execute(
            "UPDATE SongQuests SET IsMarkedFinished=0 WHERE IsMarkedFinished=1"
        ).rowcount
        history.commit()
        log.info("已唱计数已清空 affected=%d", changed)
        return json_resp({"ok": True, "cleared": changed})

    def _run_statistics_job(job_id, job):
        # 以独立只读连接汇总当前队列和历史库；只在数据页主动打开时运行。
        started = time.perf_counter()
        connection = None
        try:
            # 不使用 get_conn()/get_history_conn()：该工作线程不应借用业务线程的连接，也不允许统计意外创建或修改任一数据库。
            connection = sqlite3.connect(db.HISTORY_DB_PATH, check_same_thread=False)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            connection.execute("ATTACH DATABASE ? AS queue_db", (db.QUEUE_DB_PATH,))
            with statistics_jobs_lock:
                if statistics_jobs.get(job_id) is not job or job["cancel_event"].is_set():
                    return
                job["connection"] = connection

            def _stop_requested():
                return 1 if job["cancel_event"].is_set() else 0

            # 每批 SQLite 虚拟机指令检查一次，COUNT/GROUP BY 扫描期间也可取消。
            connection.set_progress_handler(_stop_requested, 5000)
            sources = """
                WITH all_songs AS (
                    SELECT Status, SongName, UserName, UserOpenId, IsSuperchat,
                           CreateTime, FinishTime, CancelTime
                    FROM main.SongQuests
                    UNION ALL
                    SELECT Status, SongName, UserName, UserOpenId, IsSuperchat,
                           CreateTime, FinishTime, CancelTime
                    FROM queue_db.SongQuests
                )
            """
            meta = connection.execute(sources + """
                SELECT
                    COUNT(*) AS total_requests,
                    SUM(CASE WHEN Status=0 THEN 1 ELSE 0 END) AS queued_count,
                    SUM(CASE WHEN Status=1 THEN 1 ELSE 0 END) AS finished_count,
                    SUM(CASE WHEN Status=2 THEN 1 ELSE 0 END) AS cancelled_count,
                    COUNT(DISTINCT CASE
                        WHEN TRIM(COALESCE(UserOpenId, '')) <> '' THEN UserOpenId
                        WHEN TRIM(COALESCE(UserName, '')) <> '' THEN UserName
                        ELSE NULL END) AS unique_users,
                    COUNT(DISTINCT NULLIF(TRIM(COALESCE(SongName, '')), '')) AS unique_songs,
                    SUM(CASE WHEN IsSuperchat=1 THEN 1 ELSE 0 END) AS superchat_count,
                    MIN(CreateTime) AS first_request_time,
                    MAX(COALESCE(FinishTime, CancelTime, CreateTime)) AS last_activity_time
                FROM all_songs
            """).fetchone()
            top_user = connection.execute(sources + """
                SELECT COALESCE(MAX(NULLIF(UserName, '')), '未知用户') AS name,
                       COUNT(*) AS request_count,
                       SUM(CASE WHEN Status=1 THEN 1 ELSE 0 END) AS finished_count,
                       SUM(CASE WHEN Status=2 THEN 1 ELSE 0 END) AS cancelled_count
                FROM all_songs
                GROUP BY COALESCE(NULLIF(UserOpenId, ''), NULLIF(UserName, ''), '未知用户')
                ORDER BY request_count DESC, finished_count DESC, MAX(CreateTime) DESC
                LIMIT 1
            """).fetchone()
            top_song = connection.execute(sources + """
                SELECT SongName AS name, COUNT(*) AS request_count,
                       SUM(CASE WHEN Status=1 THEN 1 ELSE 0 END) AS finished_count
                FROM all_songs
                WHERE TRIM(COALESCE(SongName, '')) <> ''
                GROUP BY SongName
                ORDER BY request_count DESC, finished_count DESC, MAX(CreateTime) DESC
                LIMIT 1
            """).fetchone()
            if job["cancel_event"].is_set():
                return
            total = int(meta["total_requests"] or 0)
            finished = int(meta["finished_count"] or 0)
            result = {
                "total_requests": total,
                "queued_count": int(meta["queued_count"] or 0),
                "finished_count": finished,
                "cancelled_count": int(meta["cancelled_count"] or 0),
                "completion_rate": round((finished / total * 100) if total else 0, 1),
                "unique_users": int(meta["unique_users"] or 0),
                "unique_songs": int(meta["unique_songs"] or 0),
                "superchat_count": int(meta["superchat_count"] or 0),
                "first_request_time": meta["first_request_time"],
                "last_activity_time": meta["last_activity_time"],
                "top_user": dict(top_user) if top_user is not None else None,
                "top_song": dict(top_song) if top_song is not None else None,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
            with statistics_jobs_lock:
                if statistics_jobs.get(job_id) is job and not job["cancel_event"].is_set():
                    job.update(state="done", result=result, finished_at=time.monotonic())
        except sqlite3.OperationalError as exc:
            # interrupt() / progress handler 会以 interrupted 结束查询，这是预期的取消路径，不能被记录为应用异常或把错误展示给已经离开页面的用户。
            if not job["cancel_event"].is_set() and "interrupted" not in str(exc).lower():
                log.warning("统计任务失败 job=%s error=%s", job_id, exc)
                with statistics_jobs_lock:
                    if statistics_jobs.get(job_id) is job:
                        job.update(state="failed", error="统计数据时发生数据库错误", finished_at=time.monotonic())
        except Exception:
            if not job["cancel_event"].is_set():
                log.exception("统计任务异常 job=%s", job_id)
                with statistics_jobs_lock:
                    if statistics_jobs.get(job_id) is job:
                        job.update(state="failed", error="统计数据时发生异常", finished_at=time.monotonic())
        finally:
            if connection is not None:
                try:
                    connection.set_progress_handler(None, 0)
                    connection.close()
                except sqlite3.Error:
                    pass
            with statistics_jobs_lock:
                if statistics_jobs.get(job_id) is job:
                    job["connection"] = None

    @app.route("/api/statistics/start", methods=["POST"])
    def start_statistics():
        _prune_statistics_jobs()
        # 单个桌面程序只需要一份数据页统计；重新打开时先停止旧扫描。
        with statistics_jobs_lock:
            old_jobs = list(statistics_jobs)
        for old_job_id in old_jobs:
            _cancel_statistics_job(old_job_id)
        job_id = secrets.token_urlsafe(18)
        job = {"state": "running", "cancel_event": threading.Event(), "connection": None}
        with statistics_jobs_lock:
            statistics_jobs[job_id] = job
        threading.Thread(target=_run_statistics_job, args=(job_id, job),
                         name="stage-statistics", daemon=True).start()
        return json_resp({"job_id": job_id})

    @app.route("/api/statistics/status")
    def statistics_status():
        job_id = request.args.get("job_id", "")
        with statistics_jobs_lock:
            job = statistics_jobs.get(job_id)
            if job is None:
                return fail("统计任务不存在或已取消", 404)
            payload = {"state": job.get("state", "running")}
            if payload["state"] == "done":
                payload["result"] = job.get("result", {})
            elif payload["state"] == "failed":
                payload["message"] = job.get("error", "统计失败")
        return json_resp(payload)

    @app.route("/api/statistics/cancel", methods=["POST"])
    def cancel_statistics():
        req = request.get_json(silent=True) or {}
        _cancel_statistics_job(str(req.get("job_id") or ""))
        return json_resp({"ok": True})

    @app.route("/api/song", methods=["POST"])
    def get_songs():
        req = request.get_json(silent=True) or {}
        total = _filtered_song_rows(req)
        total_count = len(total)
        skip = max(0, _safe_int(req.get("skip"), 0))
        take = max(0, _safe_int(req.get("take"), 0))
        total = sorted(total, key=lambda item: item[1]["CreateTime"] or "", reverse=True)
        rows = total[skip:skip + take]
        active, _ = _active_songs()
        order_map = {s["db_id"]: i + 1 for i, s in enumerate(active)}
        songs = []
        for scope, row in rows:
            d = song_dict(row, record_scope=scope)
            d["current_queue_order"] = order_map.get(d["db_id"], 0) if scope == "queue" else 0
            songs.append(d)
        return json_resp({"songs": songs, "total": total_count})

    @app.route("/api/history/import-legacy", methods=["POST"])
    def import_legacy_history():
        # 从旧数据根导入历史；底层明确排除队列中歌曲。
        try:
            result = db.import_legacy_history()
        except RuntimeError as exc:
            return fail(str(exc), 400)
        messages = {
            "legacy-missing": "未找到可导入的旧历史记录",
            "same-path": "当前数据已经位于该位置，无需导入",
            "history-missing": "旧数据中没有可导入的点歌历史",
            "invalid-history": "旧历史记录格式不受支持",
        }
        if result.get("reason") in messages:
            return fail(messages[result["reason"]], 404)
        log.info("旧历史导入完成 imported=%s skipped=%s", result.get("imported", 0), result.get("skipped", 0))
        return json_resp(result)

    @app.route("/api/song", methods=["DELETE"])
    def delete_song():
        id_ = request.args.get("id", type=int)
        if not id_:
            return fail("id required")
        scope = request.args.get("scope", "queue")
        if scope not in ("queue", "history"):
            return fail("invalid record scope")
        conn = db.get_history_conn() if scope == "history" else db.get_conn()
        if scope == "queue":
            row = conn.execute("SELECT IsLocked FROM SongQuests WHERE DbId=?", (id_,)).fetchone()
            if row and row["IsLocked"]:
                return fail("该歌曲已锁定，无法删除", 403)
        conn.execute("DELETE FROM SongQuests WHERE DbId=?", (id_,))
        conn.commit()
        log.info("单条点歌记录已永久删除 scope=%s id=%s", scope, id_)
        return json_resp({"ok": True})

    @app.route("/api/song/batch-delete", methods=["POST"])
    def batch_delete_songs():
        # 按勾选记录或创建日期范围删除，并返回仅供本次运行撤销的完整快照。
        req = request.get_json(silent=True) or {}
        mode = str(req.get("mode") or "")
        candidates = []
        if mode == "selected":
            requested = req.get("records") or []
            if not isinstance(requested, list) or not requested:
                return fail("请选择至少一条点歌记录")
            if len(requested) > 5000:
                return fail("单次最多删除 5000 条记录")
            seen = set()
            for item in requested:
                if not isinstance(item, dict):
                    continue
                scope = item.get("scope")
                ident = _safe_int(item.get("id"))
                if scope not in ("queue", "history") or ident <= 0 or (scope, ident) in seen:
                    continue
                seen.add((scope, ident))
                conn = db.get_conn() if scope == "queue" else db.get_history_conn()
                row = conn.execute('SELECT * FROM "SongQuests" WHERE "DbId"=?', (ident,)).fetchone()
                if row is not None:
                    candidates.append((scope, row))
        elif mode == "date_range":
            try:
                start = datetime.strptime(str(req.get("start_date") or ""), "%Y-%m-%d")
                end = datetime.strptime(str(req.get("end_date") or ""), "%Y-%m-%d")
            except ValueError:
                return fail("日期范围格式无效")
            if end < start:
                return fail("结束日期不能早于开始日期")
            lower = start.isoformat(timespec="seconds")
            upper = (end + timedelta(days=1)).isoformat(timespec="seconds")
            candidates = [(scope, row) for scope, row in _filtered_song_rows(req)
                          if lower <= str(row["CreateTime"] or "") < upper]
            if len(candidates) > 5000:
                return fail("当前日期范围超过 5000 条，请缩小范围后重试")
        else:
            return fail("无效的批量删除方式")
        locked_count = sum(1 for scope, row in candidates if scope == "queue" and row["IsLocked"])
        if locked_count:
            candidates = [(scope, row) for scope, row in candidates
                          if not (scope == "queue" and row["IsLocked"])]
        if not candidates:
            return fail("所选队列歌曲已锁定，无法删除" if locked_count
                        else "没有符合条件的点歌记录", 403 if locked_count else 404)
        snapshots = [{"scope": scope, "record": dict(row)} for scope, row in candidates]
        queue = db.get_conn()
        history = db.get_history_conn()
        for scope, row in candidates:
            (queue if scope == "queue" else history).execute(
                'DELETE FROM "SongQuests" WHERE "DbId"=?', (row["DbId"],))
        queue.commit()
        history.commit()
        log.info("批量永久删除点歌记录 mode=%s count=%d", mode, len(snapshots))
        return json_resp({"ok": True, "deleted": len(snapshots), "snapshots": snapshots,
                          "skipped_locked": locked_count})

    @app.route("/api/song/batch-delete/undo", methods=["POST"])
    def undo_batch_delete_songs():
        req = request.get_json(silent=True) or {}
        snapshots = req.get("snapshots") or []
        if not isinstance(snapshots, list) or not snapshots:
            return fail("没有可恢复的点歌记录")
        if len(snapshots) > 5000:
            return fail("撤销记录过多")
        result = db.restore_deleted_song_records(
            snapshots, replace_transformed=bool(req.get("replace_transformed")))
        if not result["restored"]:
            return fail("没有可恢复的点歌记录", 404)
        log.info("撤销数据页操作 restored=%d skipped=%d replace_transformed=%s",
                 result["restored"], result["skipped"], bool(req.get("replace_transformed")))
        return json_resp({"ok": True, **result})

    @app.route("/api/song/active", methods=["DELETE"])
    def delete_active_songs():
        include_top = request.args.get("include_top", "0").lower() in ("1", "true", "yes", "on")
        include_bottom = request.args.get("include_bottom", "0").lower() in ("1", "true", "yes", "on")
        conn = db.get_conn()
        clauses = ["Status=0", "IsLocked=0"]
        if not include_top:
            clauses.append("IsManualTop=0")
        if not include_bottom:
            clauses.append("IsManualBottom=0")
        rows = conn.execute("SELECT * FROM SongQuests WHERE " + " AND ".join(clauses)).fetchall()
        for row in rows:
            db.archive_queue_song(conn, row, SongQuestStatus.Cancelled, db.now_iso())
        log.info("清空活动队列 count=%d include_top=%s include_bottom=%s",
                 len(rows), include_top, include_bottom)
        return json_resp({"ok": True})

    @app.route("/api/song/active/undo", methods=["POST"])
    def undo_active_songs():
        # 恢复管理端最近一次队列操作的快照。
        #
        # 快照只由管理界面生成，且仅恢复当时仍在队列中的歌曲；这避免把用户后来主动删除的历史记录误当成新歌插入，也让清空、取消、置顶/置底和拖动排序可以使用同一条撤销通道。
        req = request.get_json(silent=True) or {}
        snapshots = req.get("songs") or []
        restore_ids = req.get("restore_ids") or []
        remove_ids = req.get("remove_ids") or []
        restore_latest = bool(req.get("restore_latest"))
        if not isinstance(snapshots, list) or not isinstance(restore_ids, list) or not isinstance(remove_ids, list):
            return fail("invalid undo payload")
        if len(snapshots) > 500 or len(restore_ids) > 500 or len(remove_ids) > 500:
            return fail("undo payload too large")

        def as_int(value, default=0):
            try:
                return int(value)
            except (TypeError, ValueError):
                return default

        conn = db.get_conn()
        history = db.get_history_conn()
        if restore_latest and not snapshots and not remove_ids:
            # 优先恢复弹幕取消的原始快照，覆盖多人合并、暂离等无法由 Status 推断的状态；进程重启后再退化为恢复最近一条取消记录。
            if manager.undo_last_cancel(conn):
                return json_resp({"ok": True, "restored": 1})
            latest = history.execute(
                "SELECT DbId FROM SongQuests WHERE Status=2 AND CancelTime IS NOT NULL "
                "ORDER BY CancelTime DESC LIMIT 1").fetchone()
            if latest is None:
                return fail("没有可撤销的移除操作", 404)
            restored = db.restore_history_song(latest["DbId"])
            return json_resp({"ok": True, "restored": 1 if restored is not None else 0})
        restored_relations = set()
        restored_ids = []
        # 未携带 restore_ids 时兼容早期客户端：默认快照内全部歌曲都要恢复。
        restore_set = {as_int(value) for value in restore_ids if as_int(value) > 0}
        if not restore_ids:
            restore_set = {as_int(item.get("db_id")) for item in snapshots if isinstance(item, dict)}
        order_entries = []
        for item in snapshots:
            if not isinstance(item, dict):
                continue
            sid = as_int(item.get("db_id"))
            if sid <= 0:
                continue
            old = conn.execute("SELECT RelatedPlaylistEntryId, Status FROM SongQuests WHERE DbId=?", (sid,)).fetchone()
            queue_id = sid
            if sid not in restore_set:
                if old is not None:
                    order_entries.append((queue_id, as_int(item.get("current_queue_order"), len(order_entries) + 1), item))
                continue
            updates = {
                "IsManualTop": 1 if item.get("is_manual_top") else 0,
                "IsManualBottom": 1 if item.get("is_manual_bottom") else 0,
                "IsLocked": 1 if item.get("is_locked") else 0,
                "IsSinging": 1 if item.get("is_singing") else 0,
                "IsHalted": 1 if item.get("is_halted") else 0,
                "PrimaryIsHalted": 1 if item.get("undo_primary_is_halted") else 0,
                "ReplacedUsernames": item.get("undo_replaced_members"),
            }
            if old is None:
                historical = _history_row_for_snapshot(item)
                if historical is None:
                    continue
                if historical["RelatedPlaylistEntryId"]:
                    restored_relations.add(historical["RelatedPlaylistEntryId"])
                queue_id = db.restore_history_song(historical["DbId"], updates)
                if queue_id is None:
                    continue
            else:
                if old["RelatedPlaylistEntryId"]:
                    restored_relations.add(old["RelatedPlaylistEntryId"])
                conn.execute(
                    "UPDATE SongQuests SET Status=0, CancelTime=NULL, FinishTime=NULL, IsMarkedFinished=0, "
                    "IsManualTop=?, IsManualBottom=?, IsLocked=?, IsSinging=?, IsHalted=?, PrimaryIsHalted=?, "
                    "ReplacedUsernames=? WHERE DbId=?",
                    (*updates.values(), sid),
                )
            order_entries.append((queue_id, as_int(item.get("current_queue_order"), len(order_entries) + 1), item))
            restored_ids.append(queue_id)

        for sid in {as_int(value) for value in remove_ids}:
            if sid > 0:
                row = conn.execute("SELECT * FROM SongQuests WHERE DbId=? AND Status=0 AND IsLocked=0", (sid,)).fetchone()
                if row is not None:
                    db.archive_queue_song(conn, row, SongQuestStatus.Cancelled, db.now_iso())

        # 撤销后按当前四分组分别恢复人工位置，绝不能再回写互相竞争的数值分。
        # 同一固定区在快照里的 current_queue_order 都可能为 0，因此额外保留快照遍历顺序，确保置顶/置底歌的精确相对位置也能恢复。
        cfg = load_config()
        grouped_orders = {}
        for sequence, (sid, queue_order, _) in enumerate(order_entries):
            row = conn.execute("SELECT * FROM SongQuests WHERE DbId=? AND Status=0", (sid,)).fetchone()
            if row is None:
                continue
            group = manager.get_sort_group(dict(row), cfg)
            if group != "singing":
                grouped_orders.setdefault(group, []).append((queue_order, sequence, sid))
        for group, rows in grouped_orders.items():
            for rank, (_, _, sid) in enumerate(sorted(rows)):
                conn.execute("UPDATE SongQuests SET ManualSortOrder=?, ManualSortGroup=?, "
                             "CustomSortingScore=0 WHERE DbId=?", (rank, group, sid))

        # “完成”撤销后需回写歌单统计，否则历史计数会和队列状态脱节。
        for rel_id in restored_relations:
            stats = history.execute(
                "SELECT COUNT(*) c, MAX(FinishTime) latest FROM SongQuests "
                "WHERE RelatedPlaylistEntryId=? AND Status=1", (rel_id,)).fetchone()
            conn.execute("UPDATE PlaylistEntries SET QuestFinishCount=?, LastFinishedAt=? WHERE Id=?",
                         (stats["c"], stats["latest"], rel_id))
        conn.commit()
        return json_resp({"ok": True, "restored": len(restored_ids)})

    @app.route("/api/song/detail")
    def song_detail():
        id_ = request.args.get("id", type=int)
        scope = request.args.get("scope", "queue")
        if scope not in ("queue", "history"):
            return fail("invalid record scope")
        conn = db.get_history_conn() if scope == "history" else db.get_conn()
        song = conn.execute("SELECT * FROM SongQuests WHERE DbId=?", (id_,)).fetchone()
        if not song:
            return fail("not found", 404)
        name = song["SongName"]
        today = datetime.now().strftime("%Y-%m-%d")
        d30 = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
        d7 = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        history = db.get_history_conn()
        queue = db.get_conn()
        finish_total = history.execute("SELECT COUNT(*) c FROM SongQuests WHERE SongName=? AND Status=1", (name,)).fetchone()["c"]
        finish_30 = history.execute("SELECT COUNT(*) c FROM SongQuests WHERE SongName=? AND Status=1 AND FinishTime>?",
                                 (name, d30)).fetchone()["c"]
        q_today = sum(source.execute("SELECT COUNT(*) c FROM SongQuests WHERE UserOpenId=? AND CreateTime>?",
                                     (song["UserOpenId"], today)).fetchone()["c"]
                      for source in (queue, history))
        q_7 = sum(source.execute("SELECT COUNT(*) c FROM SongQuests WHERE UserOpenId=? AND CreateTime>?",
                                 (song["UserOpenId"], d7)).fetchone()["c"]
                  for source in (queue, history))
        return json_resp({"finish_count_total": finish_total, "finish_count_last_30": finish_30,
                          "quest_count_today": q_today, "quest_count_last_7": q_7})

    @app.route("/api/song/add", methods=["POST"])
    def add_song_manually():
        req = request.get_json(silent=True) or {}
        name = (req.get("song_name") or "").strip()
        # 手动添加默认置顶；manual_top=false 时不置顶。
        manual_top = True if req.get("manual_top", True) else False
        if not name:
            return fail("歌曲名不能为空")
        user_name, user_face, user_open_id = "主播", "", ""
        if get_blive() and get_blive().anchor:
            a = get_blive().anchor
            user_name = a.get("uname") or "主播"
            user_face = a.get("uface") or ""
            user_open_id = a.get("open_id") or ""
        conn = db.get_conn()
        # 与弹幕/SC 点歌共用互斥锁，避免两个入口同时检查后各自插入同名歌曲。
        # 手动添加属于普通队列，只与其他普通歌曲查重；SC 不参与内容查重。
        with manager._song_lock:
            name_key = manager._song_key(name)
            active_names = conn.execute(
                "SELECT SongName FROM SongQuests WHERE Status=? AND IsSuperchat=0", (SongQuestStatus.Quested,)
            ).fetchall()
            if any(manager._song_key(row["SongName"]) == name_key for row in active_names):
                return fail("歌曲已存在", 409)
            cur = conn.execute(
                "INSERT INTO SongQuests (CreateTime, EventMsgId, SongName, Status, IsManualTop, CustomSortingScore,"
                " FanMedalLevel, GuardLevel, HasFanMedal, IsHalted, IsLocked, IsMarkedFinished, IsSinging, IsSuperchat,"
                " RelatedPlaylistSuggested, SuperchatPrice, UserId, UserPlatform, UserName, UserFace, UserOpenId) "
                "VALUES (?,?,?,?,?,0,0,0,0,0,0,0,0,0,0,0,0,0,?,?,?)",
                (db.now_iso(), "ManualAdd-" + os.urandom(8).hex(), name, SongQuestStatus.Quested,
                 1 if manual_top else 0,
                 user_name, user_face, user_open_id))
            conn.execute('UPDATE SongQuests SET _CooldownCreateUtc=? WHERE DbId=?', (time.time(), cur.lastrowid))
            conn.commit()
        return json_resp({"ok": True, "db_id": cur.lastrowid})

    @app.route("/api/song/export", methods=["POST"])
    def export_songs():
        req = request.get_json(silent=True) or {}
        rows = [row for _, row in _filtered_song_rows(req)]
        rows.sort(key=lambda row: row["CreateTime"] or "", reverse=True)
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "Sheet1"
        # Excel 列序、表头和格式。
        headers = ["歌曲名称", "创建时间", "取消时间", "完成时间", "是否SC", "SC金额", "用户来源",
                   "用户名", "佩戴粉丝牌", "粉丝牌等级", "粉丝牌名称", "状态", "大航海等级"]
        ws.append(headers)
        status_text = ["已点", "完成", "取消"]  # HumanizeStatus：完成/取消/未知
        guard_text = ["", "总督", "提督", "舰长"]  # HumanizeGuard：越界空串
        for r in rows:
            excel_mod._append_literal_text_row(ws, [
                r["SongName"],
                _to_xl_dt(r["CreateTime"]),
                _to_xl_dt(r["CancelTime"]),
                _to_xl_dt(r["FinishTime"]),
                bool(r["IsSuperchat"]),
                r["SuperchatPrice"],
                "BLive",
                r["UserName"],
                bool(r["HasFanMedal"]),
                r["FanMedalLevel"],
                r["FanMedalName"],
                status_text[r["Status"]] if 0 <= r["Status"] < 3 else "未知",
                guard_text[r["GuardLevel"]] if 0 <= r["GuardLevel"] < 4 else "",
            ], (1, 7, 8, 11, 12, 13))
        for row in ws.iter_rows(min_row=2, min_col=2, max_col=4):
            for cell in row:
                cell.number_format = "yyyy/mm/dd hh:mm:ss"
        excel_mod.auto_fit_columns(ws)
        import io
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=f"点歌姬导出-{int(time.time())}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.route("/api/song/<action>")
    def song_action(action):
        id_ = request.args.get("id", type=int)
        if not id_:
            return fail("id required")
        scope = request.args.get("scope", "queue")
        if scope not in ("queue", "history"):
            return fail("invalid record scope")
        conn = db.get_history_conn() if scope == "history" else db.get_conn()
        song = conn.execute("SELECT * FROM SongQuests WHERE DbId=?", (id_,)).fetchone()
        if not song:
            return fail("not found", 404)
        now = db.now_iso()
        if action == "copy":
            return json_resp({"song_name": song["SongName"]})
        undo_snapshot = {"scope": scope, "record": dict(song)}
        if scope == "history":
            if action != "activate":
                return fail("历史记录仅支持恢复或删除", 400)
            restored = db.restore_history_song(id_)
            log.info("点歌记录状态操作 action=activate scope=history id=%s restored_id=%s", id_, restored)
            return json_resp({"ok": restored is not None, "db_id": restored,
                              "undo_snapshot": undo_snapshot})
        # 锁定是管理端的保护状态：既不能移除记录，也不能改变演唱生命周期。
        # 这项拦截必须在切换演唱状态前执行，避免锁定目标的请求把其他歌曲的IsSinging 一并清零。排序、置顶、置底以及解锁则仍然是允许的操作。
        if song["IsLocked"] and action in ("cancel", "finish", "singing"):
            locked_errors = {
                "cancel": "该歌曲已锁定，无法取消",
                "finish": "该歌曲已锁定，无法完成演唱",
                "singing": "该歌曲已锁定，无法改变演唱状态",
            }
            return fail(locked_errors[action], 403)
        if action == "finish":
            rel = song["RelatedPlaylistEntryId"]
            db.archive_queue_song(conn, song, SongQuestStatus.Finished, now)
            if rel:
                conn.execute("UPDATE PlaylistEntries SET LastFinishedAt=? WHERE Id=?", (now, rel))
                count = db.get_history_conn().execute("SELECT COUNT(*) c FROM SongQuests WHERE RelatedPlaylistEntryId=? AND Status=1",
                                     (rel,)).fetchone()["c"]
                conn.execute("UPDATE PlaylistEntries SET QuestFinishCount=? WHERE Id=?", (count, rel))
        elif action == "cancel":
            db.archive_queue_song(conn, song, SongQuestStatus.Cancelled, now)
            if song["UserOpenId"]:
                manager._preserve_create_time[song["UserOpenId"]] = song["CreateTime"]
        elif action == "top":
            new_val = 0 if song["IsManualTop"] else 1
            # 跨分组时清空旧组内人工位置；新组仍可独立拖动排序。
            conn.execute("UPDATE SongQuests SET IsManualTop=?, IsManualBottom=0, "
                         "ManualSortOrder=NULL, ManualSortGroup=NULL, CustomSortingScore=0 WHERE DbId=?",
                         (new_val, id_))
        elif action == "bottom":
            # 置低（固定队列下方，与置顶互斥）
            new_val = 0 if song["IsManualBottom"] else 1
            conn.execute("UPDATE SongQuests SET IsManualBottom=?, IsManualTop=0, "
                         "ManualSortOrder=NULL, ManualSortGroup=NULL, CustomSortingScore=0 WHERE DbId=?", (new_val, id_))
        elif action == "lock":
            conn.execute("UPDATE SongQuests SET IsLocked=? WHERE DbId=?", (0 if song["IsLocked"] else 1, id_))
        elif action == "singing":
            if song["IsHalted"] and not song["IsSinging"]:
                return fail("用户已暂时离开", 400)
            if conn.execute(
                "SELECT 1 FROM SongQuests WHERE Status=0 AND IsSinging=1 AND IsLocked=1 AND DbId!=? LIMIT 1",
                (id_,),
            ).fetchone() is not None:
                return fail("正在演唱的歌曲已锁定，无法切换演唱状态", 403)
            conn.execute("UPDATE SongQuests SET IsSinging=0 WHERE Status=0")
            new_val = 0 if song["IsSinging"] else 1
            conn.execute("UPDATE SongQuests SET IsSinging=? WHERE DbId=?", (new_val, id_))
        elif action == "activate":
            return fail("活动队列歌曲无需恢复", 400)
        else:
            return fail("unknown action", 404)
        conn.commit()
        log.info("点歌记录状态操作 action=%s scope=queue id=%s", action, id_)
        return json_resp({"ok": True, "undo_snapshot": undo_snapshot})

    @app.route("/api/song/name")
    def change_song_name():
        id_ = request.args.get("id", type=int)
        name = (request.args.get("name") or "").strip()
        if not id_:
            return fail("id required")
        conn = db.get_conn()
        if not conn.execute("SELECT 1 FROM SongQuests WHERE DbId=?", (id_,)).fetchone():
            return fail("not found", 404)
        conn.execute("UPDATE SongQuests SET SongName=? WHERE DbId=?", (name, id_))
        conn.commit()
        return json_resp({"ok": True})

    @app.route("/api/song/sorting", methods=["POST"])
    def song_sorting():
        req = request.get_json(silent=True) or {}
        song_ids = req.get("song_id_list") or []
        if not isinstance(song_ids, list) or not song_ids:
            return fail("song_id_list required")
        normalized_ids = []
        for value in song_ids:
            sid = _safe_int(value)
            if sid <= 0 or sid in normalized_ids:
                return fail("invalid song_id_list")
            normalized_ids.append(sid)
        dragged_id = _safe_int(req.get("dragged_id"))
        # 兼容未更新完的旧管理端：它传完整列表与最终位置。新管理端只传同一分组的顺序和 dragged_id，服务端会执行严格的集合校验。
        legacy_payload = dragged_id <= 0
        if legacy_payload:
            to_index = _safe_int(req.get("to_index"), -1)
            if to_index < 0 or to_index >= len(normalized_ids):
                return fail("index out of range")
            dragged_id = normalized_ids[to_index]
        conn = db.get_conn()
        cfg = load_config()
        if not cfg.get("custom_sorting"):
            return fail("拖动排序未开启", 409)
        active = manager.get_active_songs(conn, cfg)
        by_id = {s["DbId"]: s for s in active}
        target = by_id.get(dragged_id)
        if target is None:
            return fail("not found", 404)
        target_group = manager.get_sort_group(target, cfg)
        if target_group == "singing":
            return fail("target is not draggable", 400)
        declared_group = req.get("group")
        if declared_group is not None and declared_group != target_group:
            return fail("不允许跨分组拖动", 409)
        expected_ids = [s["DbId"] for s in active if manager.get_sort_group(s, cfg) == target_group]
        expected_set = set(expected_ids)
        if legacy_payload:
            # 旧客户端的完整列表仅取本组项，防止它意外把其他分组带入排序。
            ordered_ids = [sid for sid in normalized_ids if sid in expected_set]
        else:
            ordered_ids = normalized_ids
            if set(ordered_ids) != expected_set or len(ordered_ids) != len(expected_ids):
                return fail("不允许跨分组拖动", 409)
        if dragged_id not in ordered_ids or set(ordered_ids) != expected_set:
            return fail("不允许跨分组拖动", 409)
        # 位置是无上限的独立整数序列；不会因无限次数拖动与自动优先级冲突。
        for rank, sid in enumerate(ordered_ids):
            conn.execute("UPDATE SongQuests SET ManualSortOrder=?, ManualSortGroup=?, "
                         "CustomSortingScore=0 WHERE DbId=?", (rank, target_group, sid))
        conn.commit()
        return json_resp({"ok": True, "target_id": dragged_id, "group": target_group,
                          "order": ordered_ids})

    @app.route("/api/song/suggest")
    def suggest_song_name():
        name = request.args.get("name", "")
        names = sorted({r["SongName"] for conn in (db.get_conn(), db.get_history_conn())
                        for r in conn.execute("SELECT DISTINCT SongName FROM SongQuests WHERE SongName LIKE ?",
                                              (f"%{name}%",)).fetchall() if r["SongName"]})
        try:
            import locale
            locale.setlocale(locale.LC_COLLATE, "")
            names.sort(key=locale.strxfrm)
        except Exception:
            names.sort()
        return json_resp({"names": names})

    @app.route("/api/song/playlist/relate", methods=["GET"])
    def set_song_relate():
        id_ = request.args.get("id", type=int)
        candidate = request.args.get("candidate", type=int)
        alias = request.args.get("alias", "0").lower() in ("1", "true", "yes", "on")
        if not id_ or not candidate:
            return fail("id/candidate required")
        conn = db.get_conn()
        if not conn.execute("SELECT 1 FROM PlaylistEntries WHERE Id=?", (candidate,)).fetchone():
            return fail("candidate not found", 404)
        conn.execute("UPDATE SongQuests SET RelatedPlaylistEntryId=? WHERE DbId=?", (candidate, id_))
        if alias:
            row = conn.execute("SELECT SongName FROM SongQuests WHERE DbId=?", (id_,)).fetchone()
            if row and row["SongName"]:
                exists = conn.execute(
                    "SELECT 1 FROM PlaylistTags t JOIN M2M_PlaylistEntryTag m ON m.PlaylistTagType=t.Type AND m.PlaylistTagValue=t.Value "
                    "WHERE m.PlaylistEntryId=? AND t.Type=7 AND t.Value=?", (candidate, row["SongName"])).fetchone()
                if not exists:
                    conn.execute("INSERT OR IGNORE INTO PlaylistTags(Type, Value) VALUES(7, ?)", (row["SongName"],))
                    conn.execute("INSERT OR IGNORE INTO M2M_PlaylistEntryTag(PlaylistEntryId, PlaylistTagType, PlaylistTagValue) VALUES(?,7,?)",
                                 (candidate, row["SongName"]))
        conn.commit()
        return json_resp({"ok": True})

    @app.route("/api/song/playlist/relate", methods=["DELETE"])
    def remove_song_relate():
        id_ = request.args.get("id", type=int)
        if not id_:
            return fail("id required")
        conn = db.get_conn()
        conn.execute("UPDATE SongQuests SET RelatedPlaylistEntryId=NULL WHERE DbId=?", (id_,))
        conn.commit()
        return json_resp({"ok": True})

    @app.route("/api/song/group/song", methods=["POST"])
    def group_by_song():
        req = request.get_json(silent=True) or {}
        filters = {"song_name": req.get("song_name")}
        if req.get("finished_only"):
            filters["valid_status"] = [SongQuestStatus.Finished]
        rows = [row for _, row in _filtered_song_rows(filters)]
        groups = {}
        for r in rows:
            g = groups.setdefault(r["SongName"], [])
            g.append(r)
        items = []
        for name, g in groups.items():
            items.append({
                "song_name": name,
                "count": len(g),
                "last_finish_time": next((x["FinishTime"] for x in sorted(g, key=lambda x: x["FinishTime"] or "", reverse=True) if x["FinishTime"]), None),
                "last_quest_time": max((x["CreateTime"] for x in g), default=None),
            })
        items.sort(key=lambda x: x["count"], reverse=True)
        total = len(items)
        skip = max(0, _safe_int(req.get("skip"), 0))
        take = max(0, _safe_int(req.get("take"), 20))
        return json_resp({"songs": items[skip:skip + take], "total": total})

    @app.route("/api/song/group/user", methods=["POST"])
    def group_by_user():
        req = request.get_json(silent=True) or {}
        rows = [row for _, row in _filtered_song_rows({"user_name": req.get("user_name")})]
        groups = {}
        for r in rows:
            g = groups.setdefault(r["UserOpenId"], [])
            g.append(r)
        items = []
        for oid, g in groups.items():
            finished = [x for x in g if x["Status"] == 1]
            last_fin = sorted(finished, key=lambda x: x["FinishTime"] or "", reverse=True)
            items.append({
                "user_open_id": oid,
                "last_user_name": last_fin[0]["UserName"] if last_fin else None,
                "count": len(g),
                "finish_count": len(finished),
                "last_finish_time": last_fin[0]["FinishTime"] if last_fin else None,
                "last_quest_time": max((x["CreateTime"] for x in g), default=None),
            })
        items.sort(key=lambda x: x["count"], reverse=True)
        total = len(items)
        skip = max(0, _safe_int(req.get("skip"), 0))
        take = max(0, _safe_int(req.get("take"), 20))
        return json_resp({"songs": items[skip:skip + take], "total": total})

    # ================= 歌单 =================
    @app.route("/api/playlist", methods=["POST"])
    def get_playlist():
        req = request.get_json(silent=True) or {}
        conn = db.get_conn()
        where_sql = " FROM PlaylistEntries WHERE 1=1"
        params = []
        if req.get("song_name"):
            where_sql += " AND SongName LIKE ?"
            params.append(f"%{req['song_name']}%")
        if req.get("artist"):
            where_sql += " AND Artist LIKE ?"
            params.append(f"%{req['artist']}%")
        if req.get("tag"):
            where_sql += (" AND Id IN (SELECT PlaylistEntryId FROM M2M_PlaylistEntryTag m JOIN PlaylistTags t "
                          "ON t.Type=m.PlaylistTagType AND t.Value=m.PlaylistTagValue WHERE t.Value LIKE ?)")
            params.append(f"%{req['tag']}%")
        sort = req.get("sort")
        order_sql = ""
        if isinstance(sort, list) and sort:
            cols = []
            for st in sort:
                field = {"song_name": "SongName", "artist": "Artist", "create_time": "CreatedAt",
                         "last_finished_at": "LastFinishedAt", "quest_finish_count": "QuestFinishCount"}.get(st.get("field"))
                if field is None:
                    return fail("unknown sort field", 500)
                if st.get("order") == 1:
                    cols.append(field + " ASC")
                elif st.get("order") == -1:
                    cols.append(field + " DESC")
            if cols:
                order_sql = " ORDER BY " + ", ".join(cols)
        total = conn.execute("SELECT COUNT(*) c" + where_sql, params).fetchone()["c"]
        skip = max(0, _safe_int(req.get("skip"), 0))
        take = max(0, _safe_int(req.get("take"), 0))
        rows = conn.execute(
            "SELECT *" + where_sql + (order_sql or " ORDER BY Id DESC") + " LIMIT ? OFFSET ?",
            [*params, take, skip],
        ).fetchall()
        tags_by_id = _playlist_tags_by_id(conn, [row["Id"] for row in rows])
        items = [_playlist_entry_dict(r, tags_by_id=tags_by_id) for r in rows]
        return json_resp({"items": items, "count": total})

    @app.route("/api/playlist/song", methods=["POST", "PATCH"])
    def save_playlist_entry():
        entry = request.get_json(silent=True) or {}
        song_name = (entry.get("song_name") or "").strip()
        artist = (entry.get("artist") or "").strip()
        if not song_name:
            return fail("歌曲名或艺术家为空")
        conn = db.get_conn()
        # 重复检查（歌名+艺术家）
        dup = conn.execute("SELECT Id FROM PlaylistEntries WHERE SongName=? AND Artist=?",
                           (song_name, artist)).fetchone()
        eid = entry.get("id")
        if request.method == "POST":
            if dup:
                return fail("可能存在重复的歌曲记录（歌曲名与艺术家组合）")
            cur = conn.execute("INSERT INTO PlaylistEntries (SongName, Artist, Comment, CreatedAt, QuestFinishCount) VALUES (?,?,?,?,0)",
                               (song_name, artist, entry.get("comment"), db.now_iso()))
            eid = cur.lastrowid
        else:
            if not eid:
                return fail("id required")
            if dup and dup["Id"] != eid:
                return fail("可能存在重复的歌曲记录（歌曲名与艺术家组合）")
            conn.execute("UPDATE PlaylistEntries SET SongName=?, Artist=?, Comment=?, CreatedAt=?, LastFinishedAt=?, QuestFinishCount=? WHERE Id=?",
                         (song_name, artist, entry.get("comment"), entry.get("created_at"),
                          entry.get("last_finished_at"), entry.get("quest_finish_count"), eid))
        # 标签
        conn.execute("DELETE FROM M2M_PlaylistEntryTag WHERE PlaylistEntryId=?", (eid,))
        for t in entry.get("tags") or []:
            typ = int(t.get("type", 0))
            val = str(t.get("value", "")).strip()
            if val:
                conn.execute("INSERT OR IGNORE INTO PlaylistTags(Type, Value) VALUES(?,?)", (typ, val))
                conn.execute("INSERT OR IGNORE INTO M2M_PlaylistEntryTag(PlaylistEntryId, PlaylistTagType, PlaylistTagValue) VALUES(?,?,?)",
                             (eid, typ, val))
        try:
            conn.commit()
        except Exception:
            return fail("更新歌曲失败")
        row = conn.execute("SELECT * FROM PlaylistEntries WHERE Id=?", (eid,)).fetchone()
        log.info("歌单条目已%s id=%s song=%s artist=%s",
                 "新建" if request.method == "POST" else "更新", eid, song_name, artist)
        return json_resp(_playlist_entry_dict(row))

    @app.route("/api/playlist/song", methods=["DELETE"])
    def remove_playlist_entry():
        id_ = request.args.get("id", type=int)
        if not id_:
            return fail("id required")
        conn = db.get_conn()
        conn.execute("DELETE FROM PlaylistEntries WHERE Id=?", (id_,))
        conn.commit()
        log.info("歌单条目已删除 id=%s", id_)
        return json_resp({"ok": True})

    @app.route("/api/playlist/song/name")
    def copy_playlist_name():
        id_ = request.args.get("id", type=int)
        conn = db.get_conn()
        row = conn.execute("SELECT SongName FROM PlaylistEntries WHERE Id=?", (id_,)).fetchone()
        if not row:
            return fail("not found", 404)
        return json_resp({"song_name": row["SongName"]})

    @app.route("/api/playlist/song/search")
    def search_playlist_entry():
        name = request.args.get("name", "")
        conn = db.get_conn()

        def distinct(rows):
            seen, out = set(), []
            for r in rows:
                k = (r["SongName"], r["Artist"])
                if k not in seen:
                    seen.add(k)
                    out.append(r)
            return out

        rows = conn.execute(
            "SELECT DISTINCT pe.* FROM PlaylistEntries pe "
            "LEFT JOIN M2M_PlaylistEntryTag m ON m.PlaylistEntryId=pe.Id "
            "LEFT JOIN PlaylistTags t ON t.Type=m.PlaylistTagType AND t.Value=m.PlaylistTagValue "
            "WHERE pe.SongName=? OR (t.Type=7 AND t.Value=?)",
            (name, name)).fetchall()
        if not rows:
            rows = conn.execute(
                "SELECT DISTINCT pe.* FROM PlaylistEntries pe "
                "LEFT JOIN M2M_PlaylistEntryTag m ON m.PlaylistEntryId=pe.Id "
                "LEFT JOIN PlaylistTags t ON t.Type=m.PlaylistTagType AND t.Value=m.PlaylistTagValue "
                "WHERE pe.SongName LIKE ? OR (t.Type=7 AND t.Value LIKE ?)",
                (f"%{name}%", f"%{name}%")).fetchall()
        ret = distinct(rows)
        art = conn.execute(
            "SELECT DISTINCT pe.* FROM PlaylistEntries pe "
            "WHERE pe.Artist=? OR pe.Artist LIKE ?",
            (name, f"%{name}%")).fetchall()
        ret = distinct(ret + list(art))[:50]
        return json_resp({"result": [_playlist_entry_dict(r) for r in ret]})

    @app.route("/api/playlist/import/pre", methods=["POST"])
    def pre_import_playlist():
        content = (request.get_json(silent=True) or {}).get("content") or ""
        conn = db.get_conn()
        added, existed, error = [], [], []
        for line in content.split("\n"):
            t = line.strip()
            if not t:
                continue
            parts = t.split(" - ")
            if len(parts) > 2:
                error.append({"song_name": parts[0].strip(), "artist": " - ".join(parts[1:]).strip()})
                continue
            song_name = parts[0].strip()
            artist = parts[1].strip() if len(parts) == 2 else ""
            exists = conn.execute("SELECT 1 FROM PlaylistEntries WHERE SongName=? AND Artist=?", (song_name, artist)).fetchone()
            item = {"song_name": song_name, "artist": artist}
            (existed if exists else added).append(item)
        def dedup(lst):
            seen, out = set(), []
            for x in lst:
                k = (x["song_name"], x["artist"])
                if k not in seen:
                    seen.add(k)
                    out.append(x)
            return out
        return json_resp({"added": dedup(added), "split_error": dedup(error), "existed": dedup(existed)})

    @app.route("/api/playlist/import", methods=["POST"])
    def import_playlist():
        content = (request.get_json(silent=True) or {}).get("content") or ""
        conn = db.get_conn()
        pairs = []
        for line in content.split("\n"):
            parts = line.strip().split(" - ")
            if len(parts) <= 2 and len(parts) != 0:
                song_name = parts[0].strip()
                artist = parts[1].strip() if len(parts) == 2 else ""
                if song_name:
                    pairs.append((song_name, artist))
        count = 0
        for song_name, artist in set(pairs):
            exists = conn.execute("SELECT 1 FROM PlaylistEntries WHERE SongName=? AND Artist=?", (song_name, artist)).fetchone()
            if not exists:
                conn.execute("INSERT INTO PlaylistEntries (SongName, Artist, CreatedAt, QuestFinishCount) VALUES (?,?,?,0)",
                             (song_name, artist, db.now_iso()))
                count += 1
        try:
            conn.commit()
        except Exception:
            return fail("导入歌单失败")
        log.info("文本歌单导入完成 added=%d", count)
        return json_resp({"count": count})

    @app.route("/api/playlist/import/excel/pre", methods=["POST"])
    def pre_import_excel():
        f = request.files.get("file")
        if not f:
            return fail("file required")
        entries = excel_mod.read_excel(f.read())
        conn = db.get_conn()
        existing = [dict(r) for r in conn.execute("SELECT * FROM PlaylistEntries").fetchall()]
        added, updated, existed, repeated = [], [], [], []
        seen = {}
        for e in entries:
            key = (e["song_name"], e["artist"])
            seen.setdefault(key, []).append(e)
        for key, items in seen.items():
            if len(items) > 1:
                repeated.extend(items)
                continue
            e = items[0]
            cur = next((x for x in existing if x["SongName"] == e["song_name"] and (x["Artist"] or "") == e["artist"]), None)
            if cur:
                if _same_with_excel(cur, e):
                    existed.append(e)
                else:
                    updated.append(e)
            else:
                added.append(e)
        deleted = [x for x in existing
                   if not any(a["song_name"] == x["SongName"] and (a["artist"] or "") == (x["Artist"] or "") for a in entries)]
        return json_resp({"added": added, "updated": updated, "deleted": deleted,
                          "existed_count": len(existed), "repeated": repeated})

    @app.route("/api/playlist/import/excel", methods=["POST"])
    def import_excel():
        f = request.files.get("file")
        if not f:
            return fail("file required")
        entries = excel_mod.read_excel(f.read())
        conn = db.get_conn()
        existing = [dict(r) for r in conn.execute("SELECT * FROM PlaylistEntries").fetchall()]
        deleted = added = updated = 0
        # 删除 Excel 中没有的
        for x in existing:
            if not any(a["song_name"] == x["SongName"] and (a["artist"] or "") == (x["Artist"] or "") for a in entries):
                conn.execute("DELETE FROM PlaylistEntries WHERE Id=?", (x["Id"],))
                deleted += 1
        # 分组去重（重复组跳过）
        seen = {}
        for e in entries:
            seen.setdefault((e["song_name"], e["artist"]), []).append(e)
        for (song_name, artist), items in seen.items():
            if len(items) != 1:
                continue
            e = items[0]
            cur = next((x for x in existing if x["SongName"] == song_name and (x["Artist"] or "") == artist), None)
            if cur:
                if not _same_with_excel(cur, e):
                    conn.execute("DELETE FROM M2M_PlaylistEntryTag WHERE PlaylistEntryId=?", (cur["Id"],))
                    conn.execute("UPDATE PlaylistEntries SET SongName=?, Artist=?, Comment=? WHERE Id=?",
                                 (song_name, artist, e["comment"], cur["Id"]))
                    _save_tags(conn, cur["Id"], e["tags"])
                    updated += 1
            else:
                cur = conn.execute("INSERT INTO PlaylistEntries (SongName, Artist, Comment, CreatedAt, QuestFinishCount) VALUES (?,?,?,?,0)",
                                   (song_name, artist, e["comment"], db.now_iso()))
                _save_tags(conn, cur.lastrowid, e["tags"])
                added += 1
        try:
            conn.commit()
        except Exception:
            return fail("导入歌单失败")
        log.info("Excel 歌单导入完成 added=%d updated=%d deleted=%d", added, updated, deleted)
        return json_resp({"added": added, "updated": updated, "deleted": deleted})

    @app.route("/api/playlist/export")
    def export_playlist():
        conn = db.get_conn()
        rows = conn.execute("SELECT * FROM PlaylistEntries").fetchall()
        entries = []
        for r in rows:
            d = _playlist_entry_dict(r)
            entries.append({
                "song_name": d["song_name"], "artist": d["artist"], "comment": d["comment"],
                "tags": json.dumps(d["tags"], ensure_ascii=False),
                "created_at": d["created_at"], "quest_finish_count": d["quest_finish_count"],
                "last_finished_at": d["last_finished_at"],
            })
        data = excel_mod.write_excel(entries)
        log.info("Excel 歌单导出完成 records=%d", len(entries))
        import io
        return send_file(io.BytesIO(data), as_attachment=True, download_name="点歌姬歌单.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def _same_with_excel(cur, e):
        cur_tags = _playlist_entry_dict(cur)["tags"]
        e_tags = [{"type": t["type"], "value": t["value"]} for t in e["tags"]]
        return (cur["SongName"] == e["song_name"] and (cur["Artist"] or "") == e["artist"]
                and sorted(cur_tags, key=lambda x: (x["type"], x["value"])) == sorted(e_tags, key=lambda x: (x["type"], x["value"]))
                and cur["Comment"] == e["comment"])

    def _save_tags(conn, entry_id, tags):
        for t in tags:
            typ, val = int(t["type"]), str(t["value"]).strip()
            if val:
                conn.execute("INSERT OR IGNORE INTO PlaylistTags(Type, Value) VALUES(?,?)", (typ, val))
                conn.execute("INSERT OR IGNORE INTO M2M_PlaylistEntryTag(PlaylistEntryId, PlaylistTagType, PlaylistTagValue) VALUES(?,?,?)",
                             (entry_id, typ, val))

    # ================= 黑名单 =================
    @app.route("/api/blacklist", methods=["POST"])
    def get_blacklist():
        req = request.get_json(silent=True) or {}
        conn = db.get_conn()
        rows = conn.execute("SELECT * FROM BlacklistUsers ORDER BY UserPlatform, UserOpenId").fetchall()
        total = len(rows)
        skip = max(0, _safe_int(req.get("skip"), 0))
        take = max(0, _safe_int(req.get("take"), 0))
        items = []
        for r in rows[skip:skip + take]:
            items.append({"id": r["Id"], "user_name": r["UserName"], "user_open_id": r["UserOpenId"],
                          "create_time": r["CreateTime"], "end_time": r["EndTime"],
                          "user_platform": r["UserPlatform"]})
        return json_resp({"items": items, "count": total})

    @app.route("/api/blacklist/add", methods=["POST"])
    def add_blacklist():
        req = request.get_json(silent=True) or {}
        user_name = (req.get("user_name") or "").strip()
        end_time = req.get("end_time") or db.now_iso()
        platform = req.get("user_platform", 0)
        user_id_text = (req.get("user_id_text") or "").strip() or None
        conn = db.get_conn()
        # openId 按用户名从点歌历史回填（取最新一条）；删除条件只按 openId；UID 存 UserIdText。
        open_id = None
        if user_name:
            rows = []
            for source in (conn, db.get_history_conn()):
                row = source.execute(
                    "SELECT UserOpenId, CreateTime FROM SongQuests WHERE UserName=? ORDER BY CreateTime DESC LIMIT 1",
                    (user_name,),
                ).fetchone()
                if row is not None:
                    rows.append(row)
            row = max(rows, key=lambda item: item["CreateTime"] or "") if rows else None
            open_id = row["UserOpenId"] if row else None
        conn.execute("DELETE FROM BlacklistUsers WHERE UserOpenId=?", (open_id,))
        conn.execute("INSERT INTO BlacklistUsers (CreateTime, EndTime, UserName, UserOpenId, UserPlatform, UserIdText) VALUES (?,?,?,?,?,?)",
                     (db.now_iso(), end_time, user_name or None, open_id, platform, user_id_text))
        conn.commit()
        return json_resp({"ok": True})

    @app.route("/api/blacklist/remove")
    def remove_blacklist():
        id_ = request.args.get("id", type=int)
        conn = db.get_conn()
        conn.execute("DELETE FROM BlacklistUsers WHERE Id=?", (id_,))
        conn.commit()
        return json_resp({"ok": True})

    # ================= 配置 =================
    def _strip_null_config(cfg):
        keep = {"room_code", "style_custom_font", "app_version"}
        out = dict(cfg)
        for k, v in list(out.items()):
            if v is None and k not in keep:
                del out[k]
        return out

    @app.route("/api/config", methods=["GET"])
    def get_config():
        cfg = load_config()
        cfg["app_version"] = APP_VERSION
        return json_resp({"config": _strip_null_config(cfg)})

    @app.route("/api/stage/config", methods=["GET"])
    def get_stage_config():
        # 舞台只读取外观、公告、公开点歌规则与显示用房间号，不向浏览器源发送管理凭据或房间身份码。
        cfg = load_config()
        public_cfg = {
            key: value for key, value in cfg.items()
            if key.startswith(("style_", "board_notice_", "pred_")) or key == "board_title"
        }
        public_cfg["room_id"] = cfg.get("room_id")
        public_cfg["app_version"] = APP_VERSION
        return json_resp({"config": _strip_null_config(public_cfg)})

    @app.route("/api/config", methods=["POST"])
    def set_config():
        cfg = request.get_json(silent=True) or {}
        if "config" in cfg:
            cfg = cfg["config"]
        if not isinstance(cfg, dict):
            return fail("config 必须是对象", 400)
        save_config(cfg)
        log.info("配置已保存 top_level_keys=%d", len(cfg) if isinstance(cfg, dict) else 0)
        if app_holder:
            app_holder.reload_config_in_background()
        # 外观编辑需要实时预览。以 SSE 通知所有舞台立即拉取新配置，而不是等待轮询。
        events.add_config_event()
        return json_resp({"config": _strip_null_config(load_config())})

    # ================= 主题 =================
    def _theme_dirs():
        dirs = []
        dirs.append(os.path.join(db.DATA_DIR, "theme"))
        if FRONTEND_DIR:
            dirs.append(os.path.join(FRONTEND_DIR, "theme"))
        return [d for d in dirs if os.path.isdir(d)]

    def _stop_preview_server(session_id):
        with preview_servers_lock:
            entry = preview_servers.pop(session_id, None)
        if entry is None:
            return
        server = entry["server"]
        try:
            server.shutdown()
        finally:
            try:
                server.server_close()
            except Exception:
                pass

    @app.route("/api/theme/preview/start", methods=["POST"])
    def start_theme_preview():
        # 为一次主题编辑启动仅绑定本机的独立舞台预览端口。
        try:
            from werkzeug.serving import make_server
            # 在 WSGI 边界固定预览权限，关闭登记移除后也不能恢复成管理端。
            def preview_app(environ, start_response):
                environ["stage.read_only_preview"] = True
                return app(environ, start_response)
            server = make_server("127.0.0.1", 0, preview_app, threaded=True)
        except OSError as exc:
            return fail("无法启动主题预览端口：%s" % exc, 500)
        session_id = secrets.token_urlsafe(18)
        thread = threading.Thread(target=server.serve_forever, daemon=True,
                                  name="theme-preview-%s" % session_id[:8])
        with preview_servers_lock:
            preview_servers[session_id] = {"server": server, "thread": thread}
        try:
            thread.start()
        except Exception:
            with preview_servers_lock:
                preview_servers.pop(session_id, None)
            server.server_close()
            raise
        return json_resp({"session_id": session_id, "port": int(server.server_port)})

    @app.route("/api/theme/preview/close", methods=["POST"])
    def close_theme_preview():
        req = request.get_json(silent=True) or {}
        session_id = str(req.get("session_id") or "")
        if not session_id:
            return fail("session_id required")
        with preview_servers_lock:
            known = session_id in preview_servers
        stopping = None
        if known:
            stopping = threading.Thread(target=_stop_preview_server, args=(session_id,), daemon=True,
                                        name="theme-preview-stop")
            stopping.start()
            # shutdown 最多等待服务循环一个 poll 周期。确认端口已释放后才响应，让编辑器可以安全删除临时主题目录，不留下可访问的预览服务。
            stopping.join(timeout=2)
        # 关闭操作保持幂等：编辑器的重复清理不会产生错误或遗留端口。
        return json_resp({"ok": True, "already_closed": not known,
                          "closed": not stopping or not stopping.is_alive()})

    @app.route("/api/theme/list")
    def theme_list():
        themes = []
        seen_ids = set()
        for d in _theme_dirs():
            for name in sorted(os.listdir(d)):
                theme_dir = safe_theme_directory(d, name, require_exists=True)
                if not theme_dir:
                    continue
                meta_path = safe_theme_asset_path(theme_dir, "meta.json", require_exists=True)
                if not meta_path:
                    continue
                if os.path.isfile(meta_path):
                    try:
                        with open(meta_path, encoding="utf-8") as _f:
                            meta = json.load(_f)
                        if meta.get("_temporary"):
                            continue
                        # 用户直接改文件夹名时，用户目录名即主题名/ID；主题列表读取时也同步一次，使未选中的主题同样能立即显示为新名称。
                        if os.path.abspath(d) == os.path.abspath(os.path.join(db.DATA_DIR, "theme")):
                            synced, _, changed = synchronize_theme_metadata(meta, name)
                            if synced is not None:
                                meta = synced
                            if changed:
                                with open(meta_path, "w", encoding="utf-8") as _f:
                                    json.dump(meta, _f, ensure_ascii=False, indent=2)
                                    _f.write("\n")
                        tid = meta.get("id") or name
                        normalized_tid, tid_error = normalize_theme_name(tid)
                        if tid_error or normalized_tid != tid:
                            continue
                        if tid in seen_ids:
                            continue
                        seen_ids.add(tid)
                        themes.append({"protocol": meta.get("protocol", 1), "id": tid, "name": meta.get("name", name),
                                       "author": meta.get("author", ""), "version": meta.get("version", ""), "description": meta.get("description", ""),
                                       "options": meta.get("options", []), "appearance": meta.get("appearance")})
                    except Exception:
                        pass
        return json_resp(themes)

    @app.route("/api/theme")
    def theme_meta():
        id_ = request.args.get("id", "")
        for d in _theme_dirs():
            for name in os.listdir(d):
                theme_dir = safe_theme_directory(d, name, require_exists=True)
                if not theme_dir:
                    continue
                meta_path = safe_theme_asset_path(theme_dir, "meta.json", require_exists=True)
                if not meta_path:
                    continue
                try:
                    with open(meta_path, encoding="utf-8") as _f:
                        meta = json.load(_f)
                    if (meta.get("id") or name) != id_:
                        continue
                    meta["id"] = id_
                    if _is_stage_listener():
                        public_meta = {
                            key: meta[key] for key in ("protocol", "id", "name", "version", "preview_revision")
                            if key in meta
                        }
                        options = meta.get("options")
                        if isinstance(options, list):
                            public_meta["options"] = [
                                {key: option[key] for key in ("id", "default", "value") if key in option}
                                for option in options if isinstance(option, dict)
                            ]
                        appearance = meta.get("appearance")
                        if isinstance(appearance, dict):
                            saved = appearance.get("config", appearance)
                            if isinstance(saved, dict):
                                safe_saved = {
                                    key: value for key, value in saved.items()
                                    if key.startswith(("style_", "board_notice_")) or key == "board_title"
                                }
                                public_meta["appearance"] = ({"config": safe_saved}
                                    if "config" in appearance else safe_saved)
                        meta = public_meta
                    return json_resp(meta)
                except Exception:
                    return fail("bad request")
        return fail("theme not found", 404)

    @app.route("/api/theme/save", methods=["POST"])
    def theme_save():
        # 保存主题，并保持显示名称、ID 与用户主题目录完全一致。
        req = request.get_json(silent=True) or {}
        tid, error = normalize_theme_name(req.get("id"))
        meta = req.get("meta") or {}
        if error:
            return fail(error)
        if not isinstance(meta, dict):
            return fail("meta invalid")
        name, error = normalize_theme_name(meta.get("name"))
        if error:
            return fail(error)
        if meta.get("id") != tid or name != tid:
            return fail("主题名称、主题 ID 与主题文件夹必须一致")
        source_id = str(req.get("source_id") or tid).strip()
        overwrite = bool(req.get("overwrite"))
        normalized_source_id, source_error = normalize_theme_name(source_id)
        if source_error or normalized_source_id != source_id:
            return fail("source_id invalid")
        meta["id"] = tid
        meta["name"] = tid

        user_dir = os.path.join(db.DATA_DIR, "theme")
        os.makedirs(user_dir, exist_ok=True)
        # 改名时 GUI 会先把文件写入旧目录，避免中途丢失背景资源；优先按旧目录定位，而不是依赖其中已被更新的 meta.id。
        staged_source = safe_theme_directory(user_dir, source_id, require_exists=True)
        src_dir = staged_source
        src_is_user_theme = bool(src_dir)
        src_dir = None
        if staged_source and os.path.isdir(staged_source):
            src_dir = staged_source
        else:
            for d in _theme_dirs():
                for dirname in os.listdir(d):
                    candidate_dir = safe_theme_directory(d, dirname, require_exists=True)
                    if not candidate_dir:
                        continue
                    mp = safe_theme_asset_path(candidate_dir, "meta.json", require_exists=True)
                    if not mp:
                        continue
                    try:
                        with open(mp, encoding="utf-8") as _f:
                            existing_meta = json.load(_f)
                        if (existing_meta.get("id") or dirname) == source_id:
                            src_dir = candidate_dir
                            src_is_user_theme = same_theme_path(d, user_dir)
                            break
                    except Exception:
                        continue
                if src_dir:
                    break
        if not src_dir:
            return fail("theme not found", 404)
        if not theme_tree_is_link_free(src_dir):
            return fail("主题目录包含不安全的链接")
        dest_dir = safe_theme_directory(user_dir, tid)
        if not dest_dir:
            return fail("主题目录无效")
        # 保留用户请求的目录大小写；realpath 对已存在的大小写别名可能返回旧目录名。
        dest_dir = os.path.join(os.path.realpath(user_dir), tid)
        if os.path.lexists(dest_dir) and not theme_tree_is_link_free(dest_dir):
            return fail("目标主题目录包含不安全的链接")
        same_source_destination = same_theme_path(src_dir, dest_dir)
        source_name = os.path.basename(os.path.normpath(src_dir))
        if src_is_user_theme:
            try:
                for entry in os.scandir(user_dir):
                    if same_theme_path(entry.path, src_dir):
                        source_name = entry.name
                        src_dir = entry.path
                        break
            except OSError:
                return fail("无法读取主题目录")
        if (same_source_destination and src_is_user_theme and source_name != tid
                and os.path.normcase(source_name) == os.path.normcase(tid)):
            # Windows 不允许直接把目录改成仅大小写不同的名字，先移到唯一临时名再改回目标名。
            temporary_dir = os.path.join(user_dir, f".theme-rename-{secrets.token_hex(8)}")
            try:
                os.rename(src_dir, temporary_dir)
                try:
                    os.rename(temporary_dir, dest_dir)
                except OSError as exc:
                    try:
                        os.rename(temporary_dir, src_dir)
                    except OSError:
                        return fail(f"主题大小写改名失败，主题暂存目录为：{temporary_dir}（{exc}）")
                    return fail(f"主题大小写改名失败：{exc}")
                src_dir = dest_dir
            except OSError as exc:
                return fail(f"主题大小写改名失败：{exc}")
            same_source_destination = True
        if not same_source_destination:
            dest_has_theme = os.path.isfile(os.path.join(dest_dir, "meta.json"))
            if os.path.exists(dest_dir) and dest_has_theme and not overwrite:
                return fail("同名主题已存在，请使用其他名称")
            try:
                shutil.copytree(src_dir, dest_dir, dirs_exist_ok=(overwrite or os.path.exists(dest_dir)))
            except OSError as exc:
                return fail(f"主题目录迁移失败：{exc}")
        meta_path = os.path.join(dest_dir, "meta.json")
        try:
            with open(meta_path, "w", encoding="utf-8") as _f:
                json.dump(meta, _f, ensure_ascii=False, indent=2)
        except Exception as e:
            return fail(f"保存失败：{e}")
        if src_is_user_theme and not same_theme_path(src_dir, dest_dir):
            try:
                source_name = os.path.basename(os.path.normpath(src_dir))
                deletable_source = safe_theme_directory(user_dir, source_name, require_exists=True)
                if (not deletable_source or os.path.normcase(deletable_source) != os.path.normcase(os.path.realpath(src_dir))
                        or not theme_tree_is_link_free(deletable_source)):
                    return fail("旧主题目录状态已变化，未执行清理")
                shutil.rmtree(deletable_source)
            except OSError as exc:
                return fail(f"主题已保存，但旧目录清理失败：{exc}")
        if source_id != tid:
            cfg = load_config()
            changed = False
            if cfg.get("style_theme_id") == source_id:
                cfg["style_theme_id"] = tid
                changed = True
            if cfg.get("style_stage_background_image_theme") == source_id:
                cfg["style_stage_background_image_theme"] = tid
                changed = True
            if changed:
                cfg["style_theme_revision"] = time.time_ns()
                save_config(cfg)
                if app_holder:
                    app_holder.reload_config_in_background()
                events.add_config_event()
        return json_resp({"ok": True})

    # ================= 工具 =================
    @app.route("/api/util/font")
    def util_font():
        fonts = []
        if sys.platform == "win32":
            try:
                import winreg
                for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                    try:
                        key = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
                    except OSError:
                        continue
                    try:
                        i = 0
                        while True:
                            try:
                                name, _ = winreg.EnumValue(key, i)
                            except OSError:
                                break
                            i += 1
                            # 去掉 " (TrueType)" 等后缀
                            base = name.rsplit(" (", 1)[0]
                            if base and base not in fonts:
                                fonts.append(base)
                    finally:
                        winreg.CloseKey(key)
            except Exception:
                fonts = []
        if not fonts:
            # 非 Windows / 读取失败回退：Fonts 目录文件名去扩展名
            font_dir = os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts")
            if os.path.isdir(font_dir):
                for fn in os.listdir(font_dir):
                    if fn.lower().endswith((".ttf", ".ttc", ".otf")):
                        name = os.path.splitext(fn)[0]
                        if name not in fonts:
                            fonts.append(name)
        # OBS 舞台随源码提供的字体由基础 CSS 的 @font-face 注册，虽然不安装到Windows，也应能在“自定义字体”中直接选择。
        for name in ("HarmonyOS Sans SC", "ZCOOL KuaiLe"):
            if name not in fonts:
                fonts.insert(0, name)
        cfg = load_config()
        out = {"fonts": fonts}
        if cfg.get("style_custom_font"):
            out["custom_font"] = cfg["style_custom_font"]
        return json_resp(out)

    @app.route("/api/util/log")
    def util_open_log():
        log_dir = os.path.join(db.DATA_DIR, "logs")
        os.makedirs(log_dir, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(log_dir)
        return json_resp({"ok": True})

    @app.route("/api/util/log/upload")
    def util_upload_log():
        from .diagnostics import build_diagnostic_archive
        # 脱敏失败必须中止，不能回退为包含登录会话的原始数据库。
        buf = build_diagnostic_archive(db.DB_PATH, os.path.join(db.DATA_DIR, "logs"))
        return send_file(buf, as_attachment=True, download_name="点歌姬日志.zip",
                         mimetype="application/zip")

    @app.route("/api/util/theme/shared")
    def util_theme_shared():
        d = os.path.join(db.DATA_DIR, "theme")
        os.makedirs(d, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(d)
        return json_resp({"ok": True})

    @app.route("/api/util/theme/builtin")
    def util_theme_builtin():
        if FRONTEND_DIR:
            d = os.path.join(FRONTEND_DIR, "theme")
            os.makedirs(d, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(d)
        return json_resp({"ok": True})

    # ================= 测试 =================
    @app.route("/api/test/danmu", methods=["POST"])
    def test_danmu():
        # 与 SC 一样，模拟器优先发送房间号 WebSocket 的 DANMU_MSG 原始包，以便测试数据确实覆盖真实的 info 数组字段解析逻辑。
        payload = request.get_json(silent=True) or {}
        if payload.get("cmd") == "DANMU_MSG" and isinstance(payload.get("info"), list):
            from .blive import parse_danmu_msg
            dm = parse_danmu_msg(payload)
        else:
            dm = payload
        manager.process_danmaku(dm, load_config())
        return jsonify(payload)

    @app.route("/api/test/superchat", methods=["POST"])
    def test_superchat():
        # 弹幕模拟器的 SC 采用房间号 WebSocket 收到的原始SUPER_CHAT_MESSAGE 结构。先走与真实收流完全相同的解包函数，这样 user_info / medal_info / guard_level 的兼容逻辑不会在测试时被绕过。接受内部扁平字段输入，确保已有第三方测试脚本可继续调用。
        payload = request.get_json(silent=True) or {}
        if (payload.get("cmd") == "SUPER_CHAT_MESSAGE"
                and isinstance(payload.get("data"), dict)):
            from .blive import parse_superchat_msg
            sc = parse_superchat_msg(payload)
        else:
            sc = payload
        manager.process_superchat(sc, load_config())
        return jsonify(payload)

    @app.route("/api/event")
    def event_stream():
        def gen():
            for e in events.get_history_events():
                yield f"event: quest\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
            q = events.subscribe()
            try:
                while True:
                    try:
                        # 短保活：GUI 关闭时 SSE 读取线程至多等待数秒即可自行退出，不需要由主线程跨线程强关 socket（Windows 上会造成关闭卡顿）。
                        e = q.get(timeout=2)
                        if e is None:
                            return
                        yield f"event: quest\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
                    except Exception:
                        yield ": keep-alive\n\n"
            finally:
                events.unsubscribe(q)
        resp = Response(gen(), mimetype="text/event-stream")
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["X-Accel-Buffering"] = "no"
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    # ================= 静态前端（OBS 浏览器源专用：/stage；管理界面已迁移为桌面 GUI） =================
    @app.route("/")
    def index():
        return redirect("/stage")

    @app.route("/stage")
    def stage_page():
        resp = send_from_directory(FRONTEND_DIR, "stage.html")
        # 直播姬浏览器源常驻且会跨主程序重启保留页面；HTML 不允许缓存，否则会继续引用已经过时的舞台 DOM/CSS。
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp

    @app.route("/<path:path>")
    def static_files(path):
        def _cached(send_fn, *args, max_age=60):
            resp = send_fn(*args)
            # 样式和脚本会在主题编辑/程序更新后立即生效，不能让 OBS 或浏览器使用既定定位规则；图片、字体等大资源仍保留普通缓存。
            resp.headers["Cache-Control"] = (
                "no-cache, no-store" if max_age <= 0 else f"public, max-age={max_age}"
            )
            if max_age <= 0:
                resp.headers["Pragma"] = "no-cache"
                resp.headers["Expires"] = "0"
            return resp
        if path.startswith("theme/"):
            # 用户主题目录优先，其次前端内置
            for d in _theme_dirs():
                relative = path[len("theme/"):]
                theme_name, separator, asset = relative.partition("/")
                theme_dir = safe_theme_directory(d, theme_name, require_exists=True)
                if not separator or not theme_dir:
                    continue
                safe_asset = safe_theme_asset_path(theme_dir, asset, require_exists=True)
                if safe_asset:
                    css_or_meta = path.endswith((".css", "meta.json"))
                    resp = _cached(send_from_directory, theme_dir, asset, max_age=0 if css_or_meta else 300)
                    resp.headers["X-Content-Type-Options"] = "nosniff"
                    if os.path.splitext(asset)[1].lower() == ".svg":
                        resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
                    return resp
            return fail("not found", 404)
        fp = os.path.join(FRONTEND_DIR, path)
        if os.path.isfile(fp):
            css_or_js = path.endswith((".css", ".js", ".html"))
            return _cached(send_from_directory, FRONTEND_DIR, path, max_age=0 if css_or_js else 60)
        return fail("not found", 404)

    return app
