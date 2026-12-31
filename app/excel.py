# 歌单 Excel 导入/导出（openpyxl）。
import io
import logging
import re
from copy import copy
from datetime import datetime
from math import ceil

from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

from .db import PlaylistTagType, PREDEFINED_LANGUAGES, parse_json_list

log = logging.getLogger("excel")

EXCEL_HEADERS = ["添加时间", "歌曲名", "艺术家", "备注", "标签", "演唱次数", "最近演唱时间"]


def _append_literal_text_row(ws, values, text_columns):
    # 将用户提供的内容写成文本单元格，避免 Excel 把以等号开头的字段执行为公式。
    ws.append(values)
    for column in text_columns:
        cell = ws.cell(row=ws.max_row, column=column)
        if cell.value is not None:
            cell.data_type = "s"


def auto_fit_columns(ws):
    # 按导出的实际文本设置 Excel 列宽，避免长歌名、备注和标签被压缩。
    for index, column in enumerate(ws.iter_cols(), start=1):
        widest = 0
        visual_widths = []
        for cell in column:
            value = cell.value
            if value is None:
                text = ""
            elif isinstance(value, datetime):
                text = value.strftime("%Y/%m/%d %H:%M:%S")
            else:
                text = str(value)
            # 中文等全角字符通常占两格；取最长的换行行段而不是全文。
            visual = max((sum(2 if ord(ch) > 255 else 1 for ch in part)
                          for part in text.splitlines()), default=0)
            widest = max(widest, visual)
            visual_widths.append((cell, visual))
        # Excel 单列最大宽度为 255。超过该上限时保留最大列宽并自动换行/增高行高，使内容完整可见，而不是在导出文件中被横向截断。
        usable_width = 250
        ws.column_dimensions[get_column_letter(index)].width = min(255, max(10, widest + 2))
        if widest > usable_width:
            for cell, visual in visual_widths:
                if visual <= usable_width:
                    continue
                alignment = copy(cell.alignment)
                alignment.wrap_text = True
                alignment.vertical = "top"
                cell.alignment = alignment
                required_height = 15 * ceil(visual / usable_width)
                current_height = ws.row_dimensions[cell.row].height or 15
                ws.row_dimensions[cell.row].height = max(current_height, required_height)


def _parse_tags(tags_str: str):
    # 解析本项目歌单标签文本。
    out = []
    if not tags_str:
        return out
    for part in re.split(r"[|;；]", tags_str):
        part = part.strip()
        if not part:
            continue
        segs = [s.strip() for s in part.split("=", 1)]
        if len(segs) == 1:
            v = segs[0]
            if v in ("舰长", "提督", "总督"):
                out.append({"type": PlaylistTagType.BiliGuardLevel, "value": v})
            elif v == "学习中":
                out.append({"type": PlaylistTagType.Learning, "value": v})
            else:
                out.append({"type": PlaylistTagType.Language if v in PREDEFINED_LANGUAGES else PlaylistTagType.Custom,
                            "value": v})
        elif len(segs) == 2:
            k, v = segs
            if k == "SC" and v.isdigit():
                out.append({"type": PlaylistTagType.BiliSuperchatPrice, "value": v})
            elif k == "礼物":
                out.append({"type": PlaylistTagType.GiftName, "value": v})
            elif k == "金额":
                out.append({"type": PlaylistTagType.GiftPrice, "value": v})
            elif k == "语言":
                out.append({"type": PlaylistTagType.Language, "value": v})
            elif k == "别名":
                out.append({"type": PlaylistTagType.Alias, "value": v})
    # 去重
    seen, dedup = set(), []
    for t in out:
        k = (t["type"], t["value"])
        if k not in seen:
            seen.add(k)
            dedup.append(t)
    return dedup


def _format_tags(tags) -> str:
    # 导出歌单标签文本，保留当前导航加载顺序。
    parts = []
    for t in tags:
        typ, val = t["type"], t["value"]
        if typ == PlaylistTagType.BiliSuperchatPrice:
            parts.append(f"SC={val}")
        elif typ == PlaylistTagType.GiftName:
            parts.append(f"礼物={val}")
        elif typ == PlaylistTagType.GiftPrice:
            parts.append(f"金额={val}")
        elif typ == PlaylistTagType.BiliGuardLevel:
            parts.append(val)
        elif typ == PlaylistTagType.Language:
            parts.append(val if val in PREDEFINED_LANGUAGES else f"语言={val}")
        elif typ == PlaylistTagType.Learning:
            parts.append(val)
        elif typ == PlaylistTagType.Alias:
            parts.append(f"别名={val}")
        else:
            parts.append(val)
    return "；".join(parts)


def _parse_dt(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, str):
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%d"):
            try:
                return datetime.strptime(v, fmt)
            except ValueError:
                continue
    return None


def _safe_int(v):
    try:
        return int(float(str(v)))
    except (ValueError, TypeError):
        return 0


def read_excel(data: bytes):
    # 读取 Excel → [{song_name, artist, comment, tags, created_at, quest_finish_count, last_finished_at}]
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    if not rows:
        return []
    header = [str(h).strip() if h else "" for h in rows[0]]
    idx = {name: i for i, name in enumerate(header)}
    out = []
    for r in rows[1:]:
        if not any(r):
            continue
        def col(name):
            i = idx.get(name)
            return r[i] if i is not None and i < len(r) else None
        song_name = str(col("歌曲名") or "").strip()
        if not song_name:
            continue
        entry = {
            "song_name": song_name,
            "artist": str(col("艺术家") or "").strip(),
            "comment": str(col("备注") or "") if col("备注") is not None else None,
            "tags": _parse_tags(str(col("标签") or "") if col("标签") is not None else ""),
            "created_at": _parse_dt(col("添加时间")),
            "quest_finish_count": _safe_int(col("演唱次数")),
            "last_finished_at": _parse_dt(col("最近演唱时间")),
        }
        out.append(entry)
    log.info("Excel 歌单读取完成 bytes=%d records=%d", len(data or b""), len(out))
    return out


def write_excel(entries) -> bytes:
    # 导出歌单 Excel。
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(EXCEL_HEADERS)
    count = 0
    for e in entries:
        count += 1
        _append_literal_text_row(ws, [
            e.get("created_at") or datetime.now(),
            e.get("song_name") or "",
            e.get("artist") or "",
            e.get("comment") or "",
            _format_tags(parse_json_list(e.get("tags"))) if isinstance(e.get("tags"), str) else _format_tags(e.get("tags") or []),
            e.get("quest_finish_count") or 0,
            e.get("last_finished_at"),
        ], (2, 3, 4, 5))
    auto_fit_columns(ws)
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    log.info("Excel 歌单导出完成 records=%d bytes=%d", count, len(data))
    return data
