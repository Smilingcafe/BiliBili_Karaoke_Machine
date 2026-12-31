# 页面包：Page 基类 + 各功能页。
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QWidget, QVBoxLayout
import logging

from ..widgets import ErrorBanner

log = logging.getLogger("gui.pages")


class Page(QWidget):
    # 页面基类：统一错误横幅 + 加载中提示 + 内容区。
    title = ""

    def __init__(self, mw):
        super().__init__()
        self.setObjectName("page")
        self.mw = mw
        self.api = mw.api
        # 页面里的预览/复制地址均应使用用户可见的 OBS 舞台端口，而不是管理 API 端口。
        self.port = getattr(mw, "stage_port", mw.api.port)
        self.loaded = False
        self.banner = ErrorBanner(self)
        self.banner.retry_clicked.connect(self.refresh)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 16, 16)
        root.setSpacing(12)
        root.addWidget(self.banner)
        self.loading_label = QLabel("加载中…", self)
        self.loading_label.setObjectName("hint")
        self.loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_label.hide()
        root.addWidget(self.loading_label)
        self.body = QWidget(self)
        root.addWidget(self.body, 1)
        self.layout_body = QVBoxLayout(self.body)
        self.layout_body.setContentsMargins(0, 0, 0, 0)
        self.layout_body.setSpacing(12)
        self.build()

    def build(self):  # 子类实现：填充 layout_body
        pass

    def refresh(self):
        pass

    def loading_show(self):
        # 首次切页数据未就绪时显示轻量「加载中…」。
        self.loading_label.show()

    def loading_hide(self):
        self.loading_label.hide()

    def api_error(self, err):
        log.warning("页面 API 请求失败 page=%s error=%s", type(self).__name__, err)
        self.banner.show_error(str(err))
        self.loading_hide()

    def api_ok(self):
        self.banner.clear()
        self.loading_hide()


from .queue_page import QueuePage        # noqa: E402
from .data_page import DataPage          # noqa: E402
from .settings_page import SettingsPage  # noqa: E402
from .theme_page import ThemePage        # noqa: E402
from .playlist_page import PlaylistPage  # noqa: E402
