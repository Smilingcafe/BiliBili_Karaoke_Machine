# 离屏 GUI 回归：所有 API 使用临时数据库，不连接真实直播间。
#
# 用法：python tools/界面自测试.py [--screenshots 输出目录]不启动网络服务；截图只包含本脚本的虚构示例数据。
import argparse
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import uuid
import shutil
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if (ROOT / "vendor").is_dir():
    sys.path.insert(0, str(ROOT / "vendor"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
TEMP = Path(tempfile.gettempdir()) / ("stage-gui-test-" + uuid.uuid4().hex)
TEMP.mkdir()
os.environ["STAGE_DATA_DIR"] = str(TEMP)
os.environ.pop("STAGE_LEGACY_DATA_DIR", None)

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QLineEdit, QPushButton, QToolButton
from app import db
from app.config import default_config, save_config
from app.api import create_app
from gui import main_window

spec = importlib.util.spec_from_file_location("stage_selftest", Path(__file__).with_name("自测试.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class LocalApi(QObject):
    # GUI 信号协议不变，HTTP 以 Flask 测试客户端替代。
    quest_event = Signal(dict)
    stream_status = Signal(bool)
    errors = []

    def __init__(self, port, parent=None):
        super().__init__(parent)
        self.port = port
        self.closed = False

    def start_sse(self):
        pass

    def shutdown(self):
        self.closed = True

    def _request(self, method, path, body, callback):
        def execute():
            if self.closed:
                return
            kwargs = {"query_string": body} if method in ("get", "delete") else {"json": body}
            response = getattr(CLIENT, method)(path, **kwargs)
            result = response.get_json(silent=True)
            error = None if response.status_code == 200 else str(result)
            if callback:
                try:
                    callback(result, error)
                except Exception as exc:
                    self.errors.append(repr(exc))
        QTimer.singleShot(0, execute)

    def get(self, path, params=None, on_result=None, timeout=None):
        self._request("get", path, params, on_result)

    def post(self, path, body=None, on_result=None, timeout=None):
        self._request("post", path, body, on_result)

    def delete(self, path, params=None, on_result=None, timeout=None):
        self._request("delete", path, params, on_result)

    def update_config(self, mutate, on_result=None):
        config = CLIENT.get("/api/config").get_json()["config"]
        mutate(config)
        self.post("/api/config", {"config": config}, on_result)


class GuiTests(unittest.TestCase):
    def settle(self):
        for _ in range(12):
            APP.processEvents()
        QTest.qWait(100)

    def test_01_pages_and_resize(self):
        for width in (1000, 1340, 1760, 1080, 1000):
            WINDOW.resize(width, 760)
            for index, page in enumerate(WINDOW.pages):
                WINDOW.show_page(index)
                self.settle()
                self.assertEqual(WINDOW.width(), width)
                self.assertTrue(page.isVisible())
                if SHOTS and width == 1340:
                    WINDOW.grab().save(str(SHOTS / f"page-{index}.png"))
        self.assertFalse(LocalApi.errors, LocalApi.errors)

    def test_02_queue_columns_and_long_text(self):
        WINDOW.show_page(0)
        self.settle()
        queue = WINDOW.queue_page
        for width in (1000, 1340, 1760, 1000):
            WINDOW.resize(width, 760)
            self.settle()
            queue.list._fit_embedded_rows()
            self.settle()
            dates, requesters = set(), set()
            for row in queue._row_widgets:
                self.assertLess(row.height(), 450,
                                (row._song_name[:12], row.size().toTuple(),
                                 row._song_name_cell.size().toTuple(),
                                 row._song_name_label.size().toTuple()))
                date = row._timestamp_label
                dates.add(date.mapTo(row, date.rect().topLeft()).x())
                requesters.add(row._requester_cell.x())
                self.assertLessEqual(date.geometry().right(), queue.list.viewport().width())
                self.assertGreaterEqual(date.width(), date.fontMetrics().horizontalAdvance(date.text()))
                self.assertEqual(row._song_name_label.text(), row._song_name)
                if len(row._song_name) >= 110:
                    self.assertGreater(row._song_name_label.height(), row._song_name_label.fontMetrics().height())
                    self.assertGreater(row._song_name_label.width(), row._song_name_cell.width() - 130)
            self.assertEqual(len(dates), 1)
            self.assertEqual(len(requesters), 1)
            if SHOTS:
                WINDOW.grab().save(str(SHOTS / f"queue-{width}.png"))

    def test_03_add_and_keyboard_undo(self):
        WINDOW.show_page(0)
        self.settle()
        page = WINDOW.queue_page
        before = len(CLIENT.get("/api/song/active").get_json()["songs"])
        page.add_edit.setText("界面自测新增歌曲")
        page.add_edit.setFocus()
        QTest.keyClick(page.add_edit, Qt.Key.Key_Return)
        self.settle()
        self.assertEqual(len(CLIENT.get("/api/song/active").get_json()["songs"]), before + 1)
        page.add_edit.setText("")  # 无本地输入撤销时应分发业务撤销。
        QTest.keyClick(page.add_edit, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.settle()
        self.assertEqual(len(CLIENT.get("/api/song/active").get_json()["songs"]), before)

    def test_04_locked_buttons_and_copy(self):
        WINDOW.queue_page.refresh()
        self.settle()
        locked = next(row for row in WINDOW.queue_page._row_widgets if row.song.get("is_locked"))
        delete = next(b for b in locked.findChildren(QToolButton) if "不可删除" in b.toolTip())
        self.assertFalse(delete.isEnabled())
        copy = next(b for b in locked.findChildren(QToolButton) if b.toolTip() == "复制歌名")
        copy.click()
        self.assertEqual(APP.clipboard().text(), locked.song["song_name"])

    def test_05_continuous_resize_and_scroll(self):
        page = WINDOW.queue_page
        WINDOW.show_page(0)
        WINDOW.resize(1000, 760)
        self.settle()
        row = page._row_widgets[0]
        row.set_dragging(True)
        try:
            preview = page.list._drag_preview(row).toImage()
            max_alpha = max(
                preview.pixelColor(x, y).alpha()
                for y in range(preview.height())
                for x in range(preview.width())
            )
            self.assertGreater(max_alpha, 0)
            self.assertLess(max_alpha, 255)
        finally:
            row.set_dragging(False)
        bar = page.list.verticalScrollBar()
        bar.setValue(bar.maximum())
        before = bar.value()
        page._apply_songs(CLIENT.get("/api/song/active").get_json())
        self.settle()
        self.assertEqual(bar.value(), before)
        durations = []
        for width in list(range(1000, 1440, 8)) + list(range(1440, 999, -8)):
            start = time.perf_counter()
            WINDOW.resize(width, 760)
            APP.processEvents()
            durations.append((time.perf_counter() - start) * 1000)
        print("Resize processing p95 ms:", round(sorted(durations)[int(len(durations) * .95)], 2))
        self.settle()
        self.assertEqual(page.list.horizontalScrollBar().maximum(), 0)

    def test_06_history_keyboard_undo(self):
        WINDOW.show_page(1)
        self.settle()
        history = WINDOW.data_page.history
        songs = CLIENT.get("/api/song/active").get_json()["songs"]
        target = next(song for song in songs if not song.get("is_locked"))
        history._selected_records = {("queue", target["db_id"])}
        with patch("gui.pages.data_page.confirm", return_value=True):
            history.delete_selected()
        self.settle()
        self.assertEqual(len(CLIENT.get("/api/song/active").get_json()["songs"]), len(songs) - 1)
        history.table.setFocus()
        QTest.keyClick(history.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.settle()
        self.assertEqual(len(CLIENT.get("/api/song/active").get_json()["songs"]), len(songs))

    def test_08_window_frame(self):
        from PySide6.QtCore import QPoint
        self.assertTrue(WINDOW.windowFlags() & Qt.WindowType.FramelessWindowHint)
        WINDOW.showNormal()
        WINDOW.resize(1340, 760)
        self.settle()
        self.assertEqual(WINDOW.resize_edges(QPoint(0, 0)), Qt.Edge.LeftEdge | Qt.Edge.TopEdge)
        self.assertEqual(WINDOW.resize_edges(QPoint(100, 100)), Qt.Edge(0))
        self.assertEqual(len(WINDOW._frame_handles), 8)
        self.assertTrue(all(handle.isVisible() for handle in WINDOW._frame_handles))
        QTest.mouseClick(WINDOW.window_bar.maximize, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertTrue(WINDOW.isMaximized())
        self.assertTrue(all(not handle.isVisible() for handle in WINDOW._frame_handles))
        self.assertEqual(WINDOW.window_bar.maximize.accessibleName(), "还原")
        QTest.mouseDClick(WINDOW.window_bar, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertFalse(WINDOW.isMaximized())
        QTest.mouseClick(WINDOW.window_bar.minimize, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertTrue(WINDOW.isMinimized())
        WINDOW.showNormal()
        self.settle()
        with patch.object(WINDOW, "closeEvent", side_effect=lambda event: event.ignore()) as close:
            # 拦截最终关闭，验证按钮确实进入既有关闭事件，不终止共享测试窗口。
            self.assertEqual(WINDOW.window_bar.close_button.accessibleName(), "关闭")
            QTest.mouseClick(WINDOW.window_bar.close_button, Qt.MouseButton.LeftButton)
            self.assertEqual(close.call_count, 1)

    def test_09_mixed_toolbar_rows_share_vertical_center(self):
        # 输入框/复选框/标签/按钮/开关在同一 FlowLayout 行不应上下漂移。
        WINDOW.show_page(1)
        self.settle()
        history = WINDOW.data_page.history
        history_items = [history.song_edit, history.exact_check, history.user_edit,
                         *history.status_checks.values(), history.undo_btn, history.batch_mode_btn]
        centers = [item.geometry().center().y() for item in history_items]
        self.assertLessEqual(max(centers) - min(centers), 1, centers)

        WINDOW.show_page(0)
        self.settle()
        queue = WINDOW.queue_page
        queue_items = [queue.time_sort, queue.drag_sort, queue.halt_sync, queue.undo_btn]
        centers = [item.geometry().center().y() for item in queue_items]
        self.assertLessEqual(max(centers) - min(centers), 1, centers)

    def test_10_hidden_pages_pause_background_polling(self):
        # 队列与弹幕监视只在对应页面可见时轮询，重新进入立即恢复。
        queue = WINDOW.queue_page
        settings = WINDOW.settings_page
        WINDOW.show_page(0)
        self.settle()
        self.assertTrue(queue._poll.isActive())

        WINDOW.show_page(1)
        self.settle()
        self.assertFalse(queue._poll.isActive())

        WINDOW.show_page(2)
        settings._on_nav(0)
        self.settle()
        self.assertFalse(settings._watch_timer.isActive())
        settings._on_nav(settings.NAV.index("直播间"))
        self.settle()
        self.assertTrue(settings._watch_timer.isActive())

        WINDOW.show_page(0)
        self.settle()
        self.assertFalse(settings._watch_timer.isActive())
        self.assertTrue(queue._poll.isActive())

    def test_11_settings_captions_fit_and_align(self):
        WINDOW.show_page(2)
        page = WINDOW.settings_page
        page._on_nav(page.NAV.index("点歌板外观"))
        for width in (1000, 1500):
            WINDOW.resize(width, 780)
            self.settle()
            captions = [label for label in page.findChildren(QLabel)
                        if label.isVisible() and label.width() == 180 and label.wordWrap()]
            self.assertTrue(captions)
            for label in captions:
                needed = label.fontMetrics().boundingRect(
                    0, 0, label.width(), 10000, int(Qt.TextFlag.TextWordWrap), label.text())
                self.assertLessEqual(needed.height(), label.height() + 2, label.text())
            groups = {}
            for label in captions:
                groups.setdefault(label.parentWidget(), []).append(label.mapTo(page, label.rect().topLeft()).x())
            for positions in groups.values():
                self.assertLessEqual(max(positions) - min(positions), 2, "同组设置标签没有对齐")
            opacity = page.stage_sc_tag_background_opacity
            color = page.stage_sc_tag_background_color
            self.assertLessEqual(abs(opacity.mapTo(page, opacity.rect().topLeft()).x()
                                     - color.mapTo(page, color.rect().topLeft()).x()), 2)
            if width == 1500:
                self.assertEqual(opacity.width(), 440)
            self.assertIn("不", page.stage_loop_gap.toolTip())
            self.assertIn("队列字号", page.stage_loop_gap.toolTip())

    def test_07_settings_keyboard_undo(self):
        WINDOW.show_page(2)
        self.settle()
        page = WINDOW.settings_page
        before = bool(page.cfg.get("pred_master"))
        page._put("pred_master", not before)
        page._save_timer.stop()
        page._save()
        self.settle()
        self.assertEqual(CLIENT.get("/api/config").get_json()["config"]["pred_master"], not before)
        page._on_nav(page.NAV.index("点歌规则"))
        self.settle()
        self.assertEqual(page.source_combo.count(), 2)
        self.assertIn(page.source_combo.currentData(), ("room", "openlive"))
        self.assertTrue(page.source_combo.isEnabled())
        self.assertTrue(hasattr(page, "_getcode_btn"))
        self.assertEqual(page._openlive_credentials_card.isHidden(), page.source_combo.currentData() == "room")
        self.assertEqual(
            page._openlive_credential_edits["openlive_access_key_secret"].echoMode(),
            QLineEdit.EchoMode.Password,
        )
        medal_checkbox = page.findChild(QCheckBox, "predMedalRequireLit")
        medal_switch = page.findChild(QCheckBox, "predMedalSwitch")
        self.assertIsNotNone(medal_checkbox)
        self.assertIsNotNone(medal_switch)
        self.assertTrue(medal_checkbox.isChecked())
        self.assertTrue(medal_checkbox.isVisible())
        self.assertGreater(medal_checkbox.geometry().left(), medal_switch.geometry().right())
        self.assertLessEqual(medal_checkbox.geometry().left() - medal_switch.geometry().right(), 8)
        page._on_nav(page.NAV.index("关于"))
        self.settle()
        self.assertFalse(hasattr(page, "_reset_tutorial"))
        self.assertFalse(any(button.text() == "重置教程进度"
                             for button in page.findChildren(QPushButton)))
        page.nav[0].setFocus()
        QTest.keyClick(page.nav[0], Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.settle()
        self.assertEqual(CLIENT.get("/api/config").get_json()["config"]["pred_master"], before)
        page.source_combo.setCurrentIndex(0)
        self.settle()
        self.assertFalse(page._openlive_credentials_card.isHidden())
        page.source_combo.setCurrentIndex(1)
        self.settle()
        self.assertTrue(page._openlive_credentials_card.isHidden())
        self.assertFalse(LocalApi.errors, LocalApi.errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    SHOTS = args.screenshots
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
    db.init_db()
    config = default_config()
    config.update(pred_master=True, custom_sorting=True)
    save_config(config)
    CLIENT = create_app(str(ROOT / "web"), fixture._TestAppInstance()).test_client()
    names = ["晴天", "这是用于验证完整显示的超长歌曲标题" * 7,
             "来个《征服》— 那英", "风衣", "亲爱的", "海阔天空", "下一站 Beyond This Station",
             "爱不在", "星座书上", "Landslide — Fleetwood Mac"]
    for i, name in enumerate(names):
        result = CLIENT.post("/api/song/add", json={"song_name": name[:110], "manual_top": i == 0})
        song_id = result.get_json()["db_id"]
        # 所有标记、昵称和数字都是虚构的测试夹具。
        db.get_conn().execute(
            'UPDATE SongQuests SET UserName=?, UserIdText=?, HasFanMedal=1, '
            'FanMedalLevel=?, GuardLevel=?, IsSuperchat=?, SuperchatPrice=?, IsSinging=?, '
            'IsHalted=?, IsManualBottom=? WHERE DbId=?',
            (["星河", "夏日微光", "听风", "小满"][i % 4], str(990000 + i),
             30 + i, 3 if i % 2 else 2, int(i in (1, 2)), 50 if i == 1 else 30,
             int(i == 5), int(i == 3), int(i == 9), song_id))
        db.get_conn().commit()
        if i == 4:
            CLIENT.get("/api/song/lock", query_string={"id": song_id})
    APP = QApplication.instance() or QApplication([])
    # Windows 的 offscreen 平台不自动发现系统字体，显式注册以验证真实字宽。
    for filename in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / filename
        if font_path.exists():
            QFontDatabase.addApplicationFont(str(font_path))
    with patch.object(main_window, "ApiClient", LocalApi):
        WINDOW = main_window.MainWindow()
    WINDOW.show()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(GuiTests))
    WINDOW.close()
    APP.processEvents()
    # 本进程连接先关闭，随后仅清理随机创建的测试目录。
    db.close_conn()
    shutil.rmtree(TEMP)
    sys.exit(0 if result.wasSuccessful() else 1)
