# B站直播客户端（双通道）：
# 1) OpenBLive 官方开放平台（accessKeyId/secret + 房间身份码，HMAC-SHA256 签名 + WS op7/op2/op5）2) 直播间弹幕通道（仅房间号：B站直播弹幕 WebSocket + op7 鉴权，协议容器与开放平台一致）弹幕消息原生携带大航海（guard）与粉丝牌（等级/名称/佩戴）。
import hashlib
import hmac
import json
import logging
import threading
import time
import uuid
import zlib
from urllib.parse import parse_qsl, urlparse

import requests
import websocket

log = logging.getLogger("blive")

OPEN_LIVE_DOMAIN = "https://live-open.biliapi.com"
APP_ID = ""
ACCESS_KEY_ID = ""
ACCESS_KEY_SECRET = ""

def configure_openlive_credentials(app_id="", access_key_id="", access_key_secret=""):
    global APP_ID, ACCESS_KEY_ID, ACCESS_KEY_SECRET
    APP_ID = str(app_id or "").strip()
    ACCESS_KEY_ID = str(access_key_id or "").strip()
    ACCESS_KEY_SECRET = str(access_key_secret or "").strip()


def openlive_credentials_configured():
    return bool(APP_ID and ACCESS_KEY_ID and ACCESS_KEY_SECRET)


def _require_openlive_credentials():
    if not openlive_credentials_configured():
        raise RuntimeError("请先在设置的身份码模式中填写开放平台凭据")

# ---- 直播间弹幕通道（房间号模式） ----
DM_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
DM_INIT_URL = "https://api.live.bilibili.com/room/v1/Room/room_init"          # short_id → real
DM_INFO_URL = "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo"  # token + host_list
DM_SPI_URL = "https://api.bilibili.com/x/frontend/finger/spi"                 # buvid b_3/b_4
DM_QR_GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
DM_QR_POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"

CMD_DANMAKU = "LIVE_OPEN_PLATFORM_DM"
CMD_SUPER_CHAT = "LIVE_OPEN_PLATFORM_SUPER_CHAT"
CMD_SUPER_CHAT_DEL = "LIVE_OPEN_PLATFORM_SUPER_CHAT_DEL"
CMD_SEND_GIFT = "LIVE_OPEN_PLATFORM_SEND_GIFT"
CMD_GUARD = "LIVE_OPEN_PLATFORM_GUARD"
CMD_INTERACTION_END = "LIVE_OPEN_PLATFORM_INTERACTION_END"

# 弹幕通道 cmd（内部统一映射到平台 cmd，业务层无需区分来源）
DM_WS_CMD_DANMAKU = "DANMU_MSG"
DM_WS_CMD_SUPER_CHAT = "SUPER_CHAT_MESSAGE"

# 房间号 WebSocket 与内部/开放平台使用同一套大航海等级：
# 1=总督、2=提督、3=舰长。此前误作反向映射，导致舰长显示为总督。
_WS_GUARD_TO_INTERNAL = {1: 1, 2: 2, 3: 3}

OP_HEARTBEAT = 2
OP_HEARTBEAT_RESPONSE = 3
OP_SERVER_NOTIFY = 5
OP_AUTHORITY = 7
OP_AUTHORITY_RESPONSE = 8

PROTO_UNCOMPRESSED = 0
PROTO_HEARTBEAT = 1
PROTO_ZLIB = 2
PROTO_BROTLI = 3


def _md5_hex(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _hmac_sha256_hex(message: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_headers(json_body: str) -> dict:
    _require_openlive_credentials()
    headers = {
        "x-bili-content-md5": _md5_hex(json_body),
        "x-bili-timestamp": str(int(time.time())),
        "x-bili-signature-method": "HMAC-SHA256",
        "x-bili-signature-nonce": str(uuid.uuid4()),
        "x-bili-accesskeyid": ACCESS_KEY_ID,
        "x-bili-signature-version": "1.0",
    }
    ordered = "".join(f"{k}:{headers[k]}\n" for k in sorted(headers))
    ordered = ordered.rstrip("\n")
    headers["Authorization"] = _hmac_sha256_hex(ordered, ACCESS_KEY_SECRET)
    headers["Accept"] = "application/json"
    headers["Content-Type"] = "application/json"
    return headers


def _post(path: str, body: dict, timeout=30):
    url = OPEN_LIVE_DOMAIN + path
    data = json.dumps(body)
    resp = requests.post(url, data=data, headers=sign_headers(data), timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def start_interactive_play(code: str, app_id=None):
    _require_openlive_credentials()
    return _post("/v2/app/start", {"code": code, "app_id": int(app_id or APP_ID)})


def end_interactive_play(app_id, game_id):
    return _post("/v2/app/end", {"app_id": int(app_id), "game_id": game_id})


def heartbeat_interactive_play(game_id):
    return _post("/v2/app/heartbeat", {"game_id": game_id})


def batch_heartbeat(game_ids):
    return _post("/v2/app/batchHeartbeat", {"gameIds": game_ids})


# ---------- WS 打包 ----------
def _packet(operation: int, body: bytes = None, protocol_version=PROTO_HEARTBEAT, seq=1):
    header_len = 16
    body_len = len(body) if body else 0
    header = (header_len + body_len).to_bytes(4, "big") + header_len.to_bytes(2, "big") \
        + protocol_version.to_bytes(2, "big") + operation.to_bytes(4, "big") + seq.to_bytes(4, "big")
    return header + (body or b"")


def authority_packet(auth_body: str) -> bytes:
    return _packet(OP_AUTHORITY, auth_body.encode("utf-8"), protocol_version=PROTO_HEARTBEAT)


def heartbeat_packet(msg: str = None) -> bytes:
    return _packet(OP_HEARTBEAT, msg.encode("utf-8") if msg else None, protocol_version=PROTO_HEARTBEAT)


def _decompress_brotli(data: bytes) -> bytes:
    try:
        import brotli
        return brotli.decompress(data)
    except ImportError:
        # 纯 Python 回退（慢）
        try:
            from brotlicffi import brotli
            return brotli.decompress(data)
        except Exception:
            raise RuntimeError("需要 brotli 或 brotlicffi 库解码开放平台数据")


def _parse_packet(buf: bytes, on_notify):
    # 校验包头后解析一个完整包；压缩正文可继续包含多个子包。
    if len(buf) < 16:
        return
    packet_len = int.from_bytes(buf[0:4], "big")
    header_len = int.from_bytes(buf[4:6], "big")
    proto = int.from_bytes(buf[6:8], "big")
    op = int.from_bytes(buf[8:12], "big")
    if packet_len < 16 or header_len < 16 or header_len > packet_len:
        return
    if packet_len > len(buf):
        return  # 不完整
    body = buf[header_len:packet_len]

    if proto in (PROTO_ZLIB, PROTO_BROTLI):
        try:
            raw = zlib.decompress(body) if proto == PROTO_ZLIB else _decompress_brotli(body)
        except Exception as e:
            log.warning("解压失败: %s", e)
            return
        pos = 0
        while pos + 16 <= len(raw):
            sub_len = int.from_bytes(raw[pos:pos + 4], "big")
            if sub_len < 16 or pos + sub_len > len(raw):
                break
            _parse_packet(raw[pos:pos + sub_len], on_notify)
            pos += sub_len
        return

    if op == OP_AUTHORITY_RESPONSE:
        raw = body.decode("utf-8", errors="replace")
        try:
            auth_obj = json.loads(raw)
            if not isinstance(auth_obj, dict):
                raise ValueError("invalid authentication response")
            auth_code = auth_obj.get("code", 0)
        except Exception:
            auth_code = -1
        # 认证正文可能包含连接信息；日志仅保留结果码，既可定位失败又不泄露会话数据。
        log.info("长连鉴权返回 code=%s", auth_code)
        if auth_code != 0:
            on_notify({"__auth_fail": raw})
        else:
            on_notify({"__auth": True})
    elif op == OP_HEARTBEAT_RESPONSE:
        on_notify({"__heartbeat": True})
    elif op == OP_SERVER_NOTIFY:
        try:
            raw_msg = body.decode("utf-8")
            obj = json.loads(raw_msg)
            if not isinstance(obj, dict):
                return
            data_str = obj.get("data")
            if isinstance(data_str, str) and data_str:
                try:
                    obj["data"] = json.loads(data_str)
                except Exception:
                    pass
            on_notify(obj)
        except Exception as e:
            log.warning("消息解析失败: %s", e)


class BliveClient:
    # OpenBLive 客户端：管理 REST + WS 长连 + 心跳，事件回调给 on_message

    def __init__(self, on_message=None, on_connect=None, on_disconnect=None):
        self.on_message = on_message          # fn(cmd: str, data: dict)
        self.on_connect = on_connect          # fn()
        self.on_disconnect = on_disconnect    # fn()
        self.info = None
        self._ws = None
        self._ws_thread = None
        self._buf = b""
        self._lock = threading.Lock()
        self._hb_stop = threading.Event()     # 心跳线程停止标志（每次连接独立）
        self._auth_ok = False                 # WS 鉴权是否成功（op8 code==0）
        self._closing = False                 # 主动断开标记（区分被动断线）
        self._conn_lock = threading.RLock()   # connect/disconnect 串行化（可重入：connect 内部调 disconnect）

    @property
    def is_connected(self):
        ws = self._ws
        return (ws is not None and ws.sock is not None
                and self.info is not None and self.info.get("code") == 0 and self._auth_ok)

    @property
    def anchor(self):
        if not self.is_connected:
            return None
        return (self.info.get("data") or {}).get("anchor_info")

    def connect(self, code: str):
        with self._conn_lock:
            self.disconnect()
            self._closing = False
            if not openlive_credentials_configured():
                log.warning("开放平台凭据未填写，跳过身份码连接")
                return False
            log.info("启动互动")
            try:
                self.info = start_interactive_play(code)
            except Exception as e:
                log.error("开放平台连接异常: %s", type(e).__name__)
                self.info = None
                return False
            if self.info.get("code") != 0:
                log.error("开放平台连接失败（error_code=%s）", self.info.get("code"))
                self.info = None
                return False
            data = self.info.get("data") or {}
            wss_links = (data.get("websocket_info") or {}).get("wss_link") or []
            auth_body = (data.get("websocket_info") or {}).get("auth_body")
            if not wss_links or not auth_body:
                log.error("启动互动响应缺少 websocket 信息")
                self.info = None
                return False
            log.info("启动互动成功 game_id=%s", (data.get("game_info") or {}).get("game_id"))
            self._run_ws(wss_links[0], auth_body)
            return True

    def disconnect(self):
        with self._conn_lock:
            self._closing = True
            self._hb_stop.set()
            ws = self._ws
            self._ws = None
            if ws:
                try:
                    ws.close()
                except Exception:
                    pass
            if self.info:
                game_id = (self.info.get("data") or {}).get("game_info", {}).get("game_id")
                if game_id:
                    try:
                        end_interactive_play(APP_ID, game_id)
                    except Exception as e:
                        log.warning("互动长连结束异常 %s", e)
            self.info = None
            self._auth_ok = False

    def _run_ws(self, url, auth_body):
        self._hb_stop = threading.Event()  # 每个连接独立心跳停止标志（隔离旧线程）
        stop = self._hb_stop
        self._auth_ok = False
        self._buf = b""  # 断线/重连后清空残留字节，避免污染下次连接解析

        def on_open(ws):
            log.info("WS 已连接，发送鉴权")
            ws.send(authority_packet(auth_body), opcode=websocket.ABNF.OPCODE_BINARY)

        def on_message(ws, message):
            if ws is not self._ws:
                return
            self._buf += message if isinstance(message, bytes) else message.encode("latin-1")
            while len(self._buf) >= 16:
                packet_len = int.from_bytes(self._buf[0:4], "big")
                if packet_len < 16:
                    self._buf = b""
                    log.warning("忽略无效的弹幕包长度")
                    break
                if packet_len > len(self._buf):
                    break
                chunk = self._buf[:packet_len]
                self._buf = self._buf[packet_len:]
                _parse_packet(chunk, self._handle_notify)

        def on_error(ws, error):
            log.warning("WS 错误 %s", error)

        def on_close(ws, code, msg):
            log.info("WS 关闭 %s %s", code, msg)
            if ws is not self._ws:
                return
            stop.set()
            self._ws = None
            self._auth_ok = False
            if not self._closing and self.on_disconnect:
                self.on_disconnect()  # 被动断线 → 触发上层重连

        def runner():
            ws = websocket.WebSocketApp(
                url,
                on_open=on_open, on_message=on_message, on_error=on_error, on_close=on_close)
            self._ws = ws
            ws.run_forever(ping_interval=0)

        self._ws_thread = threading.Thread(target=runner, daemon=True, name="blive-ws")
        self._ws_thread.start()

        def heartbeat_loop():
            while not stop.wait(10):
                ws = self._ws
                if ws and ws.sock:
                    try:
                        ws.send(heartbeat_packet(), opcode=websocket.ABNF.OPCODE_BINARY)
                    except Exception as e:
                        log.warning("心跳发送失败 %s", e)

        threading.Thread(target=heartbeat_loop, daemon=True, name="blive-hb").start()

    def _handle_notify(self, obj: dict):
        if obj.get("__auth_fail"):
            # 原始响应可能包含服务端连接资料，不能写入日志。
            log.error("长连鉴权失败")
            return
        if obj.get("__auth"):
            self._auth_ok = True
            if self.on_connect:
                self.on_connect()
            return
        if obj.get("__heartbeat"):
            return
        cmd = obj.get("cmd")
        data = obj.get("data")
        if cmd == CMD_INTERACTION_END:
            log.info("互动结束")
        if self.on_message and cmd:
            self.on_message(cmd, data)


# ======================================================================
# 直播间弹幕通道（仅房间号，非开放平台）：B站直播弹幕 WebSocket弹幕消息原生携带：大航海守卫（info[7]）、粉丝牌（info[3]: 等级/名称/佩戴）协议容器（包头部/protover/op 常量与解包）与开放平台一致，直接复用 _packet/_parse_packet
# ======================================================================

def _dm_http_get(url, params=None, cookies=None):
    # 弹幕通道 HTTP 请求（公开接口，带浏览器 UA；buvid 缺失时二次纠错）
    headers = {
        "User-Agent": DM_UA,
        "Referer": "https://live.bilibili.com/",
        "Origin": "https://live.bilibili.com",
        "Accept": "application/json",
    }
    r = requests.get(url, params=params, headers=headers, cookies=cookies, timeout=10)
    r.raise_for_status()
    obj = r.json()
    if obj.get("code") not in (0, None):
        raise RuntimeError("B站接口错误 %s: %s" % (obj.get("code"), obj.get("message")))
    return obj


_buvid_cache = {}
_qr_login_sessions = {}
_qr_login_lock = threading.RLock()
_ROOM_LOGIN_COOKIE_KEYS = {
    "SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "buvid3", "buvid4",
    "sid", "bili_ticket", "bili_ticket_expires",
}


def begin_room_login() -> dict:
    # 申请网页登录二维码。二维码密钥只保留在内存，过期或完成后立即丢弃。
    session = requests.Session()
    session.headers.update({"User-Agent": DM_UA, "Referer": "https://www.bilibili.com/"})
    r = session.get(DM_QR_GENERATE_URL, timeout=10)
    r.raise_for_status()
    obj = r.json()
    data = obj.get("data") or {}
    key, url = str(data.get("qrcode_key") or ""), str(data.get("url") or "")
    if obj.get("code") != 0 or not key or not url:
        raise RuntimeError("获取登录二维码失败：%s" % (obj.get("message") or obj.get("code") or "未知错误"))
    with _qr_login_lock:
        _qr_login_sessions[key] = (session, time.time())
        # 清理遗留二维码会话，避免长时间运行后累积。
        for old_key, (_, started) in list(_qr_login_sessions.items()):
            if time.time() - started > 300:
                _qr_login_sessions.pop(old_key, None)
    log.info("已创建房间号登录二维码会话 active_sessions=%d", len(_qr_login_sessions))
    return {"qrcode_key": key, "url": url}


def poll_room_login(qrcode_key: str) -> dict:
    # 轮询二维码登录。成功时仅向调用方返回内存使用的 Cookie 字典，绝不写日志。
    key = str(qrcode_key or "")
    with _qr_login_lock:
        pair = _qr_login_sessions.get(key)
    if not pair:
        return {"status": "expired", "message": "二维码已过期，请重新获取"}
    session, _ = pair
    r = session.get(DM_QR_POLL_URL, params={"qrcode_key": key}, timeout=10)
    r.raise_for_status()
    obj = r.json()
    data = obj.get("data") or {}
    # 成功状态码为 0，不能用 ``or -1`` 兜底；否则 0 会被错误地转换为 -1，导致用户已经扫码授权却始终无法进入登录成功分支。
    raw_code = data.get("code", obj.get("code", -1))
    try:
        code = int(raw_code)
    except (TypeError, ValueError):
        code = -1
    if code == 0:
        login_url = str(data.get("url") or "")
        cookies = {k: v for k, v in parse_qsl(urlparse(login_url).query, keep_blank_values=True)
                   if k in _ROOM_LOGIN_COOKIE_KEYS and v}
        # 部分响应会通过 Set-Cookie 回传，作为 URL 参数的兼容补充。
        for k, v in session.cookies.get_dict().items():
            if k in _ROOM_LOGIN_COOKIE_KEYS and v:
                cookies[k] = v
        with _qr_login_lock:
            _qr_login_sessions.pop(key, None)
        if not cookies.get("SESSDATA"):
            log.warning("房间号登录回调完成但未取得有效会话")
            return {"status": "error", "message": "登录完成但未取得有效会话，请重新扫码"}
        log.info("房间号登录成功 cookie_fields=%d", len(cookies))
        return {"status": "success", "cookies": cookies,
                "uid": str(cookies.get("DedeUserID") or "")}
    status = {86101: "waiting", 86090: "scanned", 86038: "expired"}.get(code, "error")
    if status in ("expired", "error"):
        with _qr_login_lock:
            _qr_login_sessions.pop(key, None)
    return {"status": status, "message": str(data.get("message") or obj.get("message") or "")}


def _fetch_buvid():
    # 取游客 buvid3/buvid4（部分接口需要 cookie 才能返回 token/host_list）；进程内缓存。
    global _buvid_cache
    if _buvid_cache:
        return _buvid_cache
    try:
        obj = _dm_http_get(DM_SPI_URL)
        data = obj.get("data") or {}
        _buvid_cache = {"buvid3": data.get("b_3") or "", "buvid4": data.get("b_4") or ""}
    except Exception:
        _buvid_cache = {}
    return _buvid_cache


# ---- WBI 签名（2025 起 getDanmuInfo 等直播接口要求 w_rid/wts，否则返回 -352） ----
_WBI_MIXIN = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43,
              5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16,
              24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59,
              6, 63, 57, 62, 11, 36, 20, 34, 44, 52]
_wbi_key_cached = None


def _wbi_mixin_key():
    global _wbi_key_cached
    if _wbi_key_cached:
        return _wbi_key_cached
    try:
        nav = requests.get("https://api.bilibili.com/x/web-interface/nav",
                           headers={"User-Agent": DM_UA}, timeout=10).json()
        wbi = (nav.get("data") or {}).get("wbi_img") or {}
        img = (wbi.get("img_url") or "").rsplit("/", 1)[-1].split(".")[0]
        sub = (wbi.get("sub_url") or "").rsplit("/", 1)[-1].split(".")[0]
        _wbi_key_cached = "".join([(img + sub)[i] for i in _WBI_MIXIN])[:32] if img and sub else None
    except Exception:
        _wbi_key_cached = None
    return _wbi_key_cached


def _wbi_sign(params: dict) -> dict:
    # 给接口参数加 wts/w_rid（正常签名成功；失败原样返回由上层重试）
    key = _wbi_mixin_key()
    if not key:
        return params
    p = dict(params)
    p["wts"] = int(time.time())
    query = "&".join("%s=%s" % (k, str(v)) for k, v in sorted(p.items()))
    p["w_rid"] = hashlib.md5((query + key).encode()).hexdigest()
    return p


def resolve_room_id(room_id: str) -> int:
    # 短号/房号 → 真实房间号
    obj = _dm_http_get(DM_INIT_URL, {"id": str(room_id).strip()})
    return int(obj["data"]["room_id"])


def fetch_danmu_info(room_id, account_cookies=None):
    # 弹幕 WebSocket 信息：token + 主机列表（WBI 签名 + buvid cookie；缺签名时 B站返回 -352）
    real_id = resolve_room_id(room_id)
    cookies = dict(_fetch_buvid())
    cookies.update(dict(account_cookies or {}))
    cookies["b_nut"] = str(int(time.time() * 1000))
    headers = {"User-Agent": DM_UA, "Referer": "https://live.bilibili.com/",
               "Origin": "https://live.bilibili.com"}
    obj = None
    for attempt in range(2):
        try:
            params = _wbi_sign({"id": real_id})
            r = requests.get(DM_INFO_URL, params=params, headers=headers,
                             cookies=cookies, timeout=10)
            r.raise_for_status()
            obj = r.json()
            if obj.get("code") == 0:
                break
            _wbi_clear()  # 签名被拒 → 重新拉取 mixin key 再试
        except Exception as e:
            log.warning("获取弹幕信息失败（第 %d 次）: %s", attempt + 1, e)
            obj = None
        time.sleep(0.4)
    data = (obj or {}).get("data") or {}
    hosts = data.get("host_list") or []
    token = data.get("token") or ""
    if not hosts:
        raise RuntimeError("弹幕服务器列表为空（token=%s）" % bool(token))
    return real_id, token, hosts


def _wbi_clear():
    global _wbi_key_cached
    _wbi_key_cached = None


def _cell(lst, idx, default=None):
    try:
        v = lst[idx]
        return default if v is None else v
    except Exception:
        return default


def parse_danmu_msg(obj: dict) -> dict:
    # DANMU_MSG → 内部弹幕字典（字段与开放平台 DM 对齐，业务层零感知）。
    # 真实 info 结构（实测 2026）：info[0]=弹幕元组 / info[1]=文本 / info[2]=用户 /info[3]=粉丝牌[等级, 名称, 主播名, 房号, ..., 佩戴, ...] /info[7]=守卫（1总督、2提督、3舰长）。
    info = obj.get("info") or []
    cell0 = info[0] if info and isinstance(info[0], (list, tuple)) else []
    cell1 = info[1] if len(info) > 1 else ""
    user = info[2] if len(info) > 2 and isinstance(info[2], (list, tuple)) else []
    cell3 = info[3] if len(info) > 3 and isinstance(info[3], (list, tuple)) else []
    # 兼容两种布局：新式 info[1]=文本 / 旧式 info[0][0]=文本
    text = str(cell1) if cell1 else str(_cell(cell0, 0, "") or "")
    uid = _cell(user, 0, "")
    uname = _cell(user, 1, "")
    # 守卫等级在顶层 info[7]，不是 info[2] 的用户数组。user[6] 是移动端认证/状态字段而非大航海等级；将其回退使用会把房管等普通字段误识别为总督或舰长。仅兼容很早期的顶层 info[6] 为整数的短帧，绝不读取 user[6]。
    guard_ws = _cell(info, 7, 0)
    try:
        guard_ws = int(guard_ws or 0)
    except (TypeError, ValueError):
        guard_ws = 0
    if guard_ws not in _WS_GUARD_TO_INTERNAL:
        try:
            legacy_guard = int(_cell(info, 6, 0) or 0)
        except (TypeError, ValueError):
            legacy_guard = 0
        if legacy_guard in _WS_GUARD_TO_INTERNAL:
            guard_ws = legacy_guard
    guard = _WS_GUARD_TO_INTERNAL.get(guard_ws, 0)
    medal_level = int(_cell(cell3, 0, 0) or 0)
    medal_name = _cell(cell3, 1, "") or ""
    medal_room_id = _cell(cell3, 3, "") or ""
    # 佩戴标志：新式（13 项）在索引 11；旧式（短数组）在索引 4
    medal_wearing = _cell(cell3, 11, None)
    if medal_wearing is None:
        medal_wearing = _cell(cell3, 4, 0) or 0
    return {
        "uid": uid,
        "open_id": str(uid),
        "uname": str(uname),
        "uface": str(_cell(cell0, 14, "") or ""),
        "msg": str(text),
        "guard_level": guard,
        "fans_medal_level": medal_level,
        "fans_medal_name": medal_name,
        "fans_medal_room_id": str(medal_room_id),
        "fans_medal_wearing_status": bool(int(medal_wearing or 0)),
        "dm_type": 0,
        "msg_id": "ws-%s-%s" % (uid, int(time.time() * 1000)),
    }


def parse_superchat_msg(obj: dict) -> dict:
    # SUPER_CHAT_MESSAGE → 内部 SC 字典（对齐开放平台 SC 字段）
    data = obj.get("data") or {}
    # 当前房间号 WebSocket 的真实 SC 结构把用户名、头像、守卫等级放在data.user_info；早期样本/部分兼容实现则是 data.user。此前只读取后者，使真实 SC 被写入队列时 UserName 为空，管理端只能显示 "?"。
    user_info = data.get("user_info")
    user = user_info if isinstance(user_info, dict) else (data.get("user") or {})
    if not isinstance(user, dict):
        user = {}
    medal_info = data.get("medal_info")
    medal = medal_info if isinstance(medal_info, dict) else (user.get("medal") or {})
    if not isinstance(medal, dict):
        medal = {}
    uid = user.get("uid") or data.get("uid") or ""
    medal_level = int(medal.get("medal_level") or medal.get("level") or 0)
    medal_name = medal.get("medal_name") or medal.get("name") or ""
    # medal_info 出现且带等级即代表当前佩戴；保留旧 user.medal.wear / is_lighted 兼容。
    medal_wearing = bool(medal.get("wear") or medal.get("is_lighted") or medal_level > 0)
    return {
        "uid": uid,
        "open_id": str(uid),
        "uname": user.get("uname") or data.get("uname") or data.get("user_name") or "",
        "uface": user.get("face") or data.get("face") or "",
        "message": data.get("message", ""),
        "rmb": int(data.get("price") or 0),
        "timestamp": int((data.get("time_stamp") or data.get("ts") or time.time())),
        "timeStamp": int((data.get("time_stamp") or data.get("ts") or time.time())),
        "startTime": int((data.get("start_time") or data.get("time_stamp") or time.time())),
        "endTime": int((data.get("end_time") or data.get("time_stamp") or time.time())),
        "guard_level": _WS_GUARD_TO_INTERNAL.get(int(data.get("user_guard") or user.get("guard_level") or 0), 0),
        "fans_medal_level": medal_level,
        "fans_medal_name": medal_name,
        "fans_medal_wearing_status": medal_wearing,
        "msg_id": str(data.get("id") or ""),
        "dm_type": 0,
    }


class RoomDanmakuClient:
    # 房间号弹幕客户端：rooms → real id + token + host（REST），随后 WebSocket op7 鉴权、心跳 op2 30s；收 op5 弹幕/SC。回调接口与 BliveClient 一致：
    # on_message(cmd, data)（cmd 为内部 CMD_DANMAKU/CMD_SUPER_CHAT，data 已标准化）

    def __init__(self, on_message=None, on_connect=None, on_disconnect=None):
        self.on_message = on_message
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.real_room_id = None
        self._room_input = None
        self._ws = None
        self._ws_thread = None
        self._buf = b""
        self._hb_stop = threading.Event()
        self._auth_ok = False
        self._closing = False
        self._conn_lock = threading.RLock()
        # 登录会话可由调用方恢复；实际持久化由独立配置记录负责，绝不写入主题或日志。
        self._login_cookies = {}
        self._login_uid = 0
        self._login_persisted = False
        self._host_cursor = 0
        self._connect_generation = 0

    @property
    def is_connected(self):
        ws = self._ws
        return ws is not None and ws.sock is not None and self._auth_ok and self.real_room_id

    @property
    def anchor(self):
        if not self.is_connected:
            return None
        return {"room_id": self.real_room_id, "uname": "", "uid": 0, "uface": ""}

    @property
    def login_status(self):
        return {"logged_in": bool(self._login_cookies.get("SESSDATA")),
                "uid": str(self._login_uid or ""),
                "persistent": bool(self._login_persisted)}

    def set_login_cookies(self, cookies: dict, persistent=False):
        # 启用登录态；下一次连接将携带 Cookie 与账号 UID。
        clean = {str(k): str(v) for k, v in (cookies or {}).items()
                 if k in _ROOM_LOGIN_COOKIE_KEYS and v}
        with self._conn_lock:
            self._login_cookies = clean
            self._login_persisted = bool(persistent and clean.get("SESSDATA"))
            try:
                self._login_uid = int(clean.get("DedeUserID") or 0)
            except (TypeError, ValueError):
                self._login_uid = 0

    def clear_login(self):
        with self._conn_lock:
            self._login_cookies = {}
            self._login_uid = 0
            self._login_persisted = False

    def connect(self, room_id: str, cancelled=None):
        with self._conn_lock:
            if cancelled and cancelled():
                return False
            self.disconnect()
            self._closing = False
            # 房间号通道使用游客或扫码登录会话，不依赖开放平台身份码及开发者凭据。
            if not room_id or not str(room_id).strip():
                log.warning("房间号为空，忽略连接")
                return False
            self._room_input = str(room_id).strip()
            generation = self._connect_generation
            room_input = self._room_input
            cookies = dict(self._login_cookies)
            uid = self._login_uid
        # 网络取数不占用连接锁；手动取消可立刻使旧请求失效，不等待 HTTP 超时。
        try:
            real_id, token, hosts = fetch_danmu_info(room_input, cookies)
            with self._conn_lock:
                if generation != self._connect_generation or (cancelled and cancelled()):
                    return False
                candidates = hosts or [{}]
                endpoint = candidates[self._host_cursor % len(candidates)] or {}
                self._host_cursor += 1
            host = endpoint.get("host") or "broadcastlv.chat.bilibili.com"
            wss_port = endpoint.get("wss_port") or 443
            url = f"wss://{host}:{wss_port}/sub"
            # 无登录态仍兼容游客 buvid；已登录时优先使用二维码会话带来的 buvid/UID。
            _buv = dict(_fetch_buvid())
            _buv.update(cookies)
            auth = {"uid": uid, "roomid": real_id, "protover": 3,
                    "platform": "web", "type": 2, "key": token,
                    "buvid": _buv.get("buvid3") or ""}
        except Exception as e:
            with self._conn_lock:
                if generation != self._connect_generation:
                    return False
                self.real_room_id = None
                log.error("获取弹幕信息失败 %s: %s", room_id, e)
                self.info = None
                return False
        with self._conn_lock:
            if generation != self._connect_generation or (cancelled and cancelled()):
                return False
            self.real_room_id = real_id
            log.info("房间号通道就绪 room=%s token=%s host=%s", real_id, bool(token), host)
            self._run_ws(url, json.dumps(auth, ensure_ascii=False), cookies)
            return True

    def disconnect(self):
        with self._conn_lock:
            self._connect_generation += 1
            self._closing = True
            self._hb_stop.set()
            ws = self._ws
            self._ws = None
            if ws:
                def close_socket():
                    try:
                        ws.close()
                    except Exception:
                        pass
                threading.Thread(target=close_socket, daemon=True, name="danmu-close").start()
            self.real_room_id = None
            self._auth_ok = False

    def _run_ws(self, url, auth_body, cookies=None):
        self._hb_stop = threading.Event()
        stop = self._hb_stop
        self._buf = b""
        self._auth_ok = False

        def on_open(ws):
            if ws is not self._ws or stop.is_set():
                ws.close()
                return
            log.info("弹幕 WS 已连接，发送鉴权")
            ws.send(authority_packet(auth_body), opcode=websocket.ABNF.OPCODE_BINARY)

        def on_message(ws, message):
            if ws is not self._ws:
                return
            self._buf += message if isinstance(message, bytes) else message.encode("latin-1")
            while len(self._buf) >= 16:
                packet_len = int.from_bytes(self._buf[0:4], "big")
                if packet_len < 16:
                    self._buf = b""
                    log.warning("忽略无效的弹幕包长度")
                    break
                if packet_len > len(self._buf):
                    break
                chunk = self._buf[:packet_len]
                self._buf = self._buf[packet_len:]
                _parse_packet(chunk, self._handle_notify)

        def on_error(ws, error):
            log.warning("弹幕 WS 错误 %s", error)

        def on_close(ws, code, msg):
            log.info("弹幕 WS 关闭 %s %s", code, msg)
            if ws is not self._ws:
                return
            stop.set()
            self._ws = None
            self._auth_ok = False
            if not self._closing and self.on_disconnect:
                self.on_disconnect()

        cookie_header = "; ".join("%s=%s" % (k, v) for k, v in (cookies or {}).items())
        ws = websocket.WebSocketApp(url, on_open=on_open, on_message=on_message,
                                    on_error=on_error, on_close=on_close, cookie=cookie_header or None)
        self._ws = ws

        def runner():
            try:
                if stop.is_set():
                    return
                ws.run_forever(ping_interval=0)
            finally:
                if ws is self._ws:
                    on_close(ws, None, None)

        self._ws_thread = threading.Thread(target=runner, daemon=True, name="danmu-ws")
        self._ws_thread.start()
        def heartbeat_loop():
            while not stop.wait(30):
                ws = self._ws
                if ws and ws.sock:
                    try:
                        ws.send(heartbeat_packet(), opcode=websocket.ABNF.OPCODE_BINARY)
                    except Exception as e:
                        log.warning("弹幕心跳发送失败 %s", e)

        threading.Thread(target=heartbeat_loop, daemon=True, name="danmu-hb").start()

    def _handle_notify(self, obj: dict):
        if obj.get("__auth_fail"):
            log.error("弹幕鉴权失败")
            if self._ws:
                self._ws.close()
            return
        if obj.get("__auth"):
            self._auth_ok = True
            if self.on_connect:
                self.on_connect()
            return
        if obj.get("__heartbeat"):
            return
        cmd = obj.get("cmd")
        try:
            if cmd == DM_WS_CMD_DANMAKU:
                dm = parse_danmu_msg(obj)
                if dm and self.on_message:
                    # 连接后的真实房间号与用户输入一并附在消息上，用粉丝牌所属房间校验当前主播。
                    dm["room_id"] = self.real_room_id
                    dm["room_input"] = self._room_input
                    dm["source"] = "room"
                    self.on_message(CMD_DANMAKU, dm)
            elif cmd == DM_WS_CMD_SUPER_CHAT:
                sc = parse_superchat_msg(obj)
                if sc and self.on_message:
                    self.on_message(CMD_SUPER_CHAT, sc)
        except Exception:
            log.exception("解析弹幕消息失败 cmd=%s", cmd)
