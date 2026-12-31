# 点歌姬自测试套件。
#
# 本脚本不会连接直播间，也不会启动桌面界面。运行时会先创建一个随机的临时数据目录，并在导入项目模块前通过 ``STAGE_DATA_DIR`` 将全部数据库、配置、主题和日志操作定向到该目录；因此不会读取、写入或清空正在使用的弹幕记录、点歌队列和用户配置。
#
# 覆盖范围：
# * 弹幕模拟器生成的房间号 DANMU_MSG / SUPER_CHAT_MESSAGE 字段解析；
# * 拟真弹幕、SC 注入后的点歌与按序号取消；
# * 完整舞台主题快照（标题、公告文字、外观）与非舞台设置隔离；
# * 舞台静态页面、配置接口和主题独立预览端口生命周期。
# * 点歌记录批量删除/本次运行内撤销，以及 Excel 长文本导出的完整可读性。
#
# 用法：
# python tools/自测试.pypython tools/自测试.py --keep-data   # 失败排查时保留本次临时数据
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
VENDOR_DIR = ROOT_DIR / "vendor"
WEB_DIR = ROOT_DIR / "web"
SIMULATOR_PATH = Path(__file__).with_name("弹幕模拟器.py")


def _prepare_isolated_data_dir() -> Path:
    # 创建一次性数据目录，必须在导入 app.* 前调用。
    # tempfile.mkdtemp 在少数受限 Windows 环境会以仅当前子进程可见的 ACL创建目录，继而导致 SQLite 无法打开数据库。这里以普通继承权限创建一个带随机名的子目录；仍在系统临时目录中，且不会接触项目或用户数据目录。
    temp_root = Path(os.environ.get("STAGE_SELFTEST_TMPDIR") or tempfile.gettempdir())
    temp_root.mkdir(parents=True, exist_ok=True)
    data_dir = temp_root / ("stage-selftest-" + uuid.uuid4().hex)
    data_dir.mkdir()
    # 绝不沿用调用者可能已设置的数据根：那可能正是正在直播的实例。
    os.environ.pop("STAGE_LEGACY_DATA_DIR", None)
    os.environ["STAGE_DATA_DIR"] = str(data_dir)
    return data_dir


def _bootstrap_imports():
    # 在隔离数据目录已就绪后加载项目与模拟器构造器。
    for folder in (str(ROOT_DIR), str(VENDOR_DIR)):
        if folder not in sys.path:
            sys.path.insert(0, folder)
    # 自测试只构造不可见的 Qt 页面；不依赖当前桌面会话或显示器。
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from app import config, db, excel, manager  # pylint: disable=import-outside-toplevel
    from app.api import create_app  # pylint: disable=import-outside-toplevel
    from app.blive import (ACCESS_KEY_ID, ACCESS_KEY_SECRET, APP_ID, CMD_DANMAKU,
                           BliveClient, RoomDanmakuClient,
                           configure_openlive_credentials,
                           openlive_credentials_configured,
                           parse_danmu_msg, parse_superchat_msg,
                           sign_headers)  # pylint: disable=import-outside-toplevel
    from app.config import (default_config, load_config, save_config,  # pylint: disable=import-outside-toplevel
                            save_room_login_cookies)
    from app.logging_config import RetentionFileHandler  # pylint: disable=import-outside-toplevel
    from gui.appearance import apply_snapshot, snapshot_from_config  # pylint: disable=import-outside-toplevel

    spec = importlib.util.spec_from_file_location("stage_danmaku_simulator", SIMULATOR_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载弹幕模拟器构造器")
    simulator = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = simulator
    spec.loader.exec_module(simulator)
    return {
        "db": db,
        "config": config,
        "excel": excel,
        "manager": manager,
        "create_app": create_app,
        "parse_danmu_msg": parse_danmu_msg,
        "parse_superchat_msg": parse_superchat_msg,
        "CMD_DANMAKU": CMD_DANMAKU,
        "BliveClient": BliveClient,
        "configure_openlive_credentials": configure_openlive_credentials,
        "openlive_credentials_configured": openlive_credentials_configured,
        "APP_ID": APP_ID,
        "ACCESS_KEY_ID": ACCESS_KEY_ID,
        "ACCESS_KEY_SECRET": ACCESS_KEY_SECRET,
        "sign_headers": sign_headers,
        "RoomDanmakuClient": RoomDanmakuClient,
        "default_config": default_config,
        "load_config": load_config,
        "save_config": save_config,
        "save_room_login_cookies": save_room_login_cookies,
        "RetentionFileHandler": RetentionFileHandler,
        "apply_snapshot": apply_snapshot,
        "snapshot_from_config": snapshot_from_config,
        "build_room_danmaku": simulator.build_room_danmaku,
        "build_room_superchat": simulator.build_room_superchat,
    }


class _DisconnectedLiveClient:
    # 供 Flask 测试客户端使用的无网络运行时替身。

    is_connected = False
    anchor = None

    def clear_login(self):
        return None

    def disconnect(self):
        return None


class _TestAppInstance:
    # 只提供 API 需要的最小运行时接口，绝不建立真实直播连接。

    def __init__(self):
        self.blive = _DisconnectedLiveClient()
        self.danmu = _DisconnectedLiveClient()
        self.stage_port = 39998
        self._reload_count = 0

    @property
    def live_client(self):
        return self.blive

    def reload_config_in_background(self):
        self._reload_count += 1


class StageSelfTest(unittest.TestCase):
    # 全部测试共享同一个临时数据目录，但每个用例都会清空其中的业务数据。

    modules: dict = {}
    data_dir: Path
    client = None

    @classmethod
    def setUpClass(cls):
        cls.modules["db"].init_db()
        instance = _TestAppInstance()
        flask_app = cls.modules["create_app"](str(WEB_DIR), instance)
        flask_app.config.update(TESTING=True)
        cls.client = flask_app.test_client()

    def setUp(self):
        db = self.modules["db"]
        conn = db.get_conn()
        # 保留表结构，且只操作由本脚本创建的临时数据库。
        for table in ("M2M_PlaylistEntryTag", "PlaylistTags", "PlaylistEntries", "BlacklistUsers", "SongQuests"):
            conn.execute(f'DELETE FROM "{table}"')
        history = db.get_history_conn()
        history.execute('DELETE FROM "SongQuests"')
        history.commit()
        conn.execute("DROP TABLE IF EXISTS ConfigStores")
        conn.execute("DELETE FROM JsonSingletons")
        conn.commit()
        self.modules["manager"]._cancel_undo_stack.clear()
        self.modules["manager"]._preserve_create_time.clear()

        cfg = self.modules["default_config"]()
        cfg.update({
            "pred_master": True,
            "pred_normal": True,
            "pred_medal": False,
            "pred_prefix": "点歌",
            "pred_cancel_command": "取消点歌",
            "pred_queue_max": 0,
            "cooldown_user": 0,
            "cooldown_song": 0,
            "pred_superchat": True,
            "pred_superchat_price_min": 30,
            "pred_superchat_prefix": False,
        })
        self.modules["save_config"](cfg)

    def _active_songs(self) -> list[dict]:
        response = self.client.get("/api/song/active")
        self.assertEqual(response.status_code, 200)
        return response.get_json()["songs"]

    def test_01_data_directory_is_isolated(self):
        # 项目数据根目录必须是本次临时目录，而非默认用户数据目录。
        db = self.modules["db"]
        self.assertEqual(Path(db.DATA_DIR).resolve(), self.data_dir.resolve())
        self.assertTrue((self.data_dir / "queue.db").is_file())
        self.assertTrue((self.data_dir / "history.db").is_file())
        self.assertEqual(db.migrate_legacy_runtime_data()["reason"], "explicit-data-dir")

    def test_01b_relative_runtime_paths_ignore_launch_directory(self):
        # 相对数据目录必须锚定程序根，不随快捷方式/终端工作目录漂移。
        outside = self.data_dir / "different-launch-directory"
        outside.mkdir()
        env = dict(os.environ)
        env["STAGE_DATA_DIR"] = "portable-config"
        env.pop("STAGE_LEGACY_DATA_DIR", None)
        old_pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(ROOT_DIR) + (os.pathsep + old_pythonpath if old_pythonpath else "")
        probe = subprocess.run(
            [sys.executable, "-B", "-c", "from app import db; print(db.DATA_DIR)"],
            cwd=outside, env=env, capture_output=True, text=True, check=True,
        )
        self.assertEqual(Path(probe.stdout.strip()).resolve(), (ROOT_DIR / "portable-config").resolve())
        self.assertEqual(Path(self.modules["db"].program_path("web", "stage.html")).resolve(),
                         (ROOT_DIR / "web" / "stage.html").resolve())

    def test_02_static_pages_and_config_api(self):
        config_response = self.client.get("/api/config")
        self.assertEqual(config_response.status_code, 200)
        self.assertIn("config", config_response.get_json())
        # 歌名单程时长与终点停留保存后应立即以原数值传递到舞台配置接口。
        config = config_response.get_json()["config"]
        config.update({"style_stage_song_name_scroll_speed": 7.25,
                       "style_stage_song_name_scroll_pause": 0.6})
        self.assertEqual(self.client.post("/api/config", json={"config": config}).status_code, 200)
        stage_config = self.client.get("/api/stage/config", environ_overrides={
            "SERVER_PORT": "39998",
        }).get_json()["config"]
        self.assertEqual(stage_config["style_stage_song_name_scroll_speed"], 7.25)
        self.assertEqual(stage_config["style_stage_song_name_scroll_pause"], 0.6)

    def test_02c_stage_listener_exposes_only_public_read_routes_and_config(self):
        config = self.modules["default_config"]()
        config.update({
            "room_code": "private-room-code", "room_id": "9001",
            "developer_key": "private-developer-key", "SESSDATA": "private-cookie",
            "blive_access_key_secret": "private-openlive-secret",
            "board_title": "舞台标题", "style_stage_item_radius": 23,
            "pred_prefix": "点歌",
        })
        self.modules["save_config"](config)
        stage_request = {"environ_overrides": {
            "SERVER_PORT": "39998", "HTTP_HOST": "localhost:1",
        }}
        stage = self.client.get("/api/stage/config", **stage_request)
        self.assertEqual(stage.status_code, 200)
        public_cfg = stage.get_json()["config"]
        self.assertEqual(public_cfg["board_title"], "舞台标题")
        self.assertEqual(public_cfg["style_stage_item_radius"], 23)
        self.assertEqual(public_cfg["pred_prefix"], "点歌")
        self.assertEqual(public_cfg["room_id"], "9001")
        for secret_key in ("room_code", "developer_key", "SESSDATA", "blive_access_key_secret"):
            self.assertNotIn(secret_key, public_cfg)

        # 管理端继续取得完整配置，舞台端口却不能靠伪造 Host 访问它或任何写入/管理路由。
        management = self.client.get("/api/config")
        self.assertEqual(management.status_code, 200)
        self.assertEqual(management.get_json()["config"]["room_code"], "private-room-code")
        db = self.modules["db"]
        db.get_conn().execute(
            "INSERT INTO SongQuests (CreateTime, EventMsgId, SongName, Status, UserName, UserOpenId, "
            "UserFace, UserId, UserIdText, UserPlatform) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (db.now_iso(), "private-event-id", "舞台公开歌曲", 0, "公开舞台用户名",
             "private-open-id", "private-face-url", 991701, "991701", 0),
        )
        db.get_conn().commit()
        management_song = self.client.get("/api/song/active").get_json()["songs"][0]
        stage_song_response = self.client.get("/api/song/active", **stage_request)
        self.assertEqual(stage_song_response.status_code, 200)
        stage_song = stage_song_response.get_json()["songs"][0]
        self.assertEqual(stage_song["song_name"], management_song["song_name"])
        self.assertEqual(stage_song["user_name"], management_song["user_name"])
        self.assertNotIn("user_open_id", stage_song)
        self.assertNotIn("user_face", stage_song)
        self.assertNotIn("event_msg_id", stage_song)
        for path in ("/api/config", "/api/util/log/upload", "/api/room-login/status",
                     "/api/test/danmu", "/api/theme/list"):
            if path == "/api/test/danmu":
                response = self.client.post(path, json={}, **stage_request)
            else:
                response = self.client.get(path, **stage_request)
            self.assertEqual(response.status_code, 404, path)
        self.assertEqual(self.client.get("/stage", **stage_request).status_code, 200)
        self.assertEqual(self.client.get("/css/obs.css", **stage_request).status_code, 200)
        self.assertEqual(self.client.get("/js/obs.js", **stage_request).status_code, 200)
        self.assertEqual(self.client.get("/api/song/active", **stage_request).status_code, 200)

    def test_02d_stage_theme_metadata_is_projected_to_display_fields(self):
        theme_root = self.data_dir / "theme" / "stage-safe-theme"
        theme_root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, theme_root, True)
        (theme_root / "style.css").write_text(".stage-root { opacity: 1; }", encoding="utf-8")
        (theme_root / "private.txt").write_text("do-not-serve", encoding="utf-8")
        (theme_root / "meta.json").write_text(json.dumps({
            "protocol": 1, "id": "stage-safe-theme", "name": "自测主题",
            "version": "v1", "secret": "do-not-send",
            "options": [{"id": "board-title-text", "default": "公开标题", "secret": "no"}],
            "appearance": {"config": {"board_title": "公开标题", "style_stage_item_radius": 20,
                                        "room_code": "do-not-send"}},
        }, ensure_ascii=False), encoding="utf-8")
        result = self.client.get("/api/theme", query_string={"id": "stage-safe-theme"},
                                 environ_overrides={"SERVER_PORT": "39998"})
        self.assertEqual(result.status_code, 200)
        meta = result.get_json()
        self.assertNotIn("secret", meta)
        self.assertNotIn("room_code", meta["appearance"]["config"])
        self.assertEqual(meta["options"], [{"id": "board-title-text", "default": "公开标题"}])
        stage_request = {"environ_overrides": {"SERVER_PORT": "39998"}}
        css_response = self.client.get("/theme/stage-safe-theme/style.css", **stage_request)
        self.assertEqual(css_response.status_code, 200)
        self.assertIn(b"opacity: 1", css_response.data)
        self.assertEqual(self.client.get("/theme/stage-safe-theme/meta.json", **stage_request).status_code, 404)
        self.assertEqual(self.client.get("/theme/stage-safe-theme/private.txt", **stage_request).status_code, 404)

    def test_02a_openlive_mode_is_persisted_and_requires_credentials(self):
        # 身份码模式按本地配置保存；凭据缺失时拒绝连接，填写后恢复签名能力。
        config = self.modules["default_config"]()
        config.update({"blive_source": "openlive", "room_code": "legacy-code", "room_id": "12345"})
        conn = self.modules["db"].get_conn()
        conn.execute(
            "INSERT INTO JsonSingletons(Name, Value) VALUES('StageConfig', ?) "
            "ON CONFLICT(Name) DO UPDATE SET Value=excluded.Value",
            (json.dumps(config, ensure_ascii=False),),
        )
        conn.commit()
        self.assertEqual(self.modules["load_config"]()["blive_source"], "openlive")
        returned = self.client.get("/api/config").get_json()["config"]
        self.assertEqual(returned["blive_source"], "openlive")
        self.modules["save_config"](config)
        self.assertEqual(self.modules["load_config"]()["blive_source"], "openlive")
        config = self.modules["load_config"]()
        config["blive_source"] = "openlive"
        self.modules["save_config"](config)
        self.assertEqual(self.modules["load_config"]()["blive_source"], "openlive")
        config["blive_source"] = "room"
        self.modules["save_config"](config)
        self.assertFalse(self.modules["APP_ID"])
        self.assertFalse(self.modules["ACCESS_KEY_ID"])
        self.assertFalse(self.modules["ACCESS_KEY_SECRET"])
        self.assertFalse(self.modules["BliveClient"]().connect("legacy-code"))
        with self.assertRaisesRegex(RuntimeError, "请先在设置的身份码模式中填写开放平台凭据"):
            self.modules["sign_headers"]("{}")
        self.modules["configure_openlive_credentials"]("test-app", "test-key", "test-secret")
        self.assertTrue(self.modules["openlive_credentials_configured"]())
        self.assertTrue(self.modules["sign_headers"]("{}").get("Authorization"))
        self.modules["configure_openlive_credentials"]()

    def test_02b_config_cache_detects_internal_and_external_changes(self):
        # 保存后立即生效，外部直接更新配置单例也不能被进程缓存遮蔽。
        cfg = self.modules["default_config"]()
        cfg["board_title"] = "缓存前"
        self.modules["save_config"](cfg)
        self.assertEqual(self.modules["load_config"]()["board_title"], "缓存前")

        cfg["board_title"] = "内部保存后"
        self.modules["save_config"](cfg)
        self.assertEqual(self.modules["load_config"]()["board_title"], "内部保存后")

        conn = self.modules["db"].get_conn()
        raw = json.loads(conn.execute(
            "SELECT Value FROM JsonSingletons WHERE Name='StageConfig'"
        ).fetchone()["Value"])
        raw["board_title"] = "外部更新后"
        conn.execute(
            "UPDATE JsonSingletons SET Value=? WHERE Name='StageConfig'",
            (json.dumps(raw, ensure_ascii=False),),
        )
        conn.commit()
        self.assertEqual(self.modules["load_config"]()["board_title"], "外部更新后")

    def test_02bb_config_cache_detects_external_theme_rename(self):
        # 外部重命名主题目录后，目录签名检查应更新主题标识。
        theme_root = self.data_dir / "theme"
        old_folder = theme_root / "缓存主题旧名"
        new_folder = theme_root / "缓存主题新名"
        old_folder.mkdir(parents=True)
        (old_folder / "meta.json").write_text(
            json.dumps({"id": "缓存主题旧名", "name": "缓存主题旧名"}, ensure_ascii=False),
            encoding="utf-8",
        )
        (old_folder / "style.css").write_text("/* self-test */", encoding="utf-8")
        cfg = self.modules["default_config"]()
        cfg.update(style_use_theme=True, style_theme_id="缓存主题旧名")
        self.modules["save_config"](cfg)
        self.assertEqual(self.modules["load_config"]()["style_theme_id"], "缓存主题旧名")

        old_folder.rename(new_folder)
        config_module = self.modules["config"]
        old_interval = config_module._THEME_CHANGE_CHECK_INTERVAL
        try:
            config_module._THEME_CHANGE_CHECK_INTERVAL = 0.0
            loaded = self.modules["load_config"]()
        finally:
            config_module._THEME_CHANGE_CHECK_INTERVAL = old_interval
        self.assertEqual(loaded["style_theme_id"], "缓存主题新名")
        meta = json.loads((new_folder / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["id"], "缓存主题新名")
        self.assertEqual(meta["name"], "缓存主题新名")

    def test_02c_active_playlist_candidates_and_page_tags_are_equivalent(self):
        # 批量候选/标签预取与数据库分页保持原接口字段、顺序和总数。
        conn = self.modules["db"].get_conn()
        entries = [
            ("精确歌", "甲", "精确备注"),
            ("含精确歌扩展", "乙", "模糊备注"),
            ("别名目标", "丙", "别名备注"),
            ("分页末项", "丁", "分页备注"),
        ]
        ids = []
        for index, (name, artist, comment) in enumerate(entries):
            cur = conn.execute(
                "INSERT INTO PlaylistEntries(SongName,Artist,Comment,CreatedAt,QuestFinishCount) "
                "VALUES(?,?,?,?,?)", (name, artist, comment, f"2026-01-0{index + 1}", index))
            ids.append(cur.lastrowid)
        for typ, value in ((0, "标签甲"), (7, "精确别名")):
            conn.execute("INSERT INTO PlaylistTags(Type,Value) VALUES(?,?)", (typ, value))
            conn.execute(
                "INSERT INTO M2M_PlaylistEntryTag(PlaylistEntryId,PlaylistTagType,PlaylistTagValue) "
                "VALUES(?,?,?)", (ids[2], typ, value))
        conn.commit()

        for request_index, (song_name, expected_ids) in enumerate(
                (("精确歌", [ids[0]]), ("精确别名", [ids[2]]), ("分页", [ids[3]]))):
            original_ids = [row["Id"] for row in
                            self.modules["manager"].search_playlist_with_song_name(conn, song_name)[:5]]
            self.assertEqual(original_ids, expected_ids)
            added = self.client.post("/api/song/add", json={
                "song_name": song_name, "manual_top": False,
            })
            self.assertEqual(added.status_code, 200)
            conn.execute("UPDATE SongQuests SET UserOpenId=? WHERE DbId=?",
                         (f"batch-user-{request_index}", added.get_json()["db_id"]))
            conn.commit()
            active = next(song for song in self._active_songs() if song["song_name"] == song_name)
            self.assertEqual([entry["id"] for entry in active["candidate_playlist_entries"]], expected_ids)
        alias_candidate = next(song for song in self._active_songs()
                               if song["song_name"] == "精确别名")["candidate_playlist_entries"][0]
        self.assertEqual(alias_candidate["tags"], [
            {"type": 0, "value": "标签甲"}, {"type": 7, "value": "精确别名"},
        ])

        page = self.client.post("/api/playlist", json={"take": 2, "skip": 1})
        self.assertEqual(page.status_code, 200)
        payload = page.get_json()
        self.assertEqual(payload["count"], 4)
        self.assertEqual([item["id"] for item in payload["items"]], [ids[2], ids[1]])
        self.assertEqual(payload["items"][0]["tags"], alias_candidate["tags"])

        queue_sql, history_sql = [], []
        conn.set_trace_callback(queue_sql.append)
        self.modules["db"].get_history_conn().set_trace_callback(history_sql.append)
        try:
            self._active_songs()
        finally:
            conn.set_trace_callback(None)
            self.modules["db"].get_history_conn().set_trace_callback(None)
        traced = "\n".join(queue_sql + history_sql).upper()
        self.assertNotIn("WHERE M.PLAYLISTENTRYID=", traced)
        self.assertNotIn("SELECT COUNT(*) C FROM SONGQUESTS WHERE USEROPENID=", traced)
        self.assertEqual(traced.count("SELECT USEROPENID, COUNT(*) C FROM SONGQUESTS"), 2)

    def test_02d_query_indexes_and_blacklist_expiry_semantics(self):
        # 复合索引被查询计划采用；限频清理不延迟黑名单过期。
        db = self.modules["db"]
        manager = self.modules["manager"]
        conn = db.get_conn()
        history = db.get_history_conn()
        for source in (conn, history):
            indexes = {row["name"] for row in source.execute('PRAGMA index_list("SongQuests")')}
            self.assertIn("IX_SongQuests_UserCooldown", indexes)
            self.assertIn("IX_SongQuests_SongCooldown", indexes)
            self.assertIn("IX_SongQuests_SCEvent", indexes)
            plan = " ".join(row["detail"] for row in source.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM SongQuests "
                "WHERE IsSuperchat=1 AND EventMsgId=? LIMIT 1", ("event",)))
            self.assertIn("IX_SongQuests_SCEvent", plan)
            user_plan = " ".join(row["detail"] for row in source.execute(
                "EXPLAIN QUERY PLAN SELECT CreateTime FROM SongQuests "
                "WHERE UserOpenId=? AND Status!=2 AND IsSuperchat=0 "
                "ORDER BY CreateTime DESC LIMIT 1", ("user",)))
            song_plan = " ".join(row["detail"] for row in source.execute(
                "EXPLAIN QUERY PLAN SELECT CreateTime FROM SongQuests "
                "WHERE SongName COLLATE NOCASE=? AND Status!=2 AND IsSuperchat=0 "
                "ORDER BY CreateTime DESC LIMIT 1", ("song",)))
            self.assertIn("IX_SongQuests_UserCooldown", user_plan)
            self.assertIn("IX_SongQuests_SongCooldown", song_plan)

        conn.executemany(
            "INSERT INTO BlacklistUsers(CreateTime,EndTime,UserName,UserOpenId,UserPlatform) "
            "VALUES(?,?,?,?,0)", [
                ("2020-01-01", "2020-01-02", "已过期", "expired-user"),
                ("2020-01-01", "2999-01-02", "仍有效", "active-user"),
            ])
        conn.commit()
        manager._blacklist_last_cleanup = time.monotonic()
        self.assertFalse(manager.in_blive_blacklist(conn, "expired-user"))
        self.assertTrue(manager.in_blive_blacklist(conn, "active-user"))
        self.assertIsNotNone(conn.execute(
            "SELECT 1 FROM BlacklistUsers WHERE UserOpenId='expired-user'"
        ).fetchone())
        manager._blacklist_last_cleanup = 0.0
        for path in ("/stage",):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertGreater(len(response.data), 100, path)

    def test_03_simulator_packets_preserve_identity_fields(self):
        identity = {
            "uid": 910001,
            "uname": "自测提督",
            "guard_level": 2,
            "fans_medal_wearing_status": 1,
            "fans_medal_name": "自测团",
            "fans_medal_level": 42,
            "fans_medal_room_id": 9001,
            "uface": "https://example.invalid/face.png",
            "msg_id": "selftest-1",
        }
        dm = self.modules["parse_danmu_msg"](
            self.modules["build_room_danmaku"](identity, "点歌 自测弹幕歌曲", now=1_700_000_001)
        )
        self.assertEqual(dm["open_id"], "910001")
        self.assertEqual(dm["uname"], "自测提督")
        self.assertEqual(dm["guard_level"], 2)
        self.assertTrue(dm["fans_medal_wearing_status"])
        self.assertEqual(dm["fans_medal_name"], "自测团")
        self.assertEqual(dm["fans_medal_level"], 42)
        self.assertEqual(dm["fans_medal_room_id"], "9001")

        sc = self.modules["parse_superchat_msg"](
            self.modules["build_room_superchat"](identity, "自测SC歌曲", 128, now=1_700_000_002)
        )
        self.assertEqual(sc["open_id"], "910001")
        self.assertEqual(sc["uname"], "自测提督")
        self.assertEqual(sc["guard_level"], 2)
        self.assertTrue(sc["fans_medal_wearing_status"])
        self.assertEqual(sc["fans_medal_name"], "自测团")
        self.assertEqual(sc["fans_medal_level"], 42)
        self.assertEqual(sc["rmb"], 128)

    def test_03a_room_client_attaches_medal_room_context(self):
        # 房间号客户端回调必须携带真实房间和输入房间，供业务层校验粉丝牌所属主播。
        received = []
        client = self.modules["RoomDanmakuClient"](
            on_message=lambda cmd, data: received.append((cmd, data)))
        client.real_room_id = "9001"
        client._room_input = "9000"
        packet = self.modules["build_room_danmaku"]({
            "uid": 910001, "uname": "链路自测", "fans_medal_wearing_status": 1,
            "fans_medal_name": "当前房间团", "fans_medal_level": 25,
            "fans_medal_room_id": 9001,
        }, "点歌 链路自测歌曲", now=1_700_000_003)
        client._handle_notify(packet)
        self.assertEqual(len(received), 1)
        command, data = received[0]
        self.assertEqual(command, self.modules["CMD_DANMAKU"])
        self.assertEqual(data["source"], "room")
        self.assertEqual(data["room_id"], "9001")
        self.assertEqual(data["room_input"], "9000")
        self.assertEqual(data["fans_medal_room_id"], "9001")

    def test_04_danmaku_request_and_numbered_cancel(self):
        identity = {
            "uid": 910002,
            "uname": "自测舰长",
            "guard_level": 3,
            "fans_medal_wearing_status": 1,
            "fans_medal_name": "自测团",
            "fans_medal_level": 37,
            "msg_id": "selftest-dm",
        }
        request_packet = self.modules["build_room_danmaku"](
            identity, "点歌 自测弹幕歌曲", now=1_700_000_010
        )
        response = self.client.post("/api/test/danmu", json=request_packet)
        self.assertEqual(response.status_code, 200)
        songs = self._active_songs()
        self.assertEqual(len(songs), 1)
        song = songs[0]
        self.assertEqual(song["song_name"], "自测弹幕歌曲")
        self.assertEqual(song["user_name"], "自测舰长")
        self.assertEqual(song["guard_level"], 3)
        self.assertTrue(song["has_fan_medal"])
        self.assertEqual(song["fan_medal_level"], 37)

        cancel_packet = self.modules["build_room_danmaku"](
            identity, "取消点歌 #1", now=1_700_000_011
        )
        response = self.client.post("/api/test/danmu", json=cancel_packet)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._active_songs(), [])

    def test_04aa_room_medal_requires_current_room_and_optional_light(self):
        # 房间号通道仅接受所属房间一致的粉丝牌；取消点亮要求后，未点亮但等级达标的当前房间粉丝牌可点歌。
        manager = self.modules["manager"]
        cfg = self.modules["default_config"]()
        cfg.update({
            "pred_master": True, "pred_normal": False, "pred_medal": True,
            "pred_medal_level_min": 20, "pred_prefix": "点歌",
            "pred_guard_jz": False, "pred_guard_td": False, "pred_guard_zd": False,
            "pred_medal_require_lit": True,
        })

        def message(song, *, medal_room="9001", lit=False, level=25):
            return {
                "dm_type": 0, "source": "room", "room_id": "9001", "room_input": "9001",
                "open_id": "medal-check-" + song, "uname": "粉丝牌自测", "msg": "点歌 " + song,
                "fans_medal_name": "当前房间团", "fans_medal_level": level,
                "fans_medal_room_id": medal_room, "fans_medal_wearing_status": int(lit),
            }

        # 默认要求点亮：当前房间但未点亮的粉丝牌不通过。
        manager.process_danmaku(message("未点亮默认拒绝"), cfg)
        self.assertEqual(self._active_songs(), [])

        # 关闭要求点亮：同一类粉丝牌按等级参与资格判定，并保留粉丝牌用户身份。
        cfg["pred_medal_require_lit"] = False
        manager.process_danmaku(message("未点亮允许"), cfg)
        songs = self._active_songs()
        self.assertEqual(len(songs), 1)
        self.assertTrue(songs[0]["has_fan_medal"])
        self.assertEqual(songs[0]["fan_medal_level"], 25)

        # 其他主播的粉丝牌即使点亮、等级更高，也不能替代当前房间的粉丝牌。
        manager.process_danmaku(message("其他房间拒绝", medal_room="9002", lit=True, level=99), cfg)
        self.assertEqual(len(self._active_songs()), 1)

        # 重新要求点亮后，当前房间已点亮的粉丝牌照常通过。
        cfg["pred_medal_require_lit"] = True
        manager.process_danmaku(message("已点亮允许", lit=True), cfg)
        self.assertEqual(len(self._active_songs()), 2)

    def test_04b_cancel_releases_user_and_song_cooldowns(self):
        # 观众指令与主播取消都不应留下本次点歌的个人或歌曲 CD。
        cfg = self.modules["default_config"]()
        cfg.update({
            "pred_master": True, "pred_normal": True, "pred_medal": False,
            "pred_prefix": "点歌", "pred_cancel_command": "取消点歌",
            "cooldown_user": 3600, "cooldown_song": 3600,
        })
        self.modules["save_config"](cfg)
        identity = {"uid": 910004, "uname": "自测冷却用户", "msg_id": "cooldown-user"}

        self.assertEqual(self.client.post("/api/test/danmu", json=self.modules["build_room_danmaku"](
            identity, "点歌 冷却恢复甲", now=1_700_000_030)).status_code, 200)
        self.assertEqual(len(self._active_songs()), 1)
        self.assertEqual(self.client.post("/api/test/danmu", json=self.modules["build_room_danmaku"](
            identity, "取消点歌 #1", now=1_700_000_031)).status_code, 200)
        self.assertEqual(self._active_songs(), [])
        # 观众取消后，个人 CD 已恢复；换歌应立即可以点。
        self.assertEqual(self.client.post("/api/test/danmu", json=self.modules["build_room_danmaku"](
            identity, "点歌 冷却恢复乙", now=1_700_000_032)).status_code, 200)
        songs = self._active_songs()
        self.assertEqual(len(songs), 1)

        # 主播取消同样恢复本次个人和歌曲 CD；取消后的同名歌可立即重新点。
        self.assertEqual(self.client.get("/api/song/cancel", query_string={"id": songs[0]["db_id"]}).status_code, 200)
        self.assertEqual(self.client.post("/api/test/danmu", json=self.modules["build_room_danmaku"](
            identity, "点歌 冷却恢复乙", now=1_700_000_033)).status_code, 200)
        self.assertEqual(len(self._active_songs()), 1)

    def test_05_superchat_request_keeps_guard_and_medal(self):
        identity = {
            "uid": 910003,
            "uname": "自测总督",
            "guard_level": 1,
            "fans_medal_wearing_status": 1,
            "fans_medal_name": "自测团",
            "fans_medal_level": 50,
            "msg_id": "selftest-sc",
        }
        packet = self.modules["build_room_superchat"](
            identity, "自测SC歌曲", 128, now=1_700_000_020
        )
        response = self.client.post("/api/test/superchat", json=packet)
        self.assertEqual(response.status_code, 200)
        songs = self._active_songs()
        self.assertEqual(len(songs), 1)
        song = songs[0]
        self.assertEqual(song["song_name"], "自测SC歌曲")
        self.assertTrue(song["is_superchat"])
        self.assertEqual(song["superchat_price"], 128)
        self.assertEqual(song["guard_level"], 1)
        self.assertTrue(song["has_fan_medal"])
        self.assertEqual(song["fan_medal_name"], "自测团")

    def test_05b_superchat_can_ignore_master_switch(self):
        # SC 豁免仅绕过总开关，关闭豁免时仍必须被总开关拦截。
        identity = {"uid": 910005, "uname": "自测SC豁免", "msg_id": "selftest-sc-master"}
        packet = self.modules["build_room_superchat"](identity, "自测SC总开关", 128, now=1_700_000_021)
        cfg = self.modules["default_config"]()
        cfg.update({
            "pred_master": False, "pred_superchat": True,
            "pred_superchat_ignore_master": False,
            "pred_superchat_price_min": 30, "cooldown_user": 0, "cooldown_song": 0,
        })
        self.modules["save_config"](cfg)
        self.assertEqual(self.client.post("/api/test/superchat", json=packet).status_code, 200)
        self.assertEqual(self._active_songs(), [])

        cfg["pred_superchat_ignore_master"] = True
        self.modules["save_config"](cfg)
        packet = self.modules["build_room_superchat"](identity, "自测SC总开关", 128, now=1_700_000_022)
        self.assertEqual(self.client.post("/api/test/superchat", json=packet).status_code, 200)
        songs = self._active_songs()
        self.assertEqual(len(songs), 1)
        self.assertTrue(songs[0]["is_superchat"])

    def test_05c_superchat_skip_limit_covers_queue_and_personal_limit(self):
        # SC 无视上限必须同时覆盖总队列和个人点歌板两种容量限制。
        first = {"uid": 910006, "uname": "自测SC提督", "guard_level": 2,
                 "fans_medal_wearing_status": 1, "msg_id": "selftest-sc-limit-1"}
        second = {"uid": 910007, "uname": "自测SC另一用户", "msg_id": "selftest-sc-limit-2"}
        cfg = self.modules["default_config"]()
        cfg.update({
            "pred_queue_max": 1,
            "pred_user_queue_max_td": 1,
            "pred_superchat_skip_queue_max": False,
            "pred_superchat_price_min": 30,
        })
        self.modules["save_config"](cfg)

        # 关闭豁免时，第一首占满总队列；另一位用户的 SC 被总上限拦截。
        self.assertEqual(self.client.post("/api/test/superchat", json=self.modules["build_room_superchat"](
            first, "自测SC上限甲", 128, now=1_700_000_023)).status_code, 200)
        self.assertEqual(self.client.post("/api/test/superchat", json=self.modules["build_room_superchat"](
            second, "自测SC上限乙", 128, now=1_700_000_024)).status_code, 200)
        self.assertEqual(len(self._active_songs()), 1)

        # 开启后总队列已满仍可加入；同一提督已达个人上限也必须可加入。
        cfg["pred_superchat_skip_queue_max"] = True
        self.modules["save_config"](cfg)
        self.assertEqual(self.client.post("/api/test/superchat", json=self.modules["build_room_superchat"](
            second, "自测SC上限丙", 128, now=1_700_000_025)).status_code, 200)
        self.assertEqual(self.client.post("/api/test/superchat", json=self.modules["build_room_superchat"](
            first, "自测SC上限丁", 128, now=1_700_000_026)).status_code, 200)
        songs = self._active_songs()
        self.assertEqual(len(songs), 3)
        self.assertTrue(all(song["is_superchat"] for song in songs))

    def test_05d_pinned_lanes_sort_independently_and_undo(self):
        # 置顶、置底各自可排序，且撤销能恢复两个独立区段的原顺序。
        cfg = self.modules["default_config"]()
        cfg["custom_sorting"] = True
        self.modules["save_config"](cfg)

        def add(name, top=False):
            response = self.client.post("/api/song/add", json={"song_name": name, "manual_top": top})
            self.assertEqual(response.status_code, 200)
            return response.get_json()["db_id"]

        top_a, top_b = add("自测置顶甲", True), add("自测置顶乙", True)
        middle = add("自测普通")
        bottom_a, bottom_b = add("自测置底甲"), add("自测置底乙")
        for sid in (bottom_a, bottom_b):
            self.assertEqual(self.client.get("/api/song/bottom", query_string={"id": sid}).status_code, 200)

        initial = self._active_songs()
        snapshot = [{
            # 固定区在真实队列页快照中的序号为 0；恢复仍必须保持快照原有遍历顺序，不能依赖普通队列序号。
            "db_id": song["db_id"], "current_queue_order": song.get("current_queue_order", index + 1),
            "is_manual_top": song.get("is_manual_top", False),
            "is_manual_bottom": song.get("is_manual_bottom", False),
            "is_locked": song.get("is_locked", False), "is_singing": song.get("is_singing", False),
            "is_halted": song.get("is_halted", False),
        } for index, song in enumerate(initial)]
        self.assertEqual([song["db_id"] for song in initial], [top_a, top_b, middle, bottom_a, bottom_b])

        def sort_with_target(ids, target):
            return self.client.post("/api/song/sorting", json={
                "song_id_list": ids, "from_index": ids.index(target), "to_index": ids.index(target),
            })

        # 置顶乙移到置顶甲前；普通和置底的相对顺序不受影响。
        ids = [top_b, top_a, middle, bottom_a, bottom_b]
        response = sort_with_target(ids, top_b)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["group"], "top")
        self.assertEqual([song["db_id"] for song in self._active_songs()], ids)

        # 置底乙移到置底甲前；置顶已保存的顺序仍保持不变。
        ids = [top_b, top_a, middle, bottom_b, bottom_a]
        response = sort_with_target(ids, bottom_b)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["group"], "bottom")
        self.assertEqual([song["db_id"] for song in self._active_songs()], ids)

        # 队列页 Ctrl+Z 使用同一快照接口，必须恢复置顶和置底的原始排列。
        response = self.client.post("/api/song/active/undo", json={"songs": snapshot})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([song["db_id"] for song in self._active_songs()],
                         [top_a, top_b, middle, bottom_a, bottom_b])

    def test_05e_superchat_auto_top_beats_normal_manual_sorting(self):
        # 旧数值排序升级后，新 SC 仍必须排在所有普通歌曲之前。
        cfg = self.modules["default_config"]()
        cfg.update({"custom_sorting": True, "sort_top_superchat": True})
        self.modules["save_config"](cfg)

        def add_normal(name):
            response = self.client.post("/api/song/add", json={"song_name": name, "manual_top": False})
            self.assertEqual(response.status_code, 200)
            return response.get_json()["db_id"]

        first, second = add_normal("自测普通排序甲"), add_normal("自测普通排序乙")
        # 旧实现会在这里把普通歌曲写到 1000 万分段，进而压住随后进入的 SC。
        response = self.client.post("/api/song/sorting", json={
            "song_id_list": [second, first], "dragged_id": second, "group": "queue",
        })
        self.assertEqual(response.status_code, 200)
        # 模拟历史数值排序的 1000 万分段，验证首次读取会拆分为独立的手动位置，而不是继续参与自动优先级竞争。
        conn = self.modules["db"].get_conn()
        conn.execute("UPDATE SongQuests SET CustomSortingScore=?, ManualSortOrder=NULL, ManualSortGroup=NULL WHERE DbId=?",
                     (10_000_000.0, first))
        conn.execute("UPDATE SongQuests SET CustomSortingScore=?, ManualSortOrder=NULL, ManualSortGroup=NULL WHERE DbId=?",
                     (9_999_999.0, second))
        conn.commit()

        identity = {"uid": 910008, "uname": "自测SC自动置顶", "msg_id": "selftest-sc-auto-top"}
        packet = self.modules["build_room_superchat"](
            identity, "自测拖动后SC仍置顶", 128, now=1_700_000_027)
        self.assertEqual(self.client.post("/api/test/superchat", json=packet).status_code, 200)
        songs = self._active_songs()
        self.assertTrue(songs[0]["is_superchat"])
        self.assertEqual(songs[0]["song_name"], "自测拖动后SC仍置顶")
        migrated = conn.execute(
            "SELECT CustomSortingScore, ManualSortOrder, ManualSortGroup FROM SongQuests "
            "WHERE DbId=?", (first,)
        ).fetchone()
        self.assertEqual(migrated["CustomSortingScore"], 0)
        self.assertEqual(migrated["ManualSortOrder"], 0)
        self.assertEqual(migrated["ManualSortGroup"], "queue")

    def test_05f_four_sort_groups_are_isolated_but_identity_is_soft(self):
        # SC/普通不可跨拖，身份优先级仍可被普通队列的手排覆盖。
        cfg = self.modules["default_config"]()
        cfg.update({
            "custom_sorting": True,
            "sort_top_superchat": True,
            "sort_top_guard_zd": True,
            "pred_superchat": True,
            "pred_superchat_price_min": 30,
            "cooldown_user": 0,
            "cooldown_song": 0,
        })
        self.modules["save_config"](cfg)

        def add_normal(name):
            response = self.client.post("/api/song/add", json={"song_name": name, "manual_top": False})
            self.assertEqual(response.status_code, 200)
            return response.get_json()["db_id"]

        ordinary, governor = add_normal("自测普通优先"), add_normal("自测总督优先")
        conn = self.modules["db"].get_conn()
        conn.execute("UPDATE SongQuests SET GuardLevel=1 WHERE DbId=?", (governor,))
        conn.commit()
        # 普通用户手动排在总督前面，证明身份并非不可跨越的硬限制。
        response = self.client.post("/api/song/sorting", json={
            "song_id_list": [ordinary, governor], "dragged_id": ordinary, "group": "queue",
        })
        self.assertEqual(response.status_code, 200)

        def add_sc(uid, name, msg_id):
            identity = {"uid": uid, "uname": "自测SC%s" % uid, "msg_id": msg_id}
            packet = self.modules["build_room_superchat"](identity, name, 128, now=1_700_000_100 + uid)
            response = self.client.post("/api/test/superchat", json=packet)
            self.assertEqual(response.status_code, 200)
            return next(song["db_id"] for song in self._active_songs() if song["song_name"] == name)

        sc_a = add_sc(910101, "自测SC甲", "selftest-sc-group-a")
        sc_b = add_sc(910102, "自测SC乙", "selftest-sc-group-b")
        # 自动置顶 SC 组内也可手排，且它不影响普通队列的人工顺序。
        response = self.client.post("/api/song/sorting", json={
            "song_id_list": [sc_b, sc_a], "dragged_id": sc_b, "group": "sc",
        })
        self.assertEqual(response.status_code, 200)
        ordered = self._active_songs()
        self.assertEqual([song["db_id"] for song in ordered], [sc_b, sc_a, ordinary, governor])
        self.assertEqual([song["sort_group"] for song in ordered], ["sc", "sc", "queue", "queue"])

        # 伪造跨分组请求也必须被服务端拒绝，不能仅依赖 GUI 的拖放限制。
        response = self.client.post("/api/song/sorting", json={
            "song_id_list": [sc_b, ordinary, governor], "dragged_id": ordinary, "group": "queue",
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual([song["db_id"] for song in self._active_songs()],
                         [sc_b, sc_a, ordinary, governor])

        # 关闭自动置顶后，SC 手排位置不会和普通队列的同名序号冲突；重新开启后原 SC 组内的顺序仍可恢复。
        cfg["sort_top_superchat"] = False
        self.modules["save_config"](cfg)
        self.assertEqual([song["db_id"] for song in self._active_songs()][:2], [ordinary, governor])
        cfg["sort_top_superchat"] = True
        self.modules["save_config"](cfg)
        self.assertEqual([song["db_id"] for song in self._active_songs()],
                         [sc_b, sc_a, ordinary, governor])

    def test_05g_superchats_are_independent_and_event_deduplicated(self):
        # SC 只按事件 ID 去重；同内容 SC、SC 与普通歌均可安全共存。
        cfg = self.modules["default_config"]()
        cfg.update({
            "pred_superchat": True, "pred_superchat_price_min": 30,
            "sort_top_superchat": True, "sort_superchat_price": False,
            "cooldown_user": 0, "cooldown_song": 0,
        })
        self.modules["save_config"](cfg)

        # 普通置顶/置底的同歌合并仍须保留，也绝不能被同名 SC 改写。
        top = self.client.post("/api/song/add", json={"song_name": "自测SC隔离置顶", "manual_top": True})
        bottom = self.client.post("/api/song/add", json={"song_name": "自测SC隔离置底", "manual_top": False})
        self.assertEqual(top.status_code, 200)
        self.assertEqual(bottom.status_code, 200)
        self.assertEqual(self.client.get("/api/song/bottom", query_string={
            "id": bottom.get_json()["db_id"]
        }).status_code, 200)
        for uid, name in ((910151, "自测SC隔离置顶"), (910152, "自测SC隔离置底")):
            packet = self.modules["build_room_danmaku"](
                {"uid": uid, "uname": "自测普通%s" % uid, "msg_id": "normal-pin-%s" % uid},
                "点歌 " + name, now=1_700_000_300 + uid,
            )
            self.assertEqual(self.client.post("/api/test/danmu", json=packet).status_code, 200)

        same_normal_sc = self.modules["build_room_superchat"](
            {"uid": 910153, "uname": "自测SC普通共存", "msg_id": "sc-normal-coexist"},
            "自测SC隔离置顶", 128, now=1_700_000_401,
        )
        self.assertEqual(self.client.post("/api/test/superchat", json=same_normal_sc).status_code, 200)
        pins = {song["song_name"]: song for song in self._active_songs() if not song["is_superchat"]}
        self.assertTrue(pins["自测SC隔离置顶"]["is_manual_top"])
        self.assertTrue(pins["自测SC隔离置底"]["is_manual_bottom"])

        # 事件重放不增加第二条；不同 SC 事件即使内容相同也必须全部保留。
        def build_sc(uid, msg_id, price, now, name="自测重复SC"):
            return self.modules["build_room_superchat"](
                {"uid": uid, "uname": "自测SC%s" % uid, "msg_id": msg_id}, name, price, now=now,
            )

        sc_low = build_sc(910154, "sc-repeat-low", 100, 1_700_000_402)
        sc_high_first = build_sc(910155, "sc-repeat-high-1", 200, 1_700_000_403)
        sc_high_second = build_sc(910156, "sc-repeat-high-2", 200, 1_700_000_404)
        sc_rename = build_sc(910157, "sc-rename", 50, 1_700_000_405, "自测SC改名前")
        for packet in (sc_low, sc_high_first, sc_high_second, sc_rename):
            self.assertEqual(self.client.post("/api/test/superchat", json=packet).status_code, 200)
        self.assertEqual(self.client.post("/api/test/superchat", json=sc_low).status_code, 200)

        low_event_id = str(sc_low["data"]["id"])
        self.assertEqual(sum(1 for song in self._active_songs()
                             if song.get("event_msg_id") == low_event_id), 1)
        rename_id = next(song["db_id"] for song in self._active_songs()
                         if song.get("event_msg_id") == str(sc_rename["data"]["id"]))
        self.assertEqual(self.client.get("/api/song/name", query_string={
            "id": rename_id, "name": "自测重复SC"
        }).status_code, 200)

        repeated = [song for song in self._active_songs() if song["song_name"] == "自测重复SC"]
        self.assertEqual(len(repeated), 4)
        self.assertTrue(all(song["is_superchat"] for song in repeated))
        self.assertEqual([song["superchat_price"] for song in repeated], [200, 200, 100, 50])
        self.assertEqual([song["event_msg_id"] for song in repeated[:2]], [
            str(sc_high_first["data"]["id"]), str(sc_high_second["data"]["id"]),
        ])

    def test_06_complete_theme_snapshot_is_scoped_to_stage(self):
        source = self.modules["default_config"]()
        source.update({
            "board_title": "自测标题",
            "board_notice_text": "自测公告文字",
            "style_stage_item_radius": 27,
            "pred_prefix": "绝不能被主题覆盖",
        })
        source["board_notice_lanes"][0]["text"] = "自测独立公告"
        snapshot = self.modules["snapshot_from_config"](source)
        snapshot_config = snapshot["config"]
        self.assertIn("board_title", snapshot_config)
        self.assertIn("board_notice_lanes", snapshot_config)
        self.assertNotIn("pred_prefix", snapshot_config)

        target = self.modules["default_config"]()
        target["board_title"] = "旧标题"
        target["board_notice_lanes"][0]["text"] = "旧公告"
        target["pred_prefix"] = "保留的点歌指令"
        applied = self.modules["apply_snapshot"](target, snapshot)
        self.assertEqual(applied["board_title"], "自测标题")
        self.assertEqual(applied["board_notice_text"], "自测公告文字")
        self.assertEqual(applied["board_notice_lanes"][0]["text"], "自测独立公告")
        self.assertEqual(applied["style_stage_item_radius"], 27)
        self.assertEqual(applied["pred_prefix"], "保留的点歌指令")

    def test_06a_theme_save_rejects_traversal_and_preserves_valid_rename(self):
        root = self.data_dir / "theme"
        source = root / "source-theme"
        source.mkdir(parents=True)
        saved = root / "saved-theme"
        sentinel = self.data_dir / "theme-root-sentinel.txt"
        self.addCleanup(shutil.rmtree, source, True)
        self.addCleanup(shutil.rmtree, saved, True)
        self.addCleanup(lambda: sentinel.unlink(missing_ok=True))
        (source / "meta.json").write_text(json.dumps({"id": "source-theme", "name": "source-theme"}),
                                          encoding="utf-8")
        (source / "style.css").write_text("/* retain appearance */", encoding="utf-8")
        (source / "img").mkdir()
        (source / "img" / "bg.png").write_bytes(b"theme-image")
        sentinel.write_text("keep", encoding="utf-8")

        for source_id in (".", "..", "../outside", "C:\\outside", "source-theme/../../outside"):
            response = self.client.post("/api/theme/save", json={
                "id": "saved-theme", "source_id": source_id, "overwrite": True,
                "meta": {"id": "saved-theme", "name": "saved-theme"},
            })
            self.assertGreaterEqual(response.status_code, 400, source_id)
            self.assertTrue(sentinel.is_file())
            self.assertTrue(source.is_dir())

        renamed = self.client.post("/api/theme/save", json={
            "id": "saved-theme", "source_id": "source-theme", "overwrite": False,
            "meta": {"id": "saved-theme", "name": "saved-theme", "appearance": {
                "config": {"board_title": "不变"}}},
        })
        self.assertEqual(renamed.status_code, 200, renamed.get_data(as_text=True))
        self.assertTrue(saved.is_dir())
        self.assertFalse(source.exists())
        self.assertEqual((saved / "style.css").read_text(encoding="utf-8"), "/* retain appearance */")
        self.assertEqual((saved / "img" / "bg.png").read_bytes(), b"theme-image")
        self.assertTrue(sentinel.is_file())

    def test_06aa_theme_save_case_only_rename_preserves_directory(self):
        # Windows 上大小写不同的目录名可能指向同一目录，改名不能误删刚保存的主题。
        if os.name != "nt":
            self.skipTest("仅 Windows 文件系统支持大小写不敏感目录名")
        root = self.data_dir / "theme"
        source = root / "case-theme"
        source.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, source, True)
        (source / "meta.json").write_text(json.dumps({"id": "case-theme", "name": "case-theme"}),
                                          encoding="utf-8")

        response = self.client.post("/api/theme/save", json={
            "id": "Case-Theme", "source_id": "case-theme", "overwrite": True,
            "meta": {"id": "Case-Theme", "name": "Case-Theme"},
        })

        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        theme_names = os.listdir(root)
        self.assertIn("Case-Theme", theme_names)
        self.assertNotIn("case-theme", theme_names)
        metadata = json.loads((root / "Case-Theme" / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["id"], "Case-Theme")

    def test_06b_theme_background_paths_cannot_escape_theme_root(self):
        from gui.pages.theme_page import materialize_theme_background  # pylint: disable=import-outside-toplevel

        asset_root = self.data_dir / "theme" / "__appearance_assets__" / "img"
        asset_root.mkdir(parents=True)
        valid_root = self.data_dir / "theme" / "valid-theme"
        sentinel = self.data_dir / "outside.png"
        self.addCleanup(shutil.rmtree, asset_root.parent, True)
        self.addCleanup(shutil.rmtree, valid_root, True)
        self.addCleanup(lambda: sentinel.unlink(missing_ok=True))
        tiny_png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000b49444154789c636000020000050001a5f645400000000049454e44ae426082"
        )
        (asset_root / "bg.png").write_bytes(tiny_png)
        sentinel.write_bytes(b"unchanged")

        malicious = {"id": "blocked-theme", "appearance": {"config": {
            "style_stage_background_image": "../outside.png",
            "style_stage_background_image_theme": "__appearance_assets__",
        }}}
        with self.assertRaises(OSError):
            materialize_theme_background(malicious)
        self.assertEqual(sentinel.read_bytes(), b"unchanged")
        malicious["appearance"]["config"]["style_stage_background_image"] = "img/bg.png"
        malicious["appearance"]["config"]["style_stage_background_image_theme"] = ".."
        with self.assertRaises(OSError):
            materialize_theme_background(malicious)

        valid = {"id": "valid-theme", "appearance": {"config": {
            "style_stage_background_image": "img/bg.png",
            "style_stage_background_image_theme": "__appearance_assets__",
        }}}
        materialize_theme_background(valid)
        self.assertEqual((self.data_dir / "theme" / "valid-theme" / "img" / "bg.png").read_bytes(), tiny_png)

    def test_06d_theme_copy_rejects_directory_symlinks(self):
        from app.theme_names import safe_theme_asset_path, theme_tree_is_link_free  # pylint: disable=import-outside-toplevel

        root = self.data_dir / "theme"
        source = root / "linked-theme"
        outside = self.data_dir / "outside-theme-data"
        source.mkdir(parents=True)
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside, True)

        def cleanup_source_theme():
            link = source / "linked-assets"
            if os.path.islink(link) or getattr(os.path, "isjunction", lambda _path: False)(link):
                try:
                    os.unlink(link) if os.path.islink(link) else os.rmdir(link)
                except OSError:
                    return
            shutil.rmtree(source, ignore_errors=True)

        self.addCleanup(cleanup_source_theme)
        (source / "meta.json").write_text(json.dumps({"id": "linked-theme", "name": "linked-theme"}),
                                          encoding="utf-8")
        outside_sentinel = outside / "keep.txt"
        outside_sentinel.write_text("must remain", encoding="utf-8")
        junction_path = source / "linked-assets"
        simulated_junction = False
        try:
            os.symlink(outside, junction_path, target_is_directory=True)
        except (OSError, NotImplementedError):
            junction_path.mkdir()
            (junction_path / "keep.txt").write_text("local placeholder", encoding="utf-8")
            simulated_junction = True

        if simulated_junction:
            import stat
            from types import SimpleNamespace
            from unittest.mock import patch

            original_lstat = os.lstat
            path_key = os.path.normcase(str(junction_path))

            def lstat_with_junction(path, *args, **kwargs):
                if os.path.normcase(os.fspath(path)) == path_key:
                    return SimpleNamespace(st_file_attributes=0x400, st_mode=stat.S_IFDIR)
                return original_lstat(path, *args, **kwargs)

            with patch("app.theme_names.os.lstat", side_effect=lstat_with_junction), \
                    patch("app.theme_names.os.path.isjunction", return_value=False, create=True):
                self.assertFalse(theme_tree_is_link_free(source))
                self.assertIsNone(safe_theme_asset_path(source, "linked-assets/keep.txt", require_exists=True))
                response = self.client.post("/api/theme/save", json={
                    "id": "linked-copy", "source_id": "linked-theme", "overwrite": True,
                    "meta": {"id": "linked-copy", "name": "linked-copy"},
                })
        else:
            self.assertFalse(theme_tree_is_link_free(source))
            self.assertIsNone(safe_theme_asset_path(source, "linked-assets/keep.txt", require_exists=True))
            response = self.client.post("/api/theme/save", json={
                "id": "linked-copy", "source_id": "linked-theme", "overwrite": True,
                "meta": {"id": "linked-copy", "name": "linked-copy"},
            })
        self.assertGreaterEqual(response.status_code, 400)
        self.assertTrue(outside_sentinel.is_file())
        self.assertFalse((root / "linked-copy").exists())

    def test_06c_theme_css_title_is_kept_inside_a_css_string(self):
        from gui.pages.theme_page import build_theme_css  # pylint: disable=import-outside-toplevel

        title = "主标题'; background:url(https://invalid.example/x); /*\n下一行\\继续"
        css = build_theme_css({"board-title-text": title})
        title_rule = next(line for line in css.splitlines()
                          if ".stage-song-list-root-top-content::after" in line)
        self.assertIn("\\'", title_rule)
        self.assertIn("\\a ", title_rule)
        self.assertNotIn("content: '主标题'; background:", title_rule)

    def test_07_theme_preview_port_lifecycle(self):
        started = self.client.post("/api/theme/preview/start", json={})
        self.assertEqual(started.status_code, 200)
        data = started.get_json()
        session_id, port = data["session_id"], int(data["port"])
        self.assertGreater(port, 0)
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/stage?theme_preview=__selftest__", timeout=3
            ) as response:
                self.assertEqual(response.status, 200)
                self.assertGreater(len(response.read()), 100)
        finally:
            closed = self.client.post("/api/theme/preview/close", json={"session_id": session_id})
        self.assertEqual(closed.status_code, 200)
        self.assertTrue(closed.get_json()["closed"])
        with self.assertRaises((OSError, urllib.error.URLError, TimeoutError, ConnectionError)):
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                pass

    def test_08_legacy_config_records_are_not_imported_as_themes(self):
        # 旧配置存档仅保留在旧表中，绝不能在浏览主题时重新生成主题目录。
        conn = self.modules["db"].get_conn()
        conn.execute(
            "CREATE TABLE ConfigStores (Id INTEGER PRIMARY KEY, Name TEXT, Description TEXT, ConfigJson TEXT)"
        )
        conn.execute(
            "INSERT INTO ConfigStores(Id, Name, Description, ConfigJson) VALUES(1, '旧存档', '', '{}')"
        )
        conn.commit()
        response = self.client.get("/api/theme/list")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(str(item.get("id", "")).startswith("imported-stage-")
                             for item in response.get_json()))
        self.assertFalse((self.data_dir / "theme" / "imported-stage-1").exists())

    def test_09_theme_page_refresh_rebuilds_cards_once(self):
        # 并行拉取主题和配置时，卡片只能在两项数据齐备后重建一次。
        from PySide6.QtWidgets import QApplication  # pylint: disable=import-outside-toplevel
        from gui.pages.theme_page import ThemePage  # pylint: disable=import-outside-toplevel

        class FakeApi:
            port = 32768

            def __init__(self):
                self.calls = []

            def get(self, path, params=None, on_result=None, timeout=None):
                self.calls.append((path, on_result))

        class FakeWindow:
            def __init__(self):
                self.api = FakeApi()

            def toast(self, *_args, **_kwargs):
                return None

        app = QApplication.instance() or QApplication([])
        window = FakeWindow()
        page = ThemePage(window)
        renders = []
        page._render_cards = lambda: renders.append(True)
        page.refresh()
        callbacks = {path: callback for path, callback in window.api.calls}
        callbacks["/api/config"]({"config": {}}, None)
        self.assertEqual(renders, [])
        callbacks["/api/theme/list"]([], None)
        self.assertEqual(renders, [True])
        page.deleteLater()
        app.processEvents()

    def test_10_legacy_history_import_excludes_queue(self):
        # 旧数据导入只能追加历史记录，绝不能把旧队列带回当前队列。
        legacy_dir = self.data_dir / "legacy-source"
        legacy_dir.mkdir()
        legacy_db = legacy_dir / "SongChan.db"
        source = sqlite3.connect(legacy_db)
        try:
            source.executescript(self.modules["db"].SCHEMA)
            source.executemany(
                'INSERT INTO "SongQuests" ("CreateTime", "FinishTime", "CancelTime", '
                '"EventMsgId", "SongName", "Status", "IsMarkedFinished", "UserOpenId", "UserName") '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                [
                    ("2025-01-01T10:00:00", None, None, "legacy-queued", "旧队列歌曲", 0, 0, "1", "旧观众"),
                    ("2025-01-01T10:01:00", "2025-01-01T10:02:00", None, "legacy-finished", "旧完成歌曲", 1, 1, "2", "旧观众"),
                    ("2025-01-01T10:03:00", None, "2025-01-01T10:04:00", "legacy-cancelled", "旧取消歌曲", 2, 0, "3", "旧观众"),
                ],
            )
            source.commit()
        finally:
            source.close()
        os.environ["STAGE_LEGACY_DATA_DIR"] = str(legacy_dir)
        response = self.client.post("/api/history/import-legacy", json={})
        self.assertEqual(response.status_code, 200)
        imported = response.get_json()
        self.assertEqual(imported["imported"], 2)
        conn = self.modules["db"].get_history_conn()
        rows = conn.execute('SELECT "SongName", "Status" FROM "SongQuests" ORDER BY "SongName"').fetchall()
        self.assertEqual([(row["SongName"], row["Status"]) for row in rows],
                         [("旧取消歌曲", 2), ("旧完成歌曲", 1)])
        self.assertEqual(self.modules["db"].get_conn().execute(
            'SELECT COUNT(*) c FROM "SongQuests"'
        ).fetchone()["c"], 0)
        response = self.client.post("/api/history/import-legacy", json={})
        self.assertEqual(response.status_code, 200)
        second = response.get_json()
        self.assertEqual(second["imported"], 0)
        self.assertEqual(second["skipped"], 2)

    def test_11_queue_and_history_are_physically_separated(self):
        # 完成与取消会迁出活跃库，历史列表、撤销和删除仍可正常工作。
        add = self.client.post("/api/song/add", json={"song_name": "自测分库歌曲", "manual_top": False})
        self.assertEqual(add.status_code, 200)
        song_id = add.get_json()["db_id"]
        self.assertEqual(self.client.get("/api/song/finish", query_string={"id": song_id}).status_code, 200)
        queue = self.modules["db"].get_conn()
        history = self.modules["db"].get_history_conn()
        self.assertIsNone(queue.execute('SELECT 1 FROM "SongQuests" WHERE "DbId"=?', (song_id,)).fetchone())
        archived = history.execute('SELECT * FROM "SongQuests" WHERE "SongName"=?', ("自测分库歌曲",)).fetchone()
        self.assertIsNotNone(archived)
        self.assertEqual(archived["Status"], 1)

        records = self.client.post("/api/song", json={"valid_status": [1], "take": 20, "skip": 0})
        self.assertEqual(records.status_code, 200)
        item = next(song for song in records.get_json()["songs"] if song["song_name"] == "自测分库歌曲")
        self.assertEqual(item["record_scope"], "history")

        self.assertEqual(self.client.get("/api/song/activate", query_string={
            "id": archived["DbId"], "scope": "history"
        }).status_code, 200)
        self.assertIsNotNone(queue.execute('SELECT 1 FROM "SongQuests" WHERE "SongName"=?', ("自测分库歌曲",)).fetchone())
        self.assertEqual(self.client.get("/api/song/cancel", query_string={"id": song_id}).status_code, 200)
        self.assertEqual(self.client.post("/api/song/active/undo", json={"restore_latest": True}).status_code, 200)
        self.assertEqual(self.client.get("/api/song/cancel", query_string={"id": song_id}).status_code, 200)
        archived = history.execute('SELECT * FROM "SongQuests" WHERE "SongName"=?', ("自测分库歌曲",)).fetchone()
        deleted = self.client.delete("/api/song", query_string={"id": archived["DbId"], "scope": "history"})
        self.assertEqual(deleted.status_code, 200)
        self.assertIsNone(history.execute('SELECT 1 FROM "SongQuests" WHERE "DbId"=?', (archived["DbId"],)).fetchone())

    def test_12_merged_song_cancel_undo_stays_in_queue(self):
        # 同歌合并取消只替换点歌人，撤销时不能错误地要求历史记录。
        primary = {"uid": 910120, "uname": "自测首位", "msg_id": "merge-primary"}
        replacement = {"uid": 910121, "uname": "自测候补", "msg_id": "merge-replacement"}
        for identity in (primary, replacement):
            packet = self.modules["build_room_danmaku"](identity, "点歌 自测合并歌曲")
            self.assertEqual(self.client.post("/api/test/danmu", json=packet).status_code, 200)
        active = self._active_songs()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["user_name"], "自测首位")
        cancel = self.modules["build_room_danmaku"](primary, "取消点歌 #1")
        self.assertEqual(self.client.post("/api/test/danmu", json=cancel).status_code, 200)
        self.assertEqual(self._active_songs()[0]["user_name"], "自测候补")
        self.assertEqual(self.client.post("/api/song/active/undo", json={"restore_latest": True}).status_code, 200)
        self.assertEqual(self._active_songs()[0]["user_name"], "自测首位")

    def test_13_record_batch_delete_can_be_undone(self):
        # 数据页批量删除同时覆盖活动队列与历史库，撤销应回到各自原库。
        first = self.client.post("/api/song/add", json={"song_name": "自测批量活动", "manual_top": False})
        second = self.client.post("/api/song/add", json={"song_name": "自测批量历史", "manual_top": False})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        history_source_id = second.get_json()["db_id"]
        self.assertEqual(self.client.get("/api/song/finish", query_string={"id": history_source_id}).status_code, 200)
        history_row = self.modules["db"].get_history_conn().execute(
            'SELECT "DbId" FROM "SongQuests" WHERE "SongName"=?', ("自测批量历史",)
        ).fetchone()
        self.assertIsNotNone(history_row)
        response = self.client.post("/api/song/batch-delete", json={
            "mode": "selected",
            "records": [
                {"scope": "queue", "id": first.get_json()["db_id"]},
                {"scope": "history", "id": history_row["DbId"]},
            ],
        })
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["deleted"], 2)
        self.assertEqual(self.modules["db"].get_conn().execute(
            'SELECT COUNT(*) AS "Count" FROM "SongQuests"'
        ).fetchone()["Count"], 0)
        self.assertEqual(self.modules["db"].get_history_conn().execute(
            'SELECT COUNT(*) AS "Count" FROM "SongQuests"'
        ).fetchone()["Count"], 0)
        undo = self.client.post("/api/song/batch-delete/undo", json={"snapshots": payload["snapshots"]})
        self.assertEqual(undo.status_code, 200)
        self.assertEqual(self.modules["db"].get_conn().execute(
            'SELECT COUNT(*) AS "Count" FROM "SongQuests"'
        ).fetchone()["Count"], 1)
        self.assertEqual(self.modules["db"].get_history_conn().execute(
            'SELECT COUNT(*) AS "Count" FROM "SongQuests"'
        ).fetchone()["Count"], 1)

    def test_13b_locked_song_protects_lifecycle_but_keeps_ordering(self):
        # 锁定不可绕过地保护演唱/删除，仍允许同组排序和置顶置底。
        identity = {"uid": 910131, "uname": "自测锁定用户", "msg_id": "locked-request"}
        request_packet = self.modules["build_room_danmaku"](identity, "点歌 自测锁定歌曲")
        self.assertEqual(self.client.post("/api/test/danmu", json=request_packet).status_code, 200)
        song_id = self._active_songs()[0]["db_id"]
        self.assertEqual(self.client.get("/api/song/lock", query_string={"id": song_id}).status_code, 200)

        cancel_packet = self.modules["build_room_danmaku"](identity, "取消点歌 #1")
        self.assertEqual(self.client.post("/api/test/danmu", json=cancel_packet).status_code, 200)
        self.assertEqual(len(self._active_songs()), 1)
        self.assertEqual(self.client.get("/api/song/singing", query_string={"id": song_id}).status_code, 403)
        self.assertEqual(self.client.get("/api/song/finish", query_string={"id": song_id}).status_code, 403)
        locked_song = self._active_songs()[0]
        self.assertTrue(locked_song["is_locked"])
        self.assertFalse(locked_song["is_singing"])

        # 锁定条目仍可在本组内手排，并允许置顶、置底；取消置底后回到普通组，以便下面的“清空活动队列”确实验证 IsLocked 而非置底标记的保护作用。
        cfg = self.modules["default_config"]()
        cfg["custom_sorting"] = True
        self.modules["save_config"](cfg)
        other = self.client.post("/api/song/add", json={
            "song_name": "自测锁定排序对照", "manual_top": False,
        })
        self.assertEqual(other.status_code, 200)
        other_id = other.get_json()["db_id"]
        sort_response = self.client.post("/api/song/sorting", json={
            "song_id_list": [other_id, song_id], "dragged_id": song_id, "group": "queue",
        })
        self.assertEqual(sort_response.status_code, 200, sort_response.get_json())
        self.assertEqual(self.client.get("/api/song/top", query_string={"id": song_id}).status_code, 200)
        self.assertEqual(self.client.get("/api/song/bottom", query_string={"id": song_id}).status_code, 200)
        self.assertEqual(self.client.get("/api/song/bottom", query_string={"id": song_id}).status_code, 200)

        self.assertEqual(self.client.get("/api/song/cancel", query_string={"id": song_id}).status_code, 403)
        self.assertEqual(self.client.delete("/api/song", query_string={"id": song_id, "scope": "queue"}).status_code, 403)
        self.assertEqual(self.client.post("/api/song/batch-delete", json={
            "mode": "selected", "records": [{"scope": "queue", "id": song_id}],
        }).status_code, 403)
        self.assertEqual(self.client.delete("/api/song/active").status_code, 200)
        self.assertEqual(len(self._active_songs()), 1)

    def test_13c_finished_counter_reset_and_async_statistics(self):
        # 已唱计数可独立清零；全量统计同时覆盖队列与历史两个数据库。
        ids = []
        for name in ("统计自测-完成", "统计自测-取消", "统计自测-待唱"):
            added = self.client.post("/api/song/add", json={"song_name": name, "manual_top": False})
            self.assertEqual(added.status_code, 200)
            ids.append(added.get_json()["db_id"])
        self.assertEqual(self.client.get("/api/song/finish", query_string={"id": ids[0]}).status_code, 200)
        self.assertEqual(self.client.get("/api/song/cancel", query_string={"id": ids[1]}).status_code, 200)
        self.assertEqual(self.client.get("/api/song/active").get_json()["finished"], 1)

        reset = self.client.post("/api/song/finished-count/reset", json={})
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(self.client.get("/api/song/active").get_json()["finished"], 0)
        history = self.modules["db"].get_history_conn()
        self.assertEqual(history.execute("SELECT COUNT(*) c FROM SongQuests WHERE Status=1").fetchone()["c"], 1)

        started = self.client.post("/api/statistics/start", json={})
        self.assertEqual(started.status_code, 200)
        job_id = started.get_json()["job_id"]
        deadline = time.monotonic() + 5
        while True:
            status = self.client.get("/api/statistics/status", query_string={"job_id": job_id})
            self.assertEqual(status.status_code, 200)
            payload = status.get_json()
            if payload["state"] == "done":
                break
            self.assertEqual(payload["state"], "running")
            self.assertLess(time.monotonic(), deadline, "统计任务超时")
            time.sleep(0.02)
        result = payload["result"]
        self.assertEqual(result["total_requests"], 3)
        self.assertEqual(result["queued_count"], 1)
        self.assertEqual(result["finished_count"], 1)
        self.assertEqual(result["cancelled_count"], 1)
        self.assertEqual(result["superchat_count"], 0)
        self.assertEqual(result["top_user"]["request_count"], 3)
        self.assertEqual(self.client.post("/api/statistics/cancel", json={"job_id": job_id}).status_code, 200)

    def test_14_excel_export_keeps_long_values_readable(self):
        # Excel 单列到达格式上限后必须换行，不能把原始值压缩或丢弃。
        import io
        from openpyxl import load_workbook  # pylint: disable=import-outside-toplevel

        long_value = "超长中文歌曲字段" * 100
        data = self.modules["excel"].write_excel([{
            "song_name": long_value, "artist": "自测", "comment": long_value,
            "tags": [], "created_at": None, "quest_finish_count": 0, "last_finished_at": None,
        }])
        sheet = load_workbook(io.BytesIO(data)).active
        self.assertEqual(sheet["B2"].value, long_value)
        self.assertTrue(sheet["B2"].alignment.wrap_text)
        self.assertEqual(sheet.column_dimensions["B"].width, 255)
        self.assertGreater(sheet.row_dimensions[2].height or 0, 15)

    def test_14a_excel_exports_keep_formula_like_user_text_literal(self):
        import io
        import zipfile
        from xml.etree import ElementTree
        from openpyxl import load_workbook  # pylint: disable=import-outside-toplevel

        formula_text = '=HYPERLINK("https://invalid.example/","click")'
        identity = {"uid": 991701, "uname": formula_text, "guard_level": 0}
        packet = self.modules["build_room_danmaku"](identity, "点歌 " + formula_text, now=1_700_000_901)
        self.assertEqual(self.client.post("/api/test/danmu", json=packet).status_code, 200)
        song_response = self.client.post("/api/song/export", json={})
        self.assertEqual(song_response.status_code, 200)
        song_book_bytes = song_response.data
        song_sheet = load_workbook(io.BytesIO(song_book_bytes), data_only=False).active
        self.assertEqual(song_sheet["A2"].value, formula_text)
        self.assertEqual(song_sheet["H2"].value, formula_text)

        entry = self.client.post("/api/playlist/song", json={
            "song_name": formula_text, "artist": formula_text, "comment": formula_text,
            "tags": [{"type": 7, "value": formula_text}],
        })
        self.assertEqual(entry.status_code, 200, entry.get_data(as_text=True))
        playlist_response = self.client.get("/api/playlist/export")
        self.assertEqual(playlist_response.status_code, 200)
        playlist_book_bytes = playlist_response.data
        playlist_sheet = load_workbook(io.BytesIO(playlist_book_bytes), data_only=False).active
        self.assertEqual(playlist_sheet["B2"].value, formula_text)
        self.assertEqual(playlist_sheet["C2"].value, formula_text)
        self.assertEqual(playlist_sheet["D2"].value, formula_text)
        self.assertTrue(playlist_sheet["E2"].value.endswith(formula_text))
        self.assertEqual(playlist_sheet["E2"].data_type, "s")

        namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        for workbook_bytes in (song_book_bytes, playlist_book_bytes):
            with zipfile.ZipFile(io.BytesIO(workbook_bytes)) as archive:
                sheet_xml = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            self.assertEqual(sheet_xml.findall(".//x:f", namespace), [])

    def test_15_log_rotation_obeys_total_capacity(self):
        # 日志分卷后须立即回收旧归档，当前文件也计入总容量预算。
        log_dir = self.data_dir / "retention-test"
        handler = self.modules["RetentionFileHandler"](
            log_dir / "stage.log", encoding="utf-8", file_limit_bytes=40,
            total_limit_bytes=100, retention_days=180,
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger = logging.getLogger("stage-selftest-log-retention")
        logger.handlers[:] = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False
        try:
            for _ in range(8):
                logger.info("x" * 30)
        finally:
            handler.close()
            logger.handlers.clear()
        self.assertLessEqual(sum(path.stat().st_size for path in log_dir.glob("stage.log*")), 100)

    def test_16_saved_room_login_can_always_be_deleted(self):
        # 状态接口独立识别已保存凭据，未建立长连时也必须保留删除入口。
        self.modules["save_room_login_cookies"]({"SESSDATA": "selftest", "DedeUserID": "99"})
        status = self.client.get("/api/room-login/status")
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.get_json()["credentials_saved"])
        deleted = self.client.delete("/api/room-login")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(self.client.get("/api/room-login/status").get_json()["credentials_saved"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="点歌姬独立自测试套件")
    parser.add_argument(
        "--keep-data", action="store_true",
        help="测试结束后保留随机临时数据目录，便于排查失败；默认自动删除。",
    )
    args = parser.parse_args(argv)

    data_dir = _prepare_isolated_data_dir()
    StageSelfTest.data_dir = data_dir
    try:
        StageSelfTest.modules = _bootstrap_imports()
        result = unittest.TextTestRunner(verbosity=2).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(StageSelfTest)
        )
        return 0 if result.wasSuccessful() else 1
    finally:
        modules = StageSelfTest.modules
        if modules.get("db"):
            modules["db"].close_conn()
        if args.keep_data:
            print(f"\n已保留隔离测试数据：{data_dir}")
        else:
            shutil.rmtree(data_dir, ignore_errors=True)
            print("\n隔离测试数据已清理。")


if __name__ == "__main__":
    raise SystemExit(main())
