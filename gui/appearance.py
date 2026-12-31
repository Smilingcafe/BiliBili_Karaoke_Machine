# 点歌板主题配置的共享快照工具。
#
# 主题保存完整的舞台状态：布局、样式、标题以及每条公告的文字都会随主题一起保存和恢复；点歌规则、直播间连接和账号会话等非舞台设置始终不属于主题。
import copy
import glob
import os
import shutil
import time

from app import db


THEME_RUNTIME_KEYS = {
    "style_use_theme", "style_theme_id", "style_theme_revision",
}
def is_appearance_key(key):
    # 判断顶层配置键是否属于可随主题保存的舞台状态。
    return ((key.startswith("style_") and key not in THEME_RUNTIME_KEYS)
            or key.startswith("board_notice_") or key == "board_title")


def snapshot_from_config(cfg):
    # 提取可保存为主题的完整舞台快照。
    source = cfg if isinstance(cfg, dict) else {}
    result = {}
    for key, value in source.items():
        if not is_appearance_key(key):
            continue
        result[key] = copy.deepcopy(value)
    return {"version": 1, "config": result}


def _snapshot_config(snapshot):
    if not isinstance(snapshot, dict):
        return {}
    # 支持早期试制版直接把配置键平铺在 appearance 内的格式。
    raw = snapshot.get("config", snapshot)
    return raw if isinstance(raw, dict) else {}


def apply_snapshot(cfg, snapshot):
    # 将主题快照合并到配置；主题未保存的字段保持当前值。
    if not isinstance(cfg, dict):
        return cfg
    saved = _snapshot_config(snapshot)
    for key, value in saved.items():
        if not is_appearance_key(key) or key in THEME_RUNTIME_KEYS:
            continue
        cfg[key] = copy.deepcopy(value)
    return cfg


def appearance_for_editor(base_cfg, snapshot):
    # 生成主题编辑器可直接使用的完整舞台配置副本。
    cfg = copy.deepcopy(base_cfg if isinstance(base_cfg, dict) else {})
    return apply_snapshot(cfg, snapshot)


def appearance_asset_dir():
    return os.path.join(db.DATA_DIR, "theme", "__appearance_assets__", "img")


def save_background_image(source_path):
    # 复制全局外观背景图，并返回供舞台读取的主题内相对路径与修订号。
    if not source_path or not os.path.isfile(source_path):
        raise OSError("背景图片不存在")
    dest_dir = appearance_asset_dir()
    os.makedirs(dest_dir, exist_ok=True)
    for old in glob.glob(os.path.join(dest_dir, "background.*")):
        try:
            os.remove(old)
        except OSError:
            pass
    ext = os.path.splitext(source_path)[1].lower() or ".png"
    shutil.copyfile(source_path, os.path.join(dest_dir, "background" + ext))
    return "img/background" + ext, time.time_ns()
