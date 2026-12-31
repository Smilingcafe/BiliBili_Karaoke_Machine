# 主题名称与主题存储目录的统一校验。
#
# 用户主题直接以显示名称作为 ID 和 ``config/theme/<名称>`` 目录名，故必须同时满足 Windows 文件名约束，避免主题保存后在预览或分发环境中失效。
from __future__ import annotations

import re
from copy import deepcopy


_INVALID_CHARS = set('<>:"/\\|?*')
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_CONTROL_CHARS = re.compile(r"[\x00-\x1f]")


def normalize_theme_name(value: object) -> tuple[str | None, str | None]:
    # 返回可直接作为主题目录名的显示名称，或面向用户的错误信息。
    name = str(value or "").strip()
    if not name:
        return None, "主题名称不能为空"
    if len(name) > 80:
        return None, "主题名称不能超过 80 个字符"
    if name in {".", ".."}:
        return None, "主题名称不能为 . 或 .."
    if name[-1] in {".", " "}:
        return None, "主题名称不能以句点或空格结尾"
    if _CONTROL_CHARS.search(name) or any(char in _INVALID_CHARS for char in name):
        return None, "主题名称不能包含 < > : \" / \\ | ? * 等文件名字符"
    stem = name.split(".", 1)[0].upper()
    if stem in _RESERVED_NAMES:
        return None, "主题名称不能使用 Windows 保留名称"
    return name, None


def synchronize_theme_metadata(meta: object, folder_name: object) -> tuple[dict | None, str | None, bool]:
    # 以有效的用户主题文件夹名为准同步 meta，返回 ``(meta, 旧 ID, 是否变更)``。
    #
    # 此函数不进行文件 I/O，调用方可按自己的事务边界写入 ``meta.json``。
    if not isinstance(meta, dict):
        return None, None, False
    normalized, error = normalize_theme_name(folder_name)
    if error or normalized != folder_name:
        return meta, None, False
    old_id = str(meta.get("id") or folder_name)
    changed = meta.get("id") != normalized or meta.get("name") != normalized
    result = deepcopy(meta)
    result["id"] = normalized
    result["name"] = normalized
    appearance = result.get("appearance")
    if isinstance(appearance, dict):
        raw = appearance.get("config", appearance)
        if isinstance(raw, dict) and raw.get("style_stage_background_image_theme") == old_id:
            raw["style_stage_background_image_theme"] = normalized
            changed = True
    return result, old_id, changed
