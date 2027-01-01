# 本地线条图标；多分辨率缓存，不依赖系统字体或在线资源。
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap


@lru_cache(maxsize=96)
def icon(name, color="#657087", size=20):
    result = QIcon()
    for scale in (1, 1.5, 2, 3):
        pix = QPixmap(round(size * scale), round(size * scale))
        pix.setDevicePixelRatio(scale)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(size / 24, size / 24)
        pen = QPen(QColor(color), 1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        def line(x1, y1, x2, y2):
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        def rect(x, y, w, h, radius=2):
            p.drawRoundedRect(QRectF(x, y, w, h), radius, radius)
        if name == "queue":
            for y in (6, 12, 18):
                line(9, y, 21, y)
                p.drawEllipse(QRectF(3, y - 1, 2, 2))
        elif name == "data":
            rect(3, 12, 4, 9, 1)
            rect(10, 3, 4, 18, 1)
            rect(17, 8, 4, 13, 1)
        elif name == "settings":
            for x, y in ((5, 8), (12, 16), (19, 10)):
                line(x, 3, x, y - 3)
                line(x, y + 3, x, 21)
                p.drawEllipse(QRectF(x - 2.5, y - 2.5, 5, 5))
        elif name == "theme":
            rect(3, 3, 18, 18, 3)
            line(3, 10, 21, 10)
            line(10, 10, 10, 21)
        elif name == "music":
            line(9, 17, 9, 5)
            line(9, 5, 20, 3)
            line(20, 3, 20, 15)
            p.drawEllipse(QRectF(3, 16, 6, 4))
            p.drawEllipse(QRectF(14, 14, 6, 4))
        elif name == "copy":
            rect(8, 8, 12, 13, 1)
            line(15, 8, 15, 3)
            line(15, 3, 3, 3)
            line(3, 3, 3, 16)
            line(3, 16, 8, 16)
        elif name == "trash":
            line(3, 6, 21, 6)
            rect(8, 2, 8, 4, 1)
            line(5, 6, 6, 21)
            line(6, 21, 18, 21)
            line(18, 21, 19, 6)
            line(10, 10, 10, 17)
            line(14, 10, 14, 17)
        elif name == "play":
            line(7, 4, 20, 12)
            line(20, 12, 7, 20)
            line(7, 20, 7, 4)
        elif name == "stop":
            rect(5, 5, 14, 14, 1)
        elif name == "check":
            line(4, 12, 9, 17)
            line(9, 17, 20, 6)
        elif name == "more":
            p.setBrush(QColor(color))
            for y in (5, 12, 19):
                p.drawEllipse(QRectF(11, y - 1, 2, 2))
        elif name == "undo":
            line(8, 4, 3, 9)
            line(3, 9, 8, 14)
            line(3, 9, 15, 9)
            p.drawArc(QRectF(10, 9, 11, 11), -90 * 16, 180 * 16)
            line(15, 20, 8, 20)
        elif name == "monitor":
            rect(2, 3, 20, 14)
            line(12, 17, 12, 21)
            line(7, 21, 17, 21)
        p.end()
        result.addPixmap(pix)
    return result
