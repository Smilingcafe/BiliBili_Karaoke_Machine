# 通用控件：卡片、开关、徽章、Toast、错误横幅、空状态、分页、标签 chip、颜色按钮、确认框等。
import math
import time

from PySide6.QtCore import Qt, QEvent, QPropertyAnimation, QEasingCurve, QTimer, QPoint, QRectF, QRect, QSize, Signal, QObject
from PySide6.QtGui import QColor, QPainter, QPen, QBrush, QKeySequence
from PySide6.QtWidgets import (
    QFrame, QLabel, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QCheckBox,
    QGraphicsDropShadowEffect, QMessageBox, QColorDialog, QDialogButtonBox, QApplication, QSizePolicy, QLayout,
    QComboBox, QDoubleSpinBox, QSlider, QSpinBox, QLineEdit, QTextEdit, QPlainTextEdit,
)

from . import theme
from .icons import icon as line_icon


def text_undo_available(widget):
    # 单行框直接查询撤销状态，多行框通过文档查询，避免调用不存在的控件方法。
    if isinstance(widget, QLineEdit):
        return widget.isUndoAvailable()
    if isinstance(widget, (QTextEdit, QPlainTextEdit)):
        return widget.document().isUndoAvailable()
    return False


class UndoShortcutFilter(QObject):
    # 可靠分发 Ctrl+Z，同时保留文本控件自身的撤销。
    #
    # QShortcut 在 QLineEdit、表格和组合框获得焦点时可能被子控件的``ShortcutOverride`` 提前截走。全局事件过滤器先判断当前可见页面，再在文本框没有本地撤销记录时把 Ctrl+Z 交给页面的业务撤销，避免出现“按钮能用、快捷键无效”的不一致。

    def __init__(self, owner, callback, is_active=None):
        super().__init__(owner)
        self.owner = owner
        self.callback = callback
        self.is_active = is_active
        QApplication.instance().installEventFilter(self)

    def _can_handle(self):
        if not self.owner.isVisible():
            return False
        if self.is_active is not None and not self.is_active():
            return False
        modal = QApplication.activeModalWidget()
        if modal is not None and modal is not self.owner and not self.owner.isAncestorOf(modal):
            return False
        focus = QApplication.focusWidget()
        if text_undo_available(focus):
            return False
        return True

    def eventFilter(self, watched, event):
        if event.type() not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return False
        if not event.matches(QKeySequence.StandardKey.Undo) or not self._can_handle():
            return False
        if event.type() == QEvent.Type.ShortcutOverride:
            # 接受 override，让 Qt 不再把同一按键交给失焦/隐藏页面的 QShortcut；
            # KeyPress 随后会到达下方分支并只执行一次业务撤销。
            event.accept()
            return False
        if event.type() == QEvent.Type.KeyPress:
            self.callback()
            event.accept()
            return True
        return False


class _GuardedWheelInput:
    # 防止滚动表单时误改数值。
    #
    # 只有左键点击选中数值控件后，鼠标位于控件范围内时才可立即处理滚轮；其他纯悬停必须连续停留 0.5 秒。未满足条件时明确 ignore 事件，Qt 会继续将其交给外层 QScrollArea 用于滚动页面。

    _WHEEL_HOVER_DELAY = 0.5

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._init_wheel_guard()

    def _init_wheel_guard(self):
        self._wheel_hover_since = None
        self._wheel_mouse_selected = False
        # QSpinBox 的可编辑文字实际由内部 QLineEdit 接收鼠标事件；此前仅监听SpinBox 本体，用户点在文字/单位区域时没有被记为“已左键选中”，仍需等待0.5 秒。把内部编辑框也纳入同一守卫后，点击文本框任意位置都可立即滚轮调节。
        self._wheel_editor = self.lineEdit() if hasattr(self, "lineEdit") else None
        if self._wheel_editor is not None:
            self._wheel_editor.installEventFilter(self)

    def enterEvent(self, event):
        self._wheel_hover_since = time.monotonic()
        return super().enterEvent(event)

    def leaveEvent(self, event):
        self._wheel_hover_since = None
        return super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._wheel_mouse_selected = True
        return super().mousePressEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._wheel_editor and event.type() == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton:
                self._wheel_mouse_selected = True
        return super().eventFilter(watched, event)

    def focusOutEvent(self, event):
        self._wheel_mouse_selected = False
        return super().focusOutEvent(event)

    def _allows_wheel_input(self):
        if self._wheel_mouse_selected and self.hasFocus():
            return True
        return (self._wheel_hover_since is not None
                and time.monotonic() - self._wheel_hover_since >= self._WHEEL_HOVER_DELAY)

    def wheelEvent(self, event):
        if self._allows_wheel_input():
            # 设置页可按一次连续滚轮操作合并撤销记录；回调必须在 valueChanged之前触发，才能保留滚动前的起始值。
            callback = getattr(self, "_wheel_accepted_callback", None)
            if callable(callback):
                callback()
            return super().wheelEvent(event)
        event.ignore()


class WheelSafeSpinBox(_GuardedWheelInput, QSpinBox):
    pass


class WheelSafeDoubleSpinBox(_GuardedWheelInput, QDoubleSpinBox):
    pass


class WheelSafeSlider(_GuardedWheelInput, QSlider):
    pass


class WheelSafeComboBox(_GuardedWheelInput, QComboBox):
    # 带滚轮防误触与统一浅色弹出列表的下拉选择框。

    _POPUP_QSS = """
        QListView { background:#FFFFFF; color:#1B1F2A; border:1px solid #D8DDEA;
                    border-radius:8px; outline:0; padding:4px; }
        QListView::viewport { background:#FFFFFF; }
        QListView::item { background:#FFFFFF; color:#1B1F2A; min-height:26px;
                          padding:4px 10px; border-radius:5px; }
        QListView::item:hover { background:#F1F3FF; color:#3730A3; }
        QListView::item:selected { background:#6366F1; color:#FFFFFF; }
        QScrollBar:vertical { background:#FFFFFF; width:8px; margin:5px 2px; }
        QScrollBar::handle:vertical { background:#C9CEDD; border-radius:4px; min-height:24px; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style_popup()

    def _style_popup(self):
        view = self.view()
        view.setObjectName("comboPopup")
        view.setStyleSheet(self._POPUP_QSS)
        # 部分 Windows 深色系统主题会让下拉列表外层容器显示黑色原生背景。
        # 显式启用样式背景，保证圆角外侧和列表视口同为浅色。
        popup = view.window()
        popup.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        popup.setStyleSheet("background:#FFFFFF; border:1px solid #D8DDEA; border-radius:8px;")

    def showPopup(self):
        # Qt 可能在首次展开时调整弹层，展开前再应用一次以覆盖系统调色板。
        self._style_popup()
        return super().showPopup()


def input_unit(text, parent=None):
    # 输入框外侧的紧凑单位标签，避免单位文字占用/干扰可编辑数值区域。
    label = QLabel(str(text), parent)
    label.setObjectName("inputUnit")
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return label


class FlowLayout(QLayout):
    # 自动换行的流式布局（Qt 经典实现，用于标签 chip 区）。

    def __init__(self, parent=None, margin=0, h_spacing=6, v_spacing=6):
        super().__init__(parent)
        self.setContentsMargins(margin, margin, margin, margin)
        self._h = h_spacing
        self._v = v_spacing
        self._items = []

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect, test_only):
        # 按行收集后垂直居中。
        #
        # 流式工具栏混用输入框、按钮、复选框、标签和自绘开关；它们的``sizeHint`` 高度并不相同。旧实现把每项都贴在行顶部，导致同一行的文字视觉中心上下跳动。先确定一行最高项，再将每项放到该行的垂直中线，换行规则和水平位置保持不变。
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        y = effective.y()
        line = []
        line_width = 0

        def place_line(items, top):
            if not items:
                return 0
            height = max(hint.height() for _item, hint in items)
            if not test_only:
                current_x = effective.x()
                for item, hint in items:
                    item_y = top + (height - hint.height()) // 2
                    item.setGeometry(QRect(QPoint(current_x, item_y), hint))
                    current_x += hint.width() + self._h
            return height

        for item in self._items:
            hint = item.sizeHint()
            next_width = line_width + (self._h if line else 0) + hint.width()
            if line and effective.x() + next_width > effective.right() + 1:
                y += place_line(line, y) + self._v
                line = []
                line_width = 0
            line.append((item, hint))
            line_width += (self._h if line_width else 0) + hint.width()
        return y + place_line(line, y) - rect.y() + m.bottom()


class TagChip(QWidget):
    # 可删除标签 chip：文本 + × 按钮。
    removed = Signal(object)  # 发 chip 自身

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self._text = text
        self.setStyleSheet(
            "TagChip{background:#EEF2FF;border:1px solid #C7D2FE;border-radius:10px;}"
            "TagChip QLabel{color:#4F46E5;font-size:13px;background:transparent;}"
            "TagChip QPushButton{background:transparent;border:none;color:#818CF8;"
            "font-size:13px;padding:0 4px;}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 2, 4, 2)
        lay.setSpacing(2)
        label = QLabel(text, self)
        lay.addWidget(label)
        close = QPushButton("×", self)
        close.setFixedSize(16, 16)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(lambda: self.removed.emit(self))
        lay.addWidget(close)

    def text(self):
        return self._text


class EmptyState(QWidget):
    # 统一空状态：浅灰图标 + 文案 + 可选主操作按钮。

    def __init__(self, text="暂无数据", icon="♪", action_text=None, on_action=None, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 36, 0, 36)
        lay.setSpacing(8)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        glyph = QLabel(self)
        glyph.setPixmap(line_icon("theme" if icon == "🎨" else "music", "#C0C7D7", 38).pixmap(38, 38))
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        glyph.setStyleSheet("font-size:38px;color:#C9CEDD;background:transparent;")
        lay.addWidget(glyph)
        label = QLabel(text, self)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setStyleSheet("color:#6B7280;font-size:13px;background:transparent;")
        lay.addWidget(label)
        if action_text and on_action:
            b = btn(action_text, "primary", self)
            b.clicked.connect(on_action)
            row = QHBoxLayout()
            row.addStretch(1)
            row.addWidget(b)
            row.addStretch(1)
            lay.addLayout(row)
        self.setMinimumHeight(180)


class Pager(QWidget):
    # 上一页/下一页 + 页码/计数文本，与表格左缘对齐。

    def __init__(self, host, page_size=20, show_page_controls=False):
        super().__init__()
        self.host = host
        self.page_size = page_size
        self.show_page_controls = show_page_controls
        self.page = 1
        self.total = 0
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 0, 0)
        lay.setSpacing(12)
        self.prev = btn("上一页", "ghost mini", self)
        self.prev.clicked.connect(lambda: self.goto(self.page - 1))
        lay.addWidget(self.prev)
        self.label = QLabel("共 0 条", self)
        self.label.setObjectName("hint")
        lay.addWidget(self.label)
        self.next = btn("下一页", "ghost mini", self)
        self.next.clicked.connect(lambda: self.goto(self.page + 1))
        lay.addWidget(self.next)
        self.page_input = None
        self.page_size_input = None
        if self.show_page_controls:
            # 历史记录允许直接跳至指定页并调整每页条数；通用 Pager 默认不显示，避免改变歌单、统计页的既有外观和翻页行为。
            lay.addWidget(QLabel("跳至", self))
            self.page_input = QSpinBox(self)
            self.page_input.setRange(1, 1)
            self.page_input.setValue(1)
            self.page_input.setKeyboardTracking(False)
            self.page_input.setFixedWidth(64)
            self.page_input.setToolTip("输入页码后按回车跳转")
            self.page_input.editingFinished.connect(self._goto_input_page)
            lay.addWidget(self.page_input)
            lay.addWidget(QLabel("页", self))
            lay.addWidget(QLabel("每页", self))
            self.page_size_input = QSpinBox(self)
            self.page_size_input.setRange(1, 500)
            self.page_size_input.setValue(self.page_size)
            self.page_size_input.setKeyboardTracking(False)
            self.page_size_input.setFixedWidth(64)
            self.page_size_input.setToolTip("单页显示条目数量")
            self.page_size_input.valueChanged.connect(self._set_page_size)
            lay.addWidget(self.page_size_input)
            lay.addWidget(QLabel("条", self))
        lay.addStretch(1)

    def reset(self, total):
        self.total = total or 0
        self.page = 1
        self._update()

    def goto(self, page):
        pages = max(1, math.ceil(self.total / self.page_size)) if self.total else 1
        page = max(1, min(page, pages))
        if page == self.page and self.total:
            return
        self.page = page
        self._update()
        self.host.on_page_changed()

    def _goto_input_page(self):
        if self.page_input is not None:
            self.goto(self.page_input.value())

    def _set_page_size(self, page_size):
        page_size = max(1, int(page_size))
        if page_size == self.page_size:
            return
        self.page_size = page_size
        # 改变每页数量后回到第一页，保证不会跳至超出新页数的空页。
        self.page = 1
        self._update()
        handler = (getattr(self.host, "on_page_size_changed", None)
                   or getattr(self.host, "on_page_changed", None))
        if handler is not None:
            handler()

    def _update(self):
        pages = max(1, math.ceil(self.total / self.page_size)) if self.total else 1
        self.label.setText("第 %d / %d 页（共 %d 条）" % (self.page, pages, self.total))
        self.prev.setEnabled(self.page > 1)
        self.next.setEnabled(self.page < pages)
        if self.page_input is not None:
            self.page_input.blockSignals(True)
            self.page_input.setRange(1, pages)
            self.page_input.setValue(self.page)
            self.page_input.blockSignals(False)


def make_shadow(widget, blur=20, dy=2, alpha=31):
    # 卡片阴影：blur 20，透明度 12%（31/255）。
    eff = QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.setColor(QColor(27, 31, 42, alpha))
    widget.setGraphicsEffect(eff)
    return eff


class Card(QFrame):
    # 白色圆角卡片（12px 圆角 + 1px 边框 + 阴影）。

    def __init__(self, parent=None, shadow=False):
        super().__init__(parent)
        self.setObjectName("card")
        if shadow:
            make_shadow(self)


def btn(text, cls="ghost", parent=None, tip=None):
    # 按样式类构造按钮；cls 可用词：primary/danger/danger-ghost/link/link-danger/mini。
    b = QPushButton(text, parent)
    b.setProperty("class", cls)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        b.setToolTip(tip)
    return b


class Switch(QCheckBox):
    # 自绘胶囊滑动开关（checked=indigo）。

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(22)
        self._w = 38
        self._update_width()

    def setText(self, text):
        super().setText(text)
        self._update_width()

    def _update_width(self):
        extra = self.fontMetrics().horizontalAdvance(self.text()) + 8 if self.text() else 0
        self.setFixedWidth(self._w + extra)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        h = 20.0
        y = (self.height() - h) / 2.0
        checked = self.isChecked()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(theme.PRIMARY if checked else "#D8DBE6")))
        p.drawRoundedRect(QRectF(0.0, y, float(self._w), h), h / 2, h / 2)
        r = 8.0
        kx = float(self._w) - r - 3.0 if checked else 3.0
        p.setBrush(QBrush(QColor("#FFFFFF")))
        p.drawEllipse(QPoint(int(kx + r), int(y + h / 2)), int(r), int(r))
        if self.text():
            p.setPen(QPen(QColor(theme.TEXT)))
            p.setFont(self.font())
            tr = self.rect()
            tr.setLeft(self._w + 8)
            p.drawText(tr, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        p.end()


class Badge(QLabel):
    # 圆角胶囊标签。

    def __init__(self, text, bg, fg="#FFFFFF", parent=None, font_size=11):
        super().__init__(text, parent)
        self.setStyleSheet(
            f"background:{bg};color:{fg};border-radius:4px;"
            f"padding:2px 6px;font-size:{font_size}px;font-weight:600;")
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)


class DotChip(QLabel):
    # 带状态点的胶囊（HTML 文本）。

    def __init__(self, color, text, parent=None):
        super().__init__(parent)
        self.setObjectName("chipRoom")
        self.set_color(color, text)

    def set_color(self, color, text):
        self.setText(f'<span style="color:{color};font-weight:bold;">●</span>&nbsp;{text}')


class ErrorBanner(QFrame):
    # 页面内错误横幅：文案 + 重试按钮。
    retry_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("banner")
        self.hide()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 8, 6)
        lay.setSpacing(8)
        self.label = QLabel("", self)
        self.label.setObjectName("bannerLabel")
        self.label.setWordWrap(True)
        lay.addWidget(self.label, 1)
        self.retry = btn("重试", "primary mini", self)
        self.retry.setFixedHeight(24)
        self.retry.clicked.connect(self.retry_clicked)
        lay.addWidget(self.retry)

    def show_error(self, msg):
        self.label.setText(msg or "网络错误，请确认主程序窗口是否保持开启")
        self.show()

    def clear(self):
        self.hide()


class Toast(QFrame):
    # 单条 toast：右上角滑入，自动消失。

    def __init__(self, parent, text, kind="ok", ms=3000):
        super().__init__(parent)
        border = {"ok": theme.SUCCESS, "error": theme.DANGER, "info": theme.PRIMARY}.get(kind, theme.PRIMARY)
        self.setObjectName("toast")
        self.setStyleSheet(
            f"#toast{{background:#FFFFFF;border:1px solid {theme.BORDER};"
            f"border-left:4px solid {border};border-radius:8px;}}"
            f"#toastLabel{{color:{theme.TEXT};font-size:13px;}}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        label = QLabel(text, self)
        label.setObjectName("toastLabel")
        label.setWordWrap(True)
        label.setMaximumWidth(420)
        lay.addWidget(label)
        make_shadow(self, blur=24, dy=4, alpha=40)
        self.adjustSize()
        self.raise_()
        # 滑入动画
        tw = self.width()
        self.move(parent.width(), 24)
        self.show()
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(220)
        anim.setStartValue(QPoint(parent.width(), 24))
        anim.setEndValue(QPoint(parent.width() - tw - 20, 24))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start()
        self._anim = anim
        QTimer.singleShot(ms, self._dismiss)

    def _dismiss(self):
        try:
            anim = QPropertyAnimation(self, b"windowOpacity", self)
            anim.setDuration(180)
            anim.setStartValue(1.0)
            anim.setEndValue(0.0)
            anim.finished.connect(self.deleteLater)
            anim.start()
            self._anim2 = anim
        except Exception:
            self.deleteLater()


class ToastManager:
    # 窗口右上角 toast 栈（ok/error/info）。

    def __init__(self, window):
        self._window = window
        self._stack = 0

    def show(self, text, kind="ok", ms=3000):
        try:
            y = 24 + self._stack * 52
            t = Toast(self._window, text, kind, ms)
            t.move(self._window.width() - t.width() - 20, y)
            self._stack += 1
            t.destroyed.connect(lambda *_: self._dec())
        except Exception:
            pass

    def _dec(self):
        self._stack = max(0, self._stack - 1)


def confirm(parent, text, title="确认", info=None):
    # QMessageBox.question 确认框。
    if info:
        text = text + "\n\n" + info
    return (QMessageBox.question(parent, title, text,
                                 QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                 QMessageBox.StandardButton.No)
            == QMessageBox.StandardButton.Yes)


def info_box(parent, text, title="提示"):
    QMessageBox.information(parent, title, text)


class ColorButton(QPushButton):
    # 色板按钮：点击弹 QColorDialog，changed 发无 # 十六进制（allow_alpha 时为 RRGGBBAA）。
    changed = Signal(str)

    def __init__(self, hex_text="6366F1", parent=None, allow_alpha=False):
        super().__init__("", parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(64, 28)
        self.allow_alpha = allow_alpha
        self._hex = (hex_text or "6366F1").lstrip("#")
        self._apply()
        self.clicked.connect(self._pick)

    def _apply(self):
        bg = self._hex[:6] if len(self._hex) >= 6 else self._hex
        self.setStyleSheet(
            f"QPushButton{{background:#{bg};border:1px solid {theme.BORDER};"
            f"border-radius:6px;color:transparent;}}"
            f"QPushButton:hover{{border-color:{theme.PRIMARY};}}")
        self.setToolTip("#" + self._hex)

    def _pick(self):
        # 原生 Windows 取色器不会完整继承 QSS；在深色系统主题下会出现深色按钮配深色文字的低可读性组合，因此强制使用受应用主题控制的 Qt 对话框。
        dialog = QColorDialog(QColor("#" + self._hex[:6]), self)
        dialog.setWindowTitle("选择颜色")
        dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
        dialog.setOption(QColorDialog.ColorDialogOption.ShowAlphaChannel, self.allow_alpha)
        # QColorDialog 在部分 Qt/Windows 组合中会用当前色板着色标准按钮，导致按钮和按钮文字同色。直接指定不随取色变化的高对比颜色，并固定中文文案。
        box = dialog.findChild(QDialogButtonBox)
        if box:
            ok = box.button(QDialogButtonBox.StandardButton.Ok)
            cancel = box.button(QDialogButtonBox.StandardButton.Cancel)
            if ok:
                ok.setText("确定")
                ok.setStyleSheet(
                    f"background:{theme.PRIMARY};color:#FFFFFF;border:1px solid {theme.PRIMARY};"
                    "border-radius:8px;padding:6px 16px;font-weight:600;")
            if cancel:
                cancel.setText("取消")
                cancel.setStyleSheet(
                    f"background:#FFFFFF;color:{theme.TEXT};border:1px solid {theme.BORDER};"
                    "border-radius:8px;padding:6px 16px;font-weight:600;")
        if dialog.exec():
            c = dialog.currentColor()
            if self.allow_alpha:
                self._hex = "%02x%02x%02x%02x" % (c.red(), c.green(), c.blue(), c.alpha())
            else:
                self._hex = c.name()[1:]
            self._apply()
            self.changed.emit(self._hex)

    def value(self):
        return self._hex

    def set_value(self, hex_text):
        self._hex = (hex_text or "6366F1").lstrip("#")
        self._apply()


def copy_text(text, window=None):
    # 复制到剪贴板。
    try:
        QApplication.clipboard().setText(text)
        return True
    except Exception:
        return False


def clamp_dialog(dialog, scrollable=True, avail=None, max_ratio=0.8):
    # 弹窗屏幕适配（复用统一方案）：
    # - 高度 clamp 到可用屏 max_ratio（默认 80%），宽度 clamp 到可用屏 -40px；
    # - scrollable=True：把现有内容布局迁入 QScrollArea（内容超屏可滚动），并把 dialog._button_row（若有）拆出固定在底部；
    # - 居中 clamp：弹窗 frame 完全落在可用屏内。
    # avail 可注入（测试用假屏，如 1280x720）。
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QCursor
    if avail is None:
        screen = QApplication.screenAt(QCursor.pos())
        if screen is None:
            screen = QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
    if avail is None:
        return
    avail = QRect(avail)
    max_h = int(avail.height() * max_ratio)
    max_w = avail.width() - 40
    dialog.setMaximumHeight(max_h)
    if dialog.maximumWidth() > max_w:
        dialog.setMaximumWidth(max_w)
    old = dialog.layout()
    btn_row = getattr(dialog, "_button_row", None)
    # 注意：不做布局迁移——QScrollArea + 布局迁移与 FlowLayout 组合在 Windows 上会native 崩溃（0xC0000005）。内容多的弹窗请自建 QScrollArea（参考 ThemeEditDialog）。
    _ = (old, btn_row, scrollable)  # 保留占位，兼容调用方
    # 尺寸与居中 clamp
    w = min(dialog.sizeHint().width(), max_w)
    h = min(dialog.sizeHint().height(), max_h)
    dialog.resize(w, h)
    fg = dialog.frameGeometry()
    fg.moveCenter(avail.center())
    dialog.move(max(avail.left(), fg.left()), max(avail.top(), fg.top()))


def elided_label(text, width, fm=None, mode="right"):
    # QFontMetrics.elidedText 截断长文本（用于 QLabel）。fm 可传 QFontMetrics 或 QFont。
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFontMetrics
    if fm is None:
        fm = QFontMetrics(QApplication.font())
    elif not isinstance(fm, QFontMetrics):
        fm = QFontMetrics(fm)
    elide_mode = {"right": Qt.TextElideMode.ElideRight,
                  "middle": Qt.TextElideMode.ElideMiddle,
                  "left": Qt.TextElideMode.ElideLeft}.get(mode, Qt.TextElideMode.ElideRight)
    return fm.elidedText(str(text), elide_mode, width)
