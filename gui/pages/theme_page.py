# 皮肤页：主题卡片选择 + 完整主题编辑器（新建/编辑）+ 舞台预览。
#
# 主题编辑器参数序列化进 meta.json options（type: select/color/number/switch/image/text），并按参数渲染生成 ThemeV1 契约 style.css（.stage-song-list-* 类 + CSS 变量），与 meta 一同落盘程序配置目录（config\theme\<id>\）。
import copy
import glob as _glob
import json
import os
import secrets
import shutil
import time
from urllib.parse import quote

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QCursor, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QScrollArea, QSizePolicy,
    QTextEdit, QVBoxLayout, QWidget,
)

from app import db
from app.theme_names import (normalize_theme_name, safe_theme_asset_path,
                             safe_theme_directory, theme_tree_is_link_free)
from ..appearance import appearance_for_editor, apply_snapshot, snapshot_from_config
from ..widgets import (Card, ColorButton, EmptyState, FlowLayout, Switch, WheelSafeComboBox, WheelSafeDoubleSpinBox,
                       WheelSafeSlider, WheelSafeSpinBox, btn, confirm, make_shadow, input_unit)
from . import Page

CSS_HEADER = "/* 由点歌姬主题编辑器生成，可手动修改 */\n"

# 编辑器自管参数 id → type（options 里以同 id 存放）
EDITOR_IDS = {
    "bg-type": "select",          # transparent | color | image
    "bg-color": "color",          # #RRGGBBAA
    "bg-opacity": "number",       # 0-100
    "bg-image": "image",          # img/bg.<ext> 主题内相对路径
    "bg-image-mode": "select",    # cover | repeat | contain
    "glass-enable": "switch",
    "glass-strength": "number",   # 0-40 px
    "glass-type": "select",       # fast | gauss
    "text-color-song": "color",
    "text-color-user": "color",
    "text-color-index": "color",
    "text-color-replaced": "color",
    "outline-enable": "switch",
    "outline-color": "color",
    "outline-width": "number",    # 0-10 px
    "shadow-enable": "switch",
    "shadow-color": "color",
    "shadow-blur": "number",
    "board-title-enable": "switch",   # 顶部标题栏开关（开=显示）
    "board-title-text": "text",       # 空=用全局 board_title
    "notice-enable": "switch",        # 公告栏开关（默认开）
}

EDITOR_DEFAULTS = {
    "bg-type": "transparent", "bg-color": "1e293bff", "bg-opacity": 92,
    "bg-image": "", "bg-image-mode": "cover",
    "glass-enable": False, "glass-strength": 8, "glass-type": "fast",
    "text-color-song": "", "text-color-user": "", "text-color-index": "",
    "text-color-replaced": "",
    "outline-enable": False, "outline-color": "000000", "outline-width": 1,
    "shadow-enable": False, "shadow-color": "000000", "shadow-blur": 5,
    "board-title-enable": True, "board-title-text": "",
    "notice-enable": True,
}

# 默认（非主题）展示样式的编辑器参数常量：「不使用主题」卡的编辑起点，保存时强制另存为新主题，内置默认样式本身永不修改。
DEFAULT_STYLE_PARAMS = {
    "bg-type": "transparent", "bg-color": "1e293bff", "bg-opacity": 92,
    "bg-image": "", "bg-image-mode": "cover",
    "glass-enable": False, "glass-strength": 8, "glass-type": "fast",
    "text-color-song": "818cf8", "text-color-user": "a1a1aa",
    "text-color-index": "a1a1aa", "text-color-replaced": "6ea88a",
    "outline-enable": False, "outline-color": "000000", "outline-width": 1,
    "shadow-enable": False, "shadow-color": "000000", "shadow-blur": 5,
    "board-title-enable": True, "board-title-text": "",
    "notice-enable": True,
}

OPTION_LABELS = {
    "bg-type": ("背景类型", "完全透明 / 纯色 / 背景图片"),
    "bg-color": ("背景颜色", "支持透明通道 #RRGGBBAA"),
    "bg-opacity": ("不透明度", "0-100%，0=完全透明"),
    "bg-image": ("背景图片", "主题目录内相对路径"),
    "bg-image-mode": ("图片显示方式", "拉伸铺满 / 平铺 / 居中"),
    "glass-enable": ("毛玻璃", "是否启用模糊效果"),
    "glass-strength": ("模糊强度", "0-40px"),
    "glass-type": ("模糊类型", "快速模糊（仅卡片底）/ 高斯模糊（整层背景）"),
    "text-color-song": ("歌名颜色", "CSS 变量 --stage-song-main-text-color"),
    "text-color-user": ("用户名颜色", "CSS 变量 --stage-song-user-name-color"),
    "text-color-index": ("序号颜色", ".stage-song-list-item-index"),
    "text-color-replaced": ("被替换用户名颜色", ".stage-song-list-item-user-name-replaced"),
    "outline-enable": ("文字描边", "歌名描边"),
    "outline-color": ("描边颜色", "-webkit-text-stroke 颜色"),
    "outline-width": ("描边宽度", "0-10px"),
    "shadow-enable": ("文字阴影", "歌名阴影"),
    "shadow-color": ("阴影颜色", "text-shadow 颜色"),
    "shadow-blur": ("阴影模糊", "text-shadow 模糊半径"),
    "board-title-enable": ("显示顶部标题栏", "关=隐藏顶部横幅"),
    "board-title-text": ("标题文字", "空=使用全局点歌板标题"),
    "notice-enable": ("显示公告栏", "公告栏默认开启"),
}

SELECT_CHOICES = {
    "bg-type": [("完全透明", "transparent"), ("纯色", "color"), ("背景图片", "image")],
    "bg-image-mode": [("拉伸铺满", "cover"), ("平铺", "repeat"), ("居中", "contain")],
    "glass-type": [("快速模糊（backdrop-filter，仅卡片底虚化，文字清晰）", "fast"),
                   ("高斯模糊（filter，模糊整层背景图，文字不模糊）", "gauss")],
}


# ================= 目录定位 =================
def theme_data_dir():
    return db.DATA_DIR


def theme_user_dir(tid):
    path = safe_theme_directory(os.path.join(theme_data_dir(), "theme"), tid)
    if not path:
        raise ValueError("主题目录名称无效")
    return path


def builtin_theme_dir(tid):
    # web/theme/<id>（gui/ 与 web/ 均位于项目根目录）。
    path = safe_theme_directory(db.program_path("web", "theme"), tid)
    if not path:
        raise ValueError("内置主题目录名称无效")
    return path


def new_theme_id():
    return secrets.token_hex(4).lower()


def blank_theme_meta(name):
    return {"protocol": 1, "name": name, "id": "", "author": "",
            "version": "v1", "description": "", "options": [],
            "thirdPartyCopyrights": []}


def theme_id_from_name(name):
    # 主题名称、ID 与主题目录名必须相同；失败时交给 UI 显示原因。
    normalized, error = normalize_theme_name(name)
    if error:
        raise ValueError(error)
    return normalized


def theme_name_conflicts(page, target_id, source_id):
    # 目标名称是否已属于另一主题。
    for meta in getattr(page, "_themes", []) or []:
        if str(meta.get("id") or "") != target_id:
            continue
        return target_id != source_id
    return False


def confirm_theme_overwrite(page, target_id, source_id):
    # 仅在目标名称属于另一主题时询问覆盖，普通保存当前主题不重复打扰。
    return (not theme_name_conflicts(page, target_id, source_id)
            or confirm(page.mw, "同名主题已存在，是否用当前外观覆盖它？",
                       "覆盖同名主题", info="覆盖后原主题文件夹内容将被替换。"))


# ================= 参数 <-> meta 序列化 =================
def params_from_meta(meta):
    # 从 meta.options 回填编辑器参数；缺失项用默认空值。
    params = dict(EDITOR_DEFAULTS)
    for opt in (meta or {}).get("options") or []:
        if opt.get("id") in EDITOR_IDS and "default" in opt:
            params[opt["id"]] = opt["default"]
    return params


def meta_from_params(base_meta, params):
    # 参数写回 meta.options：编辑器参数全部输出（select/color/number/switch/image/text），保留其它未知 option 原样。
    meta = copy.deepcopy(base_meta or {})
    options = [copy.deepcopy(o) for o in (meta.get("options") or [])
               if o.get("id") not in EDITOR_IDS]
    for oid, typ in EDITOR_IDS.items():
        label, desc = OPTION_LABELS[oid]
        options.append({"id": oid, "type": typ,
                        "default": params.get(oid, EDITOR_DEFAULTS[oid]),
                        "name": label, "description": desc})
    meta["options"] = options
    meta["id"] = meta.get("id") or new_theme_id()
    meta.setdefault("protocol", 1)
    meta.setdefault("thirdPartyCopyrights", [])
    return meta


# ================= style.css 渲染（ThemeV1 契约） =================
def _rgba(hex8, opacity_pct):
    # #RRGGBBAA + 0-100% 不透明度 → rgba(r,g,b,a)。
    h = (hex8 or "").lstrip("#")
    h = (h + "ff")[:8] if len(h) == 6 else (h or "1e293bff")
    r, g, b, a = (int(h[i:i + 2], 16) for i in (0, 2, 4, 6))
    alpha = (a / 255.0) * (int(opacity_pct) / 100.0)
    return "rgba(%d,%d,%d,%.3f)" % (r, g, b, max(0.0, min(1.0, alpha)))


def _qcolor_with_opacity(hex8, opacity_pct):
    # 供 Qt 固定预览使用的 QColor；避免依赖 Qt 对 CSS rgba() 文本的解析。
    h = (hex8 or "").lstrip("#")
    h = (h + "ff")[:8] if len(h) == 6 else (h or "1e293bff")
    color = QColor("#" + h[:6])
    try:
        source_alpha = int(h[6:8], 16) / 255.0
        opacity = max(0.0, min(1.0, int(opacity_pct) / 100.0))
    except (TypeError, ValueError):
        source_alpha, opacity = 1.0, 1.0
    color.setAlphaF(source_alpha * opacity)
    return color


def _color(hex_text):
    h = (hex_text or "").lstrip("#")
    if not h:
        return None
    return "#" + (h[:6] if len(h) >= 6 else h)


def build_theme_css(params):
    # 按编辑器参数渲染 ThemeV1 契约 style.css：
    # 背景（透明/纯色/图片）+ 玻璃 + 文字颜色 + 描边 + 阴影，且成套覆盖顶部横幅 / 规则条 / 歌曲行，不得残留默认实心紫/深灰。
    p = params or {}
    lines = [CSS_HEADER, "", "/* 点歌姬 ThemeV1 主题样式（stage 舞台） */",
             "body { background: transparent !important; }",
             ".stage-root { position: relative; isolation: isolate; overflow: hidden; min-height: 100vh; }"]
    bg_type = p.get("bg-type", "transparent")
    glass_on = bool(p.get("glass-enable"))
    strength = max(0, int(p.get("glass-strength", 8) or 0))
    glass_fast = glass_on and p.get("glass-type", "fast") == "fast"

    # ---- 三块共用填充（横幅/规则条）----
    if bg_type == "transparent":
        panel_bg = "transparent"
        panel_border = "1px solid rgba(255,255,255,.28)"
    elif glass_fast:
        panel_bg = "rgba(255,255,255,.10)"
        panel_border = "1px solid rgba(255,255,255,.16)"
    elif bg_type == "color":
        panel_bg = _rgba(p.get("bg-color", "1e293bff"), 55)
        panel_border = "1px solid rgba(255,255,255,.14)"
    else:  # image（背景图仅整页层，面板半透明玻璃防条/字与浅底融合）
        panel_bg = "rgba(0,0,0,.36)"
        panel_border = "1px solid rgba(255,255,255,.24)"
    panel_extra = (" backdrop-filter: blur(%dpx); -webkit-backdrop-filter: blur(%dpx);"
                   % (strength, strength)) if glass_fast else ""
    panel_blur = (" backdrop-filter: blur(3px); -webkit-backdrop-filter: blur(3px);"
                  if bg_type == "image" and not glass_fast else "")

    # ---- 背景 ----
    if bg_type == "color":
        lines.append(".stage-root { background: %s; }" % _rgba(p.get("bg-color", "1e293bff"),
                                                              p.get("bg-opacity", 92)))
    elif bg_type == "image" and p.get("bg-image"):
        mode = {"cover": "cover", "repeat": "repeat", "contain": "contain"}.get(
            p.get("bg-image-mode"), "cover")
        repeat = "repeat" if mode == "repeat" else "no-repeat"
        image_rev = str(p.get("bg-image-revision") or "")
        lines.append(
            ".stage-root::before { content:''; position:absolute; inset:0; z-index:-1;"
            " background-image:url('%s%s'); background-position:center; background-size:%s;"
            " background-repeat:%s; }" % (p["bg-image"], ("?v=" + image_rev) if image_rev else "",
                                               mode, repeat))
        lines.append(".stage-song-list-root { position: relative; }")

    # ---- 玻璃效果 ----
    if glass_on:
        if p.get("glass-type", "fast") == "gauss":
            lines.append(".stage-root::before { filter: blur(%dpx); transform: scale(1.08); }"
                         % strength)
        else:
            lines.append(".stage-song-list-item-root { backdrop-filter: blur(%dpx);"
                         " -webkit-backdrop-filter: blur(%dpx);"
                         " background: rgba(255,255,255,.14) !important; }" % (strength, strength))

    # ---- 歌曲行底色（与页面底对比不足时增强：rgba(255,255,255,.14) 起步）----
    if not glass_fast:
        if bg_type == "transparent":
            lines.append(".stage-song-list-item-root { background: transparent !important;"
                         " border: 1px solid rgba(255,255,255,.22); }")
        else:
            lines.append(".stage-song-list-item-root { background: rgba(255,255,255,.14) !important;"
                         " border: 1px solid rgba(255,255,255,.14); }")

    # ---- 文字颜色 ----
    vars_ = []
    if p.get("text-color-song"):
        vars_.append("--stage-song-main-text-color: %s;" % _color(p["text-color-song"]))
    if p.get("text-color-user"):
        vars_.append("--stage-song-user-name-color: %s;" % _color(p["text-color-user"]))
    if vars_:
        lines.append(".stage-root { %s }" % " ".join(vars_))
    if p.get("text-color-index"):
        lines.append(".stage-song-list-item-index { color: %s !important; }"
                     % _color(p["text-color-index"]))
    if p.get("text-color-replaced"):
        lines.append(".stage-song-list-item-user-name-replaced { color: %s !important; }"
                     % _color(p["text-color-replaced"]))

    # ---- 文字边缘（描边：-webkit-text-stroke + 四向 text-shadow 双保险） ----
    shadow_parts = []
    if p.get("outline-enable"):
        width = max(0, min(10, int(p.get("outline-width", 1) or 0)))
        color = _color(p.get("outline-color", "000000")) or "#000000"
        lines.append(".stage-song-list-item-song-name { -webkit-text-stroke: %dpx %s;"
                     " text-stroke: %dpx %s; }" % (width, color, width, color))
        if width:
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                shadow_parts.append("%dpx %dpx 0 %s" % (dx, dy, color))
    if p.get("shadow-enable"):
        blur = max(0, int(p.get("shadow-blur", 5) or 0))
        color = _color(p.get("shadow-color", "000000")) or "#000000"
        shadow_parts.append("0 0 %dpx %s" % (blur, color))
    if shadow_parts:
        lines.append(".stage-song-list-item-song-name { text-shadow: %s; }"
                     % ", ".join(shadow_parts))

    # ---- 顶部横幅 / 规则条（成套覆盖默认实心紫/深灰）----
    text_color = _color(p.get("text-color-song")) or "#ffffff"
    panels_sel = ".stage-song-list-root-top-content, .stage-song-list-quest-rule-root"
    lines.append("%s { background: %s !important; border: %s; color: %s; }"
                 % (panels_sel, panel_bg, panel_border, text_color))
    blur_rule = panel_extra or panel_blur
    if blur_rule:
        lines.append("%s { %s }" % (panels_sel, blur_rule))

    # ---- 规则条文字配色两档化：白/浅灰 + 单一 accent（仅 SC 价格用歌名色）----
    lines.append(
        ".stage-quest-rule-song-count-root, .stage-quest-rule-title-root,"
        " .stage-quest-rule-prefix-root, .stage-quest-rule-pred-normal-root,"
        " .stage-quest-rule-pred-medal-root, .stage-quest-rule-pred-guard-jz-root,"
        " .stage-quest-rule-pred-guard-td-root, .stage-quest-rule-pred-guard-zd-root,"
        " .stage-quest-rule-hint-root, .stage-quest-rule-time-root,"
        " .stage-quest-rule-stop-quest-root { color: rgba(255,255,255,.88) !important; }")
    lines.append(
        ".stage-quest-rule-song-count-root::after, .stage-quest-rule-superchat-root::after,"
        " .stage-quest-rule-prefix-root::after { color: rgba(255,255,255,.55) !important; }")
    accent = _color(p.get("text-color-song")) or "#f0abfc"
    lines.append(
        ".stage-quest-rule-superchat-root, .stage-quest-rule-superchat-price"
        " { color: %s !important; }" % accent)

    # ---- 行排版（徽章统一锚定行右上角内侧；相对行内背景）----
    lines.append(".stage-song-list-item-root { position: relative; }")
    lines.append(".stage-song-list-item-song-name { font-size: min(1.06em, 22px); }")
    lines.append(".stage-song-list-item-is-top, .stage-song-list-item-is-singing,"
                 " .stage-song-list-item-is-halted { position: absolute; top: 4px; right: 8px;"
                 " z-index: 3; margin: 0; }")
    # 用户名副行（「主播」等）字号下限 10px
    lines.append(".stage-song-list-item-user-name-root { font-size: max(.75em, 10px); }")

    # ---- 标题（编辑器参数消费）----
    if p.get("board-title-enable") is False:
        lines.append(".stage-song-list-root-top-content { display: none !important; }")
    if p.get("board-title-text"):
        title = str(p["board-title-text"])
        title = "".join(
            "\\\\" if char == "\\" else
            "\\'" if char == "'" else
            ("\\%x " % ord(char)) if ord(char) < 0x20 or ord(char) == 0x7f else char
            for char in title
        )
        lines.append(".stage-song-list-root-top-content::after"
                     " { content: '%s'; }" % title)

    lines.append("")
    return "\n".join(lines)


# ================= 落盘（GUI 侧文件写入 + API 保存） =================
def write_theme_files(tid, meta, css, bg_src=None, source_id=None):
    # 确保用户主题目录存在（编辑内置主题自动复制整套资源），写入 meta.json / style.css / img 背景图。
    source_id = str(source_id or tid)
    normalized_tid, tid_error = normalize_theme_name(tid)
    normalized_source, source_error = normalize_theme_name(source_id)
    if tid_error or normalized_tid != str(tid) or source_error or normalized_source != source_id:
        raise ValueError("主题目录名称无效")
    user_dir = theme_user_dir(tid)
    # 改名前在源目录写入完整内容，再由 API 原子替换目录名称，避免资源在中途中丢失。
    if source_id != tid and os.path.isdir(theme_user_dir(source_id)):
        if not theme_tree_is_link_free(theme_user_dir(source_id)):
            raise ValueError("主题目录包含不安全的链接")
        if os.path.exists(user_dir):
            raise FileExistsError("同名主题已存在")
        user_dir = theme_user_dir(source_id)
    if not os.path.isdir(user_dir):
        src = builtin_theme_dir(source_id)
        if os.path.isdir(src):
            if not theme_tree_is_link_free(src):
                raise ValueError("主题目录包含不安全的链接")
            shutil.copytree(src, user_dir)
        else:
            os.makedirs(user_dir, exist_ok=True)
    elif not theme_tree_is_link_free(user_dir):
        raise ValueError("主题目录包含不安全的链接")
    if bg_src and os.path.isfile(bg_src):
        img_dir = os.path.join(user_dir, "img")
        os.makedirs(img_dir, exist_ok=True)
        for old in _glob.glob(os.path.join(img_dir, "bg.*")):
            try:
                os.remove(old)
            except OSError:
                pass
        ext = os.path.splitext(bg_src)[1] or ".png"
        shutil.copyfile(bg_src, os.path.join(img_dir, "bg" + ext))
    with open(os.path.join(user_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    with open(os.path.join(user_dir, "style.css"), "w", encoding="utf-8") as f:
        f.write(css)


def save_theme_api(api, meta, source_id=None, overwrite=False, on_result=None):
    # POST /api/theme/save（回调 on_result）。
    api.post("/api/theme/save", {"id": meta.get("id"), "meta": meta,
                                 "source_id": source_id or meta.get("id"),
                                 "overwrite": bool(overwrite)},
             on_result=on_result)


def _theme_source_dir(tid):
    # 优先取用户可编辑副本，其次取内置主题资源。
    if not tid:
        return None
    try:
        paths = (theme_user_dir(tid), builtin_theme_dir(tid))
    except ValueError:
        return None
    for path in paths:
        if os.path.isdir(path):
            return path
    return None


def write_appearance_preview(preview_id, source_id, meta):
    # 把未保存的外观写入专用临时主题，仅供 /stage?theme_preview= 使用。
    target = theme_user_dir(preview_id)
    if os.path.isdir(target):
        if not theme_tree_is_link_free(target):
            raise ValueError("预览主题目录包含不安全的链接")
        shutil.rmtree(target)
    source = _theme_source_dir(source_id)
    if source:
        if not theme_tree_is_link_free(source):
            raise ValueError("主题目录包含不安全的链接")
        shutil.copytree(source, target)
    else:
        os.makedirs(target, exist_ok=True)
    preview_meta = copy.deepcopy(meta)
    preview_meta["id"] = preview_id
    preview_meta["name"] = "临时外观预览"
    preview_meta["_temporary"] = True
    with open(os.path.join(target, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(preview_meta, f, ensure_ascii=False, indent=2)
    css_path = os.path.join(target, "style.css")
    if not os.path.isfile(css_path):
        with open(css_path, "w", encoding="utf-8") as f:
            f.write(CSS_HEADER)


def ensure_new_appearance_theme(meta):
    # 新建舞台主题先落一个最小主题目录，供 /api/theme/save 发现并保存。
    target = theme_user_dir(meta["id"])
    if os.path.exists(target):
        raise FileExistsError("同名主题已存在")
    os.makedirs(target)
    css_path = os.path.join(target, "style.css")
    if not os.path.isfile(css_path):
        with open(css_path, "w", encoding="utf-8") as f:
            f.write(CSS_HEADER)
    with open(os.path.join(target, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


def remove_temporary_theme(tid):
    # 仅清理经过主题根目录校验且不含外链的临时主题树。
    try:
        target = theme_user_dir(tid)
        if os.path.isdir(target) and theme_tree_is_link_free(target):
            shutil.rmtree(target)
    except (OSError, ValueError):
        pass


def materialize_theme_background(meta, source_id=None):
    # 把主题快照引用的背景图复制到主题目录，使主题不依赖当前全局外观资源。
    appearance = meta.get("appearance") if isinstance(meta, dict) else None
    snapshot = (appearance.get("config", appearance)
                if isinstance(appearance, dict) else {})
    if not isinstance(snapshot, dict):
        return
    rel = str(snapshot.get("style_stage_background_image") or "").replace("\\", "/").lstrip("/")
    if not rel:
        return
    source_theme = str(snapshot.get("style_stage_background_image_theme") or "")
    try:
        source_dir = theme_user_dir(source_theme or "__appearance_assets__")
        source = safe_theme_asset_path(source_dir, rel, require_exists=True)
    except ValueError:
        source = None
    if not source or os.path.splitext(source)[1].lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        raise OSError("找不到已选择的背景图片")
    source_id = str(source_id or meta["id"])
    try:
        source_target_dir = theme_user_dir(source_id)
        target_dir = (source_target_dir
                      if source_id != meta["id"] and os.path.isdir(source_target_dir)
                      else theme_user_dir(meta["id"]))
        target = safe_theme_asset_path(target_dir, rel)
    except ValueError:
        target = None
        target_dir = ""
    if not target:
        raise OSError("背景图片路径无效")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.abspath(source) != os.path.abspath(target):
        shutil.copyfile(source, target)
    snapshot["style_stage_background_image_theme"] = meta["id"]
    snapshot["style_stage_background_image_revision"] = time.time_ns()


class ThemePreview(QWidget):
    # 固定场景的迷你舞台预览：背景、主题资源和文字主色一眼可见。

    def __init__(self, meta, params, parent=None):
        super().__init__(parent)
        self.meta = meta or {}
        self.params = params or {}
        self.setFixedHeight(94)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._pix = None
        self._load_pix()

    def _load_pix(self):
        bg_type = self.params.get("bg-type", "transparent")
        rel = self.params.get("bg-image") or ""
        tid = self.meta.get("id")
        candidates = []
        if bg_type == "image" and rel and tid:
            try:
                base_dirs = (theme_user_dir(tid), builtin_theme_dir(tid))
            except ValueError:
                base_dirs = ()
            for base_dir in base_dirs:
                image_path = safe_theme_asset_path(base_dir, rel.replace("\\", "/").lstrip("/"), require_exists=True)
                if image_path:
                    candidates.append(image_path)
        # 内置主题的实际舞台底图也可作为缩略图，避免只显示一块空白色条。
        if tid:
            try:
                theme_dirs = (theme_user_dir(tid), builtin_theme_dir(tid))
            except ValueError:
                theme_dirs = ()
            for d in theme_dirs:
                for name in ("preview.png", "song-list-bg.png", "main-bg.png"):
                    image_path = safe_theme_asset_path(d, "img/" + name, require_exists=True)
                    if image_path:
                        candidates.append(image_path)
        for p in candidates:
            if os.path.isfile(p):
                try:
                    from PySide6.QtGui import QPixmap
                    self._pix = QPixmap(p)
                except Exception:
                    self._pix = None
                return

    def paintEvent(self, _e):
        from PySide6.QtGui import QColor, QFont, QPainter, QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        p.save()
        p.setClipRect(rect)
        bg_type = self.params.get("bg-type", "transparent")
        # 背景
        if self._pix and not self._pix.isNull():
            p.drawPixmap(rect, self._pix.scaled(
                rect.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        elif bg_type == "color":
            p.setBrush(_qcolor_with_opacity(self.params.get("bg-color", "1e293bff"),
                                             self.params.get("bg-opacity", 92)))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRect(rect)
        else:  # 透明：浅灰底 + 斜纹表示透明
            p.fillRect(rect, QColor("#FAFBFF"))
            pen = QPen(QColor("#D9DCE6"), 1)
            p.setPen(pen)
            step = 10
            for x in range(-rect.height(), rect.width(), step):
                p.drawLine(x, rect.bottom(), x + rect.height(), rect.top())
        # 固定场景：标题栏 + 一首歌，既能看出主题资源，也能确认歌名/用户名颜色。
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(24, 28, 45, 180))
        p.drawRoundedRect(8, 7, rect.width() - 16, 19, 6, 6)
        p.setPen(QPen(QColor("#FFFFFF")))
        p.setFont(QFont("Microsoft YaHei UI", 8, QFont.Weight.Bold))
        p.drawText(16, 21, "点歌姬舞台 · 固定预览")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 224))
        p.drawRoundedRect(8, 34, rect.width() - 16, 51, 8, 8)
        if self.params.get("glass-enable"):
            p.setBrush(QColor(255, 255, 255, 64))
            p.drawRoundedRect(8, 34, rect.width() - 16, 51, 8, 8)
        song = QColor(_color(self.params.get("text-color-song")) or "#6366F1")
        if song.lightness() > 195:
            song = QColor("#3730A3")
        user = QColor(_color(self.params.get("text-color-user")) or "#4B5563")
        if user.lightness() > 185:
            user = QColor("#4B5563")
        p.setPen(QPen(song))
        p.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold))
        p.drawText(17, 56, "1  海阔天空")
        p.setPen(QPen(user))
        p.setFont(QFont("Microsoft YaHei UI", 8))
        p.drawText(18, 75, "观众A · SC 30")
        p.restore()
        p.end()


class ThemeCard(QWidget):
    # 紧凑主题资料卡：固定预览、可截断元数据和明确操作按钮。

    def __init__(self, page, theme_meta=None):
        super().__init__()
        self.page = page
        self.meta = theme_meta or {}
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 300 → 360（1.2 倍）：预览与主题名称有更多呼吸空间，同时仍以固定卡宽交给 FlowLayout 做稳定的两列/单列换行。
        self.setFixedSize(360, 204)
        self.setObjectName("themeCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._apply_card_style(False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        params = (params_from_meta(self.meta) if theme_meta
                  else dict(DEFAULT_STYLE_PARAMS))

        # ---- 标题行：名称 + 使用中绿标 ----
        head = QHBoxLayout()
        head.setSpacing(6)
        full_name = ("使用默认样式" if theme_meta is None
                     else (theme_meta.get("name") or "未命名主题"))
        title = QLabel(self._short_text(full_name, 28), self)
        title.setStyleSheet("font-size:14px;font-weight:600;")
        title.setToolTip(full_name)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        head.addWidget(title, 1)
        self.check = QLabel("使用中", self)
        self.check.setStyleSheet("color:#10B981;font-weight:600;font-size:13px;")
        self.check.hide()
        head.addWidget(self.check)
        lay.addLayout(head)

        self.preview = ThemePreview(self.meta, params, self)
        lay.addWidget(self.preview)

        # ---- 作者·版本 一行小字 ----
        author = (theme_meta or {}).get("author") or ""
        version = (theme_meta or {}).get("version") or ""
        meta_line = " · ".join(x for x in (author or "默认样式", version) if x)
        sub = QLabel(self._short_text(meta_line, 42), self)
        sub.setObjectName("hint")
        sub.setToolTip(meta_line)
        sub.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(sub)

        # ---- 按钮行 ----
        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.use = btn("使用", "passive mini", self)
        self.use.setFixedHeight(24)
        self.use.clicked.connect(lambda: self.page.select_theme(self.meta if theme_meta else None))
        brow.addWidget(self.use)
        brow.addStretch(1)
        edit = btn("编辑", "ghost mini", self)
        edit.setFixedHeight(24)
        if theme_meta is None:
            edit.setToolTip("编辑默认样式（保存时将另存为新主题）")
            edit.clicked.connect(self.page.open_default_style_editor)
        else:
            edit.clicked.connect(lambda: self.page.open_theme_editor(self.meta))
        brow.addWidget(edit)
        if theme_meta is not None:
            preview = btn("预览", "ghost mini", self)
            preview.setFixedHeight(24)
            preview.clicked.connect(lambda: self.page.preview_theme(self.meta))
            brow.addWidget(preview)
        lay.addLayout(brow)

        # 简介 → tooltip
        if theme_meta:
            tips = []
            if theme_meta.get("description"):
                tips.append("简介：%s" % theme_meta["description"])
            if tips:
                self.setToolTip("\n\n".join(tips))

    @staticmethod
    def _short_text(text, limit):
        text = str(text or "")
        return text if len(text) <= limit else text[:max(1, limit - 1)] + "…"

    def _apply_card_style(self, selected):
        border = "1px solid #6366F1" if selected else "1px solid #E5E7EF"
        hover = "#4F46E5" if selected else "#6366F1"
        self.setStyleSheet(
            "QWidget#themeCard{background:#FFFFFF;border:%s;border-radius:8px;}"
            "QWidget#themeCard:hover{border:1px solid %s;}" % (border, hover))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.page.select_theme(self.meta if self.meta else None)
        super().mousePressEvent(e)

    def set_selected(self, selected):
        if hasattr(self, "check"):
            self.check.setVisible(selected)
        if hasattr(self, "use"):
            self.use.setVisible(not selected)
        self._apply_card_style(selected)


class ThemeEditDialog(QDialog):
    # 完整主题编辑器：基本信息 / 背景 / 玻璃效果 / 文字颜色 / 文字边缘 / 文字阴影/ 其它主题选项（meta.options 原样编辑）。保存 = 序列化 options + 渲染 style.css+ 落盘用户主题目录 + POST /api/theme/save + 选中该主题。

    def __init__(self, page, meta, is_new=False, save_as_new=False,
                 initial_params=None, initial_name=None):
        super().__init__(page.mw)
        self.page = page
        self.save_as_new = save_as_new
        self.is_new = is_new or save_as_new
        self.orig = meta or {}
        self.params = (dict(initial_params) if initial_params
                       else params_from_meta(self.orig))
        self._bg_src = None
        self._saved_id = None
        # 未保存预览写入唯一的临时主题目录；关闭编辑器时必定恢复此前所用主题并清理目录。
        self._preview_id = "__live_preview_" + secrets.token_hex(6)
        self._preview_active = False
        self._preview_sending = False
        self._preview_dirty = False
        self._preview_closing = False
        self._preview_keep = False
        self._pending_save = None
        current_cfg = copy.deepcopy(getattr(page, "_cfg", {}) or {})
        self._preview_original = {
            "style_use_theme": bool(current_cfg.get("style_use_theme")),
            "style_theme_id": current_cfg.get("style_theme_id"),
            "style_theme_revision": current_cfg.get("style_theme_revision", 0),
        }
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self._apply_live_preview)
        if save_as_new:
            title = "编辑默认样式（保存时将另存为新主题）"
        else:
            title = ("新建主题" if is_new else "编辑主题") + " - " + (
                (meta or {}).get("name") or (meta or {}).get("id") or "")
        self.setWindowTitle(title)
        # 屏幕适配：内容区滚动 + 尺寸 clamp 到可用屏幕，防止高 DPI/小屏时弹窗超屏
        avail = QApplication.screenAt(QCursor.pos())
        if avail is None:
            avail = QApplication.primaryScreen()
        self._avail = avail.availableGeometry() if avail else None
        max_h = int(self._avail.height() * 0.8) if self._avail else 760
        dlg_w = min(560, (self._avail.width() - 40) if self._avail else 560)
        self.setFixedWidth(max(380, dlg_w))
        self.setMaximumHeight(max_h)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        lay = QVBoxLayout()   # 滚动区内容布局
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        # 顶部标题行（与窗口标题一致，编辑器分区起点）
        title_label = QLabel(title, self)
        title_label.setStyleSheet("font-size:16px;font-weight:600;")
        title_label.setWordWrap(True)
        lay.addWidget(title_label)

        self._build_basic(lay)
        if initial_name:
            self.name_edit.setText(initial_name)
        self._build_bg(lay)
        self._build_glass(lay)
        self._build_text_colors(lay)
        self._build_outline(lay)
        self._build_shadow(lay)
        self._build_board_title(lay)
        self._build_notice(lay)
        self._build_options(lay)
        self._buttons = self._build_buttons()  # 按钮行固定于滚动区外（底部常驻）
        self._sync_sections()
        self._bind_live_preview()
        # 内容装入滚动区（弹窗高度 clamp 后内容滚动可达），按钮行固定底部
        content = QWidget(self)
        content.setLayout(lay)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        outer.addLayout(self._buttons)
        self._scroll = scroll
        # 居中 clamp 到可用屏幕（多显示器/高 DPI 屏）内
        if self._avail:
            self.resize(min(560, self._avail.width() - 40), min(640, max_h))
            fg = self.frameGeometry()
            fg.moveCenter(self._avail.center())
            self.move(max(self._avail.left(), fg.left()), max(self._avail.top(), fg.top()))

    # ---- 分区 ----
    def _section(self, lay, title):
        t = QLabel(title, self)
        t.setObjectName("cardTitle")
        lay.addWidget(t)

    def _row(self, lay, caption, widget):
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel(caption, self)
        lab.setFixedWidth(120)
        row.addWidget(lab)
        row.addWidget(widget, 1)
        lay.addLayout(row)

    def _build_basic(self, lay):
        self._section(lay, "基本信息")
        self.name_edit = QLineEdit(str(self.orig.get("name") or ""), self)
        self.author_edit = QLineEdit(str(self.orig.get("author") or ""), self)
        self.version_edit = QLineEdit(str(self.orig.get("version") or ""), self)
        self.desc_edit = QTextEdit(self)
        self.desc_edit.setPlainText(str(self.orig.get("description") or ""))
        self.desc_edit.setFixedHeight(56)
        for caption, widget in [("名称 *", self.name_edit), ("作者", self.author_edit),
                                ("版本", self.version_edit)]:
            self._row(lay, caption, widget)
        drow = QHBoxLayout()
        dlab = QLabel("简介", self)
        dlab.setFixedWidth(120)
        drow.addWidget(dlab)
        drow.addWidget(self.desc_edit, 1)
        lay.addLayout(drow)

    def _build_bg(self, lay):
        self._section(lay, "背景")
        self.bg_type = WheelSafeComboBox(self)
        for label, value in SELECT_CHOICES["bg-type"]:
            self.bg_type.addItem(label, value)
        idx = self.bg_type.findData(self.params.get("bg-type", "transparent"))
        self.bg_type.setCurrentIndex(idx if idx >= 0 else 0)
        self.bg_type.currentIndexChanged.connect(lambda _: self._sync_sections())
        self._row(lay, "类型", self.bg_type)
        self.bg_color = ColorButton(str(self.params.get("bg-color", "1e293bff")), self,
                                    allow_alpha=True)
        self._row(lay, "颜色", self.bg_color)
        orow = QHBoxLayout()
        olab = QLabel("不透明度", self)
        olab.setFixedWidth(120)
        orow.addWidget(olab)
        self.bg_opacity = WheelSafeSlider(Qt.Orientation.Horizontal, self)
        self.bg_opacity.setRange(0, 100)
        self.bg_opacity.setValue(int(self.params.get("bg-opacity", 92)))
        orow.addWidget(self.bg_opacity, 1)
        self.bg_opacity_label = QLabel("%d%%" % self.bg_opacity.value(), self)
        self.bg_opacity_label.setFixedWidth(44)
        self.bg_opacity.valueChanged.connect(
            lambda v: self.bg_opacity_label.setText("%d%%" % v))
        orow.addWidget(self.bg_opacity_label)
        lay.addLayout(orow)
        irow = QHBoxLayout()
        ilab = QLabel("图片", self)
        ilab.setFixedWidth(120)
        irow.addWidget(ilab)
        self.bg_image_label = QLabel(self.params.get("bg-image") or "未选择", self)
        self.bg_image_label.setObjectName("hint")
        irow.addWidget(self.bg_image_label, 1)
        pick = btn("选择图片…", "ghost mini", self)
        pick.clicked.connect(self._pick_bg_image)
        irow.addWidget(pick)
        lay.addLayout(irow)
        self.bg_image_mode = WheelSafeComboBox(self)
        for label, value in SELECT_CHOICES["bg-image-mode"]:
            self.bg_image_mode.addItem(label, value)
        idx = self.bg_image_mode.findData(self.params.get("bg-image-mode", "cover"))
        self.bg_image_mode.setCurrentIndex(idx if idx >= 0 else 0)
        self._row(lay, "显示方式", self.bg_image_mode)

    def _build_glass(self, lay):
        self._section(lay, "玻璃效果")
        self.glass_enable = Switch("启用毛玻璃", self)
        self.glass_enable.setChecked(bool(self.params.get("glass-enable")))
        lay.addWidget(self.glass_enable)
        srow = QHBoxLayout()
        slab = QLabel("强度", self)
        slab.setFixedWidth(120)
        srow.addWidget(slab)
        self.glass_strength = WheelSafeSpinBox(self)
        self.glass_strength.setRange(0, 999)
        self.glass_strength.setValue(int(self.params.get("glass-strength", 8) or 0))
        srow.addWidget(self.glass_strength)
        srow.addWidget(input_unit("px", self))
        srow.addStretch(1)
        lay.addLayout(srow)
        self.glass_type = WheelSafeComboBox(self)
        for label, value in SELECT_CHOICES["glass-type"]:
            self.glass_type.addItem(label, value)
        idx = self.glass_type.findData(self.params.get("glass-type", "fast"))
        self.glass_type.setCurrentIndex(idx if idx >= 0 else 0)
        self._row(lay, "类型", self.glass_type)

    def _build_text_colors(self, lay):
        self._section(lay, "文字颜色")
        self.color_song = ColorButton(self.params.get("text-color-song") or "818cf8", self)
        self.color_user = ColorButton(self.params.get("text-color-user") or "a1a1aa", self)
        self.color_index = ColorButton(self.params.get("text-color-index") or "a1a1aa", self)
        self.color_replaced = ColorButton(self.params.get("text-color-replaced") or "6ea88a", self)
        for caption, widget in [("歌名", self.color_song), ("用户名", self.color_user),
                                ("序号", self.color_index), ("被替换用户名", self.color_replaced)]:
            self._row(lay, caption, widget)

    def _build_outline(self, lay):
        self._section(lay, "文字边缘（描边，作用于歌名）")
        self.outline_enable = Switch("启用描边", self)
        self.outline_enable.setChecked(bool(self.params.get("outline-enable")))
        lay.addWidget(self.outline_enable)
        self.outline_color = ColorButton(self.params.get("outline-color") or "000000", self)
        self._row(lay, "颜色", self.outline_color)
        wrow = QHBoxLayout()
        wlab = QLabel("宽度", self)
        wlab.setFixedWidth(120)
        wrow.addWidget(wlab)
        self.outline_width = WheelSafeSpinBox(self)
        self.outline_width.setRange(0, 999)
        self.outline_width.setValue(int(self.params.get("outline-width", 1) or 0))
        wrow.addWidget(self.outline_width)
        wrow.addWidget(input_unit("px", self))
        wrow.addStretch(1)
        lay.addLayout(wrow)

    def _build_shadow(self, lay):
        self._section(lay, "文字阴影（作用于歌名）")
        self.shadow_enable = Switch("启用阴影", self)
        self.shadow_enable.setChecked(bool(self.params.get("shadow-enable")))
        lay.addWidget(self.shadow_enable)
        self.shadow_color = ColorButton(self.params.get("shadow-color") or "000000", self)
        self._row(lay, "颜色", self.shadow_color)
        brow = QHBoxLayout()
        blab = QLabel("模糊半径", self)
        blab.setFixedWidth(120)
        brow.addWidget(blab)
        self.shadow_blur = WheelSafeSpinBox(self)
        self.shadow_blur.setRange(0, 999)
        self.shadow_blur.setValue(int(self.params.get("shadow-blur", 5) or 0))
        brow.addWidget(self.shadow_blur)
        brow.addWidget(input_unit("px", self))
        brow.addStretch(1)
        lay.addLayout(brow)

    def _build_board_title(self, lay):
        self._section(lay, "点歌板标题")
        self.board_title_enable = Switch("显示顶部标题栏", self)
        self.board_title_enable.setChecked(bool(self.params.get("board-title-enable", True)))
        lay.addWidget(self.board_title_enable)
        self.board_title_text = QLineEdit(str(self.params.get("board-title-text") or ""), self)
        self.board_title_text.setPlaceholderText("留空 = 使用全局点歌板标题")
        self._row(lay, "标题文字", self.board_title_text)

    def _build_notice(self, lay):
        self._section(lay, "公告栏")
        self.notice_enable = Switch("显示公告栏", self)
        self.notice_enable.setChecked(bool(self.params.get("notice-enable", True)))
        lay.addWidget(self.notice_enable)

    def _build_options(self, lay):
        options = [o for o in (self.orig.get("options") or []) if o.get("id") not in EDITOR_IDS]
        if not options:
            return
        self._section(lay, "其它主题选项")
        self._option_widgets = []
        for opt in options:
            self._option_widgets.append(self._build_option_row(lay, opt))

    def _build_option_row(self, lay, opt):
        opt_id = opt.get("id")
        opt_type = str(opt.get("type") or "text").lower()
        default = opt.get("default")
        name = opt.get("name") or opt_id or "选项"
        desc = opt.get("description") or ""
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel(name, self)
        lab.setFixedWidth(150)
        lab.setToolTip(desc)
        row.addWidget(lab)
        widget = None
        if opt_type == "color":
            widget = ColorButton(str(default or "#6366F1").lstrip("#"), self)
        elif opt_type == "select":
            choices = opt.get("choices") or opt.get("options") or opt.get("items")
            if isinstance(choices, list) and choices:
                cm = WheelSafeComboBox(self)
                for c in choices:
                    if isinstance(c, dict):
                        cm.addItem(str(c.get("name") or c.get("value") or ""), c.get("value"))
                    else:
                        cm.addItem(str(c), c)
                idx = cm.findData(default)
                cm.setCurrentIndex(idx if idx >= 0 else 0)
                widget = cm
            else:
                widget = QLineEdit(str(default or ""), self)
        elif opt_type == "number":
            try:
                f = float(default)
            except (TypeError, ValueError):
                f = 0.0
            if isinstance(default, float):
                sp = WheelSafeDoubleSpinBox(self)
                sp.setRange(-1e9, 1e9)
                sp.setDecimals(2)
                sp.setValue(f)
            else:
                sp = WheelSafeSpinBox(self)
                sp.setRange(-1000000000, 1000000000)
                sp.setValue(int(f))
            widget = sp
        elif opt_type in ("switch", "bool", "boolean"):
            sw = Switch("", self)
            sw.setChecked(bool(default))
            widget = sw
        else:
            widget = QLineEdit(str(default or ""), self)
        row.addWidget(widget, 1)
        if desc:
            hint = QLabel(desc, self)
            hint.setObjectName("hint")
            hint.setWordWrap(True)
            hint.setFixedWidth(140)
            row.addWidget(hint)
        lay.addLayout(row)
        return {"id": opt_id, "type": opt_type, "widget": widget}

    def _build_buttons(self, lay=None):
        hrow = QHBoxLayout()
        preview = btn("预览该主题", "ghost", self)
        preview.setMinimumWidth(96)  # 容纳 5 字不截断
        preview.clicked.connect(self._preview)
        hrow.addWidget(preview)
        hrow.addStretch(1)
        cancel = btn("取消", "ghost", self)
        cancel.clicked.connect(self.reject)
        hrow.addWidget(cancel)
        save = btn("保存", "primary", self)
        save.clicked.connect(self._save)
        hrow.addWidget(save)
        if lay is not None:
            lay.addLayout(hrow)
        return hrow

    # ---- 交互 ----
    def _sync_sections(self):
        bg = self.bg_type.currentData()
        self.bg_color.setEnabled(bg == "color")
        self.bg_opacity.setEnabled(bg == "color")
        self.bg_image_label.setEnabled(bg == "image")
        self.bg_image_mode.setEnabled(bg == "image")

    def _pick_bg_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择背景图片", "",
                                              "图片 (*.png *.jpg *.jpeg *.webp *.gif)",
                                              options=QFileDialog.Option.DontUseNativeDialog)
        if path:
            self._bg_src = path
            # 舞台浏览器会缓存同名图片；把本次选择写成 CSS URL 修订号，未保存预览也会刷新。
            self.params["bg-image-revision"] = time.time_ns()
            self.bg_image_label.setText(os.path.basename(path))
            self._schedule_live_preview()

    # ---- 未保存实时预览 ----
    def _bind_live_preview(self):
        # 全部视觉输入在 180ms 防抖后同步到临时主题，避免滑块拖动产生请求风暴。
        widgets = [
            self.name_edit, self.author_edit, self.version_edit, self.desc_edit, self.bg_type,
            self.bg_color, self.bg_opacity, self.bg_image_mode, self.glass_enable,
            self.glass_strength, self.glass_type, self.color_song, self.color_user,
            self.color_index, self.color_replaced, self.outline_enable, self.outline_color,
            self.outline_width, self.shadow_enable, self.shadow_color, self.shadow_blur,
            self.board_title_enable, self.board_title_text, self.notice_enable,
        ] + [entry["widget"] for entry in getattr(self, "_option_widgets", [])]
        for widget in widgets:
            for signal_name in ("changed", "textChanged", "currentIndexChanged", "valueChanged", "toggled"):
                signal = getattr(widget, signal_name, None)
                if signal is not None:
                    signal.connect(self._schedule_live_preview)
                    break

    def _schedule_live_preview(self, *_):
        if not self._preview_closing:
            self._preview_timer.start()

    def _apply_live_preview(self):
        if self._preview_closing:
            return
        meta, params = self._collect_meta()
        meta["id"] = self._preview_id
        meta["name"] = "临时预览：" + (meta.get("name") or "未命名主题")
        try:
            write_theme_files(self._preview_id, meta, build_theme_css(params), self._bg_src)
        except OSError as e:
            self.page.mw.toast("实时预览写入失败：%s" % e, "error")
            return
        self._preview_active = True
        self._preview_dirty = True
        if not self._preview_sending:
            self._push_live_preview()

    def _push_live_preview(self):
        if self._preview_closing or not self._preview_dirty:
            return
        self._preview_dirty = False
        self._preview_sending = True
        revision = time.time_ns()

        def mutate(cfg):
            cfg["style_use_theme"] = True
            cfg["style_theme_id"] = self._preview_id
            cfg["style_theme_revision"] = revision

        self.page.api.update_config(mutate, self._on_live_preview_config)

    def _on_live_preview_config(self, _res, err):
        self._preview_sending = False
        if err and not self._preview_closing:
            self.page.mw.toast("实时预览同步失败：%s" % err, "error")
        if self._preview_closing:
            self._finish_live_preview()
        elif self._pending_save is not None:
            pending = self._pending_save
            self._pending_save = None
            self._perform_save(*pending)
        elif self._preview_dirty:
            self._push_live_preview()

    def _finish_live_preview(self):
        if self._preview_sending:
            return
        if self._preview_keep or not self._preview_active:
            self._cleanup_live_preview()
            return

        def mutate(cfg):
            cfg.update(self._preview_original)

        def done(_res, _err):
            self._cleanup_live_preview()

        self._preview_active = False
        self.page.api.update_config(mutate, done)

    def _cleanup_live_preview(self):
        remove_temporary_theme(self._preview_id)

    def reject(self):
        self._preview_timer.stop()
        self._preview_closing = True
        self._finish_live_preview()
        super().reject()

    # ---- 参数收集 ----
    def _collect_params(self):
        p = dict(self.params)
        p["bg-type"] = self.bg_type.currentData()
        p["bg-color"] = self.bg_color.value()
        p["bg-opacity"] = int(self.bg_opacity.value())
        p["bg-image-mode"] = self.bg_image_mode.currentData()
        p["glass-enable"] = bool(self.glass_enable.isChecked())
        p["glass-strength"] = int(self.glass_strength.value())
        p["glass-type"] = self.glass_type.currentData()
        p["text-color-song"] = self.color_song.value()
        p["text-color-user"] = self.color_user.value()
        p["text-color-index"] = self.color_index.value()
        p["text-color-replaced"] = self.color_replaced.value()
        p["outline-enable"] = bool(self.outline_enable.isChecked())
        p["outline-color"] = self.outline_color.value()
        p["outline-width"] = int(self.outline_width.value())
        p["shadow-enable"] = bool(self.shadow_enable.isChecked())
        p["shadow-color"] = self.shadow_color.value()
        p["shadow-blur"] = int(self.shadow_blur.value())
        p["board-title-enable"] = bool(self.board_title_enable.isChecked())
        p["board-title-text"] = self.board_title_text.text().strip()
        p["notice-enable"] = bool(self.notice_enable.isChecked())
        if self._bg_src:
            p["bg-image"] = "img/bg" + (os.path.splitext(self._bg_src)[1] or ".png")
        elif p.get("bg-type") == "image" and not p.get("bg-image"):
            p["bg-type"] = "transparent"
        return p

    def _collect_meta(self):
        params = self._collect_params()
        meta = copy.deepcopy(self.orig)
        meta["name"] = self.name_edit.text().strip()
        meta["author"] = self.author_edit.text().strip()
        meta["version"] = self.version_edit.text().strip()
        meta["description"] = self.desc_edit.toPlainText().strip()
        meta = meta_from_params(meta, params)
        # 通用 option 编辑回写
        for w in getattr(self, "_option_widgets", []):
            for opt in meta["options"]:
                if opt.get("id") != w["id"]:
                    continue
                typ = w["type"]
                widget = w["widget"]
                if typ == "color":
                    opt["default"] = "#" + widget.value()
                elif typ == "select":
                    opt["default"] = widget.currentData() if isinstance(widget, QComboBox) \
                        else widget.text()
                elif typ == "number":
                    opt["default"] = (float(widget.value())
                                      if isinstance(widget, QDoubleSpinBox)
                                      else int(widget.value()))
                elif typ in ("switch", "bool", "boolean"):
                    opt["default"] = bool(widget.isChecked())
                else:
                    opt["default"] = widget.text()
        return meta, params

    # ---- 保存 / 预览 ----
    def _save(self):
        if not self.name_edit.text().strip():
            self.page.mw.toast("主题名称不能为空", "error")
            return
        self._preview_timer.stop()
        meta, params = self._collect_meta()
        try:
            meta["id"] = theme_id_from_name(meta.get("name"))
        except ValueError as exc:
            self.page.mw.toast(str(exc), "error")
            return
        meta["name"] = meta["id"]
        source_id = str(self.orig.get("id") or "")
        compare_source = "" if self.save_as_new else source_id
        overwrite = theme_name_conflicts(self.page, meta["id"], compare_source)
        if not confirm_theme_overwrite(self.page, meta["id"], compare_source):
            return
        # 先等在途的临时主题配置提交完成，再选中正式主题，避免旧回调反向覆盖正式选择。
        if self._preview_sending:
            self._pending_save = (meta, params, source_id, overwrite)
            return
        self._perform_save(meta, params, source_id, overwrite)

    def _perform_save(self, meta, params, source_id=None, overwrite=False):
        self._preview_closing = True
        self._preview_keep = True
        self._saved_id = meta["id"]
        css = build_theme_css(params)
        try:
            write_theme_files(meta["id"], meta, css, self._bg_src, source_id=source_id)
        except OSError as e:
            # 未能落盘时仍停留在可继续编辑的实时预览状态；取消会正确恢复原主题。
            self._preview_closing = False
            self._preview_keep = False
            self.page.mw.toast("主题文件写入失败：%s" % e, "error")
            return
        save_theme_api(self.page.api, meta, source_id=source_id, overwrite=overwrite,
                       on_result=self._on_saved)

    def _on_saved(self, res, err):
        if err:
            # 保存 API 失败后不要把临时主题当作正式主题保留，否则关闭窗口会遗留一个已被删除的主题 ID；允许用户修正后重试或取消恢复。
            self._preview_closing = False
            self._preview_keep = False
            self.page.mw.toast("保存失败：%s" % err, "error")
            return
        if self.save_as_new:
            self.page.mw.toast("已另存为新主题并启用", "ok")
        else:
            self.page.mw.toast("主题已保存", "ok")
        def selected(_res, _select_err):
            if _select_err:
                self._preview_closing = False
                self._preview_keep = False
                return
            self._cleanup_live_preview()
            self.page.refresh()
            self.accept()
        self.page.select_theme({"id": self._saved_id or self.orig.get("id")}, silent=True,
                               on_result=selected)

    def _preview(self):
        self._apply_live_preview()
        QDesktopServices.openUrl(QUrl("http://127.0.0.1:%d/stage" % self.page.port))
        self.page.mw.toast("已打开舞台预览；继续编辑会实时同步，取消将恢复原主题", "ok")


class ThemeStageEditorDialog(QDialog):
    # 独立的完整舞台主题编辑器。
    #
    # 编辑区复用「点歌板外观」的全部控件，主题会保存标题、公告文字及所有舞台外观设置。草稿只写入临时主题目录，预览运行在独立本机端口，绝不改动直播中正在使用的配置。

    def __init__(self, page, meta=None, is_new=False, base_config=None,
                 allow_overwrite=False):
        super().__init__(page.mw)
        self.page = page
        self.orig = copy.deepcopy(meta or {})
        self.is_new = bool(is_new or not self.orig.get("id"))
        # “保存主题”入口可选择已有主题作为写入目标；普通的新建/编辑入口维持原来的单行名称输入，避免误把编辑操作变成覆盖操作。
        self._allow_overwrite = bool(allow_overwrite)
        self._new_theme_template = copy.deepcopy(self.orig)
        self._selected_existing_theme = None
        self._name_syncing = False
        self._preview_id = "__appearance_preview_" + secrets.token_hex(6)
        self._preview_session_id = None
        self._preview_port = None
        self._preview_starting = False
        self._closing = False
        self._saving = False
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self._sync_preview)
        source_cfg = base_config if isinstance(base_config, dict) else getattr(page, "_cfg", {}) or {}
        self._appearance_cfg = appearance_for_editor(copy.deepcopy(source_cfg), self.orig.get("appearance"))
        title = "新建舞台主题" if self.is_new else "编辑舞台主题"
        self.setWindowTitle(title)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        intro = QLabel("主题会保存完整舞台状态：标题、公告文字、布局、条目、序号、状态条、滚动和背景。点歌规则、队列及登录状态不会写入主题。", self)
        intro.setObjectName("hint")
        intro.setWordWrap(True)
        outer.addWidget(intro)

        info = Card(self, shadow=False)
        info_lay = QHBoxLayout(info)
        info_lay.setContentsMargins(12, 10, 12, 10)
        info_lay.setSpacing(8)
        if self._allow_overwrite:
            self.name_edit = QComboBox(info)
            self.name_edit.setEditable(True)
            self.name_edit.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            self.name_edit.setPlaceholderText("输入新主题名称，或选择已有主题覆盖")
            self.name_edit.setToolTip("输入名称会新建主题；从列表选择主题会覆盖保存该主题。")
            self.name_edit.currentIndexChanged.connect(self._on_existing_theme_selected)
            self.name_edit.currentTextChanged.connect(self._on_theme_name_changed)
            self._set_existing_themes(getattr(page, "_themes", None))
            # 设置页可以在“皮肤”页尚未打开时直接进入保存主题；此时主动拉取列表，保证下拉框不会因页面加载顺序而为空。
            page.api.get("/api/theme/list", on_result=self._load_existing_themes)
        else:
            self.name_edit = QLineEdit(str(self.orig.get("name") or ""), info)
            self.name_edit.setPlaceholderText("主题名称（必填）")
        info_lay.addWidget(QLabel("名称", info))
        info_lay.addWidget(self.name_edit, 2)
        self.author_edit = QLineEdit(str(self.orig.get("author") or ""), info)
        self.author_edit.setPlaceholderText("作者（可选）")
        info_lay.addWidget(QLabel("作者", info))
        info_lay.addWidget(self.author_edit, 1)
        self.version_edit = QLineEdit(str(self.orig.get("version") or "v1"), info)
        self.version_edit.setPlaceholderText("版本")
        self.version_edit.setMaximumWidth(100)
        info_lay.addWidget(QLabel("版本", info))
        info_lay.addWidget(self.version_edit)
        outer.addWidget(info)
        desc_row = QHBoxLayout()
        desc_row.addWidget(QLabel("简介", self))
        self.desc_edit = QLineEdit(str(self.orig.get("description") or ""), self)
        self.desc_edit.setPlaceholderText("主题说明（可选）")
        desc_row.addWidget(self.desc_edit, 1)
        outer.addLayout(desc_row)

        # 延迟导入，避免 pages 包初始化时 ThemePage/SettingsPage 相互导入。
        from .settings_page import SettingsPage
        self.editor = SettingsPage(page.mw, appearance_only=True,
                                   local_config=self._appearance_cfg,
                                   on_appearance_changed=self._on_appearance_changed,
                                   include_stage_content=True)
        outer.addWidget(self.editor, 1)

        buttons = QHBoxLayout()
        preview = btn("打开独立预览", "ghost", self)
        preview.clicked.connect(self._preview)
        buttons.addWidget(preview)
        buttons.addStretch(1)
        cancel = btn("取消", "ghost", self)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = btn("保存主题并使用", "primary", self)
        save.clicked.connect(self._save)
        buttons.addWidget(save)
        outer.addLayout(buttons)

        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            self.resize(min(1120, available.width() - 40), min(820, available.height() - 40))
        else:
            self.resize(1040, 760)

    def _on_appearance_changed(self, cfg):
        self._appearance_cfg = copy.deepcopy(cfg)
        if self._preview_session_id and not self._closing:
            self._preview_timer.start()

    def _theme_name(self):
        if isinstance(self.name_edit, QComboBox):
            return self.name_edit.currentText().strip()
        return self.name_edit.text().strip()

    def _load_existing_themes(self, res, err):
        if not err:
            self._set_existing_themes(res)

    def _set_existing_themes(self, themes):
        # 填充“保存主题”入口的可编辑下拉框；默认主题不是可覆盖对象。
        if not self._allow_overwrite or not isinstance(self.name_edit, QComboBox):
            return
        typed_name = self._theme_name()
        seen = set()
        self._name_syncing = True
        self.name_edit.clear()
        for theme_meta in themes or []:
            if not isinstance(theme_meta, dict):
                continue
            theme_id = str(theme_meta.get("id") or "").strip()
            if (not theme_id or theme_id.lower() == "default" or theme_meta.get("is_default")
                    or theme_id in seen):
                continue
            seen.add(theme_id)
            name = str(theme_meta.get("name") or theme_id).strip()
            self.name_edit.addItem(name, copy.deepcopy(theme_meta))
        self.name_edit.setCurrentIndex(-1)
        self.name_edit.setEditText(typed_name)
        self._name_syncing = False

    def _on_existing_theme_selected(self, index):
        if not self._allow_overwrite or self._name_syncing or index < 0:
            return
        theme_meta = self.name_edit.itemData(index)
        if not isinstance(theme_meta, dict) or not theme_meta.get("id"):
            return
        # 覆盖时复用目标主题的元数据和 ID，但舞台快照继续使用当前设置页的内容，正是“将当前舞台保存覆盖到该主题”的语义。
        self._selected_existing_theme = copy.deepcopy(theme_meta)
        self.orig = copy.deepcopy(theme_meta)
        self.is_new = False
        self._name_syncing = True
        self.name_edit.setEditText(str(theme_meta.get("name") or ""))
        self.author_edit.setText(str(theme_meta.get("author") or ""))
        self.version_edit.setText(str(theme_meta.get("version") or "v1"))
        self.desc_edit.setText(str(theme_meta.get("description") or ""))
        self._name_syncing = False

    def _on_theme_name_changed(self, value):
        # 用户从下拉框选中后又直接改名，明确回到“新建主题”语义，不能沿用已选择主题的 ID 而意外覆盖。
        if (not self._allow_overwrite or self._name_syncing
                or not self._selected_existing_theme):
            return
        if value.strip() != str(self._selected_existing_theme.get("name") or "").strip():
            self.orig = copy.deepcopy(self._new_theme_template)
            self.is_new = True
            self._selected_existing_theme = None

    def _collect_meta(self):
        meta = copy.deepcopy(self.orig) if self.orig else blank_theme_meta("")
        meta.setdefault("protocol", 1)
        meta.setdefault("options", [])
        meta.setdefault("thirdPartyCopyrights", [])
        meta.pop("_temporary", None)
        meta["id"] = theme_id_from_name(self._theme_name())
        meta["name"] = meta["id"]
        meta["author"] = self.author_edit.text().strip()
        meta["version"] = self.version_edit.text().strip() or "v1"
        meta["description"] = self.desc_edit.text().strip()
        meta["appearance"] = snapshot_from_config(self._appearance_cfg)
        return meta

    def _preview(self):
        try:
            meta = self._collect_meta()
        except ValueError as exc:
            self.page.mw.toast(str(exc), "error")
            return
        if self._preview_session_id:
            self._sync_preview()
            self._open_preview_browser()
            return
        if self._preview_starting:
            return
        self._preview_starting = True

        def started(res, err):
            self._preview_starting = False
            if err or not isinstance(res, dict):
                self.page.mw.toast("独立预览启动失败：%s" % (err or "未知错误"), "error")
                return
            session_id = str(res.get("session_id") or "")
            try:
                port = int(res.get("port"))
            except (TypeError, ValueError):
                port = 0
            if not session_id or not (1 <= port <= 65535):
                self.page.mw.toast("独立预览启动失败：服务返回无效端口", "error")
                return
            if self._closing:
                self.page.api.post("/api/theme/preview/close", {"session_id": session_id})
                return
            self._preview_session_id = session_id
            self._preview_port = port
            self._sync_preview()
            self._open_preview_browser()

        self.page.api.post("/api/theme/preview/start", {}, on_result=started)

    def _open_preview_browser(self):
        if not self._preview_port:
            return
        QDesktopServices.openUrl(QUrl("http://127.0.0.1:%d/stage?theme_preview=%s" %
                                      (self._preview_port, quote(str(self._preview_id), safe=""))))
        self.page.mw.toast("已打开独立主题预览；编辑内容会自动同步", "ok")

    def _sync_preview(self):
        if not self._preview_session_id or self._closing:
            return
        try:
            meta = self._collect_meta()
        except ValueError:
            return
        try:
            meta["preview_revision"] = time.time_ns()
            write_appearance_preview(self._preview_id, self.orig.get("id"), meta)
        except OSError as exc:
            self.page.mw.toast("预览文件写入失败：%s" % exc, "error")

    def _save(self):
        if self._closing or self._saving:
            return
        try:
            meta = self._collect_meta()
        except ValueError as exc:
            self.page.mw.toast(str(exc), "error")
            return
        source_id = str(self.orig.get("id") or "")
        compare_source = "" if self.is_new else source_id
        overwrite = theme_name_conflicts(self.page, meta["id"], compare_source)
        if not confirm_theme_overwrite(self.page, meta["id"], compare_source):
            return
        if self.is_new:
            if overwrite:
                # 用户已确认覆盖同名主题；以目标目录作为 API 的保存来源。
                source_id = meta["id"]
            else:
                try:
                    ensure_new_appearance_theme(meta)
                except OSError as exc:
                    self.page.mw.toast("新建主题失败：%s" % exc, "error")
                    return
                source_id = meta["id"]
        try:
            materialize_theme_background(meta, source_id=source_id)
        except OSError as exc:
            self.page.mw.toast("主题背景图片保存失败：%s" % exc, "error")
            return
        self._saving = True

        def done(_res, err):
            if err:
                self._saving = False
                self.page.mw.toast("保存失败：%s" % err, "error")
                return
            self.page.select_theme(meta, silent=True, on_result=self._on_selected)

        save_theme_api(self.page.api, meta, source_id=source_id, overwrite=overwrite,
                       on_result=done)

    def _on_selected(self, _res, err):
        if err:
            self._saving = False
            return
        self.page.mw.toast("舞台主题已保存并使用", "ok")
        self._closing = True
        self._close_preview(self._finish_saved)

    def _finish_saved(self):
        self.page.refresh()
        super().accept()

    def _close_preview(self, done=None):
        self._preview_timer.stop()
        session_id = self._preview_session_id
        self._preview_session_id = None
        self._preview_port = None

        def finished(_res=None, _err=None):
            self._cleanup_preview()
            if done:
                done()

        if session_id:
            self.page.api.post("/api/theme/preview/close", {"session_id": session_id},
                               on_result=finished)
        else:
            finished()

    def _cleanup_preview(self):
        remove_temporary_theme(self._preview_id)

    def reject(self):
        if self._closing:
            return
        if self._saving:
            self.page.mw.toast("主题正在保存，请稍候", "warn")
            return
        self._closing = True
        self._close_preview(self._finish_reject)

    def _finish_reject(self):
        super().reject()


class ThemePage(Page):
    title = "皮肤"

    def build(self):
        # 一次刷新要并行取得主题列表和当前配置。两项回调先后抵达时只在数据齐全后重建一次卡片，避免图片预览与 FlowLayout 在同一次进入页面时反复排版。
        self._refresh_token = 0
        self._refresh_pending = set()
        wrap = QWidget(self)
        h = QHBoxLayout(wrap)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        self.layout_body.addWidget(wrap, 1)

        # ---- 左侧：主题卡片 ----
        left = QVBoxLayout()
        left.setSpacing(8)
        self.tip = QLabel("主题列表加载失败；仍可使用默认样式或本地自定义主题", self)
        self.tip.setStyleSheet(
            "color:#B45309;font-size:13px;background:#FFFBEB;"
            "border:1px solid #FDE68A;border-radius:10px;padding:8px 12px;")
        self.tip.hide()  # 仅在主题列表拉取失败（服务不可达）时提示
        left.addWidget(self.tip)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.cards_host = QWidget()
        # 固定 360px 资料卡由流式布局自动换行：宽屏多列、小屏单列，不再被超长主题名撑成整行。
        self.grid = FlowLayout(self.cards_host, margin=4, h_spacing=12, v_spacing=12)
        self.scroll.setWidget(self.cards_host)
        left.addWidget(self.scroll, 1)
        tools = FlowLayout(margin=0, h_spacing=10, v_spacing=8)
        new_btn = btn("新建主题", "primary", self)
        new_btn.clicked.connect(self._new_theme)
        tools.addWidget(new_btn)
        open_shared = btn("打开主题文件夹", "ghost", self)
        open_shared.clicked.connect(self._open_shared)
        tools.addWidget(open_shared)
        restore = btn("恢复默认样式", "ghost", self)
        restore.clicked.connect(self._restore_default)
        tools.addWidget(restore)
        left.addLayout(tools)
        h.addLayout(left, 1)

        # ---- 右侧：OBS 浏览器源 ----
        side = Card(self)
        side.setFixedWidth(240)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(18, 16, 18, 16)
        sv.setSpacing(12)
        title = QLabel("OBS 浏览器源", side)
        title.setObjectName("cardTitle")
        sv.addWidget(title)
        hint = QLabel("在默认浏览器中打开舞台预览", side)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        sv.addWidget(hint)
        for path, label in (("/stage", "打开 /stage"),):
            row = QHBoxLayout()
            row.setSpacing(8)
            open_btn = btn(label, "primary", side)
            open_btn.clicked.connect(lambda _, p=path: self._open_preview(p))
            row.addWidget(open_btn, 1)
            copy_btn = btn("复制", "ghost mini", side)
            copy_btn.setToolTip("复制 OBS 浏览器源完整 URL")
            copy_btn.clicked.connect(lambda _, p=path: self._copy_source(p))
            row.addWidget(copy_btn)
            sv.addLayout(row)
        self.url_label = QLabel("", side)
        self.url_label.setObjectName("hint")
        self.url_label.setWordWrap(True)
        self.url_label.setStyleSheet("font-family:Consolas;font-size:13px;color:#4F46E5;")
        self.url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sv.addWidget(self.url_label)
        sv.addStretch(1)
        h.addWidget(side, 0, Qt.AlignmentFlag.AlignTop)
        self._update_urls()

    # ================= 数据 =================
    def refresh(self):
        self._refresh_token += 1
        token = self._refresh_token
        self._refresh_pending = {"themes", "config"}
        self.api.get("/api/theme/list",
                     on_result=lambda res, err: self._on_themes(res, err, token))
        self.api.get("/api/config",
                     on_result=lambda res, err: self._on_config(res, err, token))

    def _finish_refresh_part(self, part, token):
        if token != self._refresh_token:
            return
        self._refresh_pending.discard(part)
        if not self._refresh_pending:
            self._render_cards()

    def _on_themes(self, res, err, token):
        if token != self._refresh_token:
            return
        if err:
            self.api_error(err)
            self.tip.show()  # 服务不可达：提示无法加载主题
            self._finish_refresh_part("themes", token)
            return
        self.api_ok()
        self.tip.hide()
        self._themes = res or []
        self._finish_refresh_part("themes", token)

    def _on_config(self, res, err, token):
        if token != self._refresh_token:
            return
        if err:
            self._finish_refresh_part("config", token)
            return
        self._cfg = res.get("config") or {}
        self._finish_refresh_part("config", token)

    def _render_cards(self):
        if not hasattr(self, "_themes") or not hasattr(self, "_cfg"):
            return
        while self.grid.count():
            item = self.grid.takeAt(0)
            w = item.widget()
            if w:
                w.hide()          # 立即隐藏，避免 deleteLater 前残留双选中卡
                w.deleteLater()
        cfg = self._cfg
        use = bool(cfg.get("style_use_theme"))
        theme_id = cfg.get("style_theme_id")
        self._cards = []
        none_card = ThemeCard(self, None)
        none_card.set_selected(not use)
        self._cards.append(none_card)
        self.grid.addWidget(none_card)
        for t in self._themes:
            card = ThemeCard(self, t)
            card.set_selected(use and (t.get("id") == theme_id))
            self._cards.append(card)
            self.grid.addWidget(card)
        if not self._themes:
            empty = EmptyState("暂无主题", "🎨", "打开主题文件夹", self._open_shared,
                               self.cards_host)
            self.grid.addWidget(empty)

    # ================= 操作 =================
    def select_theme(self, meta, silent=False, on_result=None):
        def mutate(cfg):
            if meta is None:
                cfg["style_use_theme"] = False
            else:
                apply_snapshot(cfg, meta.get("appearance"))
                cfg["style_use_theme"] = True
                cfg["style_theme_id"] = meta.get("id")
            cfg["style_theme_revision"] = time.time_ns()

        name = "不使用主题" if meta is None else (meta.get("name") or "该主题")

        def cb(res, err):
            if err:
                self.api_error(err)
                if on_result:
                    on_result(None, err)
                return
            self._cfg = (res or {}).get("config") or getattr(self, "_cfg", None)
            if not silent:
                self.mw.toast("已使用主题：%s" % name, "ok")
            self._render_cards()
            if on_result:
                on_result(res, None)
        self.api.update_config(mutate, cb)

    def _new_theme(self):
        ThemeStageEditorDialog(self, blank_theme_meta(""), is_new=True).exec()

    def open_save_current_theme(self, current_cfg):
        # 设置页的“保存主题”入口：支持新建或覆盖已有非默认主题。
        ThemeStageEditorDialog(self, blank_theme_meta(""), is_new=True,
                                base_config=current_cfg, allow_overwrite=True).exec()

    def open_theme_editor(self, meta):
        ThemeStageEditorDialog(self, meta).exec()

    def open_default_style_editor(self):
        # 把当前默认舞台状态另存为完整主题，不改动当前配置。
        meta = blank_theme_meta("默认外观副本")
        ThemeStageEditorDialog(self, meta, is_new=True).exec()

    def _restore_default(self):
        if not confirm(self.mw, "恢复为默认样式？", "恢复默认样式",
                       info="将取消当前主题"):
            return

        def mutate(cfg):
            cfg["style_use_theme"] = False
            cfg["style_theme_id"] = None

        def cb(res, err):
            if err:
                self.api_error(err)
                return
            self._cfg = (res or {}).get("config") or getattr(self, "_cfg", None)
            self.mw.toast("已恢复默认样式", "ok")
            self._render_cards()
        self.api.update_config(mutate, cb)

    def preview_theme(self, meta):
        # 在独立浏览器页预览指定主题，不改变当前直播主题或外观配置。
        if meta is None or not meta.get("id"):
            self.mw.toast("该主题不可预览", "error")
            return
        if not hasattr(self, "_cfg"):
            self.mw.toast("配置加载中，请稍后再试", "error")
            return
        QDesktopServices.openUrl(QUrl("http://127.0.0.1:%d/stage?theme_preview=%s" %
                                      (self.port, quote(str(meta.get("id") or ""), safe=""))))
        self.mw.toast("已打开独立主题预览，当前直播主题未改变", "ok")

    def _open_shared(self):
        self.api.get("/api/util/theme/shared", on_result=self._on_tool)

    def _open_builtin(self):
        self.api.get("/api/util/theme/builtin", on_result=self._on_tool)

    def _on_tool(self, res, err):
        if err:
            self.api_error(err)
            return
        self.mw.toast("已打开主题文件夹", "ok")

    def _update_urls(self):
        if hasattr(self, "url_label"):
            self.url_label.setText("http://127.0.0.1:%d/stage" % self.port)

    def _preview_url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def _open_preview(self, path):
        self.mw.toast("正在打开浏览器预览，OBS 浏览器源请刷新缓存", "ok")
        QDesktopServices.openUrl(QUrl(self._preview_url(path)))

    def _copy_source(self, path):
        from ..widgets import copy_text
        copy_text(self._preview_url(path))
        self.mw.toast("复制成功，请复制进浏览器源地址栏，并刷新缓存", "ok")
