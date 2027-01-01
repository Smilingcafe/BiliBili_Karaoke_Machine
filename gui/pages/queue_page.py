# 队列页：状态卡、工具栏、可拖拽歌曲列表、歌曲更多操作弹窗。
import json
import math
from datetime import datetime

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from shiboken6 import isValid
from PySide6.QtGui import QCursor, QDrag, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QListView, QStackedWidget, QVBoxLayout, QWidget, QSizePolicy,
    QGridLayout, QMenu, QToolButton, QLayout,
)

from .. import theme
from ..icons import icon as line_icon
from ..widgets import (Badge, Card, EmptyState, FlowLayout, Switch, UndoShortcutFilter, btn,
                       clamp_dialog, confirm, copy_text, elided_label)
from . import Page

GUARD_TEXT = {1: "总督", 2: "提督", 3: "舰长"}
# B 站大航海角色色：总督金、提督紫、舰长蓝。使用浅底深字，保证管理端可读性。
GUARD_BADGE_STYLE = {
    1: ("#FFF3CD", "#946A00"),
    2: ("#F1E7FF", "#783AB5"),
    3: ("#E1F2FF", "#247ABC"),
}
UNDO_HISTORY_LIMIT = 20  # 人为队列操作至少保留 10 次；额外余量避免频繁操作过早挤掉历史。
# 点歌人信息区固定为截图最大间距的约 70%。它随时间戳整体移动，但自身宽度不随窗口尺寸逐像素变化，避免拖动窗口时 ID 在日期左侧来回虚晃。
REQUESTER_COLUMN_WIDTH = 270
TIME_COLUMN_WIDTH = 156  # 跨年时间同样完整展示。
ACTION_COLUMN_WIDTH = 106  # 演唱图标使用紧凑点击槽，四槽固定占位，避免窄窗口过度压缩歌名。


def sc_badge_style(price):
    # B 站醒目留言官方价格档位底栏色：30/50/100/500/1000/2000 元。
    try:
        price = float(price or 0)
    except (TypeError, ValueError):
        price = 0
    if price >= 2000:
        return "#AB1A32"
    if price >= 1000:
        return "#E54D4D"
    if price >= 500:
        return "#E09443"
    if price >= 100:
        return "#E2B52B"
    if price >= 50:
        return "#427D9E"
    return "#2A60B2"


def fmt_ts(s):
    # ISO 时间 → 'MM-dd HH:mm'；跨年带年份。
    if not s:
        return "-"
    try:
        dt = datetime.fromisoformat(s)
    except Exception:
        return str(s)[:16]
    now = datetime.now()
    if dt.year == now.year:
        return dt.strftime("%m-%d %H:%M")
    return dt.strftime("%Y-%m-%d %H:%M")


class _CooldownUserLabel(QLabel):
    # 姓名布局保持不变，延迟悬停后用独立提示层查询并展示用户普通点歌 CD。

    def __init__(self, text, user_name, song_id, page, parent):
        super().__init__(text, parent)
        self._user_name = user_name
        self._song_id = song_id
        self._page = page
        self._hovered = False
        self._generation = 0
        self._pending = False
        self._bubble = QLabel(self, Qt.WindowType.ToolTip)
        self._bubble.setTextFormat(Qt.TextFormat.PlainText)
        self._bubble.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._bubble.setStyleSheet(
            "QLabel{background:#FFFFFF;color:#374151;border:1px solid #DDE1EC;"
            "border-radius:6px;padding:7px 10px;font-size:13px;}")
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(500)
        self._delay.setTimerType(Qt.TimerType.PreciseTimer)
        self._delay.timeout.connect(self._request_cooldown)
        self._refresh = QTimer(self)
        self._refresh.setInterval(1000)
        self._refresh.timeout.connect(self._request_cooldown)

    def enterEvent(self, event):
        super().enterEvent(event)
        self._hovered = True
        self._generation += 1
        self._delay.start()

    def _dismiss(self):
        self._hovered = False
        self._generation += 1
        self._delay.stop()
        self._refresh.stop()
        self._bubble.hide()

    def leaveEvent(self, event):
        self._dismiss()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._dismiss()
        super().hideEvent(event)

    def mousePressEvent(self, event):
        self._dismiss()
        super().mousePressEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            return True
        return super().event(event)

    def _request_cooldown(self):
        if not self._hovered or not self.isVisible() or self._pending:
            return
        self._pending = True
        generation = self._generation

        def done(result, error):
            # 队列刷新可能销毁旧行；迟到的后台回调不能访问已删除的 Qt 对象或重新弹出气泡。
            if not isValid(self):
                return
            self._pending = False
            if generation != self._generation or not self._hovered or not self.isVisible():
                if self._hovered and self.isVisible() and not self._delay.isActive():
                    self._request_cooldown()
                return
            remaining = (result or {}).get("remaining_seconds")
            if error:
                text = "查询失败"
            elif remaining is None:
                text = "此记录没有用户身份，无法查询"
            else:
                seconds = max(0, math.ceil(remaining))
                hours, seconds = divmod(seconds, 3600)
                minutes, seconds = divmod(seconds, 60)
                value = ("%d小时%02d分%02d秒" % (hours, minutes, seconds) if hours
                         else "%d分%02d秒" % (minutes, seconds))
                text = "点歌 CD：剩余 " + value if hours or minutes or seconds else "点歌 CD：已冷却"
            self._bubble.setText(self._user_name + "\n" + text)
            self._bubble.adjustSize()
            point = self.mapToGlobal(QPoint(0, -self._bubble.height() - 6))
            screen = self.screen().availableGeometry()
            point.setX(max(screen.left(), min(point.x(), screen.right() - self._bubble.width() + 1)))
            point.setY(max(screen.top(), point.y()))
            self._bubble.move(point)
            self._bubble.show()
            if not self._refresh.isActive():
                self._refresh.start()

        self._page.api.get("/api/song/user-cooldown", {"id": self._song_id}, on_result=done)


class DragList(QListWidget):
    # 支持行内拖拽的列表；rowsMoved 后通知页面提交新顺序。

    DRAG_PREVIEW_OPACITY = 0.46

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        # 队列行必须以可见视口为准，不能由某行的自然 sizeHint 撑出横向滚动区域，否则小窗口会把最右侧时间戳裁到视口之外。
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSpacing(0)
        self._drag_overlay = None
        self._drag_overlay_timer = QTimer(self)
        self._drag_overlay_timer.setInterval(16)
        self._drag_overlay_timer.timeout.connect(self._move_drag_overlay)
        self.model().rowsMoved.connect(self._on_rows_moved)

    def resizeEvent(self, event):
        # 一次尺寸事件只绘制布局完成后的最终行位置。
        #
        # QListWidget 的嵌入行在 Windows 连续拖拽缩放时会先移动父视口、再依次重排子控件；若每一步都立即重绘，旧坐标会短暂留在屏幕上而形成虚影。
        # 临时合并本次 resize 的更新，待子项布局完成后统一请求视口绘制。
        self.setUpdatesEnabled(False)
        try:
            super().resizeEvent(event)
            self.doItemsLayout()
            self._fit_embedded_rows()
        finally:
            self.setUpdatesEnabled(True)
        self.viewport().update()

    def _fit_embedded_rows(self):
        # 将每个嵌入行限制为当前视口宽度，优先收缩歌名与 ID 之间的弹性区。
        viewport_width = max(1, self.viewport().width())
        for index in range(self.count()):
            item = self.item(index)
            row = self.itemWidget(item)
            if not isinstance(row, SongRow):
                continue
            if row.width() != viewport_width:
                row.setFixedWidth(viewport_width)
            row.layout().activate()
            row._refresh_song_name_text()
            item.setSizeHint(QSize(viewport_width, row.sizeHint().height()))

    def startDrag(self, supported_actions):
        current = self.currentItem()
        dragged_row = self.itemWidget(current) if current else None
        if not isinstance(dragged_row, SongRow):
            return
        self._dragged_id = current.data(Qt.ItemDataRole.UserRole) if current else None
        self._dragged_segment = self._song_segment(dragged_row.song)
        self._dragged_row = dragged_row
        self._drag_undo_snapshot = self.page._queue_snapshot()
        self.page._drag_count += 1
        self._drag_active = True
        dragged_row.set_dragging(True)
        try:
            # QListWidget 默认生成的拖动预览不会继承嵌入行的透明效果，视觉上会成为遮住落点的实心色块。
            # 显式以带 alpha 的行快照作为 QDrag 预览，拖动时始终能看见其下方的插入位置和相邻歌曲。
            drag = QDrag(self)
            drag.setMimeData(self.model().mimeData([self.currentIndex()]))
            preview = self._drag_preview(dragged_row)
            self._show_drag_overlay(preview)
            # Windows 原生拖拽图像处于系统顶层，有时会把带 alpha 的 pixmap 合成为实心色块。
            # 这里交给视口内的 Qt 覆盖层绘制半透明预览；原生 QDrag 仅维持内部移动协议。
            native_preview = QPixmap(1, 1)
            native_preview.fill(Qt.GlobalColor.transparent)
            drag.setPixmap(native_preview)
            drag.setHotSpot(QPoint(0, 0))
            drag.exec(supported_actions, Qt.DropAction.MoveAction)
        finally:
            self._release()

    @classmethod
    def _drag_preview(cls, row):
        # 将完整行先渲染到透明画布，再统一降低不透明度；不能只靠样式表，否则 Qt 的默认拖拽 pixmap 仍会不透明。
        source = QPixmap(row.size())
        source.fill(Qt.GlobalColor.transparent)
        source_painter = QPainter(source)
        row.render(source_painter, QPoint())
        source_painter.end()
        preview = QPixmap(source.size())
        preview.fill(Qt.GlobalColor.transparent)
        painter = QPainter(preview)
        painter.setOpacity(cls.DRAG_PREVIEW_OPACITY)
        painter.drawPixmap(0, 0, source)
        painter.end()
        return preview

    def _show_drag_overlay(self, preview):
        # 覆盖层属于列表视口而非 Windows 原生拖拽层，因此可保持 alpha 并随正常截图一起合成。
        if self._drag_overlay is None:
            self._drag_overlay = QLabel(self.viewport())
            self._drag_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._drag_overlay.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self._drag_overlay.setStyleSheet("background:transparent;")
        self._drag_overlay.setPixmap(preview)
        self._drag_overlay.resize(preview.size())
        self._drag_overlay.show()
        self._drag_overlay.raise_()
        self._move_drag_overlay()
        self._drag_overlay_timer.start()

    def _move_drag_overlay(self):
        overlay = self._drag_overlay
        if overlay is None or not self._drag_active:
            self._drag_overlay_timer.stop()
            return
        cursor_pos = self.viewport().mapFromGlobal(QCursor.pos())
        if self.viewport().rect().contains(cursor_pos):
            overlay.move(cursor_pos - QPoint(12, max(1, overlay.height() // 2)))
            overlay.show()
        else:
            overlay.hide()

    def _hide_drag_overlay(self):
        self._drag_overlay_timer.stop()
        if self._drag_overlay is not None:
            self._drag_overlay.hide()
            self._drag_overlay.clear()

    def dropEvent(self, e):
        # 四个区段各自独立排序：置顶 / 自动置顶 SC / 普通 / 置底。自动SC 与普通队列之间的软分隔线也是不可投放区域，避免跨区误排。
        source_segment = getattr(self, "_dragged_segment", None)
        idx = self.indexAt(e.position().toPoint())
        if idx.isValid():
            w = self.itemWidget(self.item(idx.row()))
            if (not isinstance(w, SongRow)
                    or self._song_segment(w.song) != source_segment):
                e.ignore()
                self._release()
                return
        else:
            # 唯一允许的空白落点是“置底”段末尾，便于把置底歌拖到最后。
            if source_segment != "bottom":
                e.ignore()
                self._release()
                return
        super().dropEvent(e)

    def _release(self):
        self._hide_drag_overlay()
        row = getattr(self, "_dragged_row", None)
        if isinstance(row, SongRow):
            row.set_dragging(False)
        self._dragged_row = None
        if getattr(self, "_drag_active", False):
            self.page._drag_count = max(0, self.page._drag_count - 1)
            self._drag_active = False

    @staticmethod
    def _song_segment(song):
        if song.get("is_manual_top"):
            return "top"
        if song.get("is_manual_bottom"):
            return "bottom"
        # 新服务端明确下发 sort_group；保留回退是为了更新过程中旧服务端不会让界面失去普通队列拖拽能力。
        return song.get("sort_group") or "queue"

    def _on_rows_moved(self, parent, start, end, dest, row):
        if not self.page.drag_allowed():
            return
        # destinationRow 是“移除前”的模型坐标，向下拖动时会偏一位；按拖拽歌曲在最终列表中的位置提交，确保保存结果和用户所见位置一致。
        dragged_id = getattr(self, "_dragged_id", None)
        if dragged_id is None:
            return
        segment = getattr(self, "_dragged_segment", None)
        group_ids = []
        for i in range(self.count()):
            item = self.item(i)
            row_widget = self.itemWidget(item)
            sid = item.data(Qt.ItemDataRole.UserRole)
            if (isinstance(row_widget, SongRow) and sid is not None
                    and self._song_segment(row_widget.song) == segment):
                group_ids.append(sid)
        if dragged_id not in group_ids:
            return
        self.page.renumber_visible_rows()
        self.page.submit_sort(group_ids, dragged_id, segment,
                              undo_snapshot=getattr(self, "_drag_undo_snapshot", None))

class SCSoftDivider(QWidget):
    # 自动置顶 SC 与普通队列之间的轻量视觉分隔，不承担任何交互。

    HEIGHT = 9  # 约为一行歌曲高度的 1/5，保留连续队列的视觉节奏。

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 16, 0)
        line = QWidget(self)
        line.setFixedHeight(1)
        line.setStyleSheet("background:rgba(99,102,241,0.24);border-radius:1px;")
        layout.addWidget(line)


class _ResponsiveSongLabel(QLabel):
    # 长歌名在窄行中可收缩，但保留普通 QLabel 的文字测量行为。

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        return QSize(0, size.height())


class SongRow(QWidget):
    # 单行歌曲：快捷操作置于右侧，其余管理动作通过右键菜单提供。

    def __init__(self, song, index, page):
        super().__init__()
        self.song = song
        self.page = page
        self._pulse_on = False
        self._pulse = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 9, 12, 9)
        outer.setSpacing(3)


        def icon_button(symbol, callback, tip, *, line_trash=False, enabled=True, compact=False, icon_name=None):
            # 紧凑的无文字图标按钮，保证操作列不改变文字列对齐。
            control = QToolButton(self)
            side = 14 if compact else 22 if icon_name else 28
            if line_trash or icon_name:
                control.setIcon(line_icon(icon_name or "trash", size=17))
                control.setIconSize(QSize(17, 17))
            elif compact or symbol == "⋮":
                control.setIcon(line_icon("copy" if compact else "more", size=12 if compact else 18))
                control.setIconSize(QSize(12, 12) if compact else QSize(18, 18))
            else:
                control.setText(symbol)
            control.setFixedSize(side, side)
            control.setToolTip(tip)
            control.setAccessibleName(tip)
            control.setEnabled(enabled)
            control.setCursor(Qt.CursorShape.PointingHandCursor)
            control.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            control.setStyleSheet(
                f"QToolButton{{border:0;background:transparent;color:#1F2937;font-size:{10 if compact else 20}px;"
                f"font-weight:700;border-radius:{3 if compact else 6}px;padding:0;}}"
                "QToolButton:hover{background:#EEF2FF;color:#4F46E5;}"
                "QToolButton:disabled{color:#B8C0CE;background:transparent;}"
            )
            control.clicked.connect(callback)
            return control

        # ---- 第一行：序号 + 歌名状态 + SC/用户 + 身份 + 固定时间列 + 操作 ----
        l1 = QHBoxLayout()
        l1.setSpacing(8)
        self.idx = QLabel(str(index), self)
        self.idx.setFixedWidth(24)
        self.idx.setStyleSheet("font-weight:bold;color:#6B7280;")
        l1.addWidget(self.idx)
        singing = bool(song.get("is_singing"))
        locked = bool(song.get("is_locked"))
        if singing:
            self.idx.setStyleSheet("font-weight:bold;color:#EF4444;")
            self._pulse = QTimer(self)
            self._pulse.timeout.connect(self._toggle_pulse)
            self._pulse.start(500)
        # 所有状态标签均放在歌曲单元格中。它们只会压缩当前歌曲的可用宽度，不再把点歌人、身份和时间列推向右侧。
        name_cell = QWidget(self)
        name_cell.setMinimumWidth(0)
        name_cell.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name_layout = QHBoxLayout(name_cell)
        name_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        name_layout.setContentsMargins(0, 0, 0, 0)
        name_layout.setSpacing(6)
        if singing:
            name_layout.addWidget(Badge("LIVE", theme.BADGE_LIVE, parent=name_cell))
        if locked:
            name_layout.addWidget(Badge("锁定", theme.BADGE_LOCK, "#374151", name_cell))
        if song.get("is_manual_top"):
            name_layout.addWidget(Badge("置顶", theme.BADGE_TOP, parent=name_cell))
        if song.get("is_manual_bottom"):
            name_layout.addWidget(Badge("置底", theme.BADGE_LOCK, "#374151", name_cell))
        if song.get("is_halted"):
            name_layout.addWidget(Badge("暂离", theme.BADGE_HALT, "#3A2E05", name_cell))
        if song.get("is_superchat"):
            name_layout.addWidget(Badge("SC ￥%s" % song.get("superchat_price"),
                                      sc_badge_style(song.get("superchat_price")), parent=name_cell))
        name = _ResponsiveSongLabel("", name_cell)
        raw_name = song.get("song_name") or "?"
        # 歌名不能使用固定像素上限：SC 可带很长的歌曲文本，宽窗口应优先把右侧固定信息列以外的空间交给歌名。实际截断在行尺寸变化后按name_cell 的可用宽度计算，窗口缩小时才省略。
        self._song_name = str(raw_name)
        self._song_name_label = name
        self._song_name_cell = name_cell
        self._song_name_layout = name_layout
        name.setText(self._song_name)
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setWordWrap(True)
        name.setMinimumWidth(0)
        # 初始不让原始长文本参与行最小宽度计算；实际最大宽度会在每次行尺寸变化后更新，短歌名的复制图标仍紧跟文字。
        name.setMaximumWidth(0)
        name.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        name.setStyleSheet("font-weight:600;font-size:14px;")
        name.setFixedHeight(name.fontMetrics().height())
        name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        name_layout.addWidget(name)
        # 图标跟随歌名实际宽度，避免在固定列末端留下大段空白。
        name_layout.addWidget(icon_button("⧉", lambda: page.act_copy_song(song), "复制歌名",
                                          compact=True))
        name_layout.addStretch(1)
        l1.addWidget(name_cell, 1)
        # 请求人信息整体固定锚定在日期左侧；SC 位于歌曲单元格。
        # 点歌人首字符同列，其余内容按真实文字宽度紧跟。
        requester_cell = QWidget(self)
        requester_cell.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        requester_cell.setFixedWidth(REQUESTER_COLUMN_WIDTH)
        requester_layout = QHBoxLayout(requester_cell)
        # 右侧额外保留 8px；加上行布局本来的 8px 间距后，复制图标与时间戳之间为 16px（原来为 8px 的两倍）。
        requester_layout.setContentsMargins(0, 0, 8, 0)
        requester_layout.setSpacing(6)

        # 用户名缺失是上游消息字段不完整，不应伪造成名为“?”的点歌人；
        # 直接留空名称槽，歌曲、SC 标签和时间仍按原队列位置显示。
        user_name = str(song.get("user_name") or "").strip()
        user = _CooldownUserLabel(elided_label(user_name, 128), user_name,
                                  song.get("db_id"), page, requester_cell)
        user.setTextFormat(Qt.TextFormat.PlainText)
        user.setMaximumWidth(128)
        user.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        user.setStyleSheet(f"color:{theme.TEXT_SECONDARY};font-size:13px;")
        requester_layout.addWidget(user)
        # 新记录存储 UID；旧记录仍可从 OpenId 回退。身份标记先紧跟 ID，复制图标随后紧跟身份标记；没有可复制 ID 时只禁用按钮，不伪造或复制内部数据库编号。
        requester_id = str(song.get("user_id_text") or song.get("user_open_id") or "").strip()
        # 身份徽章位于点歌人 ID 的实际文字后，复制图标紧跟在它之后；余下空间由请求人容器的弹性留白承担，而不是插在 ID 与身份标记之间。
        identity_slot = QWidget(requester_cell)
        identity_slot.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        identity_layout = QHBoxLayout(identity_slot)
        identity_layout.setContentsMargins(0, 0, 0, 0)
        identity_layout.setSpacing(3)
        guard_level = int(song.get("guard_level") or 0)
        if guard_level:
            guard_text = GUARD_TEXT.get(guard_level, "大航海")
            if song.get("has_fan_medal"):
                guard_text += " %s" % (song.get("fan_medal_level") or 0)
            bg, fg = GUARD_BADGE_STYLE.get(guard_level, (theme.BADGE_GUARD, "#FFFFFF"))
            identity_layout.addWidget(Badge(guard_text, bg, fg, identity_slot))
        if song.get("has_fan_medal") and not guard_level:
            medal = song.get("fan_medal_name") or "粉丝牌"
            lv = song.get("fan_medal_level")
            badge = Badge("%s Lv%s" % (medal, lv), theme.BADGE_MEDAL, "#7C5200", identity_slot)
            badge.setMaximumWidth(104)
            identity_layout.addWidget(badge)
        identity_layout.addWidget(icon_button("⧉", lambda: page.act_copy_user_id(song),
                                              "复制点歌人 ID" if requester_id else "此记录没有点歌人 ID",
                                              enabled=bool(requester_id), compact=True))
        requester_layout.addWidget(identity_slot)
        # 余量固定留在复制图标与时间戳之间：该最大间距与截图一致，窗口拉伸时不再重算请求人容器宽度，故 ID 相对时间戳不会左右虚晃。
        requester_layout.addStretch(1)
        l1.addWidget(requester_cell)
        t = QLabel(fmt_ts(song.get("create_time")), self)
        t.setStyleSheet(f"color:{theme.TEXT_SECONDARY};font-size:13px;")
        # 日期始终是操作列前的固定宽度单元格；不再随 LIVE/锁定/身份等可选标签的存在而左右漂移。
        t.setFixedWidth(TIME_COLUMN_WIDTH)
        self._timestamp_label = t
        self._requester_cell = requester_cell
        t.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        l1.addWidget(t)
        # 演唱、完成、删除与更多共用线条图标样式；固定操作列避免不同状态挤动其余列。
        quick_actions = QWidget(self)
        quick_actions.setFixedWidth(ACTION_COLUMN_WIDTH)
        quick_layout = QHBoxLayout(quick_actions)
        quick_layout.setContentsMargins(0, 0, 0, 0)
        quick_layout.setSpacing(2)
        quick_layout.addWidget(icon_button("", lambda: page.act_singing(song),
                                           "取消演唱" if singing else "开始演唱",
                                           icon_name="stop" if singing else "play", enabled=not locked))
        finish_slot = QWidget(quick_actions)
        finish_slot.setFixedSize(22, 28)
        finish_button = icon_button("", lambda: page.act_finish(song), "完成演唱",
                                    icon_name="check", enabled=not locked)
        finish_button.setParent(finish_slot)
        finish_button.move(0, 3)
        finish_button.setVisible(singing)
        quick_layout.addWidget(finish_slot)
        quick_layout.addWidget(icon_button("", lambda: page.act_delete(song),
                                            "锁定后不可删除" if locked else "删除点歌",
                                            line_trash=True,
                                            enabled=not locked))
        quick_layout.addWidget(icon_button("⋮", lambda: page.act_more(song), "更多信息"))
        l1.addWidget(quick_actions)
        outer.addLayout(l1)

        # 歌单关联保留在左侧，同歌点歌人按原顺序放在首次点歌人下方，并共用右侧列宽。
        info = QHBoxLayout()
        info.setSpacing(8)
        replaced = song.get("replaced_usernames")
        rel = song.get("related_playlist_entry")
        if rel:
            pl = QLabel("歌单：%s" % rel.get("song_name"), self)
            pl.setStyleSheet(f"color:{theme.PRIMARY};font-size:13px;")
            pl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            info.addWidget(pl, 1, Qt.AlignmentFlag.AlignTop)
        else:
            info.addStretch(1)
        if replaced:
            co_requesters = QWidget(self)
            co_requesters.setFixedWidth(REQUESTER_COLUMN_WIDTH)
            co_layout = QVBoxLayout(co_requesters)
            co_layout.setContentsMargins(0, 0, 8, 0)
            co_layout.setSpacing(3)
            for username in replaced:
                rp = QLabel("🐮 " + str(username), co_requesters)
                rp.setTextFormat(Qt.TextFormat.PlainText)
                rp.setStyleSheet(f"color:{theme.TEXT_SECONDARY};font-size:13px;")
                rp.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                rp.setWordWrap(True)
                rp.setFixedWidth(REQUESTER_COLUMN_WIDTH - 8)
                height = rp.fontMetrics().boundingRect(
                    QRect(0, 0, rp.width(), 100000), int(Qt.TextFlag.TextWordWrap), rp.text()
                ).height() + 2
                rp.setFixedHeight(max(rp.fontMetrics().height(), height))
                co_layout.addWidget(rp)
            info.addWidget(co_requesters)
            # 重用首行日期和操作列的占位，避免窗口缩放或歌名换行时后续点歌人偏离同一列。
            info.addSpacing(TIME_COLUMN_WIDTH + l1.spacing())
            info.addSpacing(ACTION_COLUMN_WIDTH + l1.spacing())
        if replaced or rel:
            outer.addLayout(info)

        self.setStyleSheet("SongRow{background:transparent;}")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

    def set_dragging(self, dragging):
        # 以半透明拖动源提示落点；不修改歌曲或选择状态。
        if dragging:
            self.setStyleSheet(
                "SongRow{background:rgba(99,102,241,0.24);border:1px solid rgba(79,70,229,0.42);"
                "border-radius:6px;}"
            )
            return
        self.setStyleSheet("SongRow{background:transparent;}")

    def _refresh_song_name_text(self):
        # 按当前行的真实可用空间显示歌名，而不是按固定字符或像素截断。
        cell = self._song_name_cell
        layout = self._song_name_layout
        label = self._song_name_label
        available = cell.contentsRect().width()
        # 除歌名外，状态标签、复制按钮和布局间距都是固定占用；末尾弹簧的最小宽度为 0，不会吞掉歌名的可用空间。
        for i in range(layout.count()):
            item = layout.itemAt(i)
            widget = item.widget()
            if widget is not None and widget is not label:
                available -= widget.sizeHint().width()
        available -= max(0, layout.count() - 1) * layout.spacing()
        available = max(16, available)
        # 先更新上限再更新文字，避免长文本在缩放事件中短暂撑宽整行。
        # WordWrap 的自然 sizeHint 往往主动取窄宽度；明确分配文字的实际宽度，否则按宽列计算的行高会与窄 QLabel 的换行行数不一致。
        text_width = min(available, label.fontMetrics().horizontalAdvance(self._song_name) + 2)
        label.setFixedWidth(text_width)
        label.setText(self._song_name)
        # 不用 QLabel.heightForWidth：固定高度会参与其缓存，窄转宽时可能继续返回上一次的高行值。字体测量只依赖当前文本与真实可用宽度。
        height = label.fontMetrics().boundingRect(
            QRect(0, 0, text_width, 100000), int(Qt.TextFlag.TextWordWrap), self._song_name
        ).height() + 2
        label.setFixedHeight(max(label.fontMetrics().height(), height))
        label.setToolTip(self._song_name)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 这里以 name_cell 宽度为基准，而非上一次省略后的 QLabel 宽度，窗口由窄变宽时重新展开歌名，避免保持过短的省略长度。
        self._refresh_song_name_text()

    def _show_context_menu(self, pos):
        # 低频队列管理动作，按主播操作顺序统一放入右键菜单。
        menu = QMenu(self)
        singing = bool(self.song.get("is_singing"))
        locked = bool(self.song.get("is_locked"))
        singing_action = menu.addAction("取消演唱" if singing else "开始演唱",
                                        lambda: self.page.act_singing(self.song))
        singing_action.setEnabled(not locked)
        if locked:
            singing_action.setToolTip("该歌曲已锁定，无法改变演唱状态")
        menu.addAction("解锁" if locked else "锁定（保护歌曲）",
                       lambda: self.page.act_lock(self.song))
        finish_action = menu.addAction("完成演唱", lambda: self.page.act_finish(self.song))
        finish_action.setEnabled(not locked)
        if locked:
            finish_action.setToolTip("该歌曲已锁定，无法完成演唱")
        menu.addAction("取消置顶" if self.song.get("is_manual_top") else "置顶",
                       lambda: self.page.act_top(self.song))
        menu.addAction("取消置底" if self.song.get("is_manual_bottom") else "置底",
                       lambda: self.page.act_bottom(self.song))
        menu.addAction("复制歌名", lambda: self.page.act_copy_song(self.song))
        copy_id = menu.addAction("复制点歌人 ID", lambda: self.page.act_copy_user_id(self.song))
        copy_id.setEnabled(bool(str(self.song.get("user_id_text") or self.song.get("user_open_id") or "").strip()))
        cancel_action = menu.addAction("取消点歌", lambda: self.page.act_cancel(self.song))
        cancel_action.setEnabled(not locked)
        if not cancel_action.isEnabled():
            cancel_action.setToolTip("该歌曲已锁定，无法取消")
        menu.exec(self.mapToGlobal(pos))

    def _toggle_pulse(self):
        self._pulse_on = not self._pulse_on
        self.idx.setStyleSheet("font-weight:bold;color:#EF4444;" if self._pulse_on
                               else "font-weight:bold;color:#FCA5A5;")

class HaltDialog(QDialog):
    # 按等级停止弹窗：4 等级开关。

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.setWindowTitle("按等级停止")
        self.setFixedWidth(360)
        g = cfg.get("stop_quest_by_paid_grade") or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)
        tip = QLabel("开启后，对应等级观众的点歌将不再被接收", self)
        tip.setObjectName("hint")
        lay.addWidget(tip)
        self.switches = {}
        for key, label in [("disable_guard_jz_switch", "舰长"),
                           ("disable_guard_td_switch", "提督"),
                           ("disable_guard_zd_switch", "总督"),
                           ("disable_normal_switch", "普通观众")]:
            sw = Switch(label, self)
            sw.setChecked(bool(g.get(key)))
            self.switches[key] = sw
            lay.addWidget(sw)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = btn("取消", "ghost", self)
        cancel.clicked.connect(self.reject)
        ok = btn("确定", "primary", self)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)
        clamp_dialog(self, scrollable=False)

    def result_cfg(self):
        return self.switches


class ClearQueueDialog(QDialog):
    # 清空标准队列时，可显式决定是否同时清除人工置顶/置底歌曲。

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("清空队列")
        self.setFixedWidth(390)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)
        tip = QLabel("默认只清除标准队列；置顶和置底歌曲需要单独勾选。锁定歌曲不会被清除。", self)
        tip.setObjectName("hint")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.include_top = QCheckBox("同时清除置顶歌曲", self)
        self.include_bottom = QCheckBox("同时清除置底歌曲", self)
        lay.addWidget(self.include_top)
        lay.addWidget(self.include_bottom)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = btn("取消", "ghost", self)
        cancel.clicked.connect(self.reject)
        ok = btn("清空", "danger", self)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)
        clamp_dialog(self, scrollable=False)


class MoreDialog(QDialog):
    # 歌曲「更多」弹窗：详情统计 + 改名 + 歌单关联。

    def __init__(self, song, page):
        super().__init__(page.mw)
        self.song = song
        self.page = page
        self.setWindowTitle("歌曲信息 - %s" % song.get("song_name", ""))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        # ---- 统计 ----
        card = Card(self, shadow=False)
        grid = QGridLayout(card)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        self.stat_labels = {}
        names = [("finish_count_total", "累计完成"), ("finish_count_last_30", "近30天完成"),
                 ("quest_count_today", "今日点歌"), ("quest_count_last_7", "近7天点歌")]
        for i, (key, cap) in enumerate(names):
            v = QLabel("-", card)
            v.setObjectName("statValue")
            c = QLabel(cap, card)
            c.setObjectName("statCaption")
            grid.addWidget(v, 0, i, Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(c, 1, i, Qt.AlignmentFlag.AlignCenter)
            self.stat_labels[key] = v
        lay.addWidget(card)

        # ---- 改名 ----
        rc = Card(self, shadow=False)
        rl = QHBoxLayout(rc)
        rl.setContentsMargins(14, 10, 14, 10)
        rl.addWidget(QLabel("改名", rc))
        self.rename_edit = QLineEdit(song.get("song_name") or "", rc)
        rl.addWidget(self.rename_edit, 1)
        save = btn("保存", "primary mini", rc)
        save.clicked.connect(self._rename)
        rl.addWidget(save)
        lay.addWidget(rc)

        # ---- 歌单关联 ----
        cc = Card(self, shadow=False)
        cl = QVBoxLayout(cc)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)
        title = QLabel("歌单关联", cc)
        title.setObjectName("cardTitle")
        cl.addWidget(title)
        self.rel_label = QLabel("", cc)
        self.rel_label.setObjectName("hint")
        self.rel_label.setWordWrap(True)
        cl.addWidget(self.rel_label)
        self.rel_remove = btn("取消关联", "danger-ghost mini", cc)
        self.rel_remove.clicked.connect(self._unrelate)
        cl.addWidget(self.rel_remove, 0, Qt.AlignmentFlag.AlignLeft)
        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.search_edit = QLineEdit(cc)
        self.search_edit.setPlaceholderText("搜索歌单歌曲名/艺术家…")
        self.search_edit.returnPressed.connect(self._search)
        srow.addWidget(self.search_edit, 1)
        search = btn("搜索", "primary mini", cc)
        search.clicked.connect(self._search)
        srow.addWidget(search)
        cl.addLayout(srow)
        self.alias_check = QCheckBox("关联并添加至别名", cc)
        cl.addWidget(self.alias_check)
        self.result_list = QListWidget(cc)
        self.result_list.setFixedHeight(150)
        cl.addWidget(self.result_list)
        lay.addWidget(cc)

        close = btn("关闭", "ghost", self)
        close.clicked.connect(self.reject)
        crow = QHBoxLayout()
        crow.addStretch(1)
        crow.addWidget(close)
        lay.addLayout(crow)
        clamp_dialog(self, scrollable=True)

        self.page.api.get("/api/song/detail", {"id": song.get("db_id")}, on_result=self._on_detail)
        self._update_rel()

    # ---- 统计 ----
    def _on_detail(self, res, err):
        if err:
            for v in self.stat_labels.values():
                v.setText("-")
            return
        for key, label in self.stat_labels.items():
            label.setText(str(res.get(key, 0) if res else 0))

    # ---- 关联 ----
    def _update_rel(self):
        rel = self.song.get("related_playlist_entry")
        if rel:
            self.rel_label.setText("已关联：%s - %s" % (rel.get("song_name") or "",
                                                    rel.get("artist") or ""))
            self.rel_remove.show()
        else:
            self.rel_label.setText("未关联歌单歌曲")
            self.rel_remove.hide()

    def _rename(self):
        name = self.rename_edit.text().strip()
        if not name:
            self.page.mw.toast("歌曲名不能为空", "error")
            return

        def cb(res, err):
            if err:
                self.page.api_error(err)
                return
            self.page.mw.toast("改名成功", "ok")
            self.song["song_name"] = name
            self.setWindowTitle("歌曲信息 - %s" % name)
            self.page._remember_list_viewport(exclude_song_id=self.song.get("db_id"))
            self.page.refresh()
        self.page.api.get("/api/song/name", {"id": self.song.get("db_id"), "name": name},
                          on_result=cb)

    def _search(self):
        kw = self.search_edit.text().strip()
        self.result_list.clear()
        if not kw:
            return

        def cb(res, err):
            if err:
                self.page.api_error(err)
                return
            items = (res or {}).get("result") or []
            for it in items:
                entry = QListWidgetItem()
                row = QWidget()
                h = QHBoxLayout(row)
                h.setContentsMargins(4, 2, 4, 2)
                h.setSpacing(8)
                label = QLabel("%s - %s" % (it.get("song_name") or "", it.get("artist") or ""), row)
                h.addWidget(label, 1)
                relate = btn("关联", "primary mini", row)
                relate.clicked.connect(lambda _, e=it: self._relate(e))
                h.addWidget(relate)
                row.setLayout(h)
                self.result_list.addItem(entry)
                entry.setSizeHint(row.sizeHint())
                self.result_list.setItemWidget(entry, row)
        self.page.api.get("/api/playlist/song/search", {"name": kw}, on_result=cb)

    def _relate(self, entry):
        alias = 1 if self.alias_check.isChecked() else 0
        params = {"id": self.song.get("db_id"), "candidate": entry.get("id"), "alias": alias}

        def cb(res, err):
            if err:
                self.page.mw.toast("关联失败：%s" % err, "error")
                return
            self.page.mw.toast("关联成功", "ok")
            self.song["related_playlist_entry"] = entry
            self._update_rel()
            self.page._remember_list_viewport(exclude_song_id=self.song.get("db_id"))
            self.page.refresh()
        self.page.api.get("/api/song/playlist/relate", params, on_result=cb)

    def _unrelate(self):
        def cb(res, err):
            if err:
                self.page.mw.toast("取消关联失败：%s" % err, "error")
                return
            self.page.mw.toast("已取消关联", "ok")
            self.song["related_playlist_entry"] = None
            self._update_rel()
            self.page._remember_list_viewport(exclude_song_id=self.song.get("db_id"))
            self.page.refresh()
        self.page.api.delete("/api/song/playlist/relate",
                             {"id": self.song.get("db_id")}, on_result=cb)


class QueuePage(Page):
    title = "队列"

    def __init__(self, mw):
        super().__init__(mw)
        self.cfg = None
        self.finished_count = 0
        self.sort_by_time = False
        self._busy = False
        self._pending = 0
        self._drag_count = 0
        self._last_active_raw = None
        self._last_cfg_raw = None
        self.last_songs = None  # 冒烟测试读取
        self._halt_dlg = None
        self._row_widgets = []
        # 列表重建会让 QListWidget 的滚动条归零。这里保存当前视口的歌曲锚点及其相对位置；行被置顶/置底后，仍优先把用户正在查看的区域放回原处，而不是跳回列表顶部。
        self._pending_list_viewport = None
        self._list_render_serial = 0
        self._undo_stack = []
        self._undo_in_flight = False
        self._build_ui()
        # 通过全局事件过滤器可靠捕捉子控件焦点下的 Ctrl+Z；若文本框本身有可撤销输入则仍优先交给文本框。
        self._undo_shortcut_filter = UndoShortcutFilter(self, self._undo_from_shortcut)
        self._sync_undo_button()
        self._poll = QTimer(self)
        self._poll.timeout.connect(self.refresh)
        mw.room_changed.connect(self._on_room)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "_poll") and not self._poll.isActive():
            self._poll.start(1000)
        # 页面重新进入时不等待下一秒，立即对齐服务端最新队列与配置。
        QTimer.singleShot(0, self.refresh)

    def hideEvent(self, event):
        if hasattr(self, "_poll"):
            self._poll.stop()
        super().hideEvent(event)

    # ================= UI =================
    def _build_ui(self):
        # 紧凑状态与开关，保留所有原有业务入口和信号连接。
        status = QWidget(self)
        status.setObjectName("queueStatusBar")
        flow = FlowLayout(status, margin=0, h_spacing=12, v_spacing=8)
        for label, obj in [("首待唱", "stat_queue"), ("首已唱", "stat_done")]:
            group = QWidget(status)
            row = QHBoxLayout(group)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(5)
            value = QLabel("0", group)
            value.setObjectName("statValue")
            setattr(self, obj, value)
            row.addWidget(value)
            caption = QLabel(label, group)
            caption.setObjectName("statCaption")
            row.addWidget(caption)
            if obj == "stat_done":
                self.reset_finished_count_btn = btn("清空计数", "ghost mini", group)
                self.reset_finished_count_btn.setToolTip("将已唱计数归零，不会删除历史记录")
                self.reset_finished_count_btn.clicked.connect(self._reset_finished_count)
                row.addWidget(self.reset_finished_count_btn)
            flow.addWidget(group)
        self.master_btn = btn("点歌已开启", "passive mini", status)
        self.master_btn.clicked.connect(self._toggle_master)
        flow.addWidget(self.master_btn)
        self.halt_btn = btn("按等级停止", "ghost mini", status)
        self.halt_btn.clicked.connect(self._open_halt)
        flow.addWidget(self.halt_btn)
        self.room_chip = QLabel("", status)
        self.room_chip.setObjectName("hint")
        flow.addWidget(self.room_chip)
        self.room_link_btn = btn("连接直播间", "link mini", status)
        self.room_link_btn.clicked.connect(self._goto_room_settings)
        self.room_link_btn.hide()
        flow.addWidget(self.room_link_btn)
        self.layout_body.addWidget(status)

        toolbar = QWidget(self)
        toolbar.setObjectName("queueControlBar")
        bar = FlowLayout(toolbar, margin=0, h_spacing=18, v_spacing=8)
        self.time_sort = Switch("按时间排序", toolbar)
        self.time_sort.toggled.connect(self._toggle_time_sort)
        bar.addWidget(self.time_sort)
        self.drag_sort = Switch("拖动排序", toolbar)
        self.drag_sort.setToolTip("四个分组内独立排序，并在舞台生效")
        self.drag_sort.toggled.connect(self._toggle_drag_sort)
        bar.addWidget(self.drag_sort)
        self.halt_sync = Switch("同步暂离", toolbar)
        self.halt_sync.setToolTip("用户已暂离时，后续点歌自动进入暂离状态")
        self.halt_sync.toggled.connect(self._toggle_halt_sync)
        bar.addWidget(self.halt_sync)
        self.undo_btn = btn("撤销", "ghost mini", toolbar)
        self.undo_btn.setIcon(line_icon("undo", size=16))
        self.undo_btn.setToolTip("Ctrl+Z：撤销本窗口最近一次队列操作（最多保留 20 步）")
        self.undo_btn.clicked.connect(self.undo_last)
        self.undo_btn.setEnabled(False)
        bar.addWidget(self.undo_btn)
        self.layout_body.addWidget(toolbar)

        # 添加操作始终作为一组；输入框吸收余量，按钮不再被逐个换行。
        add_bar = QWidget(self)
        add_layout = QHBoxLayout(add_bar)
        add_layout.setContentsMargins(0, 0, 0, 0)
        add_layout.setSpacing(10)
        self.add_edit = QLineEdit(add_bar)
        self.add_edit.setPlaceholderText("手动添加歌名…")
        self.add_edit.setMinimumWidth(80)
        self.add_edit.setClearButtonEnabled(True)
        self.add_edit.returnPressed.connect(self._add_song)
        add_layout.addWidget(self.add_edit, 1)
        self.top_check = QCheckBox("置顶", add_bar)
        self.top_check.setChecked(True)
        self.top_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.top_check.setToolTip("添加后置顶")
        add_layout.addWidget(self.top_check)
        add = btn("添加", "primary", add_bar)
        add.clicked.connect(self._add_song)
        add_layout.addWidget(add)
        clear = btn("清空所有歌曲", "danger-ghost", add_bar)
        clear.clicked.connect(self._clear_all)
        add_layout.addWidget(clear)
        self.layout_body.addWidget(add_bar)

        panel = QWidget(self)
        panel.setObjectName("queuePanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(1, 1, 1, 1)
        panel_layout.setSpacing(0)
        self.column_header = QWidget(panel)
        self.column_header.setObjectName("queueHeader")
        header_layout = QHBoxLayout(self.column_header)
        header_layout.setContentsMargins(12, 9, 20, 9)
        header_layout.setSpacing(8)
        for title, width in [("#", 24), ("歌名", 0),
                             ("点歌人", REQUESTER_COLUMN_WIDTH),
                             ("点歌时间", TIME_COLUMN_WIDTH), ("", ACTION_COLUMN_WIDTH)]:
            label = QLabel(title, self.column_header)
            if width:
                label.setFixedWidth(width)
            header_layout.addWidget(label, 1 if not width else 0)
        panel_layout.addWidget(self.column_header)
        self.list_stack = QStackedWidget(panel)
        self.list = DragList(self)
        self.list.setObjectName("queueList")
        self.empty = EmptyState("暂无歌曲", "♪", parent=self)
        self.list_stack.addWidget(self.list)
        self.list_stack.addWidget(self.empty)
        self.list_stack.setCurrentWidget(self.empty)
        panel_layout.addWidget(self.list_stack, 1)
        footer = QLabel("右键打开歌曲操作菜单 · 锁定歌曲仍可排序", panel)
        footer.setObjectName("queueFooter")
        panel_layout.addWidget(footer)
        self.layout_body.addWidget(panel, 1)

    def _capture_list_viewport(self, exclude_song_id=None):
        # 保存列表当前视口，供异步刷新重建列表后恢复。
        #
        # ``value`` 是兜底，歌曲锚点则可以抵消置顶、置底、删除导致的上方高度变化。操作目标会被排除，避免把刚被移动到顶部/底部的歌曲又作为锚点，从而把界面带离用户刚才查看的位置。
        bar = self.list.verticalScrollBar()
        state = {
            "value": bar.value(),
            "anchor_id": None,
            "anchor_offset": 0,
        }
        viewport_height = self.list.viewport().height()
        for index in range(self.list.count()):
            item = self.list.item(index)
            song_id = item.data(Qt.ItemDataRole.UserRole)
            if song_id is None or song_id == exclude_song_id:
                continue
            rect = self.list.visualItemRect(item)
            if rect.bottom() >= 0 and rect.top() < viewport_height:
                state["anchor_id"] = song_id
                state["anchor_offset"] = rect.top()
                break
        return state

    def _remember_list_viewport(self, exclude_song_id=None):
        # 在会改变队列的操作发出前记录当前视口。
        self._pending_list_viewport = self._capture_list_viewport(exclude_song_id)

    def _restore_list_viewport(self, state):
        # 待 Qt 完成新行布局后，恢复原来的可视位置。
        self._list_render_serial += 1
        serial = self._list_render_serial
        if not state or self.list_stack.currentWidget() is not self.list:
            return

        def restore():
            # 后续刷新已开始时，不让先前的异步恢复覆盖最新视图。
            if serial != self._list_render_serial or self.list_stack.currentWidget() is not self.list:
                return
            bar = self.list.verticalScrollBar()
            anchor_id = state.get("anchor_id")
            anchor_item = None
            if anchor_id is not None:
                for index in range(self.list.count()):
                    item = self.list.item(index)
                    if item.data(Qt.ItemDataRole.UserRole) == anchor_id:
                        anchor_item = item
                        break
            if anchor_item is not None:
                # 先使锚点进入视口，再按照更新前的 y 偏移微调。这样置顶、置底和删除改变前方行数后，用户看到的仍是同一段歌曲。
                self.list.scrollToItem(anchor_item, QAbstractItemView.ScrollHint.PositionAtTop)
                rect = self.list.visualItemRect(anchor_item)
                target = bar.value() + rect.top() - state.get("anchor_offset", 0)
                bar.setValue(max(bar.minimum(), min(bar.maximum(), target)))
            else:
                # 锚点本身被删除、或列表内容已明显变短时，保留原有像素位置并安全夹取到新的范围内。
                bar.setValue(max(bar.minimum(), min(bar.maximum(), state.get("value", 0))))

        QTimer.singleShot(0, restore)

    def _reset_finished_count(self):
        # 清零展示计数，不影响完整的演唱历史与统计数据。
        self.reset_finished_count_btn.setEnabled(False)

        def cb(res, err):
            self.reset_finished_count_btn.setEnabled(True)
            if err:
                self.api_error(err)
                return
            self.finished_count = 0
            self.stat_done.setText("0")
            self.mw.toast("已清空已唱计数，历史记录未删除", "ok")
            self.refresh()

        self.api.post("/api/song/finished-count/reset", {}, on_result=cb)

    # ================= 轮询 =================
    def refresh(self):
        if self._busy or self._drag_count > 0:
            return
        self._busy = True
        self._pending = 2
        self.api.get("/api/song/active", on_result=self._on_active)
        self.api.get("/api/config", on_result=self._on_config)

    def _settle(self):
        self._pending -= 1
        if self._pending <= 0:
            self._busy = False

    def _on_active(self, res, err):
        self._settle()
        if err:
            self.api_error(err)
            return
        self.api_ok()
        raw = json.dumps(res, sort_keys=True, ensure_ascii=False)
        if raw != self._last_active_raw:
            self._last_active_raw = raw
            self._apply_songs(res)

    def _on_config(self, res, err):
        self._settle()
        if err:
            return
        raw = json.dumps(res, sort_keys=True, ensure_ascii=False)
        if raw == self._last_cfg_raw:
            return
        self._last_cfg_raw = raw
        self.cfg = res.get("config") or {}
        self._sync_controls()

    def _sync_controls(self):
        cfg = self.cfg
        pred = bool(cfg.get("pred_master"))
        # 总开关：状态态（浅紫底 + indigo 字）；按等级停止=indigo 实底操作态
        self.master_btn.setProperty("class", "passive mini")
        self.master_btn.setText("点歌已开启" if pred else "点歌已关闭")
        self.master_btn.style().unpolish(self.master_btn)
        self.master_btn.style().polish(self.master_btn)
        self.halt_btn.setText(self._halt_btn_text())
        cs = bool(cfg.get("custom_sorting"))
        self.drag_sort.blockSignals(True)
        self.drag_sort.setChecked(cs)
        self.drag_sort.blockSignals(False)
        self.halt_sync.blockSignals(True)
        self.halt_sync.setChecked(bool(cfg.get("halt_sync_new_songs")))
        self.halt_sync.blockSignals(False)
        self._update_drag_state()

    def _halt_btn_text(self):
        g = (self.cfg or {}).get("stop_quest_by_paid_grade") or {}
        names = [("disable_guard_jz_switch", "舰长"), ("disable_guard_td_switch", "提督"),
                 ("disable_guard_zd_switch", "总督"), ("disable_normal_switch", "普通")]
        stopped = [n for k, n in names if g.get(k)]
        return ("/".join(stopped) + "已停止") if stopped else "按等级停止"

    def _apply_songs(self, res):
        # 常规轮询收到新队列也不应打断手工浏览；行操作则优先使用操作发出前保存的快照（其中已排除被操作的歌曲）。
        viewport_state = self._pending_list_viewport or self._capture_list_viewport()
        self._pending_list_viewport = None
        songs = list(res.get("songs") or [])
        self.last_songs = songs
        self.finished_count = res.get("finished") or 0
        # 独立的置顶/置底悬浮条已开启时，固定区歌曲不属于普通队列。
        # 优先使用服务端汇总；服务端未提供时按歌曲标记计算，保证统计可显示。
        queue_total = res.get("queue_total")
        if queue_total is None:
            queue_total = sum(1 for song in songs if song.get("counts_toward_queue", True))
        self.stat_queue.setText(str(queue_total))
        self.stat_done.setText(str(self.finished_count))
        if self.sort_by_time:
            songs = sorted(songs, key=lambda s: s.get("create_time") or "")
        self.list_stack.setCurrentWidget(self.list if songs else self.empty)
        self.list.clear()
        self._row_widgets = []
        # 四组排序模型：置顶 / 自动置顶 SC / 普通 / 置底。SC 与普通仍共用“队列”标题，二者之间只插入轻量软分割线，不额外制造醒目视觉层级。
        top_songs = [s for s in songs if s.get("is_manual_top")]
        bottom_songs = [s for s in songs if s.get("is_manual_bottom")]
        queue_songs = [s for s in songs if not s.get("is_manual_top") and not s.get("is_manual_bottom")]
        # 演唱中不是可拖动分组，仍按既有行为优先显示在普通队列最前方。
        singing_songs = [s for s in queue_songs if s.get("is_singing")]
        sc_songs = [s for s in queue_songs if not s.get("is_singing") and s.get("sort_group") == "sc"]
        normal_songs = [s for s in queue_songs
                        if not s.get("is_singing") and s.get("sort_group") != "sc"]
        idx = 1

        def add_songs(group):
            nonlocal idx
            for s in group:
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, s.get("db_id"))
                # 仅未进入悬浮条的歌曲占用标准队列序号；固定区用方向符号，让管理端、舞台端与“队列中”计数保持一致。
                if s.get("counts_toward_queue", True):
                    row_index = idx
                    idx += 1
                else:
                    row_index = "▲" if s.get("is_manual_top") else "▼"
                row = SongRow(s, row_index, self)
                self._row_widgets.append(row)
                self.list.addItem(item)
                item.setSizeHint(row.sizeHint())
                self.list.setItemWidget(item, row)
                self._apply_drag_flags(item, s)

        if top_songs:
            self._add_section_item("置顶")
            add_songs(top_songs)
        if queue_songs:
            self._add_section_item("队列")
            add_songs(singing_songs)
            add_songs(sc_songs)
            if sc_songs and normal_songs:
                self._add_sc_divider_item()
            add_songs(normal_songs)
        if bottom_songs:
            self._add_section_item("置底")
            add_songs(bottom_songs)
        # 首次填充也立即按当前视口约束行宽；不能等用户再拖动一次窗口才释放横向空白并恢复完整时间戳。
        self.list._fit_embedded_rows()
        self._restore_list_viewport(viewport_state)

    def _add_section_item(self, title):
        # 段小标题（置顶/队列/置低），禁拖禁选。
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, None)
        label = QLabel(title, self.list)
        label.setObjectName("sectionLabel")
        label.setContentsMargins(12, 5, 12, 3)
        label.setStyleSheet("color:#778198;font-size:11px;font-weight:600;background:#FAFBFD;")
        item.setSizeHint(label.sizeHint())
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.list.addItem(item)
        self.list.setItemWidget(item, label)

    def _add_sc_divider_item(self):
        # 插入不可选择、不可拖放的 SC/普通队列软分隔线。
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, None)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        divider = SCSoftDivider(self.list)
        item.setSizeHint(QSize(1, divider.HEIGHT))
        self.list.addItem(item)
        self.list.setItemWidget(item, divider)

    # ================= 拖拽 =================
    def drag_allowed(self):
        return bool(self.cfg and self.cfg.get("custom_sorting")) and not self.sort_by_time

    def _update_drag_state(self):
        if self.drag_allowed():
            self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        else:
            self.list.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        for i in range(self.list.count()):
            item = self.list.item(i)
            s = next((x for x in (self.last_songs or []) if x.get("db_id") == item.data(Qt.ItemDataRole.UserRole)), None)
            if s:
                self._apply_drag_flags(item, s)

    def _apply_drag_flags(self, item, s):
        flags = item.flags()
        # 置顶、自动置顶 SC、普通队列、置底均只能在各自分组内拖动；演唱中和段标题始终禁拖。
        if not self.drag_allowed() or s.get("is_singing"):
            flags &= ~Qt.ItemFlag.ItemIsDragEnabled
        else:
            flags |= Qt.ItemFlag.ItemIsDragEnabled
        item.setFlags(flags)

    def submit_sort(self, ids, dragged_id, group, undo_snapshot=None):
        self._remember_list_viewport()

        def cb(res, err):
            if err:
                self._pending_list_viewport = None
                self.mw.toast("排序保存失败：%s" % err, "error")
                return
            self._push_undo_snapshot(undo_snapshot, "拖动排序")
            self._last_active_raw = None
            self.refresh()
        self.api.post("/api/song/sorting",
                      {"song_id_list": ids, "dragged_id": dragged_id,
                       "group": group}, on_result=cb)

    def renumber_visible_rows(self):
        # 拖拽落下立即更新 GUI 序号，等待服务端回包时不显示旧编号。
        index = 1
        # _row_widgets 的创建顺序不会随 QListWidget 的拖拽同步；必须依照当前模型中的项目遍历，否则会把移动前的序号重新写回去。
        for i in range(self.list.count()):
            row = self.list.itemWidget(self.list.item(i))
            if isinstance(row, SongRow):
                if row.song.get("counts_toward_queue", True):
                    row.idx.setText(str(index))
                    row.song["current_queue_order"] = index
                    index += 1
                else:
                    row.idx.setText("▲" if row.song.get("is_manual_top") else "▼")
                    row.song["current_queue_order"] = 0

    # ================= 撤销 =================
    def _queue_snapshot(self, include=None):
        # 保存当前活跃队列的最小恢复快照；include 用于“清空”只保存实际会被清除的行。
        out = []
        for song in self.last_songs or []:
            if not song.get("db_id") or (include is not None and not include(song)):
                continue
            out.append({
                "db_id": song.get("db_id"),
                "event_msg_id": song.get("event_msg_id"),
                "create_time": song.get("create_time"),
                "song_name": song.get("song_name"),
                "user_open_id": song.get("user_open_id"),
                "user_name": song.get("user_name"),
                "current_queue_order": song.get("current_queue_order", len(out) + 1),
                "is_manual_top": bool(song.get("is_manual_top")),
                "is_manual_bottom": bool(song.get("is_manual_bottom")),
                "manual_sort_order": song.get("manual_sort_order"),
                "manual_sort_group": song.get("manual_sort_group"),
                "sort_group": song.get("sort_group"),
                "is_locked": bool(song.get("is_locked")),
                "is_singing": bool(song.get("is_singing")),
                "is_halted": bool(song.get("is_halted")),
                "undo_primary_is_halted": bool(song.get("undo_primary_is_halted")),
                "undo_replaced_members": song.get("undo_replaced_members"),
                "is_marked_finished": bool(song.get("is_marked_finished")),
            })
        return out

    def _push_undo_snapshot(self, songs, label, restore_ids=None):
        if songs:
            self._undo_stack.append({
                "songs": songs, "remove_ids": [], "label": label,
                # 清空时 songs 是完整的“删除前队列”，restore_ids 才是本次实际被清除的条目。这样恢复时既能准确复原目标，又能按全队列旧顺序插回。
                "restore_ids": restore_ids or [song["db_id"] for song in songs],
            })
            self._undo_stack = self._undo_stack[-UNDO_HISTORY_LIMIT:]
            self._sync_undo_button()

    def _push_undo_remove(self, db_id, label):
        if db_id:
            self._undo_stack.append({"songs": [], "remove_ids": [db_id], "restore_ids": [], "label": label})
            self._undo_stack = self._undo_stack[-UNDO_HISTORY_LIMIT:]
            self._sync_undo_button()

    def _sync_undo_button(self):
        if not hasattr(self, "undo_btn"):
            return
        # 没有本页快照时仍可恢复最近一次弹幕“取消点歌”（服务端会在无记录时提示），方便主播发现误取消后直接处理。
        available = not self._undo_in_flight
        self.undo_btn.setEnabled(available)
        if self._undo_stack:
            self.undo_btn.setToolTip("撤销：%s（Ctrl+Z）" % self._undo_stack[-1]["label"])
        else:
            self.undo_btn.setToolTip("恢复最近一次取消点歌（Ctrl+Z）")

    def _undo_from_shortcut(self):
        if not self.isVisible():
            return
        # 仅当用户正在编辑且输入框本身有可撤销内容时才保留 Ctrl+Z 给文本编辑。
        # 先前只要任意 QLineEdit 持有焦点就会吞掉快捷键；删除确认框关闭后，空的“手动添加歌曲名”输入框常会保留焦点，导致队列撤销栈虽仍存在却无法执行。
        focus = self.mw.focusWidget() or self.focusWidget()
        if isinstance(focus, QLineEdit) and focus.text() and focus.isUndoAvailable():
            return
        self.undo_last()

    def undo_last(self):
        if self._undo_in_flight:
            return
        entry = self._undo_stack[-1] if self._undo_stack else None
        self._remember_list_viewport()
        self._undo_in_flight = True
        self._sync_undo_button()

        def cb(res, err):
            self._undo_in_flight = False
            if err:
                self._pending_list_viewport = None
                self.mw.toast("撤销失败：%s" % err, "error")
                self._sync_undo_button()
                return
            if entry:
                self._undo_stack.pop()
            self._sync_undo_button()
            self._last_active_raw = None
            self.mw.toast("已撤销：%s" % (entry["label"] if entry else "最近一次取消点歌"), "ok")
            self.refresh()
        self.api.post("/api/song/active/undo", {
            "songs": entry["songs"] if entry else [],
            "restore_ids": entry["restore_ids"] if entry else [],
            "remove_ids": entry["remove_ids"] if entry else [],
            "restore_latest": entry is None,
        }, on_result=cb)

    # ================= 开关 =================
    def _toggle_time_sort(self, checked):
        self.sort_by_time = checked
        if checked:
            self.mw.toast("正在按时间排序", "info")
        else:
            self.mw.toast("已退出按时间排序", "info")
        self._update_drag_state()
        if self._last_active_raw:
            res = json.loads(self._last_active_raw)
            self._apply_songs(res)

    def _toggle_drag_sort(self, checked):
        if not self.cfg:
            return
        self.cfg["custom_sorting"] = bool(checked)
        self._save_config()

    def _toggle_halt_sync(self, checked):
        if not self.cfg:
            return
        self.cfg["halt_sync_new_songs"] = bool(checked)
        self._save_config()

    def _toggle_master(self):
        if not self.cfg:
            return
        self.cfg["pred_master"] = not bool(self.cfg.get("pred_master"))
        self._sync_controls()
        self._save_config()

    def _open_halt(self):
        if not self.cfg:
            return
        dlg = HaltDialog(self.cfg, self.mw)
        self._halt_dlg = dlg
        if dlg.exec() == QDialog.DialogCode.Accepted:
            g = self.cfg.setdefault("stop_quest_by_paid_grade", {})
            for key, sw in dlg.result_cfg().items():
                g[key] = bool(sw.isChecked())
            self.halt_btn.setText(self._halt_btn_text())
            self._save_config()

    def _save_config(self):
        if not self.cfg:
            return
        master = bool(self.cfg.get("pred_master"))
        custom = bool(self.cfg.get("custom_sorting"))
        halt_sync = bool(self.cfg.get("halt_sync_new_songs"))
        halt = dict(self.cfg.get("stop_quest_by_paid_grade") or {})

        def mutate(cfg):
            cfg["pred_master"] = master
            cfg["custom_sorting"] = custom
            cfg["halt_sync_new_songs"] = halt_sync
            cfg["stop_quest_by_paid_grade"] = dict(halt)

        def cb(res, err):
            if err:
                self.api_error(err)
            else:
                self.cfg = res.get("config") or self.cfg
        self.api.update_config(mutate, cb)

    # ================= 添加 / 清空 =================
    def _add_song(self):
        name = self.add_edit.text().strip()
        if not name:
            self.mw.toast("请输入歌曲名", "error")
            return

        def cb(res, err):
            if err:
                if str(err) == "歌曲已存在":
                    self.mw.toast("歌曲已存在", "error")
                    return
                self.mw.toast("添加失败：%s" % err, "error")
                return
            self._push_undo_remove((res or {}).get("db_id"), "手动添加歌曲")
            self.mw.toast("已添加：%s" % name, "ok")
            self.add_edit.clear()
            self.refresh()
        self.api.post("/api/song/add",
                      {"song_name": name, "manual_top": self.top_check.isChecked()},
                      on_result=cb)

    def _clear_all(self):
        dlg = ClearQueueDialog(self.mw)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        def should_clear(song):
            if song.get("is_locked"):
                return False
            if song.get("is_manual_top") and not dlg.include_top.isChecked():
                return False
            if song.get("is_manual_bottom") and not dlg.include_bottom.isChecked():
                return False
            return True

        full_undo_snapshot = self._queue_snapshot()
        restore_ids = [song["db_id"] for song in full_undo_snapshot if should_clear(song)]

        def cb(res, err):
            if err:
                self.api_error(err)
                return
            self._push_undo_snapshot(full_undo_snapshot, "清空歌曲", restore_ids)
            self.mw.toast("清空成功，可按 Ctrl+Z 撤销", "ok")
            self.refresh()
        self.api.delete("/api/song/active", {
            "include_top": int(dlg.include_top.isChecked()),
            "include_bottom": int(dlg.include_bottom.isChecked()),
        }, on_result=cb)

    # ================= 行操作 =================
    def _act(self, action, sid, ok_text=None, kind="ok"):
        self._remember_list_viewport(exclude_song_id=sid)
        undo_snapshot = self._queue_snapshot()

        def cb(res, err):
            if err:
                self._pending_list_viewport = None
                self.mw.toast("操作失败：%s" % err, "error")
                return
            self._push_undo_snapshot(undo_snapshot, "队列操作")
            if ok_text:
                self.mw.toast(ok_text, kind)
            self.refresh()
        self.api.get("/api/song/%s" % action, {"id": sid}, on_result=cb)

    def act_singing(self, s):
        if s.get("is_locked"):
            self.mw.toast("该歌曲已锁定，无法改变演唱状态", "error")
            return
        self._act("singing", s.get("db_id"), "操作成功", "ok")

    def act_top(self, s):
        self._act("top", s.get("db_id"))

    def act_bottom(self, s):
        self._act("bottom", s.get("db_id"))

    def act_lock(self, s):
        locked = bool(s.get("is_locked"))
        self._act("lock", s.get("db_id"),
                  "已解除锁定" if locked else "已锁定：不能删除、取消或改变演唱状态", "ok")

    def act_copy_song(self, s):
        copy_text(s.get("song_name") or "")
        self.mw.toast("已复制歌名", "ok")

    def act_copy_user_id(self, s):
        # 新记录优先复制可见 UID 文本；旧数据库只有 OpenId 时以它兼容，绝不复制内部 DbId 或无意义的默认 0。
        user_id = str(s.get("user_id_text") or s.get("user_open_id") or "").strip()
        if not user_id:
            self.mw.toast("该记录没有可复制的点歌人 ID", "error")
            return
        copy_text(user_id)
        self.mw.toast("已复制点歌人 ID", "ok")

    def act_finish(self, s):
        if s.get("is_locked"):
            self.mw.toast("该歌曲已锁定，无法完成演唱", "error")
            return
        self._act("finish", s.get("db_id"), "操作成功，可按 Ctrl+Z 撤销", "ok")

    def act_cancel(self, s):
        if s.get("is_locked"):
            self.mw.toast("该歌曲已锁定，无法取消", "error")
            return
        self._act("cancel", s.get("db_id"), "操作成功，可按 Ctrl+Z 撤销", "ok")

    def act_more(self, s):
        MoreDialog(s, self).exec()

    def act_delete(self, s):
        if s.get("is_locked"):
            self.mw.toast("该歌曲已锁定，无法删除", "error")
            return
        if not confirm(self.mw, "确认从队列移除该条点歌？", "移除歌曲",
                       info="可通过 Ctrl+Z 恢复原内容与原队列位置。"):
            return
        self._remember_list_viewport(exclude_song_id=s.get("db_id"))
        undo_snapshot = self._queue_snapshot()

        def cb(res, err):
            if err:
                self._pending_list_viewport = None
                self.mw.toast("删除失败：%s" % err, "error")
                return
            self._push_undo_snapshot(undo_snapshot, "移除歌曲")
            self.mw.toast("已从队列移除，可按 Ctrl+Z 恢复", "ok")
            self.refresh()
        # 队列页的“删除”采用可恢复的取消态；需要永久清理历史记录时仍可在数据页执行。
        self.api.get("/api/song/cancel", {"id": s.get("db_id")}, on_result=cb)

    # ================= 直播间 =================
    def _on_room(self, res):
        if res and res.get("connected"):
            self.room_chip.setText(
                f'<span style="color:{theme.SUCCESS};font-weight:bold;">●</span> 已连接房间 {res.get("room_id")}')
            self.room_link_btn.hide()
        else:
            self.room_chip.setText(
                f'<span style="color:{theme.BADGE_LOCK};font-weight:bold;">●</span> 未连接')
            self.room_link_btn.show()

    def _goto_room_settings(self):
        # 跳转设置页-直播间分区并聚焦身份码输入框。
        st = self.mw.settings_page
        self.mw.show_page(2)
        st.focus_room_section()
