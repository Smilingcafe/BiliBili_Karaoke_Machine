# 设置页：左侧分区导航 + 右侧滚动表单，改动 2s 防抖自动保存。
import copy
import json
import logging
from datetime import datetime, timedelta

from PySide6.QtCore import QDateTime, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDateTimeEdit, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea,
    QStackedWidget, QTableWidget, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget, QHeaderView,
)

from .. import theme
from ..appearance import is_appearance_key, save_background_image
from ..widgets import (Card, ColorButton, Switch, UndoShortcutFilter, WheelSafeComboBox, WheelSafeDoubleSpinBox, WheelSafeSlider,
                       WheelSafeSpinBox, btn, confirm, copy_text, input_unit, text_undo_available)
from app import db
from app.config import APP_VERSION
from . import Page

GRADE_KEYS = {
    "normal": "disable_normal_switch", "jz": "disable_guard_jz_switch",
    "td": "disable_guard_td_switch", "zd": "disable_guard_zd_switch",
}
GRADE_CAPTION = {"normal": "普通观众", "jz": "舰长", "td": "提督", "zd": "总督"}
GRADE_ORDER = ["jz", "td", "zd", "normal"]


def _fmt(s):
    if not s:
        return "-"
    return str(s).replace("T", " ")[:16]


class SettingsPage(Page):
    title = "设置"
    # / 点歌板外观 / 黑名单 / 直播间 / 关于
    NAV = ["点歌规则", "冷却时间", "排序优先级", "特殊功能", "点歌板外观",
           "黑名单", "直播间", "关于"]

    def __init__(self, mw, appearance_only=False, local_config=None, on_appearance_changed=None,
                 include_stage_content=False):
        # 属性先行初始化：super().__init__ 会立刻调用 build()（基类约定），而 build 现在会立即 _build_sections() 渲染控件（避免当 API 未就绪时右侧空白）
        self._appearance_only = bool(appearance_only)
        # 独立主题编辑器需要连同标题、公告文案一起编辑；普通的外观编辑页仍直接编辑当前舞台配置。
        self._include_stage_content = bool(include_stage_content)
        self._appearance_changed = on_appearance_changed
        self.cfg = copy.deepcopy(local_config) if isinstance(local_config, dict) else None
        self._cfg_raw = (json.dumps(self.cfg, sort_keys=True, ensure_ascii=False)
                         if self.cfg is not None else None)
        self._busy = False
        self._built = False
        self._room_id = None
        self._dirty = set()
        self._put_seq = {}
        # 设置页只保留本次打开期间的操作历史。记录到配置键一级，既不会误伤队列/点歌数据，也能准确还原冷却、规则、外观等任意设置分区的嵌套项。
        self._appearance_undo_stack = []
        self._appearance_undo_busy = False
        self._appearance_undo_group_key = None
        self._appearance_wheel_group_key = None
        self._textstyle_size_widgets = {}
        super().__init__(mw)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(2000)
        self._save_timer.timeout.connect(self._save)
        # 一次滚轮常会带来多次 valueChanged；停止 0.7 秒才结束这一组，Ctrl+Z 因而只回到滚动前的数值，不会被中间值占满。
        self._appearance_wheel_group_timer = QTimer(self)
        self._appearance_wheel_group_timer.setSingleShot(True)
        self._appearance_wheel_group_timer.setInterval(700)
        self._appearance_wheel_group_timer.timeout.connect(
            lambda: setattr(self, "_appearance_wheel_group_key", None))
        if not self._appearance_only:
            mw.room_changed.connect(self._on_room_changed)
        # 独立主题编辑器也需要局部撤销；过滤器只在当前可见/激活的设置页捕捉，不会写回正在直播的其他配置。
        self._appearance_undo_shortcut_filter = UndoShortcutFilter(
            self, self._undo_appearance_from_shortcut, self._settings_page_active)

    # ================= UI 骨架 =================
    def build(self):
        if self._appearance_only:
            self._build_appearance_editor()
            return
        wrap = QWidget(self)
        h = QHBoxLayout(wrap)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        left_column = QWidget(wrap)
        left_column.setFixedWidth(154)
        left_column_layout = QVBoxLayout(left_column)
        left_column_layout.setContentsMargins(0, 0, 0, 0)
        left_column_layout.setSpacing(10)
        left = Card(left_column, shadow=False)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(10, 12, 10, 10)
        lv.setSpacing(6)
        # 左导航：QPushButton 组（与侧栏导航一致的胶囊按钮；无 QListWidget sizeHint黑洞导致的行空缺，切换稳定、悬停高对比）
        nav_box = QWidget(left)
        nv = QVBoxLayout(nav_box)
        nv.setContentsMargins(4, 6, 4, 6)
        nv.setSpacing(4)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav = []
        for name in self.NAV:
            b = QPushButton(name, left)
            b.setObjectName("secNavBtn")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.nav_group.addButton(b)
            self.nav.append(b)
            nv.addWidget(b)
        nv.addStretch(1)
        lv.addWidget(nav_box, 0)
        for i, b in enumerate(self.nav):
            b.clicked.connect(lambda _c, idx=i: self._on_nav(idx))
        self.save_theme_button = btn("保存主题", "primary", left_column)
        self.save_theme_button.clicked.connect(self._open_save_theme_editor)
        left_column_layout.addWidget(left, 0)
        left_column_layout.addWidget(self.save_theme_button, 0)
        left_column_layout.addStretch(1)
        h.addWidget(left_column, 0, Qt.AlignmentFlag.AlignTop)
        # 外层无滚动区：每个分区页自带 QScrollArea（内容不超高时无滚动条，超高时才滚动）
        self.stack = QStackedWidget()
        self.stack.setMinimumWidth(420)
        h.addWidget(self.stack, 1)
        self.layout_body.addWidget(wrap, 1)
        # 首屏立即渲染全部分区（控件用默认值；/api/config 到位后 _on_config 重建刷新）：
        # 避免首次进设置页/服务未就绪时右侧完全空白（用户反馈的「切换不同步」根因）
        self._build_sections()

    def _build_appearance_editor(self):
        # 供独立主题编辑器复用的完整舞台编辑区，不写入全局配置。
        page = QScrollArea(self)
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(page)
        v = QVBoxLayout(content)
        v.setContentsMargins(4, 4, 8, 4)
        v.setSpacing(12)
        self._build_style(v)
        v.addStretch(1)
        page.setWidget(content)
        self._appearance_scroll = page
        self.layout_body.addWidget(page, 1)
        self._built = True

    def _rebuild_appearance_editor(self):
        # 局部撤销后重建隔离编辑器，确保复杂控件与公告列表同步回显。
        while self.layout_body.count():
            item = self.layout_body.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._build_appearance_editor()

    def _on_nav(self, idx):
        if idx < 0 or idx >= self.stack.count():
            return
        self.stack.setCurrentIndex(idx)
        self.nav[idx].setChecked(True)
        # 切换分区：滚动位置回到顶部（不居中、不残留上一下拉位置）
        w = self.stack.currentWidget()
        if w is not None:
            sb = w.verticalScrollBar()
            sb.setValue(0)
        section = self.NAV[idx]
        if section == "黑名单":
            self._refresh_blacklist()
        self._sync_watch_timer()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._appearance_only:
            QTimer.singleShot(0, self._sync_watch_timer)

    def hideEvent(self, event):
        if hasattr(self, "_watch_timer"):
            self._watch_timer.stop()
        super().hideEvent(event)

    def focus_appearance_section(self):
        # 供皮肤页跳转到正常的全局外观设置，而非打开主题编辑弹窗。
        if not self._appearance_only:
            self._on_nav(self.NAV.index("点歌板外观"))

    def _open_save_theme_editor(self):
        # 从设置页直接创建完整舞台主题。
        if not isinstance(self.cfg, dict):
            self.mw.toast("设置仍在加载，请稍后再试", "warn")
            return
        self.mw.theme_page.open_save_current_theme(copy.deepcopy(self.cfg))

    def _appearance_tab_active(self):
        return (not self._appearance_only and hasattr(self, "stack")
                and self.stack.currentIndex() == self.NAV.index("点歌板外观")
                and getattr(self.mw, "stack", None) is not None
                and self.mw.stack.currentWidget() is self)

    def _settings_page_active(self):
        # 设置页在主窗口中可见时，任意分区均可使用设置撤销。
        if self._appearance_only:
            return True
        return (not self._appearance_only and hasattr(self, "stack")
                and getattr(self.mw, "stack", None) is not None
                and self.mw.stack.currentWidget() is self)

    def _config_entry(self, keys):
        # 返回配置键当前值，连同「该键本来是否存在」用于可逆撤销。
        node = self.cfg
        for key in keys[:-1]:
            if not isinstance(node, dict) or key not in node:
                return False, None
            node = node[key]
        if not isinstance(node, dict) or keys[-1] not in node:
            return False, None
        return True, copy.deepcopy(node[keys[-1]])

    @staticmethod
    def _write_config_entry(cfg, keys, exists, value):
        node = cfg
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        if exists:
            node[keys[-1]] = copy.deepcopy(value)
        else:
            node.pop(keys[-1], None)

    def _track_appearance_change(self, keys, exists, value):
        if not keys:
            return
        # 拖动一个滑块属于一次编辑，而不是几十次像素级的改动；松手后再调另一项会自然形成新的撤销步骤。
        if ((self._appearance_undo_group_key == tuple(keys)
             or self._appearance_wheel_group_key == tuple(keys))
                and self._appearance_undo_stack
                and self._appearance_undo_stack[-1][0] == tuple(keys)):
            return
        self._appearance_undo_stack.append((tuple(keys), exists, copy.deepcopy(value)))
        # 防止长时间拖动数值控件使历史无限增长；保留足够的近期编辑步骤。
        del self._appearance_undo_stack[:-20]
        self._sync_appearance_undo_button()

    def _begin_appearance_wheel_group(self, keys):
        # 将同一数值框连续滚轮调整合并为一个设置撤销步骤。
        if not self._settings_page_active():
            return
        self._appearance_wheel_group_key = tuple(keys)
        self._appearance_wheel_group_timer.start()

    def _bind_wheel_undo_group(self, widget, key):
        keys = key if isinstance(key, (tuple, list)) else (key,)
        widget._wheel_accepted_callback = lambda: self._begin_appearance_wheel_group(keys)

    def _sync_appearance_undo_button(self):
        button = getattr(self, "appearance_undo_button", None)
        if button is not None:
            button.setEnabled(bool(self._appearance_undo_stack) and not self._appearance_undo_busy)

    def _undo_appearance_from_shortcut(self):
        if not self._settings_page_active():
            return
        # 编辑文字时 Ctrl+Z 必须保留给 Qt 输入框自身，不抢走正常的文本撤销。
        focus = self.mw.focusWidget()
        if text_undo_available(focus):
            return
        self.undo_last_appearance_change()

    def undo_last_appearance_change(self):
        # 撤销一项已经自动保存的设置改动，并立即同步相关页面/舞台。
        if self._appearance_undo_busy or not self._appearance_undo_stack or not self.cfg:
            return
        keys, old_exists, old_value = self._appearance_undo_stack[-1]
        selected_idx = self.stack.currentIndex() if hasattr(self, "stack") else 0
        current_exists, current_value = self._config_entry(keys)
        self._appearance_undo_busy = True
        self._sync_appearance_undo_button()
        if self._appearance_only:
            self._write_config_entry(self.cfg, keys, old_exists, old_value)
            self._appearance_undo_stack.pop()
            self._appearance_undo_busy = False
            self._rebuild_appearance_editor()
            if self._appearance_changed:
                self._appearance_changed(copy.deepcopy(self.cfg))
            self.mw.toast("已撤销主题编辑中的上一步修改", "ok")
            self._sync_appearance_undo_button()
            return
        # 先更新本地快照，使随后到达的自动保存请求也会带上撤销后的值。
        self._write_config_entry(self.cfg, keys, old_exists, old_value)
        self._put_seq[keys] = self._put_seq.get(keys, 0) + 1
        undo_seq = self._put_seq[keys]
        self._dirty.add(keys)
        self._save_timer.stop()

        def mutate(cfg):
            self._write_config_entry(cfg, keys, old_exists, old_value)

        def done(res, err):
            self._appearance_undo_busy = False
            if err:
                # 服务端写入失败时复原控件所对应的本地状态，历史仍可再次尝试。
                self._write_config_entry(self.cfg, keys, current_exists, current_value)
                self.api_error(err)
            else:
                self._appearance_undo_stack.pop()
                self.cfg = (res or {}).get("config") or self.cfg
                self._cfg_raw = json.dumps(res or {"config": self.cfg}, sort_keys=True, ensure_ascii=False)
                if self._put_seq.get(keys, 0) == undo_seq:
                    self._dirty.discard(keys)
                # 让各类型控件立即回显旧值，并保留用户当前所在的设置分区。
                self._build_sections(selected_idx=selected_idx)
                self.mw.toast("已撤销上一步设置修改", "ok")
            self._sync_appearance_undo_button()

        self.api.update_config(mutate, done)

    # ================= 加载 / 保存 =================
    def refresh(self):
        if self._appearance_only:
            return
        if self._busy:
            return
        self._busy = True
        self.api.get("/api/config", on_result=self._on_config)
        if self._built:
            self._refresh_blacklist()

    def _on_config(self, res, err):
        self._busy = False
        if err:
            self.api_error(err)
            return
        self.api_ok()
        raw = json.dumps(res, sort_keys=True, ensure_ascii=False)
        if raw != self._cfg_raw:
            self._cfg_raw = raw
            self.cfg = res.get("config") or {}
            self._build_sections()

    def _get(self, key, default=None):
        keys = key if isinstance(key, (tuple, list)) else (key,)
        node = self.cfg
        for k in keys:
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node

    def _put(self, key, value):
        keys = key if isinstance(key, (tuple, list)) else (key,)
        existed, previous = self._config_entry(keys)
        if existed and previous == value:
            return
        self._track_appearance_change(keys, existed, previous)
        node = self.cfg
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = value
        kk = tuple(keys)
        self._put_seq[kk] = self._put_seq.get(kk, 0) + 1
        self._dirty.add(kk)
        if self._appearance_only:
            if self._appearance_changed:
                self._appearance_changed(copy.deepcopy(self.cfg))
            return
        # 正常的设置仍保持防抖；外观区以更短的防抖即时写回，方便 OBS 实时预览，同时避免文本输入的每一个字符都发起一次网络事务。
        if self._appearance_tab_active() and is_appearance_key(str(keys[0])):
            self._save_timer.start(250)
        else:
            self._schedule_save()

    def _schedule_save(self):
        self._save_timer.start()

    def _save(self):
        # 经 update_config 串行化事务写回：先取服务端最新配置，仅覆盖本会话改动过的键，避免与其它页面（如皮肤选择）的并发配置写入互相覆盖。
        if self._appearance_only or not self.cfg:
            return
        dirty = set(self._dirty)
        if not dirty:
            return
        self._save_serial = getattr(self, "_save_serial", 0) + 1
        serial = self._save_serial
        # 提交时快照改动值（深拷贝），避免 mutate 运行时读 self.cfg 时与并发事务的 done 回写（self.cfg = 响应）竞争导致丢键。
        import copy
        snapshot = {}
        seq_at_submit = {k: self._put_seq.get(k, 0) for k in dirty}
        for key in dirty:
            keys = key if isinstance(key, (tuple, list)) else (key,)
            src = self.cfg
            for k in keys:
                if not isinstance(src, dict) or k not in src:
                    src = None
                    break
                src = src[k]
            if src is not None:
                snapshot[key] = (tuple(keys), copy.deepcopy(src))

        def mutate(cfg):
            for keys, value in snapshot.values():
                node = cfg
                for k in keys[:-1]:
                    node = node.setdefault(k, {})
                node[keys[-1]] = value

        def done(res, err):
            if err:
                self.api_error(err)
                return
            if serial < getattr(self, "_save_applied_serial", 0):
                return
            self._save_applied_serial = serial
            # 仅清除提交后未被再次修改的键（同键连续保存时保留最新待保存标记）
            for k in list(dirty):
                if self._put_seq.get(k, 0) == seq_at_submit.get(k, 0):
                    self._dirty.discard(k)
            # 回包仅代表已提交的快照；保留此后产生的待保存输入，避免连续调整被旧响应回退。
            pending = [(keys, *self._config_entry(keys)) for keys in self._dirty]
            self.cfg = copy.deepcopy(res.get("config") or self.cfg)
            for keys, exists, value in pending:
                self._write_config_entry(self.cfg, keys, exists, value)
            self._cfg_raw = json.dumps({"config": self.cfg}, sort_keys=True, ensure_ascii=False)
        self.api.update_config(mutate, done)

    # ================= 控件构建辅助 =================
    def _card(self, title=None):
        c = Card(self)
        v = QVBoxLayout(c)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(8)
        if title:
            t = QLabel(title, c)
            t.setObjectName("cardTitle")
            v.addWidget(t)
        return c, v

    def _row(self, layout, caption, widget, hint=None, unit=""):
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel(caption, widget.parentWidget())
        lab.setFixedWidth(180)
        lab.setWordWrap(True)
        row.addWidget(lab)
        row.addWidget(widget)
        if unit:
            row.addWidget(input_unit(unit, widget.parentWidget()))
        row.addStretch(1)
        if hint:
            h = QLabel(hint, widget.parentWidget())
            h.setObjectName("hint")
            h.setWordWrap(True)
            row.addWidget(h)
        layout.addLayout(row)
        return widget

    def _toggle(self, layout, caption, key, default=False, on_change=None, hint=None):
        sw = Switch(caption)
        sw.setChecked(bool(self._get(key, default)))

        def handler(v, k=key):
            self._put(k, bool(v))
            if on_change:
                on_change()
        sw.toggled.connect(handler)
        if hint:
            row = QHBoxLayout()
            row.addWidget(sw)
            row.addStretch(1)
            note = QLabel(hint, sw)
            note.setObjectName("hint")
            row.addWidget(note)
            layout.addLayout(row)
        else:
            layout.addWidget(sw)
        return sw

    def _sc_tag_controls(self, layout, on_change=None):
        # 将 SC 开关与位置选择放进同一行，位置不会在列表中脱节。
        row = QHBoxLayout()
        row.setSpacing(10)
        sw = Switch("显示 SC 价格标签")
        sw.setChecked(bool(self._get("style_show_sc_tag", True)))
        def on_visible_changed(value):
            self._put("style_show_sc_tag", bool(value))
            if on_change:
                on_change()
        sw.toggled.connect(on_visible_changed)
        row.addWidget(sw)
        row.addWidget(QLabel("位置", sw.parentWidget()))
        cm = WheelSafeComboBox()
        options = [
            ("歌曲名称左侧", "song-left"),
            ("歌曲名称右侧", "song-right"),
            ("整条信息右侧", "item-right"),
        ]
        current = self._get("style_stage_sc_tag_position", "item-right")
        for label, value in options:
            cm.addItem(label, value)
            if value == current:
                cm.setCurrentIndex(cm.count() - 1)
        cm.currentIndexChanged.connect(
            lambda index: self._put("style_stage_sc_tag_position", cm.itemData(index)))
        row.addWidget(cm)
        row.addStretch(1)
        layout.addLayout(row)
        return sw, cm

    def _spin(self, layout, caption, key, lo, hi, default=0, on_change=None, hint=None, suffix=""):
        sp = WheelSafeSpinBox()
        sp.setRange(lo, hi)
        sp.setValue(int(self._get(key, default)))

        def handler(v, k=key):
            self._put(k, int(v))
            if on_change:
                on_change()
        self._bind_wheel_undo_group(sp, key)
        sp.valueChanged.connect(handler)
        return self._row(layout, caption, sp, hint, suffix)

    def _slider(self, layout, caption, key, lo, hi, default=0, suffix="", on_change=None, hint=None):
        # 外观连续值：滑块快速调节 + 数字框精确输入。
        #
        # 该控件只用于画面表现参数，不替代队列上限、冷却时长等需要明确离散输入的设置。拖动及连续滚轮过程都会被合并为一个 Ctrl+Z 撤销步骤。
        editor = QWidget(self)
        # 宽屏时不让滑轨横跨整张设置卡片；440px（含右侧数值框）对应约 340px的可拖动轨道，兼顾可操作性与表单的紧凑感。
        editor.setMaximumWidth(440)
        row = QHBoxLayout(editor)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        slider = WheelSafeSlider(Qt.Orientation.Horizontal, editor)
        slider.setObjectName("appearanceSlider")
        slider.setRange(int(lo), int(hi))
        slider.setValue(max(int(lo), min(int(hi), int(self._get(key, default) or 0))))
        row.addWidget(slider, 1)
        spin = WheelSafeSpinBox(editor)
        spin.setRange(int(lo), int(hi))
        spin.setValue(slider.value())
        spin.setFixedWidth(88)
        row.addWidget(spin)
        if suffix:
            row.addWidget(input_unit(suffix, editor))

        keys = key if isinstance(key, (tuple, list)) else (key,)

        def save(value):
            self._put(key, int(value))
            if on_change:
                on_change()

        def from_slider(value):
            spin.blockSignals(True)
            spin.setValue(int(value))
            spin.blockSignals(False)
            save(value)

        def from_spin(value):
            if slider.value() != int(value):
                slider.setValue(int(value))
            else:
                save(value)

        slider.sliderPressed.connect(lambda: setattr(self, "_appearance_undo_group_key", tuple(keys)))
        slider.sliderReleased.connect(lambda: setattr(self, "_appearance_undo_group_key", None))
        self._bind_wheel_undo_group(slider, keys)
        self._bind_wheel_undo_group(spin, keys)
        slider.valueChanged.connect(from_slider)
        spin.valueChanged.connect(from_spin)
        # 调用者需在背景类型等联动中整体禁用该编辑器，因此返回外层 QWidget。
        editor.slider = slider
        editor.spin = spin
        # _row 会在控件后追加 stretch，普通输入框正合适，但会把滑块压缩到sizeHint 宽度。这里让编辑器取得整行余量，数值框以外都留给滑轨。
        outer = QHBoxLayout()
        outer.setSpacing(8)
        label = QLabel(caption, editor)
        label.setFixedWidth(180)
        label.setWordWrap(True)
        outer.addWidget(label)
        outer.addWidget(editor, 1)
        if hint:
            note = QLabel(hint, editor)
            note.setObjectName("hint")
            note.setWordWrap(True)
            outer.addWidget(note)
        # 右侧弹性空白吸收宽屏余量，避免限宽滑块让布局把余量分散到标签与控件两侧。
        outer.addStretch()
        layout.addLayout(outer)
        return editor

    def _dspin(self, layout, caption, key, lo, hi, default=0.0, on_change=None):
        sp = WheelSafeDoubleSpinBox()
        sp.setRange(lo, hi)
        sp.setValue(float(self._get(key, default)))

        def handler(v, k=key):
            self._put(k, float(v))
            if on_change:
                on_change()
        self._bind_wheel_undo_group(sp, key)
        sp.valueChanged.connect(handler)
        return self._row(layout, caption, sp)

    def _duration(self, layout, caption, key, default_seconds, allow_days=False):
        # 秒制配置的天/时/分/秒编辑器。
        #
        # 普通/粉丝牌与单曲冷却允许以天跨日；大航海冷却按用户要求只显示时分秒，但小时可大于 23，避免已有较长配置被截断。
        try:
            total = max(0, int(self._get(key, default_seconds) or 0))
        except (TypeError, ValueError):
            total = int(default_seconds)
        days, remainder = divmod(total, 24 * 60 * 60)
        if allow_days:
            hours, remainder = divmod(remainder, 60 * 60)
        else:
            hours, remainder = divmod(total, 60 * 60)
            days = 0
        minutes, seconds = divmod(remainder, 60)

        row = QHBoxLayout()
        row.setSpacing(6)
        label = QLabel(caption, self)
        label.setFixedWidth(150)
        row.addWidget(label)
        fields = []

        def add_field(value, maximum, suffix, width):
            spin = WheelSafeSpinBox(self)
            spin.setRange(0, maximum)
            spin.setValue(value)
            spin.setFixedWidth(width)
            row.addWidget(spin)
            row.addWidget(input_unit(suffix.strip(), self))
            fields.append(spin)
            return spin

        if allow_days:
            day = add_field(days, 3650, " 天", 78)
        else:
            day = None
        hour = add_field(hours, 23 if allow_days else 9999, " 时", 70 if allow_days else 82)
        minute = add_field(minutes, 59, " 分", 70)
        second = add_field(seconds, 59, " 秒", 70)
        row.addStretch(1)

        def save_duration():
            value = hour.value() * 60 * 60 + minute.value() * 60 + second.value()
            if day is not None:
                value += day.value() * 24 * 60 * 60
            self._put(key, value)

        for field in fields:
            field.valueChanged.connect(lambda _value: save_duration())
        layout.addLayout(row)
        return fields

    def _line(self, layout, caption, key, default="", none_ok=False, on_change=None):
        ed = QLineEdit()
        val = self._get(key, default)
        ed.setText("" if val is None else str(val))

        def handler(v, k=key):
            self._put(k, (v.strip() or None) if none_ok else v)
            if on_change:
                on_change()
        ed.textChanged.connect(handler)
        return self._row(layout, caption, ed)

    def _color(self, layout, caption, key, default="6366F1"):
        cb = ColorButton(str(self._get(key, default)))
        cb.changed.connect(lambda v, k=key: self._put(k, v))
        return self._row(layout, caption, cb)

    def _combo(self, layout, caption, key, options, default=0, on_change=None):
        # options: [(label, value), ...]
        cm = WheelSafeComboBox()
        cur = self._get(key, default)
        for label, value in options:
            cm.addItem(str(label), value)
            if value == cur:
                cm.setCurrentIndex(cm.count() - 1)
        def handler(i, k=key):
            self._put(k, cm.itemData(i))
            if on_change:
                on_change()
        cm.currentIndexChanged.connect(handler)
        return self._row(layout, caption, cm)

    def _datetime(self, layout, caption, key, default="2024-01-01T00:00:00"):
        val = self._get(key, default) or default
        dt = QDateTimeEdit()
        dt.setDisplayFormat("yyyy-MM-ddTHH:mm:ss")
        dt.setCalendarPopup(True)
        parsed = QDateTime.fromString(val, "yyyy-MM-ddTHH:mm:ss")
        dt.setDateTime(parsed if parsed.isValid() else QDateTime.currentDateTime())
        dt.dateTimeChanged.connect(
            lambda v, k=key: self._put(k, v.toString("yyyy-MM-ddTHH:mm:ss")))
        return self._row(layout, caption, dt)

    def _textstyle_row(self, layout, caption, key, default_color="6366F1", default_size=18):
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel(caption, layout.parentWidget())
        lab.setFixedWidth(130)
        row.addWidget(lab)
        color = ColorButton(str(self._get((key, "color"), default_color)))
        color.changed.connect(lambda v, k=(key, "color"): self._put(k, v))
        row.addWidget(color)
        row.addWidget(QLabel("字号"))
        size = WheelSafeSpinBox()
        size.setRange(1, 999)
        size.setValue(int(self._get((key, "font_size"), default_size)))
        size.valueChanged.connect(lambda v, k=(key, "font_size"): self._put(k, int(v)))
        row.addWidget(size)
        row.addWidget(input_unit("px", size.parentWidget()))
        self._textstyle_size_widgets[key] = size
        row.addStretch(1)
        layout.addLayout(row)

    def _set_global_font_size(self, value):
        # 全局字号是所有舞台列表文字字号的主控。
        #
        # 改全局时把四个局部字号同步为同一数值；之后直接改某一行字号只写该行，不再依赖容易失效的「自定义字号」复选框。
        size = max(1, min(999, int(value)))
        self._put("style_font_size", size)
        for key in ("style_stage_song_name", "style_stage_index",
                    "style_stage_user_name", "style_stage_replaced_user_name"):
            self._put((key, "font_size"), size)
            # 保留该配置读取；渲染不依赖此开关，避免 false 值使局部字号失效。
            self._put((key, "custom_font_size"), False)
            widget = self._textstyle_size_widgets.get(key)
            if widget is not None:
                widget.blockSignals(True)
                widget.setValue(size)
                widget.blockSignals(False)

    def _section(self, title=None):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 4, 8, 4)
        v.setSpacing(12)
        page = QScrollArea(self.stack)
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setWidget(w)
        self.stack.addWidget(page)
        return v

    # ================= 分区构建 =================
    def _build_sections(self, selected_idx=None):
        if selected_idx is None:
            selected_idx = self.stack.currentIndex() if self.stack.count() else 0
        while self.stack.count():
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()

        for build in (self._build_rules, self._build_cooldown, self._build_sort,
                      self._build_special, self._build_style, self._build_blacklist,
                      self._build_room, self._build_about):
            v = self._section()
            build(v)
            # 尾部 stretch：注入所有卡片之后 → 卡片保持内容高度、紧凑顶排；
            # 避免 widgetResizable 把剩余空间均分到每张卡/每个控件（标题被拉高的"大空白"）
            v.addStretch(1)
        self._built = True
        self._on_nav(max(0, min(int(selected_idx), self.stack.count() - 1)))
        self._refresh_blacklist()

    def _build_rules(self, v):
        # ---- 规则摘要（随配置实时更新）----
        sc, slay = self._card("规则摘要")
        self.rule_summary = QLabel("", sc)
        self.rule_summary.setWordWrap(True)
        self.rule_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.rule_summary.setStyleSheet("color:#4B5563;font-size:13px;background:transparent;")
        slay.addWidget(self.rule_summary)
        self._update_rule_summary()
        v.addWidget(sc)

        c, lay = self._card("点歌规则")
        oc = self._update_rule_summary
        self._toggle(lay, "点歌总开关（允许观众点歌）", "pred_master", True, oc)
        self._toggle(lay, "SC 无视点歌总开关", "pred_superchat_ignore_master", False, oc)
        self._toggle(lay, "允许所有弹幕点歌", "pred_normal", False, oc)
        medal_row = QHBoxLayout()
        medal_row.setSpacing(6)
        medal_switch = Switch("允许有粉丝牌的观众点歌")
        medal_switch.setObjectName("predMedalSwitch")
        medal_switch.setChecked(bool(self._get("pred_medal", True)))
        medal_switch.toggled.connect(lambda value: (self._put("pred_medal", bool(value)), oc()))
        medal_row.addWidget(medal_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        medal_require_lit = QCheckBox("必须点亮", self)
        medal_require_lit.setObjectName("predMedalRequireLit")
        medal_require_lit.setToolTip("仅允许佩戴且已点亮当前直播间主播粉丝牌的观众通过粉丝牌资格")
        medal_require_lit.setChecked(bool(self._get("pred_medal_require_lit", True)))
        medal_require_lit.toggled.connect(lambda value: (self._put("pred_medal_require_lit", bool(value)), oc()))
        medal_row.addWidget(medal_require_lit, 0, Qt.AlignmentFlag.AlignVCenter)
        medal_row.addStretch(1)
        lay.addLayout(medal_row)
        self._spin(lay, "最低粉丝牌等级", "pred_medal_level_min", 1, 99, 1, oc)
        self._toggle(lay, "允许舰长点歌", "pred_guard_jz", True, oc)
        self._toggle(lay, "允许提督点歌", "pred_guard_td", True, oc)
        self._toggle(lay, "允许总督点歌", "pred_guard_zd", True, oc)
        self._toggle(lay, "大航海免粉丝牌", "pred_guard_skip_medal", True)
        self._toggle(lay, "允许 SC（醒目留言）点歌", "pred_superchat", True, oc)
        self._spin(lay, "最低 SC 金额", "pred_superchat_price_min", 1, 999999, 30, oc)
        self._toggle(lay, "SC 使用前缀", "pred_superchat_prefix", False)
        self._toggle(lay, "SC 无视队列及个人上限", "pred_superchat_skip_queue_max", True, oc)
        self._line(lay, "自定义点歌指令", "pred_prefix", "点歌", on_change=oc)
        self._toggle(lay, "点歌指令后需要空格", "pred_prefix_need_space", False)
        self._line(lay, "自定义取消点歌指令", "pred_cancel_command", "取消点歌",
                   none_ok=True, on_change=oc)
        cancel_hint = QLabel("留空 = “取消点歌”。该指令统一用于普通取消、指定歌名（指令 + 歌名）和按序号（指令 #序号）取消。", c)
        cancel_hint.setObjectName("hint")
        cancel_hint.setWordWrap(True)
        lay.addWidget(cancel_hint)
        self._spin(lay, "队列上限", "pred_queue_max", 1, 999, 30, oc)
        note = QLabel("启用置顶/置底状态条时，对应歌曲不计入队列上限；关闭后恢复正常计数。", c)
        note.setObjectName("hint")
        lay.addWidget(note)
        self._toggle(lay, "可重复点歌（替换）", "pred_enable_replace", True)
        self._toggle(lay, "SC 可替换", "pred_enable_replace_superchat", True)
        self._toggle(lay, "关联歌单歌曲", "pred_use_related_song", False)
        self._toggle(lay, "取消后保留顺序", "preserve_order_after_cancelled", False)
        v.addWidget(c)

        c2, lay2 = self._card("按等级停止")
        self._toggle(lay2, "启用按等级停止", ("stop_quest_by_paid_grade", "switch_mode"), False)
        g = "stop_quest_by_paid_grade"
        for grade in GRADE_ORDER:
            row = QHBoxLayout()
            row.setSpacing(8)
            sw = Switch(GRADE_CAPTION[grade])
            sw.setChecked(bool(self._get((g, GRADE_KEYS[grade]), False)))
            sw.toggled.connect(lambda val, k=(g, GRADE_KEYS[grade]): self._put(k, bool(val)))
            row.addWidget(sw)
            en = Switch("时间段")
            en.setChecked(bool(self._get((g, "enable_disable_%s_time" % grade), False)))
            en.toggled.connect(
                lambda val, k=(g, "enable_disable_%s_time" % grade): self._put(k, bool(val)))
            row.addWidget(en)
            dt = QDateTimeEdit()
            dt.setDisplayFormat("yyyy-MM-ddTHH:mm:ss")
            dt.setCalendarPopup(True)
            parsed = QDateTime.fromString(
                self._get((g, "disable_%s_time" % grade), "2024-01-01T00:00:00"),
                "yyyy-MM-ddTHH:mm:ss")
            dt.setDateTime(parsed if parsed.isValid() else QDateTime.currentDateTime())
            dt.dateTimeChanged.connect(
                lambda val, k=(g, "disable_%s_time" % grade):
                self._put(k, val.toString("yyyy-MM-ddTHH:mm:ss")))
            row.addWidget(dt)
            row.addStretch(1)
            lay2.addLayout(row)
        self._datetime(lay2, "每日开始时间", (g, "day_start_time"), "2024-01-01T00:00:00")
        v.addWidget(c2)

    def _update_rule_summary(self):
        # 按当前配置生成规则摘要。
        if not hasattr(self, "rule_summary"):
            return
        lines = []
        if not self._get("pred_master", True):
            if self._get("pred_superchat", True) and self._get("pred_superchat_ignore_master", False):
                lines.append("点歌总开关已关闭，SC 仍可点歌")
            else:
                lines.append("点歌总开关已关闭，将不会记录新歌曲")
        if self._get("pred_superchat", True):
            lines.append("支持「≥%s元」SC 点歌" % self._get("pred_superchat_price_min", 30))
            if self._get("pred_superchat_skip_queue_max", True):
                lines.append("SC 无视队列及个人点歌板上限")
        if self._get("pred_normal", False):
            lines.append("所有用户均可点歌")
        if self._get("pred_medal", True):
            state = "（要求点亮）" if self._get("pred_medal_require_lit", True) else "（可未点亮）"
            lines.append("当前房间「≥%s级」粉丝牌可点歌%s" % (self._get("pred_medal_level_min", 1), state))
        if any(self._get(k, False) for k in ("pred_guard_jz", "pred_guard_td", "pred_guard_zd")):
            lines.append("「舰长/提督/总督」可点歌（无需佩戴粉丝牌）")
        if self._get("pred_prefix"):
            lines.append("点歌指令：「%s」" % self._get("pred_prefix"))
        cancel_command = str(self._get("pred_cancel_command", "取消点歌") or "取消点歌").strip() or "取消点歌"
        lines.append("取消指令：「%s」（可追加歌名或 #序号）" % cancel_command)
        lines.append("队列不能超过「%s首」歌曲" % self._get("pred_queue_max", 30))
        queue_limits = (
            ("普通用户", "pred_user_queue_max_normal"),
            ("粉丝牌用户", "pred_user_queue_max_medal"),
            ("舰长", "pred_user_queue_max_jz"),
            ("提督", "pred_user_queue_max_td"),
            ("总督", "pred_user_queue_max_zd"),
        )
        active_limits = ["%s%s首" % (name, self._get(key, 0))
                         for name, key in queue_limits if self._get(key, 0)]
        if active_limits:
            lines.append("个人点歌板上限：" + "、".join(active_limits))
        self.rule_summary.setText("\n".join("· %s" % l for l in lines))

    def _build_cooldown(self, v):
        c, lay = self._card("冷却与个人点歌板上限")
        self._duration(lay, "单曲冷却", "cooldown_song", 24 * 60 * 60, allow_days=True)
        self._duration(lay, "普通/粉丝牌用户冷却", "cooldown_user", 30 * 60, allow_days=True)
        self._spin(lay, "普通用户个人点歌板上限", "pred_user_queue_max_normal", 0, 999, 0,
                   on_change=self._update_rule_summary,
                   hint="各身份独立计算；0=不限。SC 按普通用户上限计算")
        self._spin(lay, "粉丝牌用户个人点歌板上限", "pred_user_queue_max_medal", 0, 999, 0,
                   on_change=self._update_rule_summary)
        self._spin(lay, "舰长个人点歌板上限", "pred_user_queue_max_jz", 0, 999, 0,
                   on_change=self._update_rule_summary)
        self._spin(lay, "提督个人点歌板上限", "pred_user_queue_max_td", 0, 999, 0,
                   on_change=self._update_rule_summary)
        self._spin(lay, "总督个人点歌板上限", "pred_user_queue_max_zd", 0, 999, 0,
                   on_change=self._update_rule_summary)
        self._toggle(lay, "舰长使用独立冷却", "cooldown_jz_enable", False)
        self._duration(lay, "舰长冷却", "cooldown_jz", 25 * 60)
        self._toggle(lay, "提督使用独立冷却", "cooldown_td_enable", False)
        self._duration(lay, "提督冷却", "cooldown_td", 15 * 60)
        self._toggle(lay, "总督使用独立冷却", "cooldown_zd_enable", False)
        self._duration(lay, "总督冷却", "cooldown_zd", 10 * 60)
        v.addWidget(c)

    def _build_sort(self, v):
        c, lay = self._card("排序优先级")
        self._toggle(lay, "SC（醒目留言）置顶", "sort_top_superchat", True)
        self._toggle(lay, "按 SC 金额排序", "sort_superchat_price", False)
        self._toggle(lay, "按粉丝牌等级排序", "sort_medal_level", False)
        self._toggle(lay, "舰长置顶", "sort_top_guard_jz", False)
        self._toggle(lay, "提督置顶", "sort_top_guard_td", False)
        self._toggle(lay, "总督置顶", "sort_top_guard_zd", False)
        self._toggle(lay, "允许拖动排序", "custom_sorting", True)
        v.addWidget(c)

    def _build_style(self, v):
        # 舞台显示按“正在排队歌曲 / 最近完成歌曲”划分：两个 OBS 页面的显示与滚动参数不再混排，避免把已完成歌曲的设置误当成队列效果。
        # 同一映射也用于“舞台区块顺序”中的双击直达；每次重建页面都重新登记，避免指向已删除的公告卡片。
        self._stage_module_targets = {}
        if not self._appearance_only:
            c, lay = self._card("外观编辑")
            row = QHBoxLayout()
            note = QLabel("设置页各分区的改动都会自动保存；可用 Ctrl+Z 撤销最近一次设置修改。", c)
            note.setObjectName("hint")
            note.setWordWrap(True)
            row.addWidget(note, 1)
            self.appearance_undo_button = btn("撤销上一步设置（Ctrl+Z）", "ghost mini", c)
            self.appearance_undo_button.clicked.connect(self.undo_last_appearance_change)
            row.addWidget(self.appearance_undo_button)
            lay.addLayout(row)
            self._build_stage_section_order(lay, c)
            v.addWidget(c)
            self._sync_appearance_undo_button()
        else:
            c, lay = self._card("外观编辑")
            hint = QLabel("双击区块名称可跳到对应设置；此处所有改动只写入当前主题草稿，可用 Ctrl+Z 撤销。", c)
            hint.setObjectName("hint")
            hint.setWordWrap(True)
            lay.addWidget(hint)
            self.appearance_undo_button = btn("撤销主题编辑（Ctrl+Z）", "ghost mini", c)
            self.appearance_undo_button.clicked.connect(self.undo_last_appearance_change)
            lay.addWidget(self.appearance_undo_button, 0, Qt.AlignmentFlag.AlignRight)
            self._build_stage_section_order(lay, c)
            v.addWidget(c)
            self._sync_appearance_undo_button()

        # 公告栏紧跟外观编辑，避免其与“状态条/规则条”混在页面底部；每条公告的显示模式及样式都由本区管理，一级顺序则由上方外观编辑统一调整。
        self._build_notice(v)

        if not self._appearance_only or self._include_stage_content:
            c, lay = self._card("点歌板标题")
            self._stage_module_targets["title"] = c
            self.board_title_edit = QLineEdit(str(self._get("board_title", "点歌姬.py-1.0")), c)
            self.board_title_edit.setPlaceholderText("留空 = 展示页不显示任何标题")
            self.board_title_edit.textChanged.connect(lambda value: self._put("board_title", value))
            self._row(lay, "标题文字", self.board_title_edit)
            hint = QLabel("显示于舞台页顶部横幅；保存主题后会连同文字一起恢复。", c)
            hint.setObjectName("hint")
            hint.setWordWrap(True)
            lay.addWidget(hint)
            v.addWidget(c)

        c, lay = self._card("舞台背景与玻璃效果")
        self.stage_bg_type = self._combo(lay, "背景类型", "style_stage_background_type", [
            ("完全透明", "transparent"), ("纯色", "color"), ("背景图片", "image"),
        ], "transparent", on_change=self._sync_stage_background_controls)
        self.stage_bg_color = self._color(lay, "背景颜色", "style_stage_background_color", "1E293B")
        self.stage_bg_opacity = self._slider(lay, "背景不透明度", "style_stage_background_opacity",
                                             0, 100, 92, suffix="%")
        image_row = QHBoxLayout()
        image_label = QLabel("背景图片", c)
        image_label.setFixedWidth(150)
        image_row.addWidget(image_label)
        self.stage_bg_image_name = QLabel(str(self._get("style_stage_background_image", "") or "未选择"), c)
        self.stage_bg_image_name.setObjectName("hint")
        image_row.addWidget(self.stage_bg_image_name, 1)
        self.stage_bg_pick = btn("选择图片…", "ghost mini", c)
        self.stage_bg_pick.clicked.connect(self._pick_stage_background)
        image_row.addWidget(self.stage_bg_pick)
        lay.addLayout(image_row)
        self.stage_bg_image_mode = self._combo(lay, "图片显示方式", "style_stage_background_image_mode", [
            ("拉伸铺满", "cover"), ("平铺", "repeat"), ("居中", "contain"),
        ], "cover")
        self.stage_glass_enable = self._toggle(lay, "启用条目毛玻璃", "style_stage_glass_enable", False,
                                               on_change=self._sync_stage_background_controls)
        self.stage_glass_strength = self._spin(lay, "毛玻璃强度", "style_stage_glass_strength",
                                                0, 999, 8, suffix="px")
        self.stage_glass_type = self._combo(lay, "毛玻璃类型", "style_stage_glass_type", [
            ("快速模糊（条目背景）", "fast"), ("高斯模糊（背景图）", "gauss"),
        ], "fast")
        self._sync_stage_background_controls()
        v.addWidget(c)

        c, lay = self._card("舞台基础显示")
        self.stage_base_card = c
        # 独立主题编辑器不包含标题文字；双击标题栏时落到这里调整其共享文字视觉。
        self._stage_module_targets.setdefault("title", c)
        self._toggle(lay, "显示标题背景框", "style_stage_title_box", True,
                     hint="关闭后保留标题文字，仅移除标题模块的背景、边框与毛玻璃效果。")
        self.global_font_size = WheelSafeSpinBox()
        self.global_font_size.setRange(1, 999)
        self.global_font_size.setValue(int(self._get("style_font_size", 18) or 18))
        self.global_font_size.valueChanged.connect(self._set_global_font_size)
        self._row(lay, "全局字号", self.global_font_size,
                  "修改时会同步下方歌名、序号、用户名与被替换用户名的字号。", "px")
        self._spin(lay, "舞台安全边距", "style_stage_safe_margin_percent", 0, 20, 2,
                   suffix="%", hint="按浏览器源实际宽高分别留白；0% 表示内容尽可能贴近舞台边缘。")
        self._spin(lay, "舞台逻辑宽度", "style_stage_logical_width", 320, 3840, 600,
                   suffix="px", hint="默认 600px。浏览器源会以此逻辑宽度统一缩放；增大可提升高分辨率细节，但会让同一输出中的内容更紧凑。")
        self._spin(lay, "舞台逻辑高度", "style_stage_logical_height", 320, 4320, 800,
                   suffix="px", hint="默认 800px。竖屏源高于此比例时仍会自动扩展可用逻辑高度以填满底部。")
        self._toggle(lay, "显示点歌结果", "style_show_quest_result", True)
        self._toggle(lay, "显示已唱歌曲数", "style_show_finished_song_count", True)
        self._toggle(lay, "显示规则提示文本", "style_show_rules_hint_text", False)
        self._toggle(lay, "规则条显示当前时间", "style_show_current_time", False)
        v.addWidget(c)

        c, lay = self._card("舞台列表内容与排版")
        self._stage_module_targets["queue"] = c
        self.stage_show_medal = self._toggle(lay, "显示粉丝牌", "style_show_medal", True,
                                             on_change=self._sync_stage_style_dependencies)
        self.stage_show_medal_name = self._toggle(lay, "显示粉丝牌名称", "style_show_medal_name", False)
        self.stage_show_guard = self._toggle(lay, "显示大航海", "style_show_guard", True,
                                             on_change=self._sync_stage_style_dependencies)
        self.stage_guard_role_colors = self._toggle(lay, "大航海按身份配色（舰长蓝 / 提督紫 / 总督金）",
                                                     "style_stage_guard_role_colors", True,
                                                     on_change=self._sync_stage_style_dependencies)
        self._toggle(lay, "优先显示 SC", "style_show_superchat_first", True)
        self._toggle(lay, "显示被替换名单", "style_show_replaced", True)
        self._toggle(lay, "空队列显示提示", "style_show_empty_tip", True)
        self.stage_show_sc_tag, self.stage_sc_tag_position = self._sc_tag_controls(
            lay, on_change=self._sync_stage_style_dependencies)
        self.stage_sc_tag_price_colors = self._toggle(lay, "SC 按金额档位配色（B站官方色）", "style_stage_sc_tag_price_colors", True,
                                                       on_change=self._sync_stage_style_dependencies)
        self._toggle(lay, "显示序号", "style_show_index", True)
        self.stage_show_status_tags = self._toggle(lay, "显示状态徽章（LIVE/置顶/暂离）", "style_show_status_tags", True,
                                                   on_change=self._sync_stage_style_dependencies)
        self.stage_user_position = self._combo(lay, "用户名位置", "style_stage_user_name_position",
                    [("歌名右侧", "right"), ("歌名下方", "bottom")], "right",
                    on_change=self._stage_user_position_changed)
        self._textstyle_size_widgets = {}
        self._textstyle_row(lay, "歌曲名", "style_stage_song_name", "6366F1", 18)
        self._textstyle_row(lay, "序号", "style_stage_index", "5E5E5E", 16)
        self.stage_index_background_enable = self._toggle(lay, "使用自定义序号底框颜色", "style_stage_index_background_enable", False,
                                                          on_change=self._sync_stage_style_dependencies,
                                                          hint="开启后会以自定义颜色替代主题提供的序号图片；纯数字和列表序号不显示底框。")
        self.stage_index_background_color = self._color(lay, "序号底框颜色", "style_stage_index_background_color", "FFFFFF")
        self.stage_index_background_opacity = self._slider(lay, "序号底框不透明度", "style_stage_index_background_opacity", 0, 100, 12, suffix="%")
        self._textstyle_row(lay, "用户名", "style_stage_user_name", "5E5E5E", 16)
        self._textstyle_row(lay, "被替换用户名", "style_stage_replaced_user_name", "13966A", 14)
        self._toggle(lay, "舞台列表倒序", "style_stage_reverse", False)
        self._toggle(lay, "内容倒序", "style_stage_content_reverse", False)
        self._toggle(lay, "显示关联歌曲名", "style_stage_show_related_name", False)
        self._toggle(lay, "隐藏用户名", "style_stage_keep_username_show", False)
        self._sync_stage_style_dependencies()
        v.addWidget(c)

        self._build_status_bar(v)

        c, lay = self._card("队列辅助文字与徽章")
        self._color(lay, "关联歌曲名颜色", "style_stage_related_name_color", "BFDBFE")
        self.stage_sc_tag_color = self._color(lay, "SC 标签文字颜色", "style_stage_sc_tag_color", "F0ABFC")
        self.stage_sc_tag_background_color = self._color(lay, "SC 标签底色", "style_stage_sc_tag_background_color", "F0ABFC")
        self.stage_sc_tag_background_opacity = self._slider(lay, "SC 标签底色不透明度", "style_stage_sc_tag_background_opacity", 0, 100, 14, suffix="%")
        self.stage_guard_badge_color = self._color(lay, "大航海徽章文字颜色", "style_stage_guard_badge_color", "3730A3")
        self.stage_identity_badge_font_size = self._spin(lay, "粉丝牌／大航海字号（px）", "style_stage_identity_badge_font_size", 0, 999, 0)
        self.stage_identity_badge_font_size.setSpecialValueText("跟随主题")
        self.stage_guard_badge_background_color = self._color(lay, "大航海徽章底色", "style_stage_guard_badge_background_color", "E0E7FF")
        self.stage_medal_badge_color = self._color(lay, "粉丝牌徽章文字颜色", "style_stage_medal_badge_color", "92400E")
        self.stage_medal_badge_background_color = self._color(lay, "粉丝牌徽章底色", "style_stage_medal_badge_background_color", "FEF3C7")
        self.stage_status_tag_color = self._color(lay, "状态徽章文字颜色", "style_stage_status_tag_color", "FFFFFF")
        self.stage_live_tag_background_color = self._color(lay, "LIVE 徽章底色", "style_stage_live_tag_background_color", "DC2626")
        self.stage_top_tag_background_color = self._color(lay, "置顶徽章底色", "style_stage_top_tag_background_color", "BE123C")
        self.stage_pin_tag_font_size = self._spin(lay, "置顶／置底字号（px）", "style_stage_pin_tag_font_size", 0, 999, 0)
        self.stage_pin_tag_font_size.setSpecialValueText("跟随主题")
        self.stage_bottom_tag_background_color = self._color(lay, "置底徽章底色", "style_stage_bottom_tag_background_color", "0369A1")
        self.stage_halted_tag_background_color = self._color(lay, "暂离徽章底色", "style_stage_halted_tag_background_color", "B45309")
        self._sync_stage_style_dependencies()
        v.addWidget(c)

        c, lay = self._card("歌曲文字效果")
        self.stage_song_outline_enable = self._toggle(lay, "歌名启用描边", "style_stage_song_outline_enable", False,
                                                      on_change=self._sync_stage_style_dependencies)
        self.stage_song_outline_color = self._color(lay, "描边颜色", "style_stage_song_outline_color", "000000")
        self.stage_song_outline_width = self._spin(lay, "描边宽度", "style_stage_song_outline_width", 0, 999, 1, suffix="px")
        self.stage_song_outer_outline_enable = self._toggle(lay, "歌名启用外描边（衬底）", "style_stage_song_outer_outline_enable", False,
                                                            on_change=self._sync_stage_style_dependencies,
                                                            hint="描边位于文字底层，不会侵入或压缩原字形。")
        self.stage_song_outer_outline_color = self._color(lay, "外描边颜色", "style_stage_song_outer_outline_color", "000000")
        self.stage_song_outer_outline_width = self._spin(lay, "外描边宽度", "style_stage_song_outer_outline_width", 0, 999, 1, suffix="px")
        self.stage_song_shadow_enable = self._toggle(lay, "歌名启用阴影", "style_stage_song_shadow_enable", False,
                                                     on_change=self._sync_stage_style_dependencies)
        self.stage_song_shadow_color = self._color(lay, "阴影颜色", "style_stage_song_shadow_color", "000000")
        self.stage_song_shadow_blur = self._spin(lay, "阴影模糊半径", "style_stage_song_shadow_blur", 0, 999, 5, suffix="px")
        self._sync_stage_style_dependencies()
        v.addWidget(c)

        c, lay = self._card("正在排队歌曲：条目外框与显示密度")
        self._combo(lay, "队列序号样式", "style_stage_index_mode", [
            ("数字 + 圆形底（默认）", "badge"), ("纯阿拉伯数字", "plain"),
            ("圆圈数字（支持至 99）", "circled"), ("列表序号（1、）", "list"),
        ], "badge")
        self.stage_item_box = self._toggle(lay, "显示歌曲条目外框", "style_stage_item_box", True,
                                           on_change=self._sync_stage_style_dependencies,
                                           hint="关闭后保留文字与徽章，仅移除每行的背景、边框和毛玻璃效果。")
        self.stage_item_rounded = self._toggle(lay, "条目使用圆角", "style_stage_item_rounded", True,
                                               on_change=self._sync_stage_style_dependencies)
        self.stage_item_radius = self._spin(lay, "条目圆角半径", "style_stage_item_radius", 0, 999, 10, suffix="px")
        self._slider(lay, "条目宽度", "style_stage_item_width", 30, 100, 100, suffix="%",
                     hint="小于 100% 时可配合下方对齐方式制作更紧凑的列表。")
        self._combo(lay, "窄条目对齐", "style_stage_item_align",
                    [("左对齐", "left"), ("居中", "center"), ("右对齐", "right")], "center")
        self._spin(lay, "条目最小高度（0=自适应）", "style_stage_item_min_height", 0, 999, 48,
                   suffix="px")
        self._spin(lay, "框内左右留白", "style_stage_item_padding_x", 0, 999, 14, suffix="px")
        self._spin(lay, "框内上下留白", "style_stage_item_padding_y", 0, 999, 9, suffix="px")
        self._dspin(lay, "条目之间间距（px）", "style_stage_item_gap", 0.0, 80.0, 5.0)
        self._sync_stage_style_dependencies()
        v.addWidget(c)

        c, lay = self._card("正在排队歌曲：滚动与循环")
        self.stage_loop_enable = self._toggle(lay, "舞台列表循环", "style_loop_list", True,
                                               on_change=self._sync_stage_motion_controls)
        self.stage_loop_mode = self._combo(lay, "舞台列表循环方式", "style_loop_list_mode", [
            ("单向循环（默认）", "loop"),
            ("往复循环", "pingpong"),
        ], "loop", on_change=self._sync_stage_motion_controls)
        self.stage_loop_step_wait = self._dspin(lay, "舞台：跳到下一首间隔（秒，0=连续）", "style_loop_list_step_wait", 0.0, 3600.0, 0.0)
        self.stage_loop_row_duration = self._dspin(lay, "舞台：一首歌滚动时长（秒）", "style_loop_list_row_duration", 0.2, 3600.0, 1.5)
        self.stage_loop_circle_pause = self._dspin(lay, "舞台：完整一圈后延迟（秒，0=无）", "style_loop_list_circle_pause", 0.0, 3600.0, 0.0)
        self.stage_loop_gap = self._dspin(lay, "舞台：首尾空白高度（字号倍数）", "style_loop_list_gap", 0.0, 10.0, 1.0)
        self.stage_loop_elastic = self._toggle(lay, "弹性滚动", "style_loop_list_elastic", False,
                                                on_change=self._sync_stage_motion_controls)
        self.stage_loop_ramp = self._dspin(lay, "舞台：起速/减速时长（秒）", "style_loop_list_ramp", 0.0, 10.0, 0.3)
        loop_hint = QLabel("首次开始滚动前也会等待“完整一圈后延迟”。首尾空白只位于最后一首与第一首之间，1 倍字号等于一个队列字号的高度，不改变条目间距。往复循环的延迟用于顶部与底部停留，不使用首尾空白。弹性滚动保持中段速度，起速和减速会增加移动时长；无停顿的连续单向循环保持匀速。队列放得下时保持静态。", c)
        loop_hint.setObjectName("hint")
        loop_hint.setWordWrap(True)
        lay.addWidget(loop_hint)
        self._toggle(lay, "启用超长歌名横向滚动", "style_stage_song_name_scroll", True)
        self.stage_song_meta_scroll = self._toggle(lay, "滚动时携带点歌人和身份徽章", "style_stage_song_scroll_with_meta", True,
                                                    on_change=lambda: self._stage_scroll_choice("meta"))
        # 点歌人滚动与可见宽度是同一个条件，必须同行展示，避免“6 个字”说明文字与实际可调数值产生冲突。
        user_scroll_row = QHBoxLayout()
        user_scroll_row.setSpacing(10)
        self.stage_user_scroll_switch = Switch("点歌人超长时横向滚动")
        self.stage_user_scroll_switch.setChecked(bool(self._get("style_stage_user_name_scroll", False)))
        self.stage_user_scroll_switch.toggled.connect(
            lambda value: (self._put("style_stage_user_name_scroll", bool(value)), self._stage_scroll_choice("user")))
        user_scroll_width = WheelSafeSpinBox()
        self.stage_user_scroll_width = user_scroll_width
        user_scroll_width.setRange(8, 99)
        user_scroll_width.setValue(max(8, int(self._get("style_stage_user_name_scroll_width", 8))))
        # 紧凑但必须保留数值框的文字与上下箭头可读性；过度压到开关高度会裁切内容。
        user_scroll_width.setFixedHeight(40)
        self._bind_wheel_undo_group(user_scroll_width, "style_stage_user_name_scroll_width")
        user_scroll_width.valueChanged.connect(
            lambda value: self._put("style_stage_user_name_scroll_width", int(value)))
        user_scroll_row.addWidget(self.stage_user_scroll_switch)
        user_scroll_row.addWidget(QLabel("最小可见宽度", self))
        user_scroll_row.addWidget(user_scroll_width)
        user_scroll_row.addWidget(input_unit("个汉字宽度", self))
        user_scroll_row.addStretch(1)
        lay.addLayout(user_scroll_row)
        self._dspin(lay, "歌名：单程滚动时长（秒）", "style_stage_song_name_scroll_speed", 0.1, 120.0, 6.0)
        self._dspin(lay, "歌名：完成后延迟（秒）", "style_stage_song_name_scroll_pause", 0.0, 120.0, 1.0)
        self.stage_pin_scroll_duration = self._dspin(lay, "置顶/置底单行：滚动时长（秒）", "style_stage_pin_scroll_duration", 0.1, 120.0, 10.0)
        self.stage_pin_scroll_pause = self._dspin(lay, "置顶/置底单行：完成后延迟（秒）", "style_stage_pin_scroll_pause", 0.0, 120.0, 1.0)
        if self.stage_user_scroll_switch.isChecked() or self.stage_user_position.currentData() == "bottom":
            self.stage_song_meta_scroll.setChecked(False)
        self._sync_stage_motion_controls()
        v.addWidget(c)

    def _sync_stage_background_controls(self):
        # 按背景类型收起无关控件，避免把纯色/图片参数混在一起。
        if not hasattr(self, "stage_bg_type"):
            return
        mode = self.stage_bg_type.currentData()
        is_color = mode == "color"
        is_image = mode == "image"
        self.stage_bg_color.setEnabled(is_color)
        self.stage_bg_opacity.setEnabled(is_color)
        self.stage_bg_image_name.setEnabled(is_image)
        self.stage_bg_pick.setEnabled(is_image)
        self.stage_bg_image_mode.setEnabled(is_image)
        glass_enabled = bool(getattr(self, "stage_glass_enable", None)
                             and self.stage_glass_enable.isChecked())
        self.stage_glass_strength.setEnabled(glass_enabled)
        self.stage_glass_type.setEnabled(glass_enabled)
        self.stage_glass_type.setToolTip("“高斯模糊”仅处理背景图片；透明或纯色背景请使用“快速模糊”。"
                                         if glass_enabled and not is_image else "")

    def _sync_stage_style_dependencies(self):
        # 将被主开关覆盖的颜色/尺寸暂时禁用，但绝不丢弃用户的已保存数值。
        def checked(name):
            widget = getattr(self, name, None)
            return bool(widget is not None and widget.isChecked())

        def enabled(names, value, reason):
            for name in names:
                widget = getattr(self, name, None)
                if widget is not None:
                    widget.setEnabled(value)
                    widget.setToolTip("" if value else reason)

        sc_custom = checked("stage_show_sc_tag") and not checked("stage_sc_tag_price_colors")
        enabled(("stage_sc_tag_position",), checked("stage_show_sc_tag"),
                "显示 SC 标签后才可设置其位置。")
        enabled(("stage_sc_tag_price_colors",), checked("stage_show_sc_tag"),
                "显示 SC 标签后才可设置其配色方式。")
        enabled(("stage_sc_tag_color", "stage_sc_tag_background_color", "stage_sc_tag_background_opacity"), sc_custom,
                "显示 SC 标签并关闭“按金额档位配色”后才使用自定义 SC 颜色。")
        enabled(("stage_show_medal_name",), checked("stage_show_medal"),
                "显示粉丝牌后才可显示粉丝牌名称。")
        enabled(("stage_guard_role_colors",), checked("stage_show_guard"),
                "显示大航海后才可设置大航海配色方式。")
        guard_custom = checked("stage_show_guard") and not checked("stage_guard_role_colors")
        enabled(("stage_guard_badge_color", "stage_guard_badge_background_color"), guard_custom,
                "显示大航海并关闭“按身份配色”后才使用统一的大航海徽章颜色。")
        enabled(("stage_identity_badge_font_size",), checked("stage_show_guard") or checked("stage_show_medal"),
                "显示粉丝牌或大航海后才使用身份徽章字号。")
        enabled(("stage_medal_badge_color", "stage_medal_badge_background_color"), checked("stage_show_medal"),
                "显示粉丝牌后才使用粉丝牌徽章颜色。")
        enabled(("stage_status_tag_color", "stage_live_tag_background_color", "stage_top_tag_background_color",
                 "stage_bottom_tag_background_color", "stage_halted_tag_background_color",
                 "stage_pin_tag_font_size"), checked("stage_show_status_tags"),
                "显示状态徽章后才使用状态徽章颜色。")
        enabled(("stage_index_background_color", "stage_index_background_opacity"), checked("stage_index_background_enable"),
                "启用自定义序号底框颜色后才使用。")
        enabled(("stage_song_outline_color", "stage_song_outline_width"), checked("stage_song_outline_enable"),
                "启用歌名描边后才使用。")
        enabled(("stage_song_outer_outline_color", "stage_song_outer_outline_width"), checked("stage_song_outer_outline_enable"),
                "启用歌名外描边后才使用。")
        enabled(("stage_song_shadow_color", "stage_song_shadow_blur"), checked("stage_song_shadow_enable"),
                "启用歌名阴影后才使用。")
        enabled(("stage_item_radius",), checked("stage_item_box") and checked("stage_item_rounded"),
                "显示条目外框并启用圆角后才使用。")
        rules_box = checked("stage_rules_box")
        enabled(("stage_rules_background_color", "stage_rules_background_opacity",
                 "stage_rules_border_color", "stage_rules_border_opacity",
                 "stage_rules_border_width", "stage_rules_radius", "stage_rules_glass_enable"), rules_box,
                "显示点歌要求栏背景框后才使用。")
        enabled(("stage_rules_glass_blur",), rules_box and checked("stage_rules_glass_enable"),
                "显示点歌要求栏背景框并启用毛玻璃后才使用。")

    def _stage_user_position_changed(self):
        # 下方排版使用独立轨道，不能同时将点歌人嵌入歌名的同行轨道。
        meta = getattr(self, "stage_song_meta_scroll", None)
        if meta is not None and self.stage_user_position.currentData() == "bottom":
            meta.setChecked(False)

    def _stage_scroll_choice(self, source):
        # 独立滚动与整条滚动互斥，但始终允许直接切换，避免开关被禁用后无法选择。
        chosen = self.stage_user_scroll_switch if source == "user" else self.stage_song_meta_scroll
        other = self.stage_song_meta_scroll if source == "user" else self.stage_user_scroll_switch
        if chosen.isChecked() and other.isChecked():
            other.setChecked(False)
        if source == "meta" and chosen.isChecked():
            self.stage_user_position.setCurrentIndex(self.stage_user_position.findData("right"))
        self._sync_stage_motion_controls()

    def _sync_stage_motion_controls(self):
        # 收起互斥/依赖项，避免用户修改当前不会参与舞台渲染的参数。
        loop_enabled = bool(getattr(self, "stage_loop_enable", None)
                            and self.stage_loop_enable.isChecked())
        loop_mode = (getattr(self, "stage_loop_mode", None).currentData()
                     if getattr(self, "stage_loop_mode", None) is not None else "loop")
        for name in ("stage_loop_mode", "stage_loop_row_duration", "stage_loop_circle_pause"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setEnabled(loop_enabled)
                widget.setToolTip("" if loop_enabled else "启用舞台列表循环后才可设置。")
        # 往复模式没有逐首跳转或“尾部接回首行”，两个单向专属参数保留已填数值但不参与渲染。
        for name in ("stage_loop_step_wait", "stage_loop_gap"):
            widget = getattr(self, name, None)
            if widget is not None:
                enabled = loop_enabled and loop_mode != "pingpong"
                widget.setEnabled(enabled)
                explanation = ("仅用于单向循环中最后一首与第一首之间的空白；1 表示一个队列字号的高度，不是歌曲条目之间的间距。"
                               if name == "stage_loop_gap" else "")
                widget.setToolTip(explanation if enabled else
                                  "启用单向舞台循环后才可设置；往复循环不使用逐首间隔或首尾空白。" + explanation)

        switch = getattr(self, "stage_user_scroll_switch", None)
        width = getattr(self, "stage_user_scroll_width", None)
        if switch is not None:
            switch.setEnabled(True)
            switch.setToolTip("启用时自动切换为歌名、点歌人分别滚动；宽度根据可用空间分配。")
        if width is not None:
            width.setEnabled(bool(switch and switch.isChecked()))
        ramp = getattr(self, "stage_loop_ramp", None)
        if ramp is not None:
            ramp.setEnabled(loop_enabled and self.stage_loop_elastic.isChecked())

        top_mode = getattr(self, "stage_pin_top_mode", None)
        bottom_mode = getattr(self, "stage_pin_bottom_mode", None)
        single_pin = bool((top_mode is not None and top_mode.currentData() == "single")
                          or (bottom_mode is not None and bottom_mode.currentData() == "single"))
        for name in ("stage_pin_scroll_duration", "stage_pin_scroll_pause"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setEnabled(single_pin)

    def _pick_stage_background(self):
        # 不强制 Qt 自绘对话框；在 Windows 上使用资源管理器原生文件选择器。
        path, _ = QFileDialog.getOpenFileName(
            self, "选择舞台背景图片", "", "图片 (*.png *.jpg *.jpeg *.webp *.gif)")
        if not path:
            return
        try:
            rel_path, revision = save_background_image(path)
        except OSError as exc:
            self.mw.toast("背景图片保存失败：%s" % exc, "error")
            return
        self.stage_bg_image_name.setText(rel_path)
        self._put("style_stage_background_image", rel_path)
        # 新选择的图片先放在本机外观资源区；独立主题保存时再复制进目标主题目录。
        self._put("style_stage_background_image_theme", "")
        self._put("style_stage_background_image_revision", revision)
        self._put("style_stage_background_type", "image")
        self.stage_bg_type.setCurrentIndex(max(0, self.stage_bg_type.findData("image")))
        self._sync_stage_background_controls()

    def _build_status_bar(self, v):
        # 点歌要求栏与置顶/置底分区。
        c, lay = self._card("点歌要求栏与置顶/置底")
        self._stage_module_targets["rules"] = c
        self._combo(lay, "状态条对齐", "style_stage_status_align",
                    [("左", "left"), ("中", "center"), ("右", "right")], "center")
        self._slider(lay, "点歌要求栏宽度", "style_stage_rules_width", 10, 100, 100, suffix="%",
                     hint="占舞台可用宽度的比例；高分辨率舞台建议使用 100%。")
        self._dspin(lay, "点歌要求栏字号（px）", "style_stage_rules_font_size", 1.0, 999.0, 14.5)
        self.stage_rules_box = self._toggle(
            lay, "显示点歌要求栏背景框", "style_stage_rules_box", True,
            on_change=self._sync_stage_style_dependencies,
            hint="关闭后保留规则文字，仅移除该模块的背景、边框与毛玻璃效果。")
        self.stage_rules_background_color = self._color(
            lay, "要求栏背景颜色", "style_stage_rules_background_color", "111827")
        self.stage_rules_background_opacity = self._slider(
            lay, "要求栏背景不透明度", "style_stage_rules_background_opacity", 0, 100, 95, suffix="%")
        self.stage_rules_border_color = self._color(
            lay, "要求栏边框颜色", "style_stage_rules_border_color", "FFFFFF")
        self.stage_rules_border_opacity = self._slider(
            lay, "要求栏边框不透明度", "style_stage_rules_border_opacity", 0, 100, 8, suffix="%")
        self.stage_rules_border_width = self._spin(
            lay, "要求栏边框宽度", "style_stage_rules_border_width", 0, 99, 1, suffix="px")
        self.stage_rules_radius = self._spin(
            lay, "要求栏圆角半径", "style_stage_rules_radius", 0, 999, 10, suffix="px")
        self.stage_rules_glass_enable = self._toggle(
            lay, "要求栏启用毛玻璃", "style_stage_rules_glass_enable", True,
            on_change=self._sync_stage_style_dependencies)
        self.stage_rules_glass_blur = self._spin(
            lay, "要求栏毛玻璃强度", "style_stage_rules_glass_blur", 0, 999, 8, suffix="px")
        self._toggle(lay, "置顶状态条", "style_stage_pin_top", True)
        self._toggle(lay, "置底状态条", "style_stage_pin_bottom", True)
        self._toggle(lay, "显示置顶歌曲背景框", "style_stage_pin_top_box", True)
        self._toggle(lay, "显示置底歌曲背景框", "style_stage_pin_bottom_box", True)
        note = QLabel("规则条的舞台位置由“外观编辑 → 舞台区块顺序”决定；开启置顶/置底状态条时，歌曲固定在队列区内部。", c)
        note.setObjectName("hint")
        lay.addWidget(note)
        self.stage_pin_top_mode = self._combo(lay, "置顶区展示", "style_stage_pin_top_mode",
                                              [("单行（横向滚动）", "single"), ("多行（竖排）", "multi")], "multi",
                                              on_change=self._sync_stage_motion_controls)
        self.stage_pin_bottom_mode = self._combo(lay, "置底区展示", "style_stage_pin_bottom_mode",
                                                 [("单行（横向滚动）", "single"), ("多行（竖排）", "multi")], "multi",
                                                 on_change=self._sync_stage_motion_controls)
        self._sync_stage_style_dependencies()
        self._sync_stage_motion_controls()

        # 规则条条目顺序（上移/下移，保存 id 列表）
        olabel = QLabel("规则条条目顺序", c)
        olabel.setFixedWidth(150)
        lay.addWidget(olabel)
        self.rule_order = QListWidget(c)
        self.rule_order.setFixedHeight(178)
        self.rule_order.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._rule_order_names = [("count", "已唱数"), ("title", "点歌规则"),
                                  ("sc", "SC最低"), ("prefix", "前缀"),
                                  ("normal", "所有用户"), ("medal", "粉丝牌"),
                                  ("guard", "大航海"), ("time", "时间")]
        saved = self._get("style_rule_order", None)
        if isinstance(saved, list) and saved:
            order = [k for k in saved if k in dict(self._rule_order_names)]
            order += [k for k, _n in self._rule_order_names if k not in order]
        else:
            order = [k for k, _n in self._rule_order_names]
        name_map = dict(self._rule_order_names)
        for k in order:
            item = QListWidgetItem(name_map.get(k, k))
            item.setData(Qt.ItemDataRole.UserRole, k)
            self.rule_order.addItem(item)
        lay.addWidget(self.rule_order)
        orow = QHBoxLayout()
        up = btn("上移", "ghost mini", c)
        up.clicked.connect(lambda: self._move_rule_order(-1))
        orow.addWidget(up)
        down = btn("下移", "ghost mini", c)
        down.clicked.connect(lambda: self._move_rule_order(1))
        orow.addWidget(down)
        reset = btn("恢复默认顺序", "ghost mini", c)
        reset.clicked.connect(self._reset_rule_order)
        orow.addWidget(reset)
        orow.addStretch(1)
        lay.addLayout(orow)
        v.addWidget(c)

    def _move_rule_order(self, delta):
        row = self.rule_order.currentRow()
        if row < 0:
            return
        target = row + delta
        if target < 0 or target >= self.rule_order.count():
            return
        item = self.rule_order.takeItem(row)
        self.rule_order.insertItem(target, item)
        self.rule_order.setCurrentRow(target)
        ids = [self.rule_order.item(i).data(Qt.ItemDataRole.UserRole)
               for i in range(self.rule_order.count())]
        self._put("style_rule_order", ids)

    def _reset_rule_order(self):
        # 恢复默认顺序：count/title/sc/prefix/normal/medal/guard/time。
        name_map = dict(self._rule_order_names)
        self.rule_order.clear()
        for k, _n in self._rule_order_names:
            item = QListWidgetItem(name_map.get(k, k))
            item.setData(Qt.ItemDataRole.UserRole, k)
            self.rule_order.addItem(item)
        self._put("style_rule_order", [k for k, _n in self._rule_order_names])

    @staticmethod
    def _stage_section_catalog(lanes):
        items = [("title", "标题栏"), ("rules", "点歌要求栏"),
                 ("queue", "点歌队列（含置顶与置底）")]
        for index, lane in enumerate(lanes):
            lane_id = str(lane.get("id") or "notice-%d" % (index + 1))
            name = str(lane.get("name") or "公告 %d" % (index + 1))
            items.append(("notice:" + lane_id, "公告：" + name))
        return items

    def _normalise_stage_section_order(self, lanes):
        catalog = self._stage_section_catalog(lanes)
        valid = {section for section, _name in catalog}
        saved = self._get("style_stage_section_order", [])
        order = ([str(section) for section in saved] if isinstance(saved, list) else [])
        order = [section for index, section in enumerate(order)
                 if section in valid and order.index(section) == index]
        for section, _name in catalog:
            if section not in order:
                order.append(section)
        return order

    def _build_stage_section_order(self, layout, parent):
        label = QLabel("舞台区块顺序", parent)
        label.setObjectName("sectionLabel")
        layout.addWidget(label)
        hint = QLabel("标题栏、点歌要求栏、队列（含置顶/置底）及每条公告都可独立排序；双击名称可直达详细设置。空或关闭的区块不会在舞台占位。", parent)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.stage_section_order = QListWidget(parent)
        self.stage_section_order.setFixedHeight(132)
        self.stage_section_order.itemDoubleClicked.connect(self._focus_stage_section_settings)
        layout.addWidget(self.stage_section_order)
        visibility = self._get("style_stage_section_visible", {})
        visibility = visibility if isinstance(visibility, dict) else {}
        display_row = QHBoxLayout()
        display_row.addWidget(QLabel("舞台显示", parent))
        for section_id, label_text in (("title", "标题栏"), ("rules", "要求栏"), ("queue", "点歌队列")):
            toggle = Switch(label_text, parent)
            toggle.setChecked(bool(visibility.get(section_id, True)))
            toggle.toggled.connect(
                lambda value, section=section_id: self._set_stage_section_visible(section, bool(value)))
            display_row.addWidget(toggle)
        display_row.addStretch(1)
        layout.addLayout(display_row)
        display_hint = QLabel("公告栏在各自卡片中使用“显示在舞台”开关；关闭任何项目都不会从上方排序列表中消失。", parent)
        display_hint.setObjectName("hint")
        display_hint.setWordWrap(True)
        layout.addWidget(display_hint)
        row = QHBoxLayout()
        up = btn("上移", "ghost mini", parent)
        up.clicked.connect(lambda: self._move_stage_section_order(-1))
        row.addWidget(up)
        down = btn("下移", "ghost mini", parent)
        down.clicked.connect(lambda: self._move_stage_section_order(1))
        row.addWidget(down)
        reset = btn("恢复默认", "ghost mini", parent)
        reset.clicked.connect(self._reset_stage_section_order)
        row.addWidget(reset)
        row.addStretch(1)
        layout.addLayout(row)
        self._refresh_stage_section_order()

    def _refresh_stage_section_order(self, lanes=None):
        if not hasattr(self, "stage_section_order"):
            return
        lanes = lanes if lanes is not None else self._notice_lanes_value()
        catalog = self._stage_section_catalog(lanes)
        labels = dict(catalog)
        selected = self.stage_section_order.currentItem()
        selected_id = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        order = self._normalise_stage_section_order(lanes)
        self.stage_section_order.blockSignals(True)
        self.stage_section_order.clear()
        for section in order:
            item = QListWidgetItem(labels.get(section, section))
            item.setData(Qt.ItemDataRole.UserRole, section)
            self.stage_section_order.addItem(item)
            if section == selected_id:
                self.stage_section_order.setCurrentItem(item)
        self.stage_section_order.blockSignals(False)

    def _sync_stage_section_order(self, lanes=None):
        lanes = lanes if lanes is not None else self._notice_lanes_value()
        order = self._normalise_stage_section_order(lanes)
        self._put("style_stage_section_order", order)
        self._refresh_stage_section_order(lanes)

    def _move_stage_section_order(self, delta):
        if not hasattr(self, "stage_section_order"):
            return
        row = self.stage_section_order.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= self.stage_section_order.count():
            return
        item = self.stage_section_order.takeItem(row)
        self.stage_section_order.insertItem(target, item)
        self.stage_section_order.setCurrentRow(target)
        self._put("style_stage_section_order", [
            self.stage_section_order.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.stage_section_order.count())])

    def _reset_stage_section_order(self):
        lanes = self._notice_lanes_value()
        order = ["title", "rules"] + ["notice:" + str(lane["id"]) for lane in lanes] + ["queue"]
        self._put("style_stage_section_order", order)
        self._refresh_stage_section_order(lanes)

    def _set_stage_section_visible(self, section_id, value):
        visibility = self._get("style_stage_section_visible", {})
        visibility = copy.deepcopy(visibility) if isinstance(visibility, dict) else {}
        visibility[section_id] = bool(value)
        self._put("style_stage_section_visible", visibility)

    def _focus_stage_section_settings(self, item):
        # 双击一级区块，定位到它的详细外观设置卡片。
        if item is None:
            return
        section_id = item.data(Qt.ItemDataRole.UserRole)
        target = getattr(self, "_stage_module_targets", {}).get(section_id)
        if target is None:
            # 独立主题编辑器不修改标题文字；标题/要求栏的可视参数则收敛在「舞台基础显示」，作为无文字编辑时的最接近落点。
            target = getattr(self, "stage_base_card", None)
        if target is None:
            return
        if self._appearance_only:
            area = getattr(self, "_appearance_scroll", None)
        elif hasattr(self, "stack"):
            area = self.stack.widget(self.NAV.index("点歌板外观"))
        else:
            area = None
        if not isinstance(area, QScrollArea):
            return
        # 当前轮事件要先完成 QListWidget 的双击选择，否则立刻滚动在部分 Qt版本会被列表的焦点处理覆盖。
        QTimer.singleShot(0, lambda: area.ensureWidgetVisible(target, 0, 18))

    def _build_notice(self, v):
        # 公告为独立舞台区块：名称、单/多行、滚动和样式均逐条配置。
        self._notice_content_editable = (not self._appearance_only
                                         or self._include_stage_content)
        c, lay = self._card("公告栏")
        header = QHBoxLayout()
        title = QLabel("独立公告", c)
        title.setObjectName("sectionLabel")
        header.addWidget(title)
        header.addStretch(1)
        add_lane = btn("新增公告", "ghost mini", c)
        add_lane.clicked.connect(self._add_notice_lane)
        header.addWidget(add_lane)
        lay.addLayout(header)
        tip = QLabel("每条公告都是独立区块：可单独命名、启用、选择单行或多行并设置滚动。区块顺序在上方“外观编辑”中调整。", c)
        tip.setObjectName("hint")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.notice_lanes_host = QVBoxLayout()
        self.notice_lanes_host.setSpacing(8)
        lay.addLayout(self.notice_lanes_host)
        self._render_notice_lanes()
        v.addWidget(c)

    def _schedule_notice_preview(self):
        # 公告配置属于舞台预览项：比普通设置更快写回，避免误以为开关无效。
        if hasattr(self, "_save_timer"):
            self._save_timer.start(180)

    @staticmethod
    def _notice_lane_defaults(index=1, lane_id=None):
        return {"id": lane_id or "notice-%d" % index, "name": "公告 %d" % index,
                "enabled": False, "box": True, "text": "", "single_line": False,
                "background_opacity": 62,
                "scroll_mode": "loop", "direction": "left", "align": "left",
                "speed": 20.0, "pause": 1.0, "font_size": 13.5, "color": "f8fafc",
                "outline_enable": False, "outline_color": "000000", "outline_width": 1,
                "shadow_enable": False, "shadow_color": "000000", "shadow_blur": 3}

    @staticmethod
    def _next_notice_lane_id(lanes):
        used = {str(lane.get("id") or "") for lane in lanes if isinstance(lane, dict)}
        index = 1
        while "notice-%d" % index in used:
            index += 1
        return "notice-%d" % index

    def _notice_lanes_value(self):
        # 读取并标准化公告轨道；单条公告配置会转换为第一条轨道。
        raw = self._get("board_notice_lanes", [])
        lanes = []
        if isinstance(raw, list):
            for index, item in enumerate(raw):
                if not isinstance(item, dict):
                    continue
                lane = self._notice_lane_defaults(index=index + 1)
                raw_id = "".join(ch for ch in str(item.get("id") or "") if ch.isalnum() or ch in "_-")
                lane["id"] = raw_id or self._next_notice_lane_id(lanes)
                if any(existing.get("id") == lane["id"] for existing in lanes):
                    lane["id"] = self._next_notice_lane_id(lanes)
                lane["name"] = str(item.get("name") or lane["name"])
                lane["enabled"] = bool(item.get("enabled", self._get("board_notice_enable", False)))
                lane["box"] = bool(item.get("box", True))
                lane["background_opacity"] = item.get("background_opacity", lane["background_opacity"])
                lane["text"] = str(item.get("text") or "")
                lane["single_line"] = bool(item.get("single_line", self._get("board_notice_single_line", False)))
                lane["scroll_mode"] = item.get("scroll_mode") if item.get("scroll_mode") in ("loop", "reel") else "loop"
                lane["direction"] = item.get("direction") if item.get("direction") in ("left", "right") else "left"
                lane["align"] = item.get("align") if item.get("align") in ("left", "center", "right") else "left"
                try:
                    lane["speed"] = max(0.1, float(item.get("speed", lane["speed"])))
                    lane["pause"] = max(0.0, float(item.get("pause", lane["pause"])))
                    lane["font_size"] = max(1.0, min(999.0, float(item.get("font_size", lane["font_size"]))))
                    lane["background_opacity"] = max(0, min(100, int(lane["background_opacity"])))
                    lane["outline_width"] = max(0, min(999, int(item.get("outline_width", lane["outline_width"]))))
                    lane["shadow_blur"] = max(0, min(999, int(item.get("shadow_blur", lane["shadow_blur"]))))
                except (TypeError, ValueError):
                    pass
                lane["color"] = str(item.get("color") or lane["color"]).lstrip("#")
                lane["outline_enable"] = bool(item.get("outline_enable"))
                lane["outline_color"] = str(item.get("outline_color") or lane["outline_color"]).lstrip("#")
                lane["shadow_enable"] = bool(item.get("shadow_enable"))
                lane["shadow_color"] = str(item.get("shadow_color") or lane["shadow_color"]).lstrip("#")
                lanes.append(lane)
        if lanes:
            return lanes
        # 升级旧配置时保留原文本和滚动参数，用户无需重新录入第一条公告。
        lane = self._notice_lane_defaults()
        lane.update({
            "enabled": bool(self._get("board_notice_enable", False)),
            "text": str(self._get("board_notice_text", "") or ""),
            "single_line": bool(self._get("board_notice_single_line", False)),
            "scroll_mode": self._get("board_notice_scroll_mode", "loop"),
            "direction": self._get("board_notice_direction", "left"),
            "speed": float(self._get("board_notice_speed", 20.0) or 20.0),
            "pause": float(self._get("board_notice_marquee_pause", 1.0) or 1.0),
        })
        return [lane]

    def _put_notice_lanes(self, lanes):
        self._put("board_notice_lanes", lanes)
        self._sync_stage_section_order(lanes)
        self._schedule_notice_preview()

    def _render_notice_lanes(self):
        while self.notice_lanes_host.count():
            item = self.notice_lanes_host.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        lanes = self._notice_lanes_value()
        if not hasattr(self, "_stage_module_targets"):
            self._stage_module_targets = {}
        for section_id in list(self._stage_module_targets):
            if str(section_id).startswith("notice:"):
                self._stage_module_targets.pop(section_id, None)
        for index, lane in enumerate(lanes):
            box = QFrame(self)
            box.setStyleSheet("QFrame{background:#F8F9FD;border:1px solid #E5E7EF;border-radius:8px;}")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(10, 8, 10, 8)
            bl.setSpacing(6)
            head = QHBoxLayout()
            head.addWidget(QLabel("公告：%s" % lane["name"], box))
            head.addStretch(1)
            enabled = Switch("显示在舞台", box)
            enabled.setChecked(bool(lane["enabled"]))
            enabled.toggled.connect(lambda value, i=index: self._set_notice_lane(i, "enabled", bool(value)))
            head.addWidget(enabled)
            show_box = Switch("显示背景框", box)
            show_box.setChecked(bool(lane["box"]))
            show_box.toggled.connect(lambda value, i=index: self._set_notice_lane(i, "box", bool(value)))
            head.addWidget(show_box)
            remove = btn("删除", "link-danger mini", box)
            remove.setEnabled(len(lanes) > 1)
            remove.clicked.connect(lambda _=False, i=index: self._remove_notice_lane(i))
            head.addWidget(remove)
            bl.addLayout(head)
            if self._notice_content_editable:
                name = QLineEdit(lane["name"], box)
                name.setPlaceholderText("公告名称（仅设置页可见）")
                name.textChanged.connect(lambda value, i=index: self._set_notice_lane(i, "name", value.strip() or "公告 %d" % (i + 1)))
                self._row(bl, "名称", name)
                text = QTextEdit(box)
                # 公告往往是多段规则/活动说明。保留固定高度与内部滚动条，避免内容变长把整张外观设置页无限撑高；最小宽度约为旧框的 2.2 倍。
                text.setMinimumWidth(560)
                text.setFixedHeight(87)
                text.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
                text.setPlainText(lane["text"])
                text.setPlaceholderText("公告文字；单行模式会合并换行，超长时按本条设置滚动")
                text.textChanged.connect(lambda i=index, w=text: self._set_notice_lane(i, "text", w.toPlainText()))
                self._row(bl, "公告文字", text)
            single_line = Switch("单行显示（超长时自动滚动）", box)
            single_line.setChecked(bool(lane["single_line"]))
            single_line.toggled.connect(lambda value, i=index: self._set_notice_single_line(i, bool(value)))
            bl.addWidget(single_line)
            controls = QHBoxLayout()
            mode = WheelSafeComboBox(box)
            mode.addItem("无缝循环", "loop")
            mode.addItem("卷轴循环", "reel")
            mode.setCurrentIndex(max(0, mode.findData(lane["scroll_mode"])))
            mode.currentIndexChanged.connect(lambda _v, i=index, w=mode: self._set_notice_lane(i, "scroll_mode", w.currentData()))
            controls.addWidget(mode)
            direction = WheelSafeComboBox(box)
            direction.addItem("向左", "left")
            direction.addItem("向右", "right")
            direction.setCurrentIndex(max(0, direction.findData(lane["direction"])))
            direction.currentIndexChanged.connect(lambda _v, i=index, w=direction: self._set_notice_lane(i, "direction", w.currentData()))
            controls.addWidget(direction)
            align = WheelSafeComboBox(box)
            align.addItem("左对齐", "left")
            align.addItem("居中", "center")
            align.addItem("右对齐", "right")
            align.setCurrentIndex(max(0, align.findData(lane["align"])))
            align.currentIndexChanged.connect(lambda _v, i=index, w=align: self._set_notice_lane(i, "align", w.currentData()))
            controls.addWidget(align)
            speed = WheelSafeDoubleSpinBox(box)
            speed.setRange(0.1, 600.0)
            speed.setDecimals(2)
            speed.setValue(lane["speed"])
            speed.valueChanged.connect(lambda value, i=index: self._set_notice_lane(i, "speed", float(value)))
            controls.addWidget(speed)
            controls.addWidget(input_unit("秒/程", box))
            pause = WheelSafeDoubleSpinBox(box)
            pause.setRange(0.0, 600.0)
            pause.setDecimals(2)
            pause.setValue(lane["pause"])
            pause.valueChanged.connect(lambda value, i=index: self._set_notice_lane(i, "pause", float(value)))
            controls.addWidget(pause)
            controls.addWidget(input_unit("秒停留", box))
            controls_widget = QWidget(box)
            controls_widget.setLayout(controls)
            controls_widget.setVisible(bool(lane["single_line"]))
            bl.addWidget(controls_widget)
            opacity_row = QHBoxLayout()
            opacity_row.addWidget(QLabel("背景框不透明度", box))
            background_opacity = WheelSafeSlider(Qt.Orientation.Horizontal, box)
            background_opacity.setObjectName("appearanceSlider")
            background_opacity.setRange(0, 100)
            background_opacity.setValue(int(lane["background_opacity"]))
            background_opacity.setMaximumWidth(260)
            opacity_row.addWidget(background_opacity, 1)
            background_opacity_value = WheelSafeSpinBox(box)
            background_opacity_value.setRange(0, 100)
            background_opacity_value.setValue(background_opacity.value())
            background_opacity_value.setFixedWidth(88)
            opacity_row.addWidget(background_opacity_value)
            opacity_row.addWidget(input_unit("%", box))

            def set_notice_background_opacity(value, i=index):
                self._set_notice_lane(i, "background_opacity", int(value))

            def opacity_from_slider(value, spin=background_opacity_value,
                                    save=set_notice_background_opacity):
                spin.blockSignals(True)
                spin.setValue(int(value))
                spin.blockSignals(False)
                save(value)

            def opacity_from_spin(value, slider=background_opacity,
                                  save=set_notice_background_opacity):
                if slider.value() != int(value):
                    slider.setValue(int(value))
                else:
                    save(value)

            background_opacity.valueChanged.connect(opacity_from_slider)
            background_opacity_value.valueChanged.connect(opacity_from_spin)
            opacity_row.addStretch(1)
            bl.addLayout(opacity_row)
            style = QHBoxLayout()
            style.addWidget(QLabel("字号", box))
            font_size = WheelSafeDoubleSpinBox(box)
            font_size.setRange(1.0, 999.0)
            font_size.setDecimals(1)
            font_size.setValue(lane["font_size"])
            font_size.valueChanged.connect(lambda value, i=index: self._set_notice_lane(i, "font_size", float(value)))
            style.addWidget(font_size)
            style.addWidget(input_unit("px", box))
            style.addWidget(QLabel("文字色", box))
            color = ColorButton(lane["color"], box)
            color.changed.connect(lambda value, i=index: self._set_notice_lane(i, "color", value))
            style.addWidget(color)
            outline = Switch("描边", box)
            outline.setChecked(bool(lane["outline_enable"]))
            outline.toggled.connect(lambda value, i=index: self._set_notice_lane(i, "outline_enable", bool(value)))
            style.addWidget(outline)
            outline_color = ColorButton(lane["outline_color"], box)
            outline_color.changed.connect(lambda value, i=index: self._set_notice_lane(i, "outline_color", value))
            style.addWidget(outline_color)
            outline_width = WheelSafeSpinBox(box)
            outline_width.setRange(0, 999)
            outline_width.setValue(lane["outline_width"])
            outline_width.valueChanged.connect(lambda value, i=index: self._set_notice_lane(i, "outline_width", int(value)))
            style.addWidget(outline_width)
            style.addWidget(input_unit("px", box))
            style.addStretch(1)
            bl.addLayout(style)
            shadow = QHBoxLayout()
            shadow_enable = Switch("文字阴影", box)
            shadow_enable.setChecked(bool(lane["shadow_enable"]))
            shadow_enable.toggled.connect(lambda value, i=index: self._set_notice_lane(i, "shadow_enable", bool(value)))
            shadow.addWidget(shadow_enable)
            shadow.addWidget(QLabel("阴影色", box))
            shadow_color = ColorButton(lane["shadow_color"], box)
            shadow_color.changed.connect(lambda value, i=index: self._set_notice_lane(i, "shadow_color", value))
            shadow.addWidget(shadow_color)
            shadow_blur = WheelSafeSpinBox(box)
            shadow_blur.setRange(0, 999)
            shadow_blur.setValue(lane["shadow_blur"])
            shadow_blur.valueChanged.connect(lambda value, i=index: self._set_notice_lane(i, "shadow_blur", int(value)))
            shadow.addWidget(shadow_blur)
            shadow.addWidget(input_unit("px", box))
            shadow.addStretch(1)
            bl.addLayout(shadow)
            self.notice_lanes_host.addWidget(box)
            self._stage_module_targets["notice:" + str(lane["id"])] = box

    def _set_notice_lane(self, index, key, value):
        lanes = self._notice_lanes_value()
        if 0 <= index < len(lanes):
            lanes[index][key] = value
            self._put_notice_lanes(lanes)

    def _set_notice_single_line(self, index, value):
        self._set_notice_lane(index, "single_line", value)
        self._render_notice_lanes()

    def _add_notice_lane(self):
        lanes = self._notice_lanes_value()
        lane_id = self._next_notice_lane_id(lanes)
        lanes.append(self._notice_lane_defaults(len(lanes) + 1, lane_id))
        self._put_notice_lanes(lanes)
        self._render_notice_lanes()

    def _remove_notice_lane(self, index):
        lanes = self._notice_lanes_value()
        # 至少保留一个可关闭的公告槽，避免配置标准化时重新生成已删除的默认公告。
        if not (0 <= index < len(lanes)) or len(lanes) <= 1:
            return
        lanes.pop(index)
        self._put_notice_lanes(lanes)
        self._render_notice_lanes()

    def _build_special(self, v):
        c, lay = self._card("特殊功能")
        self._toggle(lay, "启用暂离", "halt_enable", True)
        self._line(lay, "暂离关键词", "halt_on_command", "先别唱")
        self._line(lay, "回来关键词", "halt_off_command", "回来了")
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel("自定义字体", c)
        lab.setFixedWidth(150)
        row.addWidget(lab)
        self.font_combo = WheelSafeComboBox()
        self.font_combo.setEditable(True)
        self.font_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.font_combo.setEditText(str(self._get("style_custom_font") or ""))
        self.font_combo.currentTextChanged.connect(
            lambda v: self._put("style_custom_font", v.strip() or None))
        row.addWidget(self.font_combo, 1)
        lay.addLayout(row)
        self.api.get("/api/util/font", on_result=self._on_fonts)
        v.addWidget(c)

    def _on_fonts(self, res, err):
        if err or not res:
            return
        fonts = res.get("fonts") or []
        if hasattr(self, "font_combo"):
            cur = self.font_combo.currentText()
            self.font_combo.blockSignals(True)
            self.font_combo.clear()
            for f in fonts:
                self.font_combo.addItem(f)
            custom = res.get("custom_font")
            self.font_combo.setEditText(cur or custom or "")
            self.font_combo.blockSignals(False)

    # ================= 黑名单 =================
    def _build_blacklist(self, v):
        c, lay = self._card("黑名单")
        form = QHBoxLayout()
        form.setSpacing(8)
        self.bl_name = QLineEdit(c)
        self.bl_name.setPlaceholderText("用户名（必填）")
        self.bl_name.setFixedWidth(170)
        form.addWidget(self.bl_name)
        self.bl_uid = QLineEdit(c)
        self.bl_uid.setPlaceholderText("UID（可选）")
        self.bl_uid.setFixedWidth(140)
        form.addWidget(self.bl_uid)
        self.bl_days = WheelSafeComboBox(c)
        for label, days in [("3天", 3), ("7天", 7), ("30天", 30), ("365天", 365), ("永久", 0)]:
            self.bl_days.addItem(label, days)
        form.addWidget(self.bl_days)
        add = btn("添加", "primary", c)
        add.clicked.connect(self._bl_add)
        form.addWidget(add)
        form.addStretch(1)
        lay.addLayout(form)
        self.bl_table = QTableWidget(0, 4, c)
        self.bl_table.setHorizontalHeaderLabels(["用户名", "OpenId", "结束时间", "操作"])
        self.bl_table.verticalHeader().setVisible(False)
        self.bl_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.bl_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.bl_table.setAlternatingRowColors(True)
        header = self.bl_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.bl_table.verticalHeader().setDefaultSectionSize(34)
        # 固定高度 + 分页（避免长列表把设置页撑满；每页 8 条）
        self.bl_table.setFixedHeight(336)
        lay.addWidget(self.bl_table, 0)
        prow = QHBoxLayout()
        self.bl_prev = btn("上一页", "ghost mini", c)
        self.bl_prev.clicked.connect(lambda: self._refresh_blacklist(self.bl_skip - 8))
        prow.addWidget(self.bl_prev)
        self.bl_page = QLabel("", c)
        self.bl_page.setObjectName("hint")
        prow.addWidget(self.bl_page)
        self.bl_next = btn("下一页", "ghost mini", c)
        self.bl_next.clicked.connect(lambda: self._refresh_blacklist(self.bl_skip + 8))
        prow.addWidget(self.bl_next)
        prow.addStretch(1)
        lay.addLayout(prow)
        v.addWidget(c, 0)

    BL_PAGE = 8

    def _refresh_blacklist(self, skip=0):
        if not hasattr(self, "bl_table"):
            return
        self.bl_skip = max(0, skip)
        self.bl_prev.setEnabled(self.bl_skip > 0)
        self.api.post("/api/blacklist", {"take": self.BL_PAGE, "skip": self.bl_skip},
                      on_result=self._on_blacklist)

    def _on_blacklist(self, res, err):
        if err:
            return
        items = (res or {}).get("items") or []
        total = (res or {}).get("count") or 0
        self.bl_table.setRowCount(len(items))
        for r, it in enumerate(items):
            self.bl_table.setItem(r, 0, QTableWidgetItem(it.get("user_name") or "-"))
            self.bl_table.setItem(r, 1, QTableWidgetItem(it.get("user_open_id") or "-"))
            self.bl_table.setItem(r, 2, QTableWidgetItem(_fmt(it.get("end_time"))))
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(2, 0, 2, 0)
            remove = btn("移除", "link-danger", w)
            remove.clicked.connect(lambda _, iid=it.get("id"): self._bl_remove(iid))
            h.addWidget(remove)
            self.bl_table.setCellWidget(r, 3, w)
        # 页码
        pg = self.bl_skip // self.BL_PAGE + 1
        pages = max(1, (total + self.BL_PAGE - 1) // self.BL_PAGE)
        self.bl_page.setText("第 %d/%d 页（共 %d 条）" % (pg, pages, total))
        self.bl_next.setEnabled(self.bl_skip + self.BL_PAGE < total)
        self.bl_table.clearSelection()

    def _bl_add(self):
        name = self.bl_name.text().strip()
        if not name:
            self.mw.toast("用户名必填", "error")
            return
        days = self.bl_days.currentData()
        end = "" if not days else (datetime.now() + timedelta(days=int(days))).isoformat(timespec="seconds")
        body = {"user_name": name, "user_id_text": self.bl_uid.text().strip() or None,
                "end_time": end}

        def cb(res, err):
            if err:
                self.mw.toast("添加失败：%s" % err, "error")
                return
            self.mw.toast("已添加至黑名单", "ok")
            self.bl_name.clear()
            self.bl_uid.clear()
            self._refresh_blacklist()
        self.api.post("/api/blacklist/add", body, on_result=cb)

    def _bl_remove(self, iid):
        def cb(res, err):
            if err:
                self.mw.toast("移除失败：%s" % err, "error")
                return
            self.mw.toast("已移除", "ok")
            self._refresh_blacklist()
        self.api.get("/api/blacklist/remove", {"id": iid}, on_result=cb)

    # ================= 直播间 =================
    def _build_room(self, v):
        c, lay = self._card("直播间")
        srow = QHBoxLayout()
        self.room_status = QLabel("", c)
        self.room_status.setObjectName("chipRoom")
        srow.addWidget(self.room_status)
        self.room_open = btn("打开直播间", "primary mini", c)
        self.room_open.setEnabled(False)
        self.room_open.clicked.connect(self._open_room)
        srow.addWidget(self.room_open)
        self.room_retry = btn("重新连接", "mini", c)
        self.room_retry.clicked.connect(self._retry_room)
        self._retry_deadline = 0.0
        self._manual_retry_deadline = 0.0
        self._retry_countdown = QTimer(self)
        self._retry_countdown.setInterval(200)
        self._retry_countdown.timeout.connect(self._update_retry_text)
        srow.addWidget(self.room_retry)
        srow.addStretch(1)
        lay.addLayout(srow)
        requested_stage_port = int(self._get("stage_port", 32768) or 32768)
        actual_stage_port = int(self.port)
        port_hint = ("当前实际舞台端口：%d（%d 被占用，已自动避让；下方链接使用此端口）"
                     % (actual_stage_port, requested_stage_port)
                     if actual_stage_port != requested_stage_port else
                     "当前实际舞台端口：%d；管理界面使用独立本机端口。修改后重启生效。"
                     % actual_stage_port)
        self._spin(lay, "OBS 舞台端口", "stage_port", 1, 65535, 32768, hint=port_hint)
        # ---- 读取方式切换（复用同一参数输入框：openlive=房间身份码 / room=直播间号） ----
        self.source_combo = self._combo(lay, "读取方式", "blive_source",
                                        [("官方开放平台（身份码）", "openlive"), ("直播间弹幕（房间号）", "room")], "openlive")
        paramrow = QHBoxLayout()
        paramrow.setSpacing(8)
        self._param_label = QLabel("房间身份码", c)
        self._param_label.setFixedWidth(150)
        paramrow.addWidget(self._param_label)
        self._param_edit = QLineEdit("", c)
        self._param_edit.textChanged.connect(lambda t: self._put(self._param_key, t))
        paramrow.addWidget(self._param_edit, 1)
        self._getcode_btn = btn("直达获取身份码", "ghost mini", c)
        self._getcode_btn.clicked.connect(self._open_code_url)
        paramrow.addWidget(self._getcode_btn, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(paramrow)
        self._param_tip = QLabel("", c)
        self._param_tip.setObjectName("hint")
        self._param_tip.setWordWrap(True)
        lay.addWidget(self._param_tip)
        self._openlive_credentials_card = Card(c, shadow=False)
        credentials_layout = QVBoxLayout(self._openlive_credentials_card)
        credentials_layout.setContentsMargins(14, 10, 14, 10)
        credentials_layout.setSpacing(6)
        credentials_title = QLabel("开放平台开发者凭据", self._openlive_credentials_card)
        credentials_title.setObjectName("cardTitle")
        credentials_layout.addWidget(credentials_title)
        self._openlive_credential_edits = {}
        credential_fields = (
            ("openlive_app_id", "App ID", False),
            ("openlive_access_key_id", "Access Key ID", False),
            ("openlive_access_key_secret", "Access Key Secret", True),
        )
        for key, caption, secret in credential_fields:
            edit = QLineEdit(self._openlive_credentials_card)
            edit.setObjectName(key)
            edit.setText(str(self._get(key, "") or ""))
            if secret:
                edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.textChanged.connect(lambda value, config_key=key: self._put(config_key, value.strip()))
            self._openlive_credential_edits[key] = edit
            self._row(credentials_layout, caption, edit)
        credentials_tip = QLabel("凭据仅保存在本机配置中；GitHub 发行版不预置开发者凭据。", self._openlive_credentials_card)
        credentials_tip.setObjectName("hint")
        credentials_layout.addWidget(credentials_tip)
        lay.addWidget(self._openlive_credentials_card)
        login_row = QHBoxLayout()
        login_row.setSpacing(8)
        self.room_login_status = QLabel("登录状态读取中…", c)
        self.room_login_status.setObjectName("hint")
        login_row.addWidget(self.room_login_status)
        self.room_login_btn = btn("登录 B站账号（可选）", "ghost mini", c)
        # 登录按钮是状态驱动的单一入口：已保存凭据时改为安全删除入口，避免“已登录”旁仍只显示登录按钮而让隐私清理功能不可发现。
        self._room_login_credentials_saved = False
        self.room_login_btn.clicked.connect(self._handle_room_login_action)
        login_row.addWidget(self.room_login_btn)
        login_row.addStretch(1)
        lay.addLayout(login_row)
        self._param_key = "room_code"
        # 先回填旧绑定值，防止初始化切换处理器把空输入框写回已保存的身份码。
        self._param_edit.blockSignals(True)
        self._param_edit.setText(str(self._get(self._param_key, "") or ""))
        self._param_edit.blockSignals(False)
        self._on_source_changed(0)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self._on_room_changed({})
        self._refresh_room_login_status()
        src_card = Card(c, shadow=False)
        sv = QVBoxLayout(src_card)
        sv.setContentsMargins(14, 10, 14, 10)
        sv.setSpacing(6)
        for path in ("/stage",):
            row = QHBoxLayout()
            url = "http://127.0.0.1:%d%s" % (self.port, path)
            label = QLabel(url, src_card)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setStyleSheet("font-family:Consolas;font-size:13px;color:#4F46E5;")
            row.addWidget(label, 1)
            cp = btn("复制", "ghost mini", src_card)
            cp.clicked.connect(lambda _, u=url: self._copy_source(u))
            row.addWidget(cp)
            sv.addLayout(row)
        tip = QLabel("复制成功后请粘贴进 OBS 浏览器源地址栏，并刷新缓存", src_card)
        tip.setObjectName("hint")
        sv.addWidget(tip)
        lay.addWidget(src_card)
        trow = QHBoxLayout()
        log_btn = btn("打开日志文件夹", "ghost", c)
        log_btn.clicked.connect(self._open_log)
        trow.addWidget(log_btn)
        pack_btn = btn("发送问题定位文件", "ghost", c)
        pack_btn.clicked.connect(self._pack_log)
        trow.addWidget(pack_btn)
        trow.addStretch(1)
        lay.addLayout(trow)
        v.addWidget(c)

        # ---- 弹幕监视面板（直播间卡下方展示读到的每条弹幕/SC） ----
        self._build_watch_panel(v)

    def _on_source_changed(self, _idx):
        # 读取方式切换：复用同一参数输入框（label/提示/绑定键随模式变化）
        if not hasattr(self, "_param_edit"):
            return
        if self.cfg is not None:
            self._put(self._param_key, self._param_edit.text())
        room_mode = str(self.source_combo.currentData() or "openlive") == "room"
        self._param_key = "room_id" if room_mode else "room_code"
        self._param_label.setText("直播间号" if room_mode else "房间身份码")
        if hasattr(self, "_getcode_btn"):
            self._getcode_btn.setVisible(not room_mode)  # 身份码模式才显示"直达获取身份码"
            self._openlive_credentials_card.setVisible(not room_mode)
        if hasattr(self, "room_login_btn"):
            self.room_login_btn.setVisible(room_mode)
            self.room_login_status.setVisible(room_mode)
            if room_mode:
                self._refresh_room_login_status()
        self._param_tip.setText(
            "房间号模式无需开放平台：填写直播间号（支持短号）即可接收弹幕，自带大航海与粉丝牌状态；保存后自动重连。"
            if room_mode else
            "注意：身份码在 B站开放平台「主播中心 → 我的房间 → 开播设置」中查看"
            "（link.bilibili.com/p/center/index#/my-room/start-live），"
            "不是直播间号（纯数字）。填错会返回 7007 身份码错误。")
        self._param_edit.blockSignals(True)
        self._param_edit.setText(str(self._get(self._param_key, "") or ""))
        self._param_edit.blockSignals(False)

    def _refresh_room_login_status(self):
        if not hasattr(self, "room_login_status"):
            return
        def done(res, err):
            if err:
                self.room_login_status.setText("未登录（游客读取）")
                self._set_room_login_button(False)
                return
            logged = bool((res or {}).get("logged_in"))
            uid = str((res or {}).get("uid") or "")
            persistent = bool((res or {}).get("persistent"))
            credentials_saved = bool((res or {}).get("credentials_saved", persistent))
            if logged:
                self.room_login_status.setText(
                    ("已登录（已保存）" if credentials_saved else "已登录")
                    + (" · UID %s" % uid if uid else ""))
            elif credentials_saved:
                self.room_login_status.setText("已保存凭据（当前未连接）")
            else:
                self.room_login_status.setText("未登录（游客读取）")
            self._set_room_login_button(credentials_saved)
        self.api.get("/api/room-login/status", on_result=done)

    def _set_room_login_button(self, credentials_saved):
        # 根据本机持久化凭据更新单一登录/删除入口。
        self._room_login_credentials_saved = bool(credentials_saved)
        if self._room_login_credentials_saved:
            self.room_login_btn.setText("删除已储存的凭据")
            self.room_login_btn.setToolTip("删除本机保存的 B站登录凭据，并以游客身份重新连接房间。")
        else:
            self.room_login_btn.setText("登录 B站账号（可选）")
            self.room_login_btn.setToolTip("扫码登录后，房间号弹幕可获得更完整的用户信息。")
        self.room_login_btn.setEnabled(True)

    def _handle_room_login_action(self):
        if self._room_login_credentials_saved:
            self._delete_room_credentials()
        else:
            self._start_room_login()

    def _start_room_login(self):
        if str(self.source_combo.currentData() or "openlive") != "room":
            self.mw.toast("请先切换到“直播间弹幕（房间号）”模式", "warn")
            return
        self.room_login_btn.setEnabled(False)
        def done(res, err):
            self.room_login_btn.setEnabled(True)
            if err or not res or not res.get("url"):
                self.mw.toast("获取登录二维码失败，请检查网络后重试", "bad")
                return
            self._show_room_login_qr(str(res["url"]), str(res.get("qrcode_key") or ""))
        self.api.post("/api/room-login/qrcode", {}, on_result=done)

    def _show_room_login_qr(self, url, qrcode_key):
        dialog = QDialog(self.mw)
        dialog.setWindowTitle("登录 B站账号")
        dialog.setModal(True)
        dialog.setMinimumWidth(360)
        lay = QVBoxLayout(dialog)
        intro = QLabel("请用哔哩哔哩手机客户端扫码并确认登录。\n登录状态会保存在本机，不会写入主题；可随时在此页删除已储存的凭据。", dialog)
        intro.setWordWrap(True)
        lay.addWidget(intro)
        qr_view = QLabel(dialog)
        qr_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        try:
            import qrcode
            qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M,
                               box_size=1, border=2)
            qr.add_data(url)
            qr.make(fit=True)
            matrix = qr.get_matrix()
            size = len(matrix)
            image = QImage(size, size, QImage.Format.Format_RGB32)
            for y, row in enumerate(matrix):
                for x, cell in enumerate(row):
                    image.setPixel(x, y, 0xFF000000 if cell else 0xFFFFFFFF)
            qr_view.setPixmap(QPixmap.fromImage(image).scaled(
                260, 260, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation))
        except Exception as exc:
            # 不吞掉实际异常；内置依赖损坏时，用户和日志都能得到可定位的原因。
            logging.getLogger(__name__).exception("生成房间号登录二维码失败")
            qr_view.setText("二维码生成失败（%s）。请检查内置依赖后重试。" % type(exc).__name__)
        lay.addWidget(qr_view)
        state = QLabel("等待扫码…", dialog)
        state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(state)
        close_btn = btn("关闭", "ghost", dialog)
        close_btn.clicked.connect(dialog.reject)
        lay.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignCenter)
        timer = QTimer(dialog)
        pending = {"value": False}

        def poll():
            if pending["value"]:
                return
            pending["value"] = True
            def polled(res, err):
                pending["value"] = False
                if err:
                    state.setText("登录状态查询失败，正在重试…")
                    return
                status = (res or {}).get("status")
                if status == "success":
                    timer.stop()
                    state.setText("登录成功，正在重新连接弹幕…")
                    self.mw.toast("B站登录成功，房间号弹幕将使用登录身份重新连接", "ok")
                    self._refresh_room_login_status()
                    QTimer.singleShot(600, dialog.accept)
                elif status == "scanned":
                    state.setText("已扫码，请在手机上确认登录…")
                elif status == "expired":
                    timer.stop()
                    state.setText("二维码已过期，请关闭后重新获取。")
                elif status == "error":
                    timer.stop()
                    state.setText((res or {}).get("message") or "登录失败，请重新获取二维码。")
                else:
                    state.setText("等待扫码…")
            self.api.get("/api/room-login/poll", {"qrcode_key": qrcode_key}, on_result=polled)

        timer.timeout.connect(poll)
        timer.start(1200)
        poll()
        dialog.finished.connect(lambda _=0: timer.stop())
        self._room_login_dialog = dialog
        dialog.exec()

    def _delete_room_credentials(self):
        if not confirm(self.mw,
                       "确认删除本机保存的 B站登录凭据？\n\n删除后将以游客身份重新连接房间。",
                       "删除已储存的凭据"):
            return
        self.room_login_btn.setEnabled(False)
        def done(res, err):
            if err:
                self.room_login_btn.setEnabled(True)
                self.mw.toast("删除已储存的凭据失败", "bad")
                return
            self.mw.toast("已删除本机保存的登录凭据", "ok")
            self._refresh_room_login_status()
        self.api.delete("/api/room-login", on_result=done)

    def _build_watch_panel(self, v):
        # 弹幕监视：设置页内轮询 /api/live/watch 展示两个通道读到的原始消息。
        self._watch_table = QTableWidget(0, 6, self)
        self._watch_table.setHorizontalHeaderLabels(["时间", "来源", "类型", "用户", "内容", "守卫/粉丝牌"])
        self._watch_table.verticalHeader().setVisible(False)
        self._watch_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._watch_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._watch_table.setColumnWidth(0, 96)
        self._watch_table.setColumnWidth(1, 52)
        self._watch_table.setColumnWidth(2, 44)
        self._watch_table.setColumnWidth(3, 110)
        self._watch_table.setColumnWidth(4, 260)
        self._watch_table.setColumnWidth(5, 180)
        self._watch_table.horizontalHeader().setStretchLastSection(True)
        self._watch_table.setMaximumHeight(240)
        wc, wlay = self._card("弹幕监视")
        wlay.addWidget(self._watch_table)
        hint = QLabel("每 2 秒刷新：显示读取通道收到的弹幕/SC（含大航海与粉丝牌状态），用于验证点歌链路。", wc)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        wlay.addWidget(hint)
        v.addWidget(wc)
        if hasattr(self, "_watch_timer"):
            self._watch_timer.stop()
            self._watch_timer.deleteLater()
        self._watch_timer = QTimer(self)
        self._watch_timer.timeout.connect(self._refresh_watch)

    def _watch_should_run(self):
        return (not self._appearance_only
                and hasattr(self, "stack")
                and self.stack.currentIndex() == self.NAV.index("直播间")
                and getattr(self.mw, "stack", None) is not None
                and self.mw.stack.currentWidget() is self
                and self.isVisible())

    def _sync_watch_timer(self):
        if not hasattr(self, "_watch_timer"):
            return
        if self._watch_should_run():
            if not self._watch_timer.isActive():
                self._watch_timer.start(2000)
                self._refresh_watch()
        else:
            self._watch_timer.stop()

    def _refresh_watch(self):
        if not hasattr(self, "_watch_table"):
            return
        self.api.get("/api/live/watch", {"take": 100}, on_result=self._render_watch)

    def _render_watch(self, res, err):
        if err or not res or not hasattr(self, "_watch_table"):
            return
        items = res.get("items") or []
        guard_text = {0: "用户", 1: "总督", 2: "提督", 3: "舰长"}
        tbl = self._watch_table
        sb = tbl.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4   # 用户位于底部 → 刷新后保持底部（最新追加可见）；上翻时不被强拉
        tbl.setRowCount(0)
        tbl.setRowCount(len(items))
        for row, it in enumerate(items):             # 最新在最下（追加式）
            import datetime
            when = datetime.datetime.fromtimestamp((it.get("ts") or 0) / 1000)
            g = guard_text.get(int(it.get("guard") or 0), "用户")
            medal = ""
            if it.get("medal"):
                medal = "%s Lv%s%s" % (it.get("medal"), it.get("medal_lv"),
                                       " 佩" if it.get("wear") else "")
            cells = [
                when.strftime("%m-%d %H:%M:%S"),              # 时间
                "房间号" if it.get("source") == "room" else "身份码",
                "SC" if it.get("kind") == "sc" else "弹幕",
                str(it.get("user") or ""),
                str(it.get("msg") or "") + ((" ￥%s" % it.get("price")) if it.get("price") else ""),
                (it.get("kind") == "sc" and g == "用户" and it.get("price") and "SC用户" or g) + " · " + medal,
            ]
            for col, text in enumerate(cells):
                cell = QTableWidgetItem(str(text))
                tbl.setItem(row, col, cell)
        if at_bottom:
            tbl.scrollToBottom()

    def focus_room_section(self):
        # 切到直播间分区并聚焦参数输入框（队列页「连接直播间」入口）。
        try:
            idx = self.NAV.index("直播间")
        except ValueError:
            return
        self._on_nav(idx)
        if hasattr(self, "_param_edit"):
            self._param_edit.setFocus()

    def _on_room_changed(self, res):
        if hasattr(self, "room_retry"):
            seconds = int((res or {}).get("retry_seconds") or 0)
            import time
            self._retry_deadline = time.monotonic() + seconds if seconds else 0.0
            self._update_retry_text()
            if seconds:
                self._retry_countdown.start()
        if not hasattr(self, "room_status"):
            return
        if res and res.get("connected"):
            self._room_id = res.get("room_id")
            self.room_status.setText(
                f'<span style="color:{theme.SUCCESS};font-weight:bold;">●</span> 已连接房间 {res.get("room_id")}'
                + ("（%s）" % res.get("user_name") if res.get("user_name") else ""))
            self.room_open.setEnabled(bool(res.get("room_id")))
        else:
            self._room_id = None
            self.room_status.setText(
                f'<span style="color:{theme.BADGE_LOCK};font-weight:bold;">●</span> 未连接')
            self.room_open.setEnabled(False)

    def _update_retry_text(self):
        import math
        import time
        seconds = max(0, math.ceil(self._retry_deadline - time.monotonic())) if self._retry_deadline else 0
        manual = max(0, math.ceil(self._manual_retry_deadline - time.monotonic()))
        self.room_retry.setText("立即重试（%d秒）" % seconds if seconds else "重新连接")
        self.room_retry.setEnabled(not manual)
        if not seconds and not manual:
            self._retry_countdown.stop()

    def _retry_room(self):
        import time
        if time.monotonic() < self._manual_retry_deadline:
            return
        self._manual_retry_deadline = time.monotonic() + 5
        self.room_retry.setEnabled(False)
        self._retry_countdown.start()
        def done(result, error):
            if error:
                self.api_error(error)
            self.api.get("/api/status/room", on_result=lambda res, err: self._on_room_changed(res or {}))
        self.api.post("/api/room/reconnect", {}, on_result=done)

    def _open_room(self):
        if self._room_id:
            QDesktopServices.openUrl(QUrl("https://live.bilibili.com/%s" % self._room_id))

    def _open_code_url(self):
        QDesktopServices.openUrl(QUrl("https://link.bilibili.com/p/center/index#/my-room/start-live"))

    def _copy_source(self, url):
        copy_text(url)
        self.mw.toast("复制成功，请复制进浏览器源地址栏，并刷新缓存", "ok")

    def _open_log(self):
        def cb(res, err):
            if err:
                self.api_error(err)
                return
            self.mw.toast("已打开日志文件夹", "ok")
        self.api.get("/api/util/log", on_result=cb)

    def _pack_log(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存问题定位文件", "点歌姬日志.zip",
                                              "ZIP 文件 (*.zip)",
                                              options=QFileDialog.Option.DontUseNativeDialog)
        if not path:
            return

        def cb(res, err):
            if err:
                self.api_error(err)
                return
            try:
                with open(path, "wb") as f:
                    f.write(res)
                self.mw.toast("已保存问题定位文件", "ok")
            except OSError as e:
                self.mw.toast("保存失败：%s" % e, "error")
        self.api.download("/api/util/log/upload", on_result=cb)

    # ================= 关于 =================
    def _build_about(self, v):
        c, lay = self._card("关于")
        title = QLabel("点歌姬", c)
        title.setStyleSheet("font-size:18px;font-weight:bold;")
        lay.addWidget(title)
        version = QLabel("版本：%s" % APP_VERSION, c)
        version.setObjectName("hint")
        lay.addWidget(version)
        author = QLabel("作者：DeepSeek V4.1、GLM5.3、ChatGPT、快乐童年yy", c)
        lay.addWidget(author)
        licenses = btn("查看开源许可", "ghost", c)
        licenses.clicked.connect(self._open_open_source_licenses)
        lay.addWidget(licenses, 0, Qt.AlignmentFlag.AlignLeft)
        v.addWidget(c)

    def _open_open_source_licenses(self):
        # 显示随程序分发的全部第三方包及其元数据中的许可证声明。
        dialog = QDialog(self.mw)
        dialog.setWindowTitle("第三方开源项目与许可证")
        dialog.setModal(True)
        dialog.resize(780, 560)
        layout = QVBoxLayout(dialog)
        intro = QLabel("下列为点歌姬随程序分发并实际使用的第三方开源项目。"
                       "许可证以随附包的 METADATA 声明为准；许可证原文保存在 vendor 目录的对应包内。", dialog)
        intro.setObjectName("hint")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        vendor_dir = db.program_path("vendor")
        packages = []
        try:
            from importlib.metadata import distributions
            found = {}
            for distribution in distributions(path=[vendor_dir]):
                meta = distribution.metadata
                name = str(meta.get("Name") or distribution.name or "未知项目")
                normalized = name.casefold()
                license_name = str(meta.get("License-Expression") or meta.get("License") or "详见随附 LICENSE 文件")
                if license_name.strip().lower() in ("", "unknown"):
                    license_name = "详见随附 LICENSE 文件"
                found[normalized] = (name, str(meta.get("Version") or "—"), license_name)
            packages = sorted(found.values(), key=lambda item: item[0].casefold())
        except Exception:
            packages = []

        table = QTableWidget(len(packages), 3, dialog)
        table.setHorizontalHeaderLabels(["开源项目", "版本", "开源协议"])
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        for row, (name, version, license_name) in enumerate(packages):
            table.setItem(row, 0, QTableWidgetItem(name))
            table.setItem(row, 1, QTableWidgetItem(version))
            table.setItem(row, 2, QTableWidgetItem(license_name))
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table, 1)

        if not packages:
            table.setVisible(False)
            missing = QLabel("未读取到内置依赖元数据。请确认 vendor 目录完整。", dialog)
            missing.setObjectName("hint")
            layout.addWidget(missing)
        close = btn("关闭", "primary", dialog)
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()

