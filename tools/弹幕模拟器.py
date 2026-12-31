# 点歌姬弹幕模拟器。
#
# 独立工具，不依赖主程序内部模块；启动后向运行中的本地 API 注入测试弹幕/SC，用于调整舞台的排序、徽章、字号与滚动效果。普通弹幕和 SC 都会构造房间号WebSocket 实际收到的 DANMU_MSG / SUPER_CHAT_MESSAGE 原始字段结构，再由点歌姬走同一套真实解析逻辑。
from __future__ import annotations

import sys
import time
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
VENDOR_DIR = ROOT_DIR / "vendor"
if str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))

import requests
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QPlainTextEdit, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)


GUARDS = [
    ("普通观众", 0),
    ("舰长", 3),
    ("提督", 2),
    ("总督", 1),
]

# 房间号 WebSocket 与点歌姬内部均为 1=总督、2=提督、3=舰长。
_INTERNAL_GUARD_TO_ROOM_GUARD = {0: 0, 1: 1, 2: 2, 3: 3}


def build_room_danmaku(identity: dict, message: str, *, now: int | None = None) -> dict:
    # 构造房间号 WebSocket 的 DANMU_MSG 原始业务包。
    timestamp = int(now if now is not None else time.time())
    uid = int(identity.get("uid") or 0)
    wearing = bool(identity.get("fans_medal_wearing_status"))
    medal_level = int(identity.get("fans_medal_level") or 0) if wearing else 0
    medal_name = str(identity.get("fans_medal_name") or "") if wearing else ""
    medal_room_id = int(identity.get("fans_medal_room_id") or 0) if wearing else 0
    room_guard = _INTERNAL_GUARD_TO_ROOM_GUARD.get(int(identity.get("guard_level") or 0), 0)

    # parse_danmu_msg 使用的字段与真实帧相同：info[2] 为用户、info[3] 为粉丝牌、info[7] 为房间号通道守卫等级，info[0][14] 为头像地址。
    return {
        "cmd": "DANMU_MSG",
        "info": [
            [0, 4, 25, timestamp * 1000, 0, uid, 0, "sim-%d-%d" % (uid, timestamp),
             0, 0, 0, "#00D1F1", 0, "{}", str(identity.get("uface") or "")],
            str(message),
            [uid, str(identity.get("uname") or "测试观众"), 0, 0, 0, 0, room_guard, "#00D1F1"],
            [medal_level, medal_name, "", medal_room_id, 0, "", 0, 0, 0, 0, 0, 1 if wearing else 0, 0],
            [], [], [0, 0, 0, 0], room_guard, [0, 0, 0, 0], 0, {},
        ],
    }


def build_room_superchat(identity: dict, message: str, price: int, *, now: int | None = None) -> dict:
    # 构造房间号 WebSocket 的 SUPER_CHAT_MESSAGE 原始业务包。
    #
    # 此处故意不复用点歌姬内部扁平 SC 字段：模拟器经测试 API 注入后，会像真正收到房间号帧一样，由 parse_superchat_msg 从 user_info / medal_info读取用户、守护和粉丝牌数据。
    timestamp = int(now if now is not None else time.time())
    uid = int(identity.get("uid") or 0)
    wearing = bool(identity.get("fans_medal_wearing_status"))
    medal_level = int(identity.get("fans_medal_level") or 0) if wearing else 0
    medal_name = str(identity.get("fans_medal_name") or "") if wearing else ""
    room_guard = _INTERNAL_GUARD_TO_ROOM_GUARD.get(int(identity.get("guard_level") or 0), 0)
    serial_text = str(identity.get("msg_id") or "").rsplit("-", 1)[-1]
    try:
        serial = int(serial_text) % 1_000_000
    except ValueError:
        serial = 0
    # 真实 SC 的 data.id 是数值；以秒级时间、UID 尾数和发送序号生成一个稳定的64 位模拟 ID，避免测试时被事件去重逻辑误判为同一条消息。
    message_id = timestamp * 1_000_000_000 + (uid % 1_000_000) * 1_000 + (serial % 1_000)

    # 字段名和值域对齐 B 站房间号 WebSocket 的 SC 业务包。当前解析不需要的展示字段也保留在这里，方便通过抓包/日志比对模拟消息和真实消息。
    return {
        "cmd": "SUPER_CHAT_MESSAGE",
        "data": {
            "id": message_id,
            "uid": uid,
            "price": int(price),
            "message": str(message),
            # 房间号 WebSocket 的 time_stamp 为毫秒，而 start/end_time 为秒。
            "time_stamp": timestamp * 1000,
            "start_time": timestamp,
            "end_time": timestamp + 60,
            "duration": 60,
            "rate": 1,
            "background_bottom_color": "#2A60B2",
            "background_color": "#2A60B2",
            "background_color_end": "#2A60B2",
            "background_icon": "",
            "background_image": "",
            "background_price_color": "#FFFFFF",
            "color_point": 2,
            "is_ranked_red": 0,
            "is_send_audit": 0,
            "token": "",
            "user_info": {
                "uid": uid,
                "uname": str(identity.get("uname") or "测试观众"),
                "face": str(identity.get("uface") or ""),
                "face_frame": "",
                "guard_level": room_guard,
                "is_main_vip": 0,
                "is_svip": 0,
                "level_color": "#000000",
                "manager": 0,
                "name_color": "#FFFFFF",
                "user_level": 0,
            },
            "medal_info": {
                "anchor_roomid": 0,
                "anchor_uname": "",
                "guard_level": room_guard,
                "icon_id": 0,
                "is_lighted": 1 if wearing else 0,
                "medal_color": "#2A60B2",
                "medal_color_border": 0,
                "medal_color_end": 0,
                "medal_level": medal_level,
                "medal_name": medal_name,
                "special": "",
                "target_id": 0,
            },
        },
    }


def card(title: str) -> tuple[QFrame, QVBoxLayout]:
    box = QFrame()
    box.setObjectName("card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)
    heading = QLabel(title, box)
    heading.setObjectName("cardTitle")
    layout.addWidget(heading)
    return box, layout


class DanmakuSimulator(QMainWindow):
    def __init__(self):
        super().__init__()
        self._serial = int(time.time()) % 100_000
        self.setWindowTitle("点歌姬 · 弹幕模拟器")
        self.resize(820, 820)
        self.setMinimumSize(700, 620)
        self._build()
        self._apply_mode()

    def _build(self):
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        root = QWidget(scroll)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)
        scroll.setWidget(root)
        self.setCentralWidget(scroll)

        connection, con_lay = card("连接到点歌姬")
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.host = QLineEdit("127.0.0.1")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(32768)
        form.addRow("地址", self.host)
        form.addRow("端口", self.port)
        con_lay.addLayout(form)
        note = QLabel("默认端口为 32768。工具只会新增模拟消息，不会清空或改写已有队列；"
                      "普通弹幕和 Super Chat 均按直播间原始字段结构注入。")
        note.setObjectName("hint")
        note.setWordWrap(True)
        con_lay.addWidget(note)
        layout.addWidget(connection)

        message, msg_lay = card("自定义模拟消息")
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.kind = QComboBox()
        self.kind.addItem("普通弹幕（拟真直播间字段）", "dm")
        self.kind.addItem("Super Chat（拟真直播间字段）", "sc")
        self.kind.currentIndexChanged.connect(self._apply_mode)
        self.user_id = QSpinBox()
        self.user_id.setRange(1, 2_000_000_000)
        self.user_id.setValue(10001)
        self.user_name = QLineEdit("测试观众")
        self.guard = QComboBox()
        for label, value in GUARDS:
            self.guard.addItem(label, value)
        self.medal_enabled = QComboBox()
        self.medal_enabled.addItem("未佩戴粉丝牌", False)
        self.medal_enabled.addItem("已佩戴粉丝牌", True)
        self.medal_enabled.setCurrentIndex(1)
        self.medal_enabled.currentIndexChanged.connect(self._apply_medal)
        self.medal_name = QLineEdit("测试团")
        self.medal_level = QSpinBox()
        self.medal_level.setRange(0, 60)
        self.medal_level.setValue(8)
        self.content = QLineEdit("点歌 测试歌曲")
        self.sc_price = QSpinBox()
        self.sc_price.setRange(1, 100_000)
        self.sc_price.setValue(30)
        controls = (self.kind, self.user_id, self.user_name, self.guard,
                    self.medal_enabled, self.medal_name, self.medal_level, self.content, self.sc_price)
        for control in controls:
            control.setMinimumHeight(38)
            control.setFont(QFont("Microsoft YaHei UI", 11))
        for row in range(5):
            grid.setRowMinimumHeight(row, 42)
        grid.addWidget(QLabel("消息类型"), 0, 0)
        grid.addWidget(self.kind, 0, 1)
        grid.addWidget(QLabel("用户 UID"), 0, 2)
        grid.addWidget(self.user_id, 0, 3)
        grid.addWidget(QLabel("用户名"), 1, 0)
        grid.addWidget(self.user_name, 1, 1)
        grid.addWidget(QLabel("大航海身份"), 1, 2)
        grid.addWidget(self.guard, 1, 3)
        grid.addWidget(QLabel("粉丝牌状态"), 2, 0)
        grid.addWidget(self.medal_enabled, 2, 1)
        grid.addWidget(QLabel("粉丝牌"), 2, 2)
        grid.addWidget(self.medal_name, 2, 3)
        grid.addWidget(QLabel("粉丝牌等级"), 3, 0)
        grid.addWidget(self.medal_level, 3, 1)
        grid.addWidget(QLabel("SC 价格（元）"), 3, 2)
        grid.addWidget(self.sc_price, 3, 3)
        grid.addWidget(QLabel("弹幕内容 / 歌名"), 4, 0)
        grid.addWidget(self.content, 4, 1, 1, 3)
        msg_lay.addLayout(grid)
        actions = QHBoxLayout()
        fill = QPushButton("填入点歌范例")
        fill.setMinimumHeight(42)
        fill.clicked.connect(self._fill_request_example)
        actions.addWidget(fill)
        actions.addStretch(1)
        send = QPushButton("注入当前消息")
        send.setObjectName("primary")
        send.setMinimumHeight(42)
        send.clicked.connect(self._send_current)
        actions.addWidget(send)
        msg_lay.addLayout(actions)
        layout.addWidget(message)

        samples, samples_lay = card("快速视觉样例")
        sample_text = QLabel(
            "一次注入 7 条不同用户的点歌：普通观众、粉丝牌、舰长、提督、总督、30 元 SC、128 元 SC。"
            "每首歌名均不同，避免同名合并和歌曲冷却影响观察。"
        )
        sample_text.setObjectName("hint")
        sample_text.setWordWrap(True)
        samples_lay.addWidget(sample_text)
        sample_actions = QHBoxLayout()
        sample_actions.addStretch(1)
        send_samples = QPushButton("注入全部视觉样例")
        send_samples.setObjectName("primary")
        send_samples.setMinimumHeight(42)
        send_samples.clicked.connect(self._send_samples)
        sample_actions.addWidget(send_samples)
        samples_lay.addLayout(sample_actions)
        layout.addWidget(samples)

        log_card, log_lay = card("发送记录")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(300)
        self.log.setMinimumHeight(180)
        log_lay.addWidget(self.log)
        layout.addWidget(log_card, 1)

        self.status = QLabel("准备就绪")
        self.status.setObjectName("hint")
        layout.addWidget(self.status)

    def _apply_mode(self):
        is_sc = self.kind.currentData() == "sc"
        self.sc_price.setEnabled(is_sc)

    def _apply_medal(self, _index=None):
        enabled = bool(self.medal_enabled.currentData())
        self.medal_name.setEnabled(enabled)
        self.medal_level.setEnabled(enabled)

    def _fill_request_example(self):
        self.kind.setCurrentIndex(0)
        self.content.setText("点歌 测试歌曲")

    def _base_identity(self, uid: int | None = None, name: str | None = None,
                       guard: int | None = None, medal_name: str | None = None,
                       medal_level: int | None = None) -> dict:
        uid = int(uid if uid is not None else self.user_id.value())
        name = name if name is not None else self.user_name.text().strip()
        guard = int(guard if guard is not None else self.guard.currentData())
        medal_on = bool(medal_name) if medal_name is not None else bool(self.medal_enabled.currentData())
        return {
            "uid": uid,
            "open_id": "sim-user-%d" % uid,
            "uname": name or "测试观众",
            "uface": "",
            "guard_level": guard,
            "fans_medal_wearing_status": 1 if medal_on else 0,
            "fans_medal_name": (medal_name if medal_name is not None else self.medal_name.text().strip()) if medal_on else "",
            "fans_medal_level": int(medal_level if medal_level is not None else self.medal_level.value()) if medal_on else 0,
            "timestamp": int(time.time()),
            "msg_id": "sim-%d-%d" % (uid, self._serial),
        }

    def _endpoint(self) -> str:
        host = self.host.text().strip() or "127.0.0.1"
        return "http://%s:%d" % (host, self.port.value())

    def _post(self, kind: str, payload: dict) -> bool:
        endpoint = self._endpoint() + ("/api/test/superchat" if kind == "sc" else "/api/test/danmu")
        try:
            response = requests.post(endpoint, json=payload, timeout=3)
            response.raise_for_status()
        except requests.RequestException as exc:
            self._write("失败：%s" % exc)
            self.status.setText("发送失败，请确认点歌姬正在运行且端口正确")
            return False
        if kind == "sc" and isinstance(payload.get("data"), dict):
            sc_data = payload["data"]
            sc_user = sc_data.get("user_info") or {}
            display_name = sc_user.get("uname") or ""
            display_message = sc_data.get("message") or ""
        elif kind == "dm" and isinstance(payload.get("info"), list):
            dm_info = payload["info"]
            dm_user = dm_info[2] if len(dm_info) > 2 and isinstance(dm_info[2], list) else []
            display_name = dm_user[1] if len(dm_user) > 1 else ""
            display_message = dm_info[1] if len(dm_info) > 1 else ""
        else:
            display_name = payload.get("uname") or ""
            display_message = payload.get("message", payload.get("msg", ""))
        self._write("已注入 %-2s  %-10s  %s" % (
            "SC" if kind == "sc" else "弹幕", display_name, display_message))
        self.status.setText("已发送至 %s" % endpoint)
        return True

    def _send_current(self):
        self._serial += 1
        kind = self.kind.currentData()
        identity = self._base_identity()
        if kind == "sc":
            payload = build_room_superchat(identity, self.content.text(), self.sc_price.value())
        else:
            payload = build_room_danmaku(identity, self.content.text())
        self._post(kind, payload)

    def _send_samples(self):
        self._serial += 1
        samples = [
            ("dm", 11001, "普通观众", 0, "", 0, "点歌 普通观众演示"),
            ("dm", 11002, "粉丝牌观众", 0, "测试团", 12, "点歌 粉丝牌演示"),
            ("dm", 11003, "舰长演示", 3, "", 0, "点歌 舰长演示"),
            ("dm", 11004, "提督演示", 2, "", 0, "点歌 提督演示"),
            ("dm", 11005, "总督演示", 1, "", 0, "点歌 总督演示"),
            ("sc", 11006, "SC三十元", 0, "", 0, "SC 三十元演示", 30),
            ("sc", 11007, "SC一百二十八元", 3, "测试团", 28, "SC 一百二十八元演示", 128),
        ]
        success = 0
        for item in samples:
            kind, uid, name, guard, medal, medal_lv, content, *price = item
            identity = self._base_identity(uid, name, guard, medal, medal_lv)
            if kind == "sc":
                payload = build_room_superchat(identity, content, price[0])
            else:
                payload = build_room_danmaku(identity, content)
            success += int(self._post(kind, payload))
        self.status.setText("视觉样例注入完成：%d / %d 条成功" % (success, len(samples)))

    def _write(self, text: str):
        self.log.appendPlainText("[%s] %s" % (time.strftime("%H:%M:%S"), text))


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 11))
    app.setStyleSheet("""
        QWidget { background: #F5F6FB; color: #172033; }
        QFrame#card { background: white; border: 1px solid #E0E4EF; border-radius: 10px; }
        QLabel#cardTitle { font-size: 20px; font-weight: 700; min-height: 30px; }
        QLabel#hint { color: #667085; font-size: 13px; min-height: 24px; }
        QLabel { font-size: 15px; min-height: 30px; }
        QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {
            background: white; border: 1px solid #C7D0E0; border-radius: 7px;
            padding: 6px 9px; min-height: 26px; font-size: 15px;
        }
        QPushButton { background: white; border: 1px solid #C7D0E0; border-radius: 7px;
                      padding: 8px 15px; min-height: 24px; font-size: 15px; }
        QPushButton#primary { background: #625BF6; border-color: #625BF6; color: white; font-weight: 600; }
        QPushButton:hover { border-color: #625BF6; }
    """)
    window = DanmakuSimulator()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
