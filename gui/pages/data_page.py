# 数据页：演唱历史（筛选/导出/批量管理/分页）+ 按歌曲 + 按用户统计。
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QDateEdit, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .. import theme
from ..widgets import Card, EmptyState, FlowLayout, Pager, UndoShortcutFilter, btn, confirm, copy_text
from . import Page

PAGE_SIZE = 20
HISTORY_PAGE_SIZE = 40
UNDO_HISTORY_LIMIT = 20  # 与队列和设置页一致；仅在当前程序会话中保存。
STATUS_TEXT = {0: "队列中", 1: "完成", 2: "取消"}
STATUS_COLOR = {0: theme.PRIMARY, 1: theme.SUCCESS, 2: theme.BADGE_LOCK}


def _fmt(s):
    if not s:
        return "-"
    return str(s).replace("T", " ")[:16]


def _num_item(text):
    it = QTableWidgetItem(str(text))
    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return it


def _setup_header(table, headers, stretch_cols, wide_cols=None):
    # 表头中文列名预留宽度不截断；数值列右对齐由调用方单独设置。
    wide_cols = wide_cols or {}
    header = table.horizontalHeader()
    fm = table.fontMetrics()
    for i, h in enumerate(headers):
        if i in stretch_cols:
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
        else:
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        header.setMinimumSectionSize(fm.horizontalAdvance(h) + (wide_cols.get(i, 24)))
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


class _HistoryTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self._loaded = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # FlowLayout 会让混合控件按同一行的垂直中心对齐；这里不要给某个控件单独上下边距，以保证筛选项、状态复选框和操作按钮同高。
        bar = FlowLayout(margin=0, h_spacing=10, v_spacing=8)
        self.song_edit = QLineEdit(self)
        self.song_edit.setPlaceholderText("歌名")
        self.song_edit.setFixedWidth(160)
        self.song_edit.returnPressed.connect(lambda: self.reload(reset=True))
        bar.addWidget(self.song_edit)
        self.exact_check = QCheckBox("精确匹配", self)
        bar.addWidget(self.exact_check)
        self.user_edit = QLineEdit(self)
        self.user_edit.setPlaceholderText("用户名")
        self.user_edit.setFixedWidth(140)
        self.user_edit.returnPressed.connect(lambda: self.reload(reset=True))
        bar.addWidget(self.user_edit)
        bar.addWidget(QLabel("状态", self))
        self.status_checks = {}
        for v, name in [(0, "队列中"), (1, "完成"), (2, "取消")]:
            cb = QCheckBox(name, self)
            cb.setChecked(True)
            self.status_checks[v] = cb
            bar.addWidget(cb)
        query = btn("查询", "primary", self)
        query.clicked.connect(lambda: self.reload(reset=True))
        bar.addWidget(query)
        export = btn("导出 Excel", "ghost", self)
        export.clicked.connect(self.export)
        bar.addWidget(export)
        import_history = btn("导入历史记录", "ghost", self)
        import_history.clicked.connect(self.import_legacy_history)
        bar.addWidget(import_history)
        self.undo_btn = btn("撤销", "ghost mini", self)
        self.undo_btn.setToolTip("Ctrl+Z：撤销最近的历史记录操作")
        self.undo_btn.clicked.connect(self.undo_last)
        bar.addWidget(self.undo_btn)
        self.batch_mode_btn = btn("批量管理", "ghost", self)
        self.batch_mode_btn.clicked.connect(self.toggle_batch_mode)
        bar.addWidget(self.batch_mode_btn)
        lay.addLayout(bar)

        self._batch_mode = False
        self._selected_records = set()
        self._undo_stack = []
        self._undo_in_flight = False
        self.batch_controls = QWidget(self)
        batch_bar = FlowLayout(self.batch_controls, margin=0, h_spacing=8, v_spacing=8)
        hint = QLabel("批量模式：可勾选当前查询结果，或按当前筛选条件与创建日期范围删除。", self.batch_controls)
        hint.setObjectName("hint")
        batch_bar.addWidget(hint)
        batch_bar.addWidget(QLabel("起始", self.batch_controls))
        self.batch_start = QDateEdit(QDate.currentDate().addDays(-7), self.batch_controls)
        self.batch_start.setCalendarPopup(True)
        self.batch_start.setDisplayFormat("yyyy-MM-dd")
        batch_bar.addWidget(self.batch_start)
        batch_bar.addWidget(QLabel("结束", self.batch_controls))
        self.batch_end = QDateEdit(QDate.currentDate(), self.batch_controls)
        self.batch_end.setCalendarPopup(True)
        self.batch_end.setDisplayFormat("yyyy-MM-dd")
        batch_bar.addWidget(self.batch_end)
        self.delete_selected_btn = btn("删除已选 (0)", "danger-ghost mini", self.batch_controls)
        self.delete_selected_btn.clicked.connect(self.delete_selected)
        batch_bar.addWidget(self.delete_selected_btn)
        self.delete_date_btn = btn("删除日期范围", "danger-ghost mini", self.batch_controls)
        self.delete_date_btn.clicked.connect(self.delete_date_range)
        batch_bar.addWidget(self.delete_date_btn)
        self.batch_controls.setVisible(False)
        lay.addWidget(self.batch_controls)

        self.table = QTableWidget(0, 6, self)
        self.table.setHorizontalHeaderLabels(["选择", "歌曲", "用户", "状态", "时间", "操作"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setAlternatingRowColors(True)
        _setup_header(self.table, ["选择", "歌曲", "用户", "状态", "时间", "操作"],
                      stretch_cols={1}, wide_cols={0: 18, 2: 24, 3: 24, 4: 110, 5: 190})
        self.table.setColumnHidden(0, True)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.empty = EmptyState("暂无点歌记录", "🎵", "查询",
                                lambda: self.reload(reset=True), self)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        self.stack.setCurrentWidget(self.empty)
        lay.addWidget(self.stack, 1)

        # 点歌历史默认每页 40 条，并支持直接跳页与按需调整条数；统计页仍沿用原有 20 条分页，避免改变其既有浏览节奏。
        self.pager = Pager(self, HISTORY_PAGE_SIZE, show_page_controls=True)
        lay.addWidget(self.pager)
        self._undo_shortcut_filter = UndoShortcutFilter(self, self._undo_from_shortcut)
        self._sync_undo_button()

    # ---- 筛选体 ----
    def _filters(self):
        valid = [v for v, cb in self.status_checks.items() if cb.isChecked()]
        return {
            "valid_status": valid,
            "song_name": self.song_edit.text().strip() or None,
            "song_name_exact": self.exact_check.isChecked(),
            "user_name": self.user_edit.text().strip() or None,
        }

    def reload(self, reset=False):
        if reset:
            self.pager.reset(0)
        body = dict(self._filters())
        body["take"] = self.pager.page_size
        body["skip"] = (self.pager.page - 1) * self.pager.page_size
        self.page.api.post("/api/song", body, on_result=self._on_result)

    def on_page_changed(self):
        self.reload()

    def on_page_size_changed(self):
        self.reload()

    def _on_result(self, res, err):
        if err:
            self.page.api_error(err)
            return
        self.page.api_ok()
        self._loaded = True
        if self.pager.total == 0:
            self.pager.reset(res.get("total") or 0)
        self._fill(res)

    def _fill(self, res):
        songs = (res or {}).get("songs") or []
        self.stack.setCurrentWidget(self.table if songs else self.empty)
        self.table.setColumnHidden(0, not self._batch_mode)
        self.table.setColumnHidden(5, self._batch_mode)
        self.table.setRowCount(len(songs))
        for r, s in enumerate(songs):
            sid = s.get("db_id")
            scope = s.get("record_scope", "queue")
            key = (scope, sid)
            if self._batch_mode:
                checked = QCheckBox(self.table)
                checked.setChecked(key in self._selected_records)
                checked.toggled.connect(lambda value, k=key: self._set_record_selected(k, value))
                self.table.setCellWidget(r, 0, checked)
            sn = QTableWidgetItem(s.get("song_name") or "-")
            sn.setToolTip(str(s.get("song_name") or ""))
            self.table.setItem(r, 1, sn)
            un = QTableWidgetItem(s.get("user_name") or "-")
            un.setToolTip(str(s.get("user_name") or ""))
            self.table.setItem(r, 2, un)
            st = s.get("status", 0)
            item = QTableWidgetItem(STATUS_TEXT.get(st, "未知"))
            item.setForeground(QColor(STATUS_COLOR.get(st, theme.TEXT_SECONDARY)))
            self.table.setItem(r, 3, item)
            self.table.setItem(r, 4, QTableWidgetItem(_fmt(s.get("create_time"))))
            if not self._batch_mode:
                self.table.setCellWidget(r, 5, self._op_cell(s))
        self.table.resizeRowsToContents()

    def _op_cell(self, s):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(2, 0, 2, 0)
        h.setSpacing(2)

        def add(text, cls, fn):
            b = btn(text, cls, w)
            b.clicked.connect(fn)
            h.addWidget(b)

        sid = s.get("db_id")
        scope = s.get("record_scope", "queue")
        add("复制", "link", lambda: self._copy(s))
        if s.get("status") == 0:
            add("完成", "link", lambda: self._act("finish", sid, scope))
            add("取消", "link", lambda: self._act("cancel", sid, scope))
        add("删除", "link-danger", lambda: self._delete(sid, scope))
        return w

    def _copy(self, s):
        copy_text(s.get("song_name") or "")
        self.page.mw.toast("已复制歌名", "ok")

    def _act(self, action, sid, scope):
        def cb(res, err):
            if err:
                self.page.mw.toast("操作失败：%s" % err, "error")
                return
            snapshot = (res or {}).get("undo_snapshot")
            if isinstance(snapshot, dict):
                action_name = {"finish": "完成点歌", "cancel": "取消点歌", "activate": "恢复点歌"}.get(action, "点歌操作")
                self._push_undo([snapshot], action_name, replace_transformed=True)
                self.page.mw.toast("操作成功，可按 Ctrl+Z 撤销", "ok")
            else:
                self.page.mw.toast("操作成功", "ok")
            self.reload()
        self.page.api.get("/api/song/%s" % action, {"id": sid, "scope": scope}, on_result=cb)

    def _delete(self, sid, scope):
        self._request_batch_delete(
            {"mode": "selected", "records": [{"id": sid, "scope": scope}]},
            "删除记录", "确认删除该条点歌记录？\n\n可在本次程序运行期间按 Ctrl+Z 撤销。")

    # ---- 批量管理与数据页撤销 ----
    def toggle_batch_mode(self):
        self._batch_mode = not self._batch_mode
        if not self._batch_mode:
            self._selected_records.clear()
        self.batch_controls.setVisible(self._batch_mode)
        self.batch_mode_btn.setText("退出批量管理" if self._batch_mode else "批量管理")
        # 不等待异步查询回包，立即切换选择列与单条操作列的可见状态。
        self.table.setColumnHidden(0, not self._batch_mode)
        self.table.setColumnHidden(5, self._batch_mode)
        self._sync_selection_controls()
        self.reload()

    def _set_record_selected(self, key, checked):
        if not key[1]:
            return
        if checked:
            self._selected_records.add(key)
        else:
            self._selected_records.discard(key)
        self._sync_selection_controls()

    def _sync_selection_controls(self):
        count = len(self._selected_records)
        if hasattr(self, "delete_selected_btn"):
            self.delete_selected_btn.setText("删除已选 (%d)" % count)
            self.delete_selected_btn.setEnabled(count > 0)

    def delete_selected(self):
        records = [{"scope": scope, "id": ident} for scope, ident in sorted(self._selected_records)]
        self._request_batch_delete(
            {"mode": "selected", "records": records},
            "批量删除已选记录", "确认删除已选的 %d 条点歌记录？\n\n可在本次程序运行期间按 Ctrl+Z 撤销。" % len(records))

    def delete_date_range(self):
        start = self.batch_start.date()
        end = self.batch_end.date()
        if end < start:
            self.page.mw.toast("结束日期不能早于开始日期", "warn")
            return
        body = dict(self._filters())
        body.update({
            "mode": "date_range",
            "start_date": start.toString("yyyy-MM-dd"),
            "end_date": end.toString("yyyy-MM-dd"),
        })
        self._request_batch_delete(
            body, "按日期范围删除记录",
            "确认删除当前筛选条件下，%s 至 %s 创建的点歌记录？\n\n可在本次程序运行期间按 Ctrl+Z 撤销。" % (
                body["start_date"], body["end_date"]))

    def _request_batch_delete(self, body, label, prompt):
        if not confirm(self.page.mw, prompt, label):
            return

        def cb(res, err):
            if err:
                self.page.mw.toast("删除失败：%s" % err, "error")
                return
            snapshots = (res or {}).get("snapshots") or []
            if snapshots:
                self._push_undo(snapshots, label)
            self._selected_records.clear()
            self._sync_selection_controls()
            self.page.mw.toast("已删除 %d 条记录，可按 Ctrl+Z 撤销" % int((res or {}).get("deleted") or 0), "ok")
            self.reload(reset=True)
        self.page.api.post("/api/song/batch-delete", body, on_result=cb)

    def _push_undo(self, snapshots, label, replace_transformed=False):
        if not snapshots:
            return
        self._undo_stack.append({"snapshots": snapshots, "label": label,
                                 "replace_transformed": bool(replace_transformed)})
        self._undo_stack = self._undo_stack[-UNDO_HISTORY_LIMIT:]
        self._sync_undo_button()

    def _sync_undo_button(self):
        if not hasattr(self, "undo_btn"):
            return
        entry = self._undo_stack[-1] if self._undo_stack else None
        self.undo_btn.setEnabled(bool(entry) and not self._undo_in_flight)
        self.undo_btn.setToolTip("撤销：%s（Ctrl+Z；关闭程序后清空）" % entry["label"]
                                 if entry else "本次运行内暂无可撤销的数据页操作")

    def _undo_from_shortcut(self):
        if not self.isVisible():
            return
        focus = self.page.mw.focusWidget() or self.focusWidget()
        if isinstance(focus, QLineEdit) and focus.text() and focus.isUndoAvailable():
            return
        self.undo_last()

    def undo_last(self):
        if self._undo_in_flight or not self._undo_stack:
            return
        entry = self._undo_stack[-1]
        self._undo_in_flight = True
        self._sync_undo_button()

        def cb(res, err):
            self._undo_in_flight = False
            if err:
                self.page.mw.toast("撤销失败：%s" % err, "error")
                self._sync_undo_button()
                return
            self._undo_stack.pop()
            self._sync_undo_button()
            self.page.mw.toast("已撤销：%s" % entry["label"], "ok")
            self.reload(reset=True)
        self.page.api.post("/api/song/batch-delete/undo", {
            "snapshots": entry["snapshots"],
            "replace_transformed": entry["replace_transformed"],
        }, on_result=cb)

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出点歌历史", "点歌姬导出.xlsx",
                                              "Excel 文件 (*.xlsx)",
                                              options=QFileDialog.Option.DontUseNativeDialog)
        if not path:
            return

        def cb(res, err):
            if err:
                self.page.api_error(err)
                return
            try:
                with open(path, "wb") as f:
                    f.write(res)
                self.page.mw.toast("导出成功：%s" % path, "ok")
            except OSError as e:
                self.page.mw.toast("导出失败：%s" % e, "error")
        self.page.api.download("/api/song/export", body=self._filters(), method="POST",
                               on_result=cb)

    def import_legacy_history(self):
        # 按需读取旧数据根，历史导入始终不会修改当前队列。
        if not confirm(
                self.page.mw,
                "将从旧数据目录导入已完成和已取消的点歌记录。\n\n"
                "队列中的歌曲、置顶/置底和当前演唱状态不会被导入；"
                "重复历史记录会自动跳过，当前数据不会被覆盖。",
                "导入历史记录"):
            return

        def cb(res, err):
            if err:
                self.page.mw.toast("导入失败：%s" % err, "error")
                return
            imported = int((res or {}).get("imported") or 0)
            skipped = int((res or {}).get("skipped") or 0)
            self.page.mw.toast("已导入 %d 条历史记录，跳过 %d 条重复记录" % (imported, skipped), "ok")
            self.reload(reset=True)

        self.page.api.post("/api/history/import-legacy", {}, on_result=cb)


class _GroupTab(QWidget):
    # 按歌曲 / 按用户 分组统计。

    def __init__(self, page, kind):
        super().__init__()
        self.page = page
        self.kind = kind
        self._loaded = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        bar.setContentsMargins(8, 0, 8, 0)
        bar.setSpacing(12)
        self.name_edit = QLineEdit(self)
        self.name_edit.setPlaceholderText("歌曲名筛选" if kind == "song" else "用户名筛选")
        self.name_edit.setFixedWidth(200)
        self.name_edit.returnPressed.connect(lambda: self.reload(reset=True))
        bar.addWidget(self.name_edit)
        if kind == "song":
            self.finished_check = QCheckBox("仅完成", self)
            bar.addWidget(self.finished_check)
        bar.addStretch(1)
        query = btn("查询", "primary", self)
        query.clicked.connect(lambda: self.reload(reset=True))
        bar.addWidget(query)
        lay.addLayout(bar)

        if kind == "song":
            headers = ["歌曲名", "点唱次数", "最近点唱", "最近完成"]
            numeric = {1}
        else:
            headers = ["用户", "点唱次数", "完成次数", "最近点唱", "最近完成"]
            numeric = {1, 2}
        self.table = QTableWidget(0, len(headers), self)
        self.table.setHorizontalHeaderLabels(headers)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setAlternatingRowColors(True)
        _setup_header(self.table, headers, stretch_cols=set(range(len(headers))),
                      wide_cols={i: 36 for i in numeric})
        for i in numeric:
            self.table.horizontalHeaderItem(i).setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.empty = EmptyState("暂无统计数据", "📊", None, None, self)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        self.stack.setCurrentWidget(self.empty)
        lay.addWidget(self.stack, 1)

        self.pager = Pager(self, PAGE_SIZE)
        lay.addWidget(self.pager)
        self._row_names = []
        if kind == "song":
            self.table.cellClicked.connect(self._on_cell_clicked)

    def _on_cell_clicked(self, row, _col):
        if 0 <= row < len(self._row_names) and self._row_names[row]:
            self.page.jump_to_history(self._row_names[row])

    def reload(self, reset=False):
        if reset:
            self.pager.reset(0)
        text = self.name_edit.text().strip()
        body = {"take": PAGE_SIZE, "skip": (self.pager.page - 1) * PAGE_SIZE,
                "song_name": None, "user_name": None}
        if self.kind == "song":
            body["song_name"] = text or None
            body["finished_only"] = self.finished_check.isChecked()
            self.page.api.post("/api/song/group/song", body, on_result=self._on_result)
        else:
            body["user_name"] = text or None
            self.page.api.post("/api/song/group/user", body, on_result=self._on_result)

    def on_page_changed(self):
        self.reload()

    def _on_result(self, res, err):
        if err:
            self.page.api_error(err)
            return
        self.page.api_ok()
        self._loaded = True
        if self.pager.total == 0:
            self.pager.reset(res.get("total") or 0)
        songs = (res or {}).get("songs") or []
        self.stack.setCurrentWidget(self.table if songs else self.empty)
        self.table.setRowCount(len(songs))
        self._row_names = [s.get("song_name") or "" for s in songs]
        for r, s in enumerate(songs):
            if self.kind == "song":
                self.table.setItem(r, 0, QTableWidgetItem(s.get("song_name") or "-"))
                self.table.setItem(r, 1, _num_item(s.get("count", 0)))
                self.table.setItem(r, 2, QTableWidgetItem(_fmt(s.get("last_quest_time"))))
                self.table.setItem(r, 3, QTableWidgetItem(_fmt(s.get("last_finish_time"))))
            else:
                name = s.get("last_user_name") or ("(uid:%s)" % (s.get("user_open_id") or "?"))
                self.table.setItem(r, 0, QTableWidgetItem(name))
                self.table.setItem(r, 1, _num_item(s.get("count", 0)))
                self.table.setItem(r, 2, _num_item(s.get("finish_count", 0)))
                self.table.setItem(r, 3, QTableWidgetItem(_fmt(s.get("last_quest_time"))))
                self.table.setItem(r, 4, QTableWidgetItem(_fmt(s.get("last_finish_time"))))


class _StatisticsTab(QWidget):
    # 按需异步汇总全量点歌记录；离开页面便取消后台 SQLite 扫描。

    POLL_INTERVAL_MS = 250

    def __init__(self, page):
        super().__init__()
        self.page = page
        self._active = False
        self._request_token = 0
        self._job_id = None
        self._poll_in_flight = False
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self.POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.status = QLabel("打开此页面后将统计全部点歌记录", self)
        self.status.setObjectName("hint")
        lay.addWidget(self.status)

        overview = Card(self)
        overview_grid = QGridLayout(overview)
        overview_grid.setContentsMargins(18, 16, 18, 16)
        overview_grid.setHorizontalSpacing(28)
        overview_grid.setVerticalSpacing(14)
        self.metrics = {}
        for index, (title, key) in enumerate([
            ("总点歌", "total_requests"), ("队列中", "queued_count"),
            ("已唱", "finished_count"), ("已取消", "cancelled_count"),
            ("完成率", "completion_rate"), ("点歌用户", "unique_users"),
            ("歌曲种类", "unique_songs"), ("SC 点歌", "superchat_count"),
        ]):
            box = QWidget(overview)
            box_lay = QVBoxLayout(box)
            box_lay.setContentsMargins(0, 0, 0, 0)
            box_lay.setSpacing(3)
            caption = QLabel(title, box)
            caption.setObjectName("statCaption")
            value = QLabel("—", box)
            value.setObjectName("statValue")
            box_lay.addWidget(caption)
            box_lay.addWidget(value)
            self.metrics[key] = value
            overview_grid.addWidget(box, index // 4, index % 4)
        lay.addWidget(overview)

        details = Card(self)
        details_grid = QGridLayout(details)
        details_grid.setContentsMargins(18, 16, 18, 16)
        details_grid.setHorizontalSpacing(18)
        details_grid.setVerticalSpacing(12)
        self.details = {}
        for row, (title, key) in enumerate([
            ("点歌数最多的用户", "top_user"),
            ("被点次数最多的歌", "top_song"),
            ("最早点歌时间", "first_request_time"),
            ("最近记录时间", "last_activity_time"),
        ]):
            title_label = QLabel(title, details)
            title_label.setObjectName("statCaption")
            value = QLabel("—", details)
            value.setWordWrap(True)
            details_grid.addWidget(title_label, row, 0)
            details_grid.addWidget(value, row, 1)
            self.details[key] = value
        details_grid.setColumnStretch(1, 1)
        lay.addWidget(details)
        lay.addStretch(1)

    def _set_loading(self):
        self.status.setText("正在统计全部点歌记录… 可继续操作或切换页面")
        for value in self.metrics.values():
            value.setText("—")
        for value in self.details.values():
            value.setText("—")

    def activate(self):
        if self._active:
            return
        self._active = True
        self._request_token += 1
        token = self._request_token
        self._set_loading()

        def started(res, err):
            job_id = (res or {}).get("job_id")
            if token != self._request_token or not self._active:
                if job_id:
                    self._cancel_job(job_id)
                return
            if err or not job_id:
                self.status.setText("统计数据加载失败：%s" % (err or "未能启动统计任务"))
                return
            self._job_id = job_id
            self._poll_timer.start()
            self._poll()

        self.page.api.post("/api/statistics/start", {}, on_result=started)

    def deactivate(self):
        if not self._active and not self._job_id:
            return
        self._active = False
        self._request_token += 1
        self._poll_timer.stop()
        self._poll_in_flight = False
        job_id, self._job_id = self._job_id, None
        if job_id:
            self._cancel_job(job_id)

    def _cancel_job(self, job_id):
        self.page.api.post("/api/statistics/cancel", {"job_id": job_id},
                           on_result=lambda _res, _err: None)

    def _poll(self):
        if not self._active or not self._job_id or self._poll_in_flight:
            return
        token = self._request_token
        job_id = self._job_id
        self._poll_in_flight = True

        def polled(res, err):
            if token != self._request_token or not self._active or job_id != self._job_id:
                return
            self._poll_in_flight = False
            if err:
                self._poll_timer.stop()
                self._cancel_job(job_id)
                self._job_id = None
                self.status.setText("统计数据加载失败：%s" % err)
                return
            state = (res or {}).get("state")
            if state == "running":
                return
            self._poll_timer.stop()
            self._job_id = None
            self._cancel_job(job_id)  # 领取结果后立即释放服务端任务状态。
            if state != "done":
                self.status.setText((res or {}).get("message") or "统计任务未能完成")
                return
            self._apply_result((res or {}).get("result") or {})

        self.page.api.get("/api/statistics/status", {"job_id": job_id}, on_result=polled)

    def _apply_result(self, result):
        for key, value in self.metrics.items():
            raw = result.get(key, 0)
            value.setText("%.1f%%" % float(raw or 0) if key == "completion_rate" else str(raw or 0))
        top_user = result.get("top_user") or {}
        top_song = result.get("top_song") or {}
        self.details["top_user"].setText(
            "%s（%s 首）" % (top_user.get("name"), top_user.get("request_count", 0))
            if top_user else "暂无记录")
        self.details["top_song"].setText(
            "%s（%s 次）" % (top_song.get("name"), top_song.get("request_count", 0))
            if top_song else "暂无记录")
        self.details["first_request_time"].setText(_fmt(result.get("first_request_time")))
        self.details["last_activity_time"].setText(_fmt(result.get("last_activity_time")))
        self.status.setText("统计完成（耗时 %d ms）；再次进入此页会重新统计" % int(result.get("duration_ms") or 0))


class DataPage(Page):
    title = "数据"

    def build(self):
        self.tabs = QTabWidget(self)
        self.history = _HistoryTab(self)
        self.statistics = _StatisticsTab(self)
        self.by_song = _GroupTab(self, "song")
        self.by_user = _GroupTab(self, "user")
        self.tabs.addTab(self.history, "演唱历史")
        self.tabs.addTab(self.statistics, "统计数据")
        self.tabs.addTab(self.by_song, "按歌曲")
        self.tabs.addTab(self.by_user, "按用户")
        self.tabs.currentChanged.connect(self._on_tab)
        self.layout_body.addWidget(self.tabs, 1)

    def _on_tab(self, idx):
        if idx == 0:
            self.statistics.deactivate()
            self.history.reload()
        elif idx == 1:
            self.statistics.activate()
        elif idx == 2:
            self.statistics.deactivate()
            self.by_song.reload()
        else:
            self.statistics.deactivate()
            self.by_user.reload()

    def jump_to_history(self, song_name):
        # 按歌曲统计行点击 → 切历史 tab + 预填歌名 + 精确匹配。
        self.history.song_edit.setText(song_name or "")
        self.history.exact_check.setChecked(True)
        self.tabs.setCurrentIndex(0)
        self.history.reload(reset=True)

    def refresh(self):
        if self.loaded:
            self._on_tab(self.tabs.currentIndex())
        else:
            self.history.reload()

    def hideEvent(self, event):
        # 主页面切走时也要停止统计，不能让隐藏页面继续消耗 SQLite 扫描资源。
        if hasattr(self, "statistics"):
            self.statistics.deactivate()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        # 返回主页面时标签本身没有切换事件，需在实际可见后恢复一次按需统计。
        QTimer.singleShot(0, self._resume_statistics)

    def _resume_statistics(self):
        if self.isVisible() and self.tabs.currentWidget() is self.statistics:
            self.statistics.activate()
