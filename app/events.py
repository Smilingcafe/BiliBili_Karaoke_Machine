# 点歌姬事件总线：点歌结果与配置刷新事件（SSE 推送）。
import queue
import threading
import time
import uuid
import logging
from datetime import datetime, timezone

MAX_HISTORY_SECONDS = 30
_history = []  # list[(ts, event_dict)]
_subscribers = set()
_lock = threading.Lock()
log = logging.getLogger("events")


def _publish(event):
    # 记录并广播事件；配置更新与点歌结果共用同一条 SSE，舞台可即时重绘。
    with _lock:
        now = time.time()
        _history.append((now, event))
        while _history and now - _history[0][0] > MAX_HISTORY_SECONDS:
            _history.pop(0)
        for q in list(_subscribers):
            try:
                q.put_nowait(event)
            except queue.Full:
                _subscribers.discard(q)
                # 唤醒并结束拥堵订阅，让客户端重连；只移除订阅会留下永远收不到新事件的存活长连接。
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                q.put_nowait(None)


def add_quest_event(user_name, song_name, succeed, reason=None):
    # 记录业务结论而不记录原始弹幕正文，既能复盘点歌失败原因，又避免日志包含不必要的直播间内容。
    log.info("点歌判定 result=%s user=%s song=%s reason=%s",
             "accepted" if succeed else "rejected", user_name or "-", song_name or "-", reason or "-")
    event = {
        "id": uuid.uuid4().hex,
        "time": datetime.now(timezone.utc).isoformat(),
        "quest_result": {
            "user_name": user_name or "",
            "song_name": song_name or "",
            "succeed": bool(succeed),
            "reason": reason or "",
        },
    }
    _publish(event)


def add_config_event():
    # 通知展示页重新获取配置，不携带实际配置内容。
    log.info("配置已更新，通知舞台刷新")
    _publish({
        "id": uuid.uuid4().hex,
        "time": datetime.now(timezone.utc).isoformat(),
        "config_changed": True,
    })


def get_history_events():
    with _lock:
        return [e for _, e in _history]


def subscribe():
    q = queue.Queue(maxsize=256)
    with _lock:
        _subscribers.add(q)
    return q


def unsubscribe(q):
    with _lock:
        _subscribers.discard(q)


# ---------- 弹幕监视（直播间原始消息环形缓冲：设置页面板轮询展示） ----------
WATCH_MAX = 300
_watch = []           # list[dict]（旧→新）
_watch_lock = threading.Lock()


def add_live_watch(source, kind, data):
    # 记录一条直播间原始消息（弹幕/SC），供 GUI 弹幕监视面板轮询。
    # 字段兼容两种命名：通道内部 snake（guard_level/fans_medal_*）与开放平台 camel（guardLevel/…）。
    def pick(*keys):
        for k in keys:
            v = data.get(k) if isinstance(data, dict) else None
            if v not in (None, ""):
                return v
        return ""
    try:
        item = {
            "ts": int(time.time() * 1000),
            "source": source, "kind": kind,
            "user": str(pick("userName", "uname") or ""),
            "msg": str(pick("message", "msg") or ""),
            "price": int(pick("rmb", "price") or 0),
            "guard": int(pick("guardLevel", "guard_level") or 0),
            "medal": str(pick("fansMedalName", "fans_medal_name") or ""),
            "medal_lv": int(pick("fansMedalLevel", "fans_medal_level") or 0),
            "wear": bool(int(pick("fansMedalWearingStatus", "fans_medal_wearing_status") or 0)),
        }
    except Exception:
        return
    with _watch_lock:
        _watch.append(item)
        if len(_watch) > WATCH_MAX:
            del _watch[:len(_watch) - WATCH_MAX]


def get_live_watch(take=100):
    with _watch_lock:
        return list(_watch[-max(1, take):])
