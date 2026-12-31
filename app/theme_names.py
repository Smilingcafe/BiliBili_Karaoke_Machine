# 主题名称与主题存储目录的统一校验。
#
# 用户主题直接以显示名称作为 ID 和 ``config/theme/<名称>`` 目录名，故必须同时满足 Windows 文件名约束，避免主题保存后在预览或分发环境中失效。
from __future__ import annotations

import re
import os
import stat
from copy import deepcopy


_INVALID_CHARS = set('<>:"/\\|?*')
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_CONTROL_CHARS = re.compile(r"[\x00-\x1f]")


def _is_link_or_junction(path: str) -> bool:
    # 识别符号链接和 Windows 目录 junction，兼容尚无 os.path.isjunction 的解释器。
    if os.path.islink(path):
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if is_junction is not None and is_junction(path):
        return True
    if os.name == "nt":
        try:
            info = os.lstat(path)
            reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            return bool(getattr(info, "st_file_attributes", 0) & reparse_point and stat.S_ISDIR(info.st_mode))
        except OSError:
            return False
    return False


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


def safe_theme_directory(root: str | os.PathLike, name: object, require_exists: bool = False) -> str | None:
    # 将主题 ID 限定为主题根目录下的直接子目录，避免路径穿越和链接跳出根目录。
    normalized, error = normalize_theme_name(name)
    if error or normalized != str(name):
        return None
    root_path = os.path.realpath(os.path.abspath(os.fspath(root)))
    candidate = os.path.join(root_path, normalized)
    if _is_link_or_junction(candidate):
        return None
    resolved = os.path.realpath(candidate)
    if os.path.normcase(os.path.dirname(resolved)) != os.path.normcase(root_path):
        return None
    if require_exists and not os.path.isdir(resolved):
        return None
    return resolved


def same_theme_path(left: str | os.PathLike, right: str | os.PathLike) -> bool:
    # 比较主题目录的真实文件身份，兼容 Windows 大小写不敏感路径和目录别名。
    left_path = os.path.realpath(os.path.abspath(os.fspath(left)))
    right_path = os.path.realpath(os.path.abspath(os.fspath(right)))
    left_exists = os.path.exists(left_path)
    right_exists = os.path.exists(right_path)
    if left_exists != right_exists:
        return False
    if left_exists:
        try:
            return os.path.samefile(left_path, right_path)
        except (OSError, ValueError):
            return False
    if os.path.normcase(left_path) == os.path.normcase(right_path):
        return True
    try:
        return os.path.samefile(left_path, right_path)
    except (OSError, ValueError):
        return False


def theme_tree_is_link_free(root: str | os.PathLike) -> bool:
    # 复制或递归删除主题前拒绝树内的符号链接和 junction，避免跟随链接访问根目录之外的数据。
    root_path = os.path.realpath(os.path.abspath(os.fspath(root)))
    pending = [root_path]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            return False
        for entry in entries:
            path = entry.path
            if _is_link_or_junction(path):
                return False
            try:
                if os.path.normcase(os.path.commonpath((root_path, os.path.realpath(path)))) != os.path.normcase(root_path):
                    return False
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
            except (OSError, ValueError):
                return False
    return True


def safe_theme_asset_path(theme_dir: str | os.PathLike, relative_path: object,
                          require_exists: bool = False) -> str | None:
    # 主题资源只允许通过无链接的主题内相对路径读取，避免资源文件跳出其主题目录。
    relative = str(relative_path or "").replace("\\", "/")
    parts = relative.split("/")
    if (not relative or relative.startswith("/")
            or any(part in ("", ".", "..") or ":" in part for part in parts)):
        return None
    root_path = os.path.realpath(os.path.abspath(os.fspath(theme_dir)))
    candidate = root_path
    for part in parts:
        candidate = os.path.join(candidate, part)
        if _is_link_or_junction(candidate):
            return None
    resolved = os.path.realpath(candidate)
    try:
        if os.path.normcase(os.path.commonpath((root_path, resolved))) != os.path.normcase(root_path):
            return None
    except ValueError:
        return None
    if require_exists and not os.path.isfile(resolved):
        return None
    return resolved
