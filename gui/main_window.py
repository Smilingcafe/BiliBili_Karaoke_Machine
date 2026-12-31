# 主窗口：深色侧边导航 + 顶部状态栏 + 页面栈 + SSE 事件 + Toast。
import logging
import os

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QFont
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QStyleFactory, QTableWidget, QVBoxLayout, QWidget,
)

from . import theme
from .icons import icon as line_icon
from .api_client import ApiClient
from .pages import DataPage, PlaylistPage, QueuePage, SettingsPage, ThemePage
from .widgets import ToastManager
from .window_frame import FramelessWindow, TitleBar
from app import db
from app.config import APP_VERSION

log = logging.getLogger("gui.main")

NAV_ITEMS = [
    ("queue", "队列"),
    ("data", "数据"),
    ("settings", "设置"),
    ("theme", "皮肤"),
    ("music", "歌单"),
]

_translators = []  # 防止 QTranslator 被 GC


def install_chinese_translators(app):
    # 加载 Qt 中文翻译（QColorDialog/QFileDialog 等系统对话框中文）。
    # 优先项目 vendor 内置 PySide6，其次 pip 安装的 PySide6。
    global _translators
    try:
        from PySide6.QtCore import QTranslator
        import PySide6
    except Exception:
        return False
    candidates = [
        db.program_path("vendor", "PySide6", "translations"),
        os.path.join(os.path.dirname(PySide6.__file__), "translations"),
    ]
    for d in candidates:
        if not os.path.isdir(d):
            continue
        for qm in ("qtbase_zh_CN", "qt_zh_CN"):
            if not os.path.isfile(os.path.join(d, qm + ".qm")):
                continue
            t = QTranslator(app)
            if t.load(qm, d):
                app.installTranslator(t)
                _translators.append(t)
    return bool(_translators)


class MainWindow(FramelessWindow):
    room_changed = Signal(dict)

    def __init__(self, management_port=32768, stage_port=32768):
        super().__init__()
        self._closing = False
        # GUI 的 API 与 OBS 舞台使用不同端口：前者是本实例专属 loopback 服务，后者是用户可配置、可被 OBS 访问的舞台服务。
        self.stage_port = int(stage_port)
        self.setWindowTitle("BiliBili点歌姬")
        # 屏幕适配：窗口 clamp 到可用屏幕（1080p@150% 逻辑屏仅 1280x720 等场景）
        screen = QApplication.screenAt(QCursor.pos())
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            # 默认 1340px：扣除 210px 侧栏、OBS 预览栏和边距后，皮肤页可并排放下两张 360px 资料卡；小屏依旧按可用区域自动收缩。
            self.resize(min(1340, max(480, avail.width() - 24)),
                        min(760, max(420, avail.height() - 24)))
            self.setMinimumSize(min(1000, avail.width() - 40), min(680, avail.height() - 40))
            fg = self.frameGeometry()
            fg.moveCenter(avail.center())
            self.move(max(avail.left(), fg.left()), max(avail.top(), fg.top()))
        app = QApplication.instance()
        install_chinese_translators(app)
        # 使用 Qt Fusion 控件风格，确保所有非原生标准对话框与主界面保持一致的高对比度按钮/文字，而不受 Windows 深色主题的按钮色板影响。
        if "Fusion" in QStyleFactory.keys():
            app.setStyle("Fusion")
        app.setFont(QFont("Microsoft YaHei UI", 10))
        app.setStyleSheet(theme.QSS)

        self.api = ApiClient(management_port, self)
        self.toasts = ToastManager(self)

        central = QWidget(self)
        central.setObjectName("root")
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        shell = QWidget(self)
        shell_layout = QVBoxLayout(shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)
        self.window_bar = TitleBar(self)
        shell_layout.addWidget(self.window_bar)
        shell_layout.addWidget(central, 1)
        self.setCentralWidget(shell)

        # 使用零间距分隔器保留原分界外观；Qt 会为细手柄扩展鼠标命中区域。
        self.menu_splitter = QSplitter(Qt.Orientation.Horizontal, central)
        self.menu_splitter.setHandleWidth(0)
        self.menu_splitter.setChildrenCollapsible(False)
        root.addWidget(self.menu_splitter, 1)

        # ---- 左侧深色侧栏 ----
        sidebar = QFrame(self.menu_splitter)
        self.sidebar = sidebar
        sidebar.setObjectName("sidebar")
        sidebar.setMinimumWidth(136)
        sidebar.setMaximumWidth(360)
        sidebar.installEventFilter(self)
        sv = QVBoxLayout(sidebar)
        sv.setContentsMargins(12, 24, 12, 18)
        sv.setSpacing(8)
        logo = QLabel("点歌姬", sidebar)
        logo.setObjectName("logo")
        sv.addWidget(logo)
        sub = QLabel("高自定义的B站直播点歌板", sidebar)
        sub.setObjectName("sidebarHint")
        sv.addWidget(sub)
        sv.addSpacing(12)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = []
        for icon, title in NAV_ITEMS:
            b = QPushButton("  " + title, sidebar)
            b.setIcon(line_icon(icon, "#CBD2E3"))
            b.setIconSize(QSize(20, 20))
            b.setMinimumHeight(44)
            b.setObjectName("navBtn")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.nav_group.addButton(b)
            self.nav_buttons.append(b)
            sv.addWidget(b)
        sv.addStretch(1)
        self.connection_label = QLabel("● 未连接", sidebar)
        self.connection_label.setObjectName("sidebarHint")
        sv.addWidget(self.connection_label)
        version = QLabel(APP_VERSION, sidebar)
        version.setObjectName("sidebarVersion")
        version.setAlignment(Qt.AlignmentFlag.AlignLeft)
        sv.addWidget(version)
        self.menu_splitter.addWidget(sidebar)

        # ---- 右侧：顶部状态栏 + 页面栈 ----
        right = QWidget(self.menu_splitter)
        right.setObjectName("page")
        # 页面自身负责滚动与响应布局，不让隐藏页面的自然宽度反向挤压菜单。
        right.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)
        header = QWidget(right)
        header.setObjectName("appHeader")
        header.setFixedHeight(66)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(20, 0, 20, 0)
        self.title_label = QLabel("队列", header)
        self.title_label.setObjectName("pageTitle")
        hl.addWidget(self.title_label)
        hl.addStretch(1)
        # OBS 预览入口（发现性提升）：下拉打开舞台/最近/复制地址
        from PySide6.QtWidgets import QMenu, QToolButton
        obs_btn = QToolButton(header)
        obs_btn.setText("舞台预览")
        obs_btn.setIcon(line_icon("monitor", theme.PRIMARY))
        obs_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        obs_btn.setToolTip("打开 OBS / 直播姬舞台，或复制本实例的真实舞台地址")
        obs_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        obs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        obs_btn.setStyleSheet(
            "QToolButton{background:#FFFFFF;border:1px solid #E5E7EF;border-radius:8px;"
            "padding:6px 12px;color:#1B1F2A;}"
            "QToolButton:hover{border-color:#6366F1;color:#4F46E5;}")
        obs_menu = QMenu(obs_btn)
        obs_menu.addAction("打开舞台 /stage", lambda: self._open_obs("/stage"))
        obs_menu.addAction("复制舞台地址", lambda: self._copy_obs("/stage"))
        obs_btn.setMenu(obs_menu)
        hl.addWidget(obs_btn)
        # 直播间状态统一由队列页状态卡展示（room_changed 信号广播），状态栏只放页面标题
        rv.addWidget(header)
        self.stack = QStackedWidget(right)
        rv.addWidget(self.stack, 1)
        self.menu_splitter.addWidget(right)
        self.menu_splitter.setStretchFactor(0, 0)
        self.menu_splitter.setStretchFactor(1, 1)
        self.menu_splitter.setSizes([176, max(1, self.width() - 176)])
        self.menu_splitter.handle(1).setCursor(Qt.CursorShape.SplitHCursor)
        self.menu_splitter.handle(1).setToolTip("左右拖动调整菜单宽度")

        # ---- 页面 ----
        self.queue_page = QueuePage(self)
        self.data_page = DataPage(self)
        self.settings_page = SettingsPage(self)
        self.theme_page = ThemePage(self)
        self.playlist_page = PlaylistPage(self)
        self.pages = [self.queue_page, self.data_page, self.settings_page,
                      self.theme_page, self.playlist_page]
        for p in self.pages:
            self.stack.addWidget(p)
        # 最大化/还原时 Qt 可能在表格所在页面不可见的阶段跳过一次列宽计算。
        # 以单次、短延迟刷新收敛最终尺寸，避免 resize 事件期间持续重排。
        self._resize_layout_timer = QTimer(self)
        self._resize_layout_timer.setSingleShot(True)
        self._resize_layout_timer.setInterval(80)
        self._resize_layout_timer.timeout.connect(self._refresh_responsive_layouts)
        for i, b in enumerate(self.nav_buttons):
            b.clicked.connect(lambda _checked, idx=i: self.show_page(idx))

        # ---- SSE + 状态轮询 ----
        self.api.quest_event.connect(self._on_quest_event)
        self.api.stream_status.connect(lambda _ok: None)
        self.api.start_sse()
        self.room_timer = QTimer(self)
        self.room_timer.timeout.connect(self._poll_room)
        self.room_timer.start(5000)
        self._poll_room()

        self.show_page(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "sidebar"):
            # 小窗口限制菜单最大宽度，避免拖动后主内容区被过度挤压。
            self.sidebar.setMaximumWidth(min(360, max(176, self.width() - 600)))
        if hasattr(self, "_resize_layout_timer"):
            self._resize_layout_timer.start()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "sidebar", None) and event.type() == QEvent.Type.Resize:
            # 标题栏的深色区域跟随侧栏边界，页面表格则在连续拖动停下后合并刷新。
            self.window_bar.set_sidebar_width(event.size().width())
            if hasattr(self, "_resize_layout_timer"):
                self._resize_layout_timer.start()
        return super().eventFilter(obj, event)

    def _refresh_responsive_layouts(self):
        # 窗口稳定后刷新延迟页面的表格列宽与流式布局。
        for page in self.pages:
            page.updateGeometry()
            if page.layout() is not None:
                page.layout().invalidate()
            for table in page.findChildren(QTableWidget):
                table.updateGeometry()
                table.doItemsLayout()
                table.horizontalHeader().resizeSections()
                table.viewport().update()

    # ================= 页面切换 =================
    def show_page(self, index):
        if index < 0 or index >= len(self.pages):
            return
        self.nav_buttons[index].setChecked(True)
        self.stack.setCurrentIndex(index)
        self.title_label.setText(self.pages[index].title)
        page = self.pages[index]
        log.info("切换管理页面 index=%d page=%s", index, type(page).__name__)
        # 滚动归位：切换页面后内容滚动条回到顶部（修复上一下拉位置残留导致新页面顶部不可见）
        for sa in page.findChildren(QScrollArea):
            sa.verticalScrollBar().setValue(0)
        # 页面直接呈现，避免快速切页时旧动画回调影响新页面的绘制。
        if not page.loaded:
            page.loaded = True
            page.loading_show()
            page.refresh()

    def refresh_page(self):
        self.pages[self.stack.currentIndex()].refresh()

    # ================= 顶部直播间 chip =================
    def _poll_room(self):
        self.api.get("/api/status/room", on_result=self._on_room)

    def _on_room(self, res, err):
        connected = bool(not err and res and res.get("connected"))
        self.connection_label.setText("● 已连接" if connected else "● 未连接")
        self.connection_label.setStyleSheet("color:#75DDB0;" if connected else "color:#9DA8BE;")
        # 仅广播给队列页/设置页（room_changed），状态栏本身不展示
        if err or not res:
            self.room_changed.emit({})
            return
        self.room_changed.emit(res or {})

    # ================= SSE 点歌事件 =================
    def _on_quest_event(self, ev):
        # 外观配置更新也会借用 SSE 通道通知舞台刷新；这不是点歌失败，不能弹出错误提示。
        if (ev or {}).get("config_changed"):
            return
        q = (ev or {}).get("quest_result") or {}
        user = q.get("user_name") or "观众"
        song = q.get("song_name") or ""
        if q.get("succeed"):
            self.toast("「%s」点歌《%s》成功" % (user, song), "ok")
        else:
            reason = q.get("reason") or "未知原因"
            self.toast("「%s」点歌《%s》失败：%s" % (user, song, reason), "error")

    # ================= OBS 预览入口 =================
    def _obs_url(self, path):
        return "http://127.0.0.1:%d%s" % (self.stage_port, path)

    def _open_obs(self, path):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        self.toast("正在打开浏览器预览，OBS 浏览器源请刷新缓存", "ok")
        QDesktopServices.openUrl(QUrl(self._obs_url(path)))

    def _copy_obs(self, path):
        from .widgets import copy_text
        copy_text(self._obs_url(path))
        self.toast("复制成功，请复制进浏览器源地址栏，并刷新缓存", "ok")

    # ================= 通用 =================
    def toast(self, text, kind="ok"):
        self.toasts.show(text, kind)

    def closeEvent(self, e):
        if self._closing:
            e.accept()
            return
        self._closing = True
        log.info("开始关闭桌面管理界面，停止定时器与 API 客户端")
        # 先阻止所有会继续发起 HTTP 请求的定时器；关闭路径绝不等待网络 I/O。
        if hasattr(self, "room_timer"):
            self.room_timer.stop()
        for page in getattr(self, "pages", []):
            for timer_name in ("_save_timer", "_saved_timer"):
                timer = getattr(page, timer_name, None)
                if timer is not None:
                    timer.stop()
        self.api.shutdown()
        super().closeEvent(e)
        e.accept()
        # 明确结束事件循环，避免最后一个窗口的关闭事件被后台网络回调延后。
        app = QApplication.instance()
        if app is not None:
            QTimer.singleShot(0, app.quit)
