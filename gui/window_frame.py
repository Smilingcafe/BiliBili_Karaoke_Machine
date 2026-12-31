# 仅管理桌面窗口外框；移动和拉伸交给操作系统，不模拟连续重绘。
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QToolButton, QWidget


class WindowButton(QToolButton):
    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action
        self.setFixedSize(44, 36)
        self.setStyleSheet(
            "QToolButton{border:0;border-radius:0;background:transparent;}"
            "QToolButton:hover{background:" + ("#E5484D" if action == "close" else "#E5E7EF") + ";}")

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#FFFFFF" if self.action == "close" and self.underMouse() else "#657087"), 1.2))
        x, y = self.width() // 2 - 5, self.height() // 2 - 5
        if self.action == "minimize":
            painter.drawLine(x, y + 5, x + 10, y + 5)
        elif self.action == "close":
            painter.drawLine(x, y, x + 10, y + 10)
            painter.drawLine(x + 10, y, x, y + 10)
        elif self.window().isMaximized():
            painter.drawRect(x + 3, y, 8, 8)
            painter.fillRect(x, y + 3, 8, 8, QColor("#F5F6FB"))
            painter.drawRect(x, y + 3, 8, 8)
        else:
            painter.drawRect(x, y, 10, 10)


class TitleBar(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.setFixedHeight(36)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet("TitleBar{background:#F5F6FB;}")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        brand = QLabel("BiliBili点歌姬", self)
        self.brand = brand
        brand.setFixedSize(176, 36)
        brand.setStyleSheet("background:#232936;color:#CBD2E3;font-size:12px;padding-left:10px;")
        brand.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(brand)
        layout.addStretch()
        self.minimize = WindowButton("minimize", self)
        self.maximize = WindowButton("maximize", self)
        self.close_button = WindowButton("close", self)
        for button, title in ((self.minimize, "最小化"), (self.maximize, "最大化"), (self.close_button, "关闭")):
            button.setToolTip(title)
            button.setAccessibleName(title)
            layout.addWidget(button)
        self.minimize.clicked.connect(window.showMinimized)
        self.maximize.clicked.connect(self.toggle_maximized)
        self.close_button.clicked.connect(window.close)

    def set_sidebar_width(self, width):
        # 侧栏拖动时同步标题栏深色区域的宽度，避免上下分界错位。
        self.brand.setFixedWidth(width)

    def toggle_maximized(self):
        window = self.window()
        window.showNormal() if window.isMaximized() else window.showMaximized()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemMove()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_maximized()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class ResizeHandle(QWidget):
    def __init__(self, window, edges, cursor):
        super().__init__(window)
        self.edges = edges
        self.setCursor(cursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemResize(self.edges)
            event.accept()


class FramelessWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        E, C = Qt.Edge, Qt.CursorShape
        self._frame_handles = [ResizeHandle(self, edges, cursor) for edges, cursor in (
            (E.LeftEdge, C.SizeHorCursor), (E.RightEdge, C.SizeHorCursor),
            (E.TopEdge, C.SizeVerCursor), (E.BottomEdge, C.SizeVerCursor),
            (E.LeftEdge | E.TopEdge, C.SizeFDiagCursor),
            (E.RightEdge | E.TopEdge, C.SizeBDiagCursor),
            (E.LeftEdge | E.BottomEdge, C.SizeBDiagCursor),
            (E.RightEdge | E.BottomEdge, C.SizeFDiagCursor))]

    def resize_edges(self, position):
        # 逻辑像素命中，兼容高 DPI；最大化时不允许边缘拉伸。
        edges = Qt.Edge(0)
        if self.isMaximized() or self.isFullScreen() or not self.rect().contains(position):
            return edges
        if position.x() < 5:
            edges |= Qt.Edge.LeftEdge
        elif position.x() >= self.width() - 5:
            edges |= Qt.Edge.RightEdge
        if position.y() < 5:
            edges |= Qt.Edge.TopEdge
        elif position.y() >= self.height() - 5:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _layout_frame_handles(self):
        if not hasattr(self, "_frame_handles"):
            return
        w, h, b = self.width(), self.height(), 5
        rectangles = ((0, b, b, h-2*b), (w-b, b, b, h-2*b),
                      (b, 0, w-2*b, b), (b, h-b, w-2*b, b),
                      (0, 0, b, b), (w-b, 0, b, b),
                      (0, h-b, b, b), (w-b, h-b, b, b))
        for handle, rect in zip(self._frame_handles, rectangles):
            handle.setGeometry(*rect)
            handle.setVisible(not self.isMaximized() and not self.isFullScreen())
            handle.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_frame_handles()

    def showEvent(self, event):
        super().showEvent(event)
        self._layout_frame_handles()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "window_bar"):
            self._layout_frame_handles()
            text = "还原" if self.isMaximized() else "最大化"
            self.window_bar.maximize.setToolTip(text)
            self.window_bar.maximize.setAccessibleName(text)
            self.window_bar.maximize.update()
