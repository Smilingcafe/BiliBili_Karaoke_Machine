import json
import copy
import os
import threading
import time
from . import db
from .theme_names import normalize_theme_name, synchronize_theme_metadata

APP_VERSION = "26/11/01"

# 房间号模式的 B 站登录会话独立存放，不混入 StageConfig：
# 舞台主题不会携带账号 Cookie，切换主题也不会覆盖登录状态。
_ROOM_LOGIN_STORE_NAME = "RoomLoginCookies"
_ROOM_LOGIN_COOKIE_KEYS = {
    "SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5",
    "buvid3", "buvid4", "sid",
}
_CONFIG_CACHE_LOCK = threading.RLock()
_CONFIG_CACHE_RAW = object()
_CONFIG_CACHE_VALUE = None
_CONFIG_CACHE_THEME_SIGNATURE = None
_CONFIG_CACHE_THEME_CHECKED_AT = 0.0
_THEME_CHANGE_CHECK_INTERVAL = 1.0

class TextStyle:
    def __init__(self, color="6366F1", font_size=18, custom_font_size=False, shadow=False,
                 shadow_size=5, shadow_color="FFFFFF", outline=False, outline_size=2, outline_color="FFFFFF"):
        self.color = color
        self.font_size = font_size
        self.custom_font_size = custom_font_size
        self.shadow = shadow
        self.shadow_size = shadow_size
        self.shadow_color = shadow_color
        self.outline = outline
        self.outline_size = outline_size
        self.outline_color = outline_color

    def to_dict(self):
        return {
            "color": self.color, "font_size": self.font_size, "custom_font_size": self.custom_font_size,
            "shadow": self.shadow, "shadow_size": self.shadow_size, "shadow_color": self.shadow_color,
            "outline": self.outline, "outline_size": self.outline_size, "outline_color": self.outline_color,
        }

    @staticmethod
    def from_dict(d, default_color="6366F1", default_font_size=18):
        d = d or {}
        return TextStyle(
            color=d.get("color", default_color),
            font_size=d.get("font_size", default_font_size),
            custom_font_size=bool(d.get("custom_font_size", False)),
            shadow=bool(d.get("shadow", False)),
            shadow_size=d.get("shadow_size", 5),
            shadow_color=d.get("shadow_color", "FFFFFF"),
            outline=bool(d.get("outline", False)),
            outline_size=d.get("outline_size", 2),
            outline_color=d.get("outline_color", "FFFFFF"),
        )


def default_config() -> dict:
    return {
        "app_version": None,
        # OBS 舞台端口。管理 GUI 使用每次启动自动分配的本机端口，绝不与舞台混用。
        "stage_port": 32768,
        "blive_source": "openlive",
        "room_code": None,
        "openlive_app_id": "",
        "openlive_access_key_id": "",
        "openlive_access_key_secret": "",
        "board_title": "点歌姬.py-1.0",  # 点歌板标题（舞台顶栏显示；空串=完全不显示）
        # 冷却统一以秒存储，GUI 按「天/时/分/秒」拆分显示。
        # 将以分钟保存的冷却值换算为秒，保持原有冷却时长不变。
        "cooldown_unit": "seconds",
        "cooldown_user": 30 * 60,
        "cooldown_song": 24 * 60 * 60,
        "cooldown_jz": 25 * 60,
        "cooldown_td": 15 * 60,
        "cooldown_zd": 10 * 60,
        "cooldown_jz_enable": False,
        "cooldown_td_enable": False,
        "cooldown_zd_enable": False,
        "pred_master": True,
        "pred_superchat": True,
        # 点歌总开关关闭时，允许符合 SC 规则的醒目留言继续进入点歌流程。
        "pred_superchat_ignore_master": False,
        "pred_normal": False,
        "pred_medal": True,
        # 粉丝牌资格默认要求点亮；关闭后允许当前房间的未点亮粉丝牌参与等级判定。
        "pred_medal_require_lit": True,
        "pred_guard_jz": True,
        "pred_guard_td": True,
        "pred_guard_zd": True,
        "pred_guard_skip_medal": True,
        "pred_prefix": "点歌",
        "pred_prefix_need_space": False,
        # 为空时回退“取消点歌”；同一指令覆盖普通、按歌名和按序号三种取消方式。
        "pred_cancel_command": "取消点歌",
        "pred_medal_level_min": 1,
        "pred_superchat_price_min": 30,
        "pred_queue_max": 30,
        # 置顶/置底歌曲是否占用队列上限由对应状态条开关控制。
        "pred_queue_max_include_manual_top": False,
        "pred_queue_max_include_manual_bottom": False,
        # 各身份的个人点歌板（活动队列）上限；0=不限。
        # 大航海按总督/提督/舰长区分，粉丝牌仅在非大航海用户时生效。
        "pred_user_queue_max_normal": 0,
        "pred_user_queue_max_medal": 0,
        "pred_user_queue_max_jz": 0,
        "pred_user_queue_max_td": 0,
        "pred_user_queue_max_zd": 0,
        "pred_superchat_prefix": False,
        # SC 无视上限同时覆盖总队列与按身份的个人点歌板上限；黑名单、金额、SC 开关、前缀和重复歌曲保护仍然照常执行。
        "pred_superchat_skip_queue_max": True,
        "pred_use_related_song": False,
        "pred_enable_replace": True,
        "pred_enable_replace_superchat": True,
        "sort_top_guard_zd": False,
        "sort_top_guard_td": False,
        "sort_top_guard_jz": False,
        "sort_medal_level": False,
        "sort_top_superchat": True,
        "sort_superchat_price": False,
        "style_font_size": 18,
        "style_quest_spacing": 9,   # 点歌间距（行间距；值越大越宽：间距 ≈ (值-4)px）
        # 舞台四周保留的安全边距，按浏览器源实际宽高分别计算，避免固定 px 在不同分辨率下失真。
        "style_stage_safe_margin_percent": 2,
        # 舞台的统一逻辑画布。浏览器源无论大于或小于此尺寸，都会按同一逻辑比例缩放。
        "style_stage_logical_width": 600,
        "style_stage_logical_height": 800,
        # ---- 舞台背景与文字特效（点歌板外观 / 主题快照共用） ----
        "style_stage_background_type": "transparent",  # transparent | color | image
        "style_stage_background_color": "1E293B",
        "style_stage_background_opacity": 92,
        "style_stage_background_image": "",            # 主题目录内相对路径
        # 空值表示使用全局外观资源；保存为主题时会写成对应主题 ID，使图片随主题迁移。
        "style_stage_background_image_theme": "",
        "style_stage_background_image_revision": 0,
        "style_stage_background_image_mode": "cover",  # cover | repeat | contain
        "style_stage_glass_enable": False,
        "style_stage_glass_strength": 8,
        "style_stage_glass_type": "fast",              # fast | gauss
        "style_stage_song_outline_enable": False,
        "style_stage_song_outline_color": "000000",
        "style_stage_song_outline_width": 1,
        # 外描边使用同文字的底层副本，原字形不会被 -webkit-text-stroke 向内覆盖。
        "style_stage_song_outer_outline_enable": False,
        "style_stage_song_outer_outline_color": "000000",
        "style_stage_song_outer_outline_width": 1,
        "style_stage_song_shadow_enable": False,
        "style_stage_song_shadow_color": "000000",
        "style_stage_song_shadow_blur": 5,
        # ---- 舞台列表条目外观与密度 ----
        "style_stage_item_box": True,              # 是否显示每首歌的背景框/边框
        "style_stage_item_rounded": True,          # 背景框是否圆角
        "style_stage_item_radius": 10,             # 圆角半径（px）
        "style_stage_item_width": 100,             # 条目宽度（舞台可用宽度的百分比）
        "style_stage_item_align": "center",        # left | center | right（窄条目对齐）
        "style_stage_item_min_height": 48,         # 条目最小高度（px，0=由内容决定）
        "style_stage_item_padding_x": 14,          # 框内左右留白（px）
        "style_stage_item_padding_y": 9,           # 框内上下留白（px）
        "style_stage_item_gap": 5.0,               # 条目之间的外部间距（px，独立于框内留白）
        # 各舞台模块的背景框独立开关；歌曲列表沿用 style_stage_item_box。
        "style_stage_title_box": True,
        "style_stage_rules_box": True,
        # 点歌要求栏背景框：默认值沿用此前写死在 obs.css 中的视觉效果。
        "style_stage_rules_background_color": "111827",
        "style_stage_rules_background_opacity": 95,
        "style_stage_rules_border_color": "FFFFFF",
        "style_stage_rules_border_opacity": 8,
        "style_stage_rules_border_width": 1,
        "style_stage_rules_radius": 10,
        "style_stage_rules_glass_enable": True,
        "style_stage_rules_glass_blur": 8,
        # 要求栏使用统一基准字号，子项按固定比例继承以保持布局稳定。
        "style_stage_rules_font_size": 14.5,
        "style_stage_pin_top_box": True,
        "style_stage_pin_bottom_box": True,
        "style_show_quest_result": True,
        "style_show_medal": True,
        "style_show_medal_name": False,
        "style_show_guard": True,
        # 大航海按 B 站身份色显示：舰长蓝、提督紫、总督金；关闭后回退到下方统一徽章颜色。
        "style_stage_guard_role_colors": True,
        "style_show_superchat_first": True,
        "style_loop_list": True,
        # loop=单向无缝循环 | pingpong=在列表首尾间匀速往复（不复制内容、不跳回起点）
        "style_loop_list_mode": "loop",
        # 滚动设置（三键）：下一首间隔（0=完全连续） / 单行滚动时长（>0） / 每圈完成延迟（0=无）
        "style_loop_list_step_wait": 0.0,
        "style_loop_list_row_duration": 1.5,
        "style_loop_list_circle_pause": 0.0,
        "style_loop_list_elastic": False,
        "style_loop_list_ramp": 0.3,
        "style_show_finished_song_count": True,
        "style_show_rules_hint_text": False,
        "style_show_current_time": False,
        "style_custom_font": None,
        "style_stage_song_name": TextStyle(color="a5b4fc", font_size=18).to_dict(),
        "style_stage_index": TextStyle(color="e5e7eb", font_size=16).to_dict(),
        "style_stage_user_name": TextStyle(color="cbd5e1", font_size=16).to_dict(),
        "style_stage_replaced_user_name": TextStyle(color="6ee7b7", font_size=14).to_dict(),
        # 序号底框默认沿用主题素材；开启自定义后以颜色/透明度替代主题图片。
        "style_stage_index_background_enable": False,
        "style_stage_index_background_color": "FFFFFF",
        "style_stage_index_background_opacity": 12,
        # 队列辅助文字与徽章颜色。均由舞台内联样式优先于主题 CSS 渲染。
        "style_stage_related_name_color": "bfdbfe",
        "style_stage_sc_tag_color": "f0abfc",
        "style_stage_sc_tag_background_color": "f0abfc",
        "style_stage_sc_tag_background_opacity": 14,
        # SC 默认按 B 站价格档位配色；关闭后使用上方自定义文字/底色。
        "style_stage_sc_tag_price_colors": True,
        "style_stage_guard_badge_color": "3730a3",
        # 字号为 0 时保留主题样式，避免新增设置改变现有徽章外观。
        "style_stage_identity_badge_font_size": 0,
        "style_stage_pin_tag_font_size": 0,
        "style_stage_guard_badge_background_color": "e0e7ff",
        "style_stage_medal_badge_color": "92400e",
        "style_stage_medal_badge_background_color": "fef3c7",
        "style_stage_status_tag_color": "FFFFFF",
        "style_stage_live_tag_background_color": "dc2626",
        "style_stage_top_tag_background_color": "be123c",
        "style_stage_bottom_tag_background_color": "0369a1",
        "style_stage_halted_tag_background_color": "b45309",
        "style_stage_reverse": False,
        "style_stage_content_reverse": False,
        "style_stage_show_related_name": False,
        "style_stage_keep_username_show": False,
        "style_stage_show_replaced": True,
        "style_show_empty_tip": True,          # 空队列时是否显示「暂无歌曲」占位
        "style_show_sc_tag": True,             # 队列项 SC ￥价格标签
        # item-right=整条右侧；song-left=序号后、歌名前；song-right=歌名后。
        "style_stage_sc_tag_position": "item-right",
        "style_show_index": True,              # 队列项序号
        "style_stage_index_mode": "badge",    # badge | plain | circled | list
        "style_show_status_tags": True,        # LIVE/置顶/暂离 徽章
        "style_stage_user_name_position": "right",  # 用户名位置 right=歌名右侧 | bottom=歌名下方（旧两行）
        "style_stage_song_name_scroll": True,  # 歌名超宽时横向往返滚动（防溢出）
        # 默认把点歌人、被替换名单及粉丝牌/大航海徽章一并纳入歌名滚动宽度。
        "style_stage_song_scroll_with_meta": True,
        # 仅点歌人超出约 6 个汉字宽度时横向往返滚动；整条信息滚动开启时由后者统一处理。
        "style_stage_user_name_scroll": False,
        "style_stage_user_name_scroll_width": 8,  # 按实际空间分配点歌人宽度，此值规定最小汉字宽度。
        "style_stage_song_name_scroll_speed": 6.0,  # 歌名单程滚动时长（秒，仅超宽时生效）
        "style_stage_song_name_scroll_pause": 1.0,  # 歌名每次单程完成后的延迟
        "style_stage_pin_scroll_duration": 10.0,   # 单行置顶/置低区单程滚动时长
        "style_stage_pin_scroll_pause": 1.0,        # 单行置顶/置低区每轮完成后的延迟
        "style_loop_list_gap": 1.0,            # 循环边界空行高度（em，最后一行滚出后回第一条前的空行）
        "style_stage_pin_top_mode": "multi",   # 置顶区展示 multi=多行竖排 | single=单行横向（超宽横滚）
        "style_stage_pin_bottom_mode": "multi",# 置低区展示 multi=多行竖排 | single=单行横向（超宽横滚）
        "halt_enable": True,
        "halt_on_command": "先别唱",
        "halt_off_command": "回来了",
        # 用户已暂离时，新点歌曲是否自动进入暂离区；由队列工具栏开关控制。
        "halt_sync_new_songs": False,
        "style_use_theme": False,
        "style_theme_id": None,
        # 主题样式文件变动时递增，用于通知常驻浏览器源重新加载 CSS。
        "style_theme_revision": 0,
        "preserve_order_after_cancelled": False,
        # ---- 要求栏布局（条目调序/对齐；一级位置由区块顺序控制） ----
        "style_stage_status_align": "center",        # left | center | right
        # 要求栏占舞台可用宽度的比例；规则条内容过多时可以拉宽，避免高分辨率舞台仍保持窄条。
        "style_stage_rules_width": 100,               # 10 - 100 (%)
        "style_rule_order": ["count", "title", "sc", "prefix", "normal", "medal", "guard", "time"],
        # 一级舞台模块的显示状态。排序始终保存所有模块；隐藏只影响舞台输出。
        "style_stage_section_visible": {"title": True, "rules": True, "queue": True},
        # 舞台一级区块顺序。公告以 notice:<id> 标识；队列区包含置顶、滚动队列和置底。
        "style_stage_section_order": ["title", "rules", "notice:notice-1", "queue"],
        # ---- 置顶/置低独立区（功能5：固定区不参与滚动） ----
        "style_stage_pin_top": True,                 # 置顶歌曲固定在队列上方
        "style_stage_pin_bottom": True,              # 置低歌曲固定在队列下方
        # 保留该配置键以读取已有设置；固定区展示与队列占用由置顶/置底状态条开关决定。
        "style_stage_pin_bottom_follow_queue": True,
        # ---- 独立公告栏（功能6） ----
        "board_notice_enable": False,
        "board_notice_text": "",
        # top | between_title_rule | between_rule_queue | bottom
        "board_notice_position": "between_rule_queue",
        # 公告固定在规则条之后、置顶区/队列之前。默认可多行；单行超宽时自动滚动。
        "board_notice_single_line": False,
        "board_notice_scroll_mode": "loop",         # loop=左右无缝循环 | reel=卷轴式单份滚动
        "board_notice_speed": 20.0,                  # 单程时长（秒）
        "board_notice_marquee_pause": 1.0,           # 每轮完成后的延迟
        "board_notice_direction": "left",            # left | right
        # 每条公告都是独立舞台区块，单/多行、滚动和样式均独立控制；name 仅在设置页显示。
        "board_notice_lanes": [{
            "id": "notice-1", "name": "公告 1", "enabled": False, "box": True, "text": "",
            # 与 CSS 默认 rgba(..., .62) 保持一致；每条公告可独立覆盖。
            "background_opacity": 62,
            "single_line": False, "scroll_mode": "loop", "direction": "left", "align": "left",
            "speed": 20.0, "pause": 1.0, "font_size": 13.5, "color": "f8fafc",
            "outline_enable": False, "outline_color": "000000", "outline_width": 1,
            "shadow_enable": False, "shadow_color": "000000", "shadow_blur": 3,
        }],
        "stop_quest_by_paid_grade": {
            "enable_disable_normal_time": False,
            "enable_disable_guard_jz_time": False,
            "enable_disable_guard_td_time": False,
            "enable_disable_guard_zd_time": False,
            "disable_normal_time": "2024-01-01T00:00:00",
            "disable_guard_jz_time": "2024-01-01T00:00:00",
            "disable_guard_td_time": "2024-01-01T00:00:00",
            "disable_guard_zd_time": "2024-01-01T00:00:00",
            "day_start_time": "2024-01-01T00:00:00",
            "switch_mode": False,
            "disable_normal_switch": False,
            "disable_guard_jz_switch": False,
            "disable_guard_td_switch": False,
            "disable_guard_zd_switch": False,
        },
        "custom_sorting": True,
    }


def _reconcile_renamed_user_theme(theme_id):
    # 用户手动重命名 ``config/theme/<目录>`` 后，以目录名同步主题元数据。
    if not isinstance(theme_id, str) or not theme_id:
        return None
    theme_root = os.path.join(db.DATA_DIR, "theme")
    if not os.path.isdir(theme_root):
        return None
    for folder_name in os.listdir(theme_root):
        folder = os.path.join(theme_root, folder_name)
        meta_path = os.path.join(folder, "meta.json")
        if not os.path.isfile(meta_path):
            continue
        normalized, error = normalize_theme_name(folder_name)
        if error or normalized != folder_name:
            continue
        try:
            with open(meta_path, encoding="utf-8") as handle:
                meta = json.load(handle)
            old_id = str(meta.get("id") or folder_name)
            if old_id != theme_id:
                continue
            updated, _, changed = synchronize_theme_metadata(meta, folder_name)
            if changed:
                with open(meta_path, "w", encoding="utf-8") as handle:
                    json.dump(updated, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
            return folder_name
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            continue
    return None


def _read_config_raw():
    row = db.get_conn().execute(
        "SELECT Value FROM JsonSingletons WHERE Name='StageConfig'"
    ).fetchone()
    return row["Value"] if row and row["Value"] else None


def _theme_root_signature():
    # 低频检测用户手工重命名或替换主题目录，不读取文件正文。
    root = os.path.join(db.DATA_DIR, "theme")
    if not os.path.isdir(root):
        return None
    signature = []
    try:
        for name in sorted(os.listdir(root)):
            folder = os.path.join(root, name)
            if not os.path.isdir(folder):
                continue
            files = []
            for filename in ("meta.json", "style.css"):
                path = os.path.join(folder, filename)
                try:
                    stat = os.stat(path)
                    files.append((filename, stat.st_mtime_ns, stat.st_size))
                except OSError:
                    files.append((filename, None, None))
            signature.append((name, tuple(files)))
    except OSError:
        return None
    return tuple(signature)


def _load_config_uncached(saved_raw=None) -> dict:
    cfg = default_config()
    persist_port_migration = False
    if saved_raw is None:
        saved_raw = _read_config_raw()
    if saved_raw:
        try:
            saved = json.loads(saved_raw)
            # 将以分钟保存的 cooldown_* 转为秒，避免读取配置后改变冷却时长。
            if saved.get("cooldown_unit") != "seconds":
                for key in ("cooldown_user", "cooldown_song", "cooldown_jz",
                            "cooldown_td", "cooldown_zd"):
                    value = saved.get(key)
                    if isinstance(value, (int, float)):
                        saved[key] = max(0, int(value)) * 60
                saved["cooldown_unit"] = "seconds"
            # 将统一个人队列上限复制到各身份上限，已单独设置的值优先保留。
            old_user_queue_limit = saved.get("pred_user_queue_max")
            if old_user_queue_limit is not None:
                for key in (
                    "pred_user_queue_max_normal", "pred_user_queue_max_medal",
                    "pred_user_queue_max_jz", "pred_user_queue_max_td",
                    "pred_user_queue_max_zd",
                ):
                    saved.setdefault(key, old_user_queue_limit)
            saved.pop("pred_user_queue_max", None)
            # 将 ``web_port`` 的舞台端口转入 ``stage_port``；管理端口由每个实例自动分配，避免并行启动时连接到其他实例。
            if "stage_port" not in saved:
                saved["stage_port"] = saved.get("web_port", 32768)
                persist_port_migration = True
            if "web_port" in saved:
                saved.pop("web_port", None)
                persist_port_migration = True
            # 移除已不使用的最近完成歌曲设置，避免保存配置时写回无效界面选项。
            for obsolete_key in (
                "style_show_rules_in_recent", "style_recent_is_canvas_top",
                "style_recent_max_count", "style_recent_show_current_time",
                "style_recent_show_relative_finish_time", "style_recent_show_absolute_finish_time",
                "style_recent_move_speed", "style_recent_move_interval",
                "style_recent_display_mode", "style_recent_loop_interval",
                "style_recent_loop_pause", "style_recent_vertical_loop_interval",
                "style_recent_vertical_rtl", "style_recent_vertical_reverse",
                "style_recent_time_background_color", "style_recent_show_user_name",
            ):
                saved.pop(obsolete_key, None)
            _deep_merge(cfg, saved)
            # 将已弃用的滚动键映射到当前键名，后续保存仅写入当前键名。
            _LEGACY_SCROLL = [
                ("style_loop_list_duration", "style_loop_list_row_duration"),
                ("style_loop_list_pause", "style_loop_list_circle_pause"),
            ]
            for old, new in _LEGACY_SCROLL:
                if new not in saved and old in saved and saved[old] is not None:
                    cfg[new] = saved[old]
                cfg.pop(old, None)
            cfg.pop("style_loop_list_interval", None)
            # 未识别的循环模式回退为单向循环，避免手工编辑配置后舞台停止滚动。
            if cfg.get("style_loop_list_mode") not in ("loop", "pingpong"):
                cfg["style_loop_list_mode"] = "loop"
            # 将 marquee 映射为单行无缝循环，其他模式使用多行公告以保留公告文字和可选状态。
            if "board_notice_single_line" not in saved:
                cfg["board_notice_single_line"] = saved.get("board_notice_mode") == "marquee"
                if saved.get("board_notice_mode") == "marquee":
                    cfg["board_notice_scroll_mode"] = "loop"
            # 保留有效的 top/bottom 位置；其他值默认放在规则条下方。
            if saved.get("board_notice_position") not in (
                    "top", "between_title_rule", "between_rule_queue", "bottom"):
                cfg["board_notice_position"] = "between_rule_queue"
            cfg.pop("board_notice_mode", None)
            cfg.pop("board_notice_interval", None)
            # 将每条公告标准化为可独立命名、启用和排序的轨道，保留文字、方向和样式。
            raw_lanes = saved.get("board_notice_lanes")
            if not isinstance(raw_lanes, list) or not raw_lanes:
                raw_lanes = [{
                    "text": cfg.get("board_notice_text", ""),
                    "enabled": bool(cfg.get("board_notice_enable")),
                    "single_line": bool(cfg.get("board_notice_single_line")),
                    "scroll_mode": cfg.get("board_notice_scroll_mode", "loop"),
                    "direction": cfg.get("board_notice_direction", "left"),
                    "speed": cfg.get("board_notice_speed", 20.0),
                    "pause": cfg.get("board_notice_marquee_pause", 1.0),
                }]
            normalized_lanes = []
            used_lane_ids = set()
            for index, item in enumerate(raw_lanes):
                if not isinstance(item, dict):
                    continue
                lane = {
                    "id": str(item.get("id") or "").strip(),
                    "name": str(item.get("name") or "").strip(),
                    "enabled": bool(item.get("enabled", cfg.get("board_notice_enable", False))),
                    "box": bool(item.get("box", True)),
                    "background_opacity": item.get("background_opacity", 62),
                    "text": str(item.get("text") or ""),
                    "single_line": bool(item.get("single_line", cfg.get("board_notice_single_line", False))),
                    "scroll_mode": item.get("scroll_mode") if item.get("scroll_mode") in ("loop", "reel") else "loop",
                    "direction": item.get("direction") if item.get("direction") in ("left", "right") else "left",
                    "align": item.get("align") if item.get("align") in ("left", "center", "right") else "left",
                    "speed": item.get("speed", 20.0), "pause": item.get("pause", 1.0),
                    "font_size": item.get("font_size", 13.5), "color": str(item.get("color") or "f8fafc").lstrip("#"),
                    "outline_enable": bool(item.get("outline_enable")),
                    "outline_color": str(item.get("outline_color") or "000000").lstrip("#"),
                    "outline_width": item.get("outline_width", 1),
                    "shadow_enable": bool(item.get("shadow_enable")),
                    "shadow_color": str(item.get("shadow_color") or "000000").lstrip("#"),
                    "shadow_blur": item.get("shadow_blur", 3),
                }
                base_id = "".join(ch for ch in lane["id"] if ch.isalnum() or ch in "_-") or f"notice-{index + 1}"
                lane_id = base_id
                serial = 2
                while lane_id in used_lane_ids:
                    lane_id = f"{base_id}-{serial}"
                    serial += 1
                lane["id"] = lane_id
                used_lane_ids.add(lane_id)
                lane["name"] = lane["name"] or f"公告 {index + 1}"
                for number_key, lower, upper, fallback in (
                    ("speed", 0.1, 600.0, 20.0), ("pause", 0.0, 600.0, 1.0),
                    ("font_size", 1.0, 999.0, 13.5), ("background_opacity", 0, 100, 62),
                    ("outline_width", 0, 999, 1),
                    ("shadow_blur", 0, 999, 3),
                ):
                    try:
                        lane[number_key] = max(lower, min(upper, float(lane[number_key])))
                    except (TypeError, ValueError):
                        lane[number_key] = fallback
                lane["outline_width"] = int(lane["outline_width"])
                lane["shadow_blur"] = int(lane["shadow_blur"])
                normalized_lanes.append(lane)
            if not normalized_lanes:
                normalized_lanes = copy.deepcopy(default_config()["board_notice_lanes"])
            cfg["board_notice_lanes"] = normalized_lanes

            # 将区块显示与顺序分离；隐藏区块时仍保留排序位置，并从 style_show_rules 初始化要求栏状态。
            raw_visible = saved.get("style_stage_section_visible")
            if not isinstance(raw_visible, dict):
                raw_visible = {
                    "title": True,
                    "rules": bool(saved.get("style_show_rules", True)),
                    "queue": True,
                }
            cfg["style_stage_section_visible"] = {
                "title": bool(raw_visible.get("title", True)),
                "rules": bool(raw_visible.get("rules", True)),
                "queue": bool(raw_visible.get("queue", True)),
            }
            # 只保留 style_stage_section_visible.rules，避免两个要求栏开关互相覆盖。
            cfg.pop("style_show_rules", None)
            # 状态条位置由一级区块顺序控制，移除无效键以避免保存后无显示变化。
            cfg.pop("style_stage_status_position", None)

            valid_sections = {"title", "rules", "queue"}
            valid_sections.update(f"notice:{lane['id']}" for lane in normalized_lanes)
            raw_order = saved.get("style_stage_section_order")
            if isinstance(raw_order, list):
                section_order = [str(section) for section in raw_order if str(section) in valid_sections]
            else:
                notice_sections = [f"notice:{lane['id']}" for lane in normalized_lanes]
                legacy_position = cfg.get("board_notice_position", "between_rule_queue")
                if legacy_position == "top":
                    section_order = notice_sections + ["title", "rules", "queue"]
                elif legacy_position == "between_title_rule":
                    section_order = ["title"] + notice_sections + ["rules", "queue"]
                elif legacy_position == "bottom":
                    section_order = ["title", "rules", "queue"] + notice_sections
                else:
                    section_order = ["title", "rules"] + notice_sections + ["queue"]
            section_order += [section for section in ("title", "rules", "queue") if section not in section_order]
            section_order += [f"notice:{lane['id']}" for lane in normalized_lanes
                              if f"notice:{lane['id']}" not in section_order]
            cfg["style_stage_section_order"] = section_order
            try:
                cfg["style_stage_rules_width"] = max(10, min(100, int(cfg.get("style_stage_rules_width", 100))))
            except (TypeError, ValueError):
                cfg["style_stage_rules_width"] = 100
            try:
                cfg["style_stage_safe_margin_percent"] = max(
                    0, min(20, int(cfg.get("style_stage_safe_margin_percent", 2))))
            except (TypeError, ValueError):
                cfg["style_stage_safe_margin_percent"] = 2
            try:
                cfg["style_stage_logical_width"] = max(
                    320, min(3840, int(cfg.get("style_stage_logical_width", 600))))
            except (TypeError, ValueError):
                cfg["style_stage_logical_width"] = 600
            try:
                cfg["style_stage_logical_height"] = max(
                    320, min(4320, int(cfg.get("style_stage_logical_height", 800))))
            except (TypeError, ValueError):
                cfg["style_stage_logical_height"] = 800
            try:
                cfg["style_stage_rules_font_size"] = max(
                    1.0, min(999.0, float(cfg.get("style_stage_rules_font_size", 14.5))))
            except (TypeError, ValueError):
                cfg["style_stage_rules_font_size"] = 14.5
            for key in ("style_stage_identity_badge_font_size", "style_stage_pin_tag_font_size"):
                try:
                    cfg[key] = max(0, min(999, int(cfg.get(key, 0))))
                except (TypeError, ValueError, OverflowError):
                    cfg[key] = 0
            # 点歌间距默认值 9（约 5px）。
            if saved.get("style_quest_spacing") == 4:
                cfg["style_quest_spacing"] = 9
        except Exception:
            pass
    # 文件夹名是用户主题的唯一名称。直接重命名后同步 meta 与当前主题配置，使下一次启动、主题列表和舞台资源查找都使用同一个名称。
    if cfg.get("style_use_theme"):
        old_theme_id = cfg.get("style_theme_id")
        new_theme_id = _reconcile_renamed_user_theme(old_theme_id)
        if new_theme_id and new_theme_id != old_theme_id:
            cfg["style_theme_id"] = new_theme_id
            if cfg.get("style_stage_background_image_theme") == old_theme_id:
                cfg["style_stage_background_image_theme"] = new_theme_id
            try:
                save_config(cfg)
            except Exception:
                pass
    if persist_port_migration:
        try:
            save_config(cfg)
        except Exception:
            pass
    return cfg


def load_config() -> dict:
    # 高频调用只读取一次小型配置单例；原始 JSON 或主题目录变化时才重新规范化。
    global _CONFIG_CACHE_RAW, _CONFIG_CACHE_VALUE
    global _CONFIG_CACHE_THEME_SIGNATURE, _CONFIG_CACHE_THEME_CHECKED_AT
    with _CONFIG_CACHE_LOCK:
        saved_raw = _read_config_raw()
        now = time.monotonic()
        cache_matches = _CONFIG_CACHE_VALUE is not None and saved_raw == _CONFIG_CACHE_RAW
        if cache_matches:
            theme_active = bool(_CONFIG_CACHE_VALUE.get("style_use_theme"))
            if not theme_active:
                return copy.deepcopy(_CONFIG_CACHE_VALUE)
            if now - _CONFIG_CACHE_THEME_CHECKED_AT < _THEME_CHANGE_CHECK_INTERVAL:
                return copy.deepcopy(_CONFIG_CACHE_VALUE)
            theme_signature = _theme_root_signature()
            _CONFIG_CACHE_THEME_CHECKED_AT = now
            if theme_signature == _CONFIG_CACHE_THEME_SIGNATURE:
                return copy.deepcopy(_CONFIG_CACHE_VALUE)

        cfg = _load_config_uncached(saved_raw)
        # 配置规范化可能经 save_config 写回；缓存绑定写回后的内容以避免返回陈旧配置。
        _CONFIG_CACHE_RAW = _read_config_raw()
        _CONFIG_CACHE_VALUE = copy.deepcopy(cfg)
        _CONFIG_CACHE_THEME_SIGNATURE = _theme_root_signature() if cfg.get("style_use_theme") else None
        _CONFIG_CACHE_THEME_CHECKED_AT = now
        return copy.deepcopy(cfg)


def save_config(cfg: dict):
    global _CONFIG_CACHE_RAW, _CONFIG_CACHE_VALUE
    with _CONFIG_CACHE_LOCK:
        conn = db.get_conn()
        # 序列化时去掉 app_version（运行时字段）
        out = copy.deepcopy(cfg)
        out.pop("app_version", None)
        conn.execute(
            "INSERT INTO JsonSingletons(Name, Value) VALUES('StageConfig', ?) "
            "ON CONFLICT(Name) DO UPDATE SET Value=excluded.Value",
            (json.dumps(out, ensure_ascii=False),))
        conn.commit()
        _CONFIG_CACHE_RAW = object()
        _CONFIG_CACHE_VALUE = None


def load_room_login_cookies() -> dict:
    # 读取独立保存的房间号登录会话；无效或损坏数据按未登录处理。
    row = db.get_conn().execute(
        "SELECT Value FROM JsonSingletons WHERE Name=?", (_ROOM_LOGIN_STORE_NAME,)
    ).fetchone()
    if not row or not row["Value"]:
        return {}
    try:
        raw = json.loads(row["Value"])
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): str(value) for key, value in raw.items()
        if key in _ROOM_LOGIN_COOKIE_KEYS and value
    }


def save_room_login_cookies(cookies: dict):
    # 保存登录会话到独立记录，避免被舞台主题导入/导出。
    clean = {
        str(key): str(value) for key, value in (cookies or {}).items()
        if key in _ROOM_LOGIN_COOKIE_KEYS and value
    }
    if not clean.get("SESSDATA"):
        raise ValueError("缺少有效登录会话")
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO JsonSingletons(Name, Value) VALUES(?, ?) "
        "ON CONFLICT(Name) DO UPDATE SET Value=excluded.Value",
        (_ROOM_LOGIN_STORE_NAME, json.dumps(clean, ensure_ascii=False)),
    )
    conn.commit()


def clear_room_login_cookies():
    # 安全删除本地持久化会话（幂等）。
    #
    # 队列库使用 WAL 模式。普通 ``DELETE`` 后 Cookie 字节可能暂留在空闲页或WAL 文件中；此入口用于分发前清理隐私，故显式覆盖删除页并请求截断 WAL。
    conn = db.get_conn()
    conn.execute("PRAGMA secure_delete=ON")
    conn.execute("DELETE FROM JsonSingletons WHERE Name=?", (_ROOM_LOGIN_STORE_NAME,))
    conn.commit()
    # 没有其他连接占用时会清空 queue.db-wal；若恰有短暂读连接，登录态仍已删除，SQLite 会在后续检查点完成回收。
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _deep_merge(base: dict, patch: dict):
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
