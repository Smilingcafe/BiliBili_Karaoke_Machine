# 歌单页：搜索/增删改/文本与 Excel 导入/导出 + 分页。
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPlainTextEdit, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ..widgets import EmptyState, FlowLayout, Pager, TagChip, WheelSafeComboBox, btn, clamp_dialog, confirm
from . import Page

PAGE_SIZE = 20


def _fmt(s):
    if not s:
        return "-"
    return str(s).replace("T", " ")[:16]


class EntryDialog(QDialog):
    # 新增 / 编辑歌单条目（完整回传字段，保留系统标签；标签 chip 可单删）。

    def __init__(self, page, entry=None):
        super().__init__(page.mw)
        self.page = page
        self.entry = entry
        self.setWindowTitle("编辑歌曲" if entry else "新增歌曲")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        self.name_edit = QLineEdit((entry or {}).get("song_name") or "", self)
        self.artist_edit = QLineEdit((entry or {}).get("artist") or "", self)
        self.comment_edit = QLineEdit((entry or {}).get("comment") or "", self)
        self.name_edit.returnPressed.connect(self._save)

        for label, widget, ph in [
            ("歌名 *", self.name_edit, "必填"),
            ("艺术家", self.artist_edit, "可选"),
            ("备注", self.comment_edit, "可选"),
        ]:
            row = QHBoxLayout()
            lab = QLabel(label, self)
            lab.setFixedWidth(70)
            row.addWidget(lab)
            widget.setPlaceholderText(ph)
            row.addWidget(widget, 1)
            lay.addLayout(row)

        # ---- 标签 / 别名：chip + 输入框回车添加（PlaylistTagChip 交互）----
        self.tag_chips = []
        self.alias_chips = []
        tags = [t.get("value") for t in (entry or {}).get("tags", [])
                if t.get("type") == 0 and t.get("value")]
        aliases = [t.get("value") for t in (entry or {}).get("tags", [])
                   if t.get("type") == 7 and t.get("value")]
        for caption, values, chips_attr, input_attr, ph in [
            ("标签", tags, "tag_chips", "tag_input", "输入标签后回车添加"),
            ("别名", aliases, "alias_chips", "alias_input", "输入别名后回车添加"),
        ]:
            row = QHBoxLayout()
            row.setAlignment(Qt.AlignmentFlag.AlignTop)
            lab = QLabel(caption, self)
            lab.setFixedWidth(70)
            row.addWidget(lab)
            box = QVBoxLayout()
            box.setSpacing(4)
            chips_host = QWidget(self)
            flow = FlowLayout(chips_host, margin=0, h_spacing=6, v_spacing=6)
            input_edit = QLineEdit(self)
            input_edit.setPlaceholderText(ph)
            box.addWidget(chips_host)
            box.addWidget(input_edit)
            row.addLayout(box, 1)
            lay.addLayout(row)
            chips = getattr(self, chips_attr)
            for v in values:
                chips.append(self._add_chip(flow, v, chips))

            def on_return(flow=flow, chips=chips, input_edit=input_edit):
                text = input_edit.text().strip()
                if not text:
                    return
                if text not in [c.text() for c in chips]:
                    chips.append(self._add_chip(flow, text, chips))
                input_edit.clear()
            input_edit.returnPressed.connect(on_return)
            setattr(self, input_attr, input_edit)
            setattr(self, "%s_flow" % chips_attr, flow)

        hrow = QHBoxLayout()
        hrow.addStretch(1)
        cancel = btn("取消", "ghost", self)
        cancel.clicked.connect(self.reject)
        hrow.addWidget(cancel)
        save = btn("保存", "primary", self)
        save.clicked.connect(self._save)
        hrow.addWidget(save)
        lay.addLayout(hrow)
        clamp_dialog(self, scrollable=True)

    def _add_chip(self, flow, text, chips):
        chip = TagChip(text)
        chip.removed.connect(lambda c: self._remove_chip(flow, c, chips))
        flow.addWidget(chip)
        return chip

    @staticmethod
    def _remove_chip(flow, chip, chips):
        flow.removeWidget(chip)
        chip.deleteLater()
        if chip in chips:
            chips.remove(chip)

    def _tags(self):
        out = []
        for c in self.tag_chips:
            out.append({"type": 0, "value": c.text()})
        for c in self.alias_chips:
            out.append({"type": 7, "value": c.text()})
        return out

    def _save(self):
        name = self.name_edit.text().strip()
        if not name:
            self.page.mw.toast("歌曲名不能为空", "error")
            return
        artist = self.artist_edit.text().strip()
        comment = self.comment_edit.text().strip()
        tags = self._tags()
        if self.entry:
            # 保留系统标签（SC/大航海/礼物/语言/学习）
            for t in (self.entry.get("tags") or []):
                if t.get("type") not in (0, 7):
                    tags.append({"type": t.get("type"), "value": t.get("value")})
            body = {
                "id": self.entry.get("id"),
                "song_name": name, "artist": artist, "comment": comment, "tags": tags,
                "created_at": self.entry.get("created_at"),
                "last_finished_at": self.entry.get("last_finished_at"),
                "quest_finish_count": self.entry.get("quest_finish_count", 0),
            }
            self.page.api.patch("/api/playlist/song", body, on_result=self._on_saved)
        else:
            self.page.api.post("/api/playlist/song",
                               {"song_name": name, "artist": artist, "comment": comment,
                                "tags": tags}, on_result=self._on_saved)

    def _on_saved(self, res, err):
        if err:
            self.page.mw.toast("保存失败：%s" % err, "error")
            return
        self.page.mw.toast("已保存", "ok")
        self.page.refresh()
        self.accept()


class TextImportDialog(QDialog):
    # 文本导入歌单：预检（新增/已存在/无法解析）→ 确认导入。

    def __init__(self, page):
        super().__init__(page.mw)
        self.page = page
        self.setWindowTitle("文本导入歌单")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        tip = QLabel("每行一首：歌名 - 艺术家（艺术家可省略）", self)
        tip.setObjectName("hint")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.text = QPlainTextEdit(self)
        lay.addWidget(self.text, 1)
        self.status = QLabel("", self)
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        row = QHBoxLayout()
        pre = btn("预检", "ghost", self)
        pre.clicked.connect(self._pre)
        row.addWidget(pre)
        row.addStretch(1)
        cancel = btn("取消", "ghost", self)
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.import_btn = btn("确认导入", "primary", self)
        self.import_btn.setEnabled(False)
        self.import_btn.clicked.connect(self._import)
        row.addWidget(self.import_btn)
        lay.addLayout(row)
        clamp_dialog(self, scrollable=True)

    def _content(self):
        return self.text.toPlainText()

    def _pre(self):
        if not self._content().strip():
            self.page.mw.toast("请输入内容", "error")
            return
        self.page.api.post("/api/playlist/import/pre", {"content": self._content()},
                           on_result=self._on_pre)

    def _on_pre(self, res, err):
        if err:
            self.page.api_error(err)
            return
        res = res or {}
        self.status.setText("可新增 %d 首 / 已存在 %d 首 / 无法解析 %d 首" % (
            len(res.get("added") or []), len(res.get("existed") or []),
            len(res.get("split_error") or [])))
        self.import_btn.setEnabled(bool(res.get("added")))

    def _import(self):
        self.page.api.post("/api/playlist/import", {"content": self._content()},
                           on_result=self._on_import)

    def _on_import(self, res, err):
        if err:
            self.page.api_error(err)
            return
        self.page.mw.toast("成功导入 %d 首" % (res or {}).get("count", 0), "ok")
        self.page.refresh()
        self.accept()


class PlaylistPage(Page):
    title = "歌单"

    def build(self):
        bar = FlowLayout(margin=0, h_spacing=10, v_spacing=8)
        self.song_edit = QLineEdit(self)
        self.song_edit.setPlaceholderText("歌名")
        self.song_edit.setFixedWidth(140)
        bar.addWidget(self.song_edit)
        self.artist_edit = QLineEdit(self)
        self.artist_edit.setPlaceholderText("艺术家")
        self.artist_edit.setFixedWidth(120)
        bar.addWidget(self.artist_edit)
        self.tag_edit = QLineEdit(self)
        self.tag_edit.setPlaceholderText("标签")
        self.tag_edit.setFixedWidth(110)
        bar.addWidget(self.tag_edit)
        self.sort_combo = WheelSafeComboBox(self)
        self.sort_combo.addItem("默认排序", None)
        self.sort_combo.addItem("按演唱次数", [{"field": "quest_finish_count", "order": -1}])
        self.sort_combo.addItem("按歌名", [{"field": "song_name", "order": 1}])
        self.sort_combo.addItem("按最近演唱时间", [{"field": "last_finished_at", "order": -1}])
        self.sort_combo.setToolTip("歌单排序")
        self.sort_combo.currentIndexChanged.connect(lambda _: self.refresh(reset=True))
        bar.addWidget(self.sort_combo)
        query = btn("查询", "ghost", self)
        query.clicked.connect(lambda: self.refresh(reset=True))
        bar.addWidget(query)
        add = btn("新增歌曲", "primary", self)
        add.clicked.connect(self._add)
        bar.addWidget(add)
        import_text = btn("导入文本", "ghost", self)
        import_text.clicked.connect(self._import_text)
        bar.addWidget(import_text)
        import_excel = btn("导入 Excel", "ghost", self)
        import_excel.clicked.connect(self._import_excel)
        bar.addWidget(import_excel)
        export = btn("导出 Excel", "ghost", self)
        export.clicked.connect(self._export)
        bar.addWidget(export)
        self.layout_body.addLayout(bar)

        self.table = QTableWidget(0, 8, self)
        self.table.setHorizontalHeaderLabels(
            ["歌名", "艺术家", "备注", "标签", "完成次数", "创建时间", "最近完成", "操作"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        for i, mode in enumerate([QHeaderView.ResizeMode.Stretch, QHeaderView.ResizeMode.ResizeToContents,
                                  QHeaderView.ResizeMode.Stretch, QHeaderView.ResizeMode.Stretch,
                                  QHeaderView.ResizeMode.ResizeToContents,
                                  QHeaderView.ResizeMode.ResizeToContents,
                                  QHeaderView.ResizeMode.ResizeToContents,
                                  QHeaderView.ResizeMode.ResizeToContents]):
            header.setSectionResizeMode(i, mode)
        fm = self.table.fontMetrics()
        for i, h in enumerate(["歌名", "艺术家", "备注", "标签", "完成次数", "创建时间", "最近完成", "操作"]):
            header.setMinimumSectionSize(fm.horizontalAdvance(h) + 24)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.empty = EmptyState("暂无歌曲", "📃", "新增歌曲", self._add, self)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        self.stack.setCurrentWidget(self.empty)
        self.layout_body.addWidget(self.stack, 1)

        self.pager = Pager(self, PAGE_SIZE)
        self.layout_body.addWidget(self.pager)

    def on_page_changed(self):
        self.refresh()

    def refresh(self, reset=False):
        if reset:
            self.pager.reset(0)
        body = {
            "take": PAGE_SIZE, "skip": (self.pager.page - 1) * PAGE_SIZE,
            "song_name": self.song_edit.text().strip() or None,
            "artist": self.artist_edit.text().strip() or None,
            "tag": self.tag_edit.text().strip() or None,
            "sort": self.sort_combo.currentData(),
        }
        self.api.post("/api/playlist", body, on_result=self._on_list)

    def _on_list(self, res, err):
        if err:
            self.api_error(err)
            return
        self.api_ok()
        if self.pager.total == 0:
            self.pager.reset((res or {}).get("count") or 0)
        items = (res or {}).get("items") or []
        self.stack.setCurrentWidget(self.table if items else self.empty)
        self.table.setRowCount(len(items))
        for r, it in enumerate(items):
            sn = QTableWidgetItem(it.get("song_name") or "-")
            sn.setToolTip(str(it.get("song_name") or ""))
            self.table.setItem(r, 0, sn)
            ar = QTableWidgetItem(it.get("artist") or "-")
            ar.setToolTip(str(it.get("artist") or ""))
            self.table.setItem(r, 1, ar)
            cm = QTableWidgetItem(it.get("comment") or "")
            cm.setToolTip(str(it.get("comment") or ""))
            self.table.setItem(r, 2, cm)
            tags = (it.get("tags") or [])
            custom = "、".join(t.get("value", "") for t in tags if t.get("type") == 0)
            aliases = "、".join(t.get("value", "") for t in tags if t.get("type") == 7)
            text = custom + ("（别名：%s）" % aliases if aliases else "")
            tg = QTableWidgetItem(text)
            tg.setToolTip(text)
            self.table.setItem(r, 3, tg)
            cnt = QTableWidgetItem(str(it.get("quest_finish_count", 0)))
            cnt.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(r, 4, cnt)
            self.table.setItem(r, 5, QTableWidgetItem(_fmt(it.get("created_at"))))
            self.table.setItem(r, 6, QTableWidgetItem(_fmt(it.get("last_finished_at"))))
            self.table.setCellWidget(r, 7, self._op_cell(it))
        self.table.resizeRowsToContents()

    def _op_cell(self, entry):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(2, 0, 2, 0)
        h.setSpacing(2)
        edit = btn("编辑", "link", w)
        edit.clicked.connect(lambda: EntryDialog(self, entry).exec())
        h.addWidget(edit)
        remove = btn("删除", "link-danger", w)
        remove.clicked.connect(lambda: self._delete(entry))
        h.addWidget(remove)
        return w

    def _add(self):
        EntryDialog(self).exec()

    def _delete(self, entry):
        if not confirm(self.mw, "确认删除「%s」？" % entry.get("song_name"), "删除歌曲"):
            return

        def cb(res, err):
            if err:
                self.mw.toast("删除失败：%s" % err, "error")
                return
            self.mw.toast("已删除", "ok")
            self.refresh()
        self.api.delete("/api/playlist/song", {"id": entry.get("id")}, on_result=cb)

    def _import_text(self):
        TextImportDialog(self).exec()

    def _import_excel(self):
        # openpyxl 仅支持 OOXML 工作簿；此前把二进制 .xls 显示为可选项，用户选择后必然导入失败。
        path, _ = QFileDialog.getOpenFileName(self, "选择 Excel 文件", "",
                                              "Excel 工作簿 (*.xlsx)",
                                              options=QFileDialog.Option.DontUseNativeDialog)
        if not path:
            return
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            self.mw.toast("读取文件失败：%s" % e, "error")
            return
        self._excel_path = path
        self._excel_generation = getattr(self, "_excel_generation", 0) + 1
        generation = self._excel_generation
        filename = path.split("/")[-1].split("\\")[-1]
        # 每次确认绑定到实际预检的字节，后续文件变化或迟到回包不能替换同步内容。
        def previewed(res, err):
            if generation != self._excel_generation:
                return
            self._on_excel_pre(res, err, filename, data, generation)
        self.api.upload("/api/playlist/import/excel/pre", filename, data, on_result=previewed)

    def _on_excel_pre(self, res, err, filename=None, data=None, generation=None):
        if err:
            self.api_error(err)
            return
        res = res or {}

        def names(lst):
            return "、".join((x.get("song_name") or "") for x in (lst or [])[:5])

        summary = ("将新增 %d 首、更新 %d 首、删除 %d 首；已存在 %d 首、重复 %d 首（重复将被跳过）。"
                   % (len(res.get("added") or []), len(res.get("updated") or []),
                      len(res.get("deleted") or []), res.get("existed_count", 0),
                      len(res.get("repeated") or [])))
        if res.get("added"):
            summary += "\n新增示例：" + names(res["added"])
        if not confirm(self.mw, "确认导入该 Excel 并同步歌单？", "导入 Excel", info=summary):
            return
        if generation is not None and generation != self._excel_generation:
            return
        if filename is None or data is None:
            return
        self.api.upload("/api/playlist/import/excel", filename, data, on_result=self._on_excel_import)

    def _on_excel_import(self, res, err):
        if err:
            self.api_error(err)
            return
        res = res or {}
        self.mw.toast("导入完成：新增 %d、更新 %d、删除 %d" % (
            res.get("added", 0), res.get("updated", 0), res.get("deleted", 0)), "ok")
        self.refresh()

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出歌单", "点歌姬歌单.xlsx",
                                              "Excel 文件 (*.xlsx)",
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
                self.mw.toast("导出成功：%s" % path, "ok")
            except OSError as e:
                self.mw.toast("导出失败：%s" % e, "error")
        self.api.download("/api/playlist/export", on_result=cb)
