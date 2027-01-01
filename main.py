# 点歌姬入口：Flask 服务 + B站开放平台客户端 + PySide6 桌面 GUI
#
# 用法: python main.py [--port 32768] [--no-gui] [--system-deps]
#
# 默认优先使用内置依赖（vendor/ 目录）；--system-deps 或环境变量STAGE_USE_SYSTEM_DEPS=1 可改为只使用当前 Python 环境已安装的依赖。
import argparse
import atexit
import json
import logging
import os
import socket
import sys
import threading
import time
from dataclasses import dataclass

# 无控制台程序没有标准输出流，日志处理器和第三方库仍可安全写入空设备。
if getattr(sys, "frozen", False):
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

# ---- 依赖引导（默认 vendor 优先，也支持纯环境依赖） ----
def _runtime_root():
    # 源码、PyInstaller 与 pyside6-deploy/Nuitka 共用的资源根目录。
    if getattr(sys, "frozen", False) or globals().get("__compiled__"):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


_BASE_DIR = _runtime_root()
_VENDOR_DIR = os.path.join(_BASE_DIR, "vendor")
_SYSTEM_DEPS_ENV = "STAGE_USE_SYSTEM_DEPS"
_USE_SYSTEM_DEPS = (
    "--system-deps" in sys.argv
    or os.environ.get(_SYSTEM_DEPS_ENV, "").strip().lower() in {"1", "true", "yes", "on"}
)
_USING_BUNDLED_DEPS = False
if not getattr(sys, "frozen", False) and not _USE_SYSTEM_DEPS and os.path.isdir(_VENDOR_DIR) and _VENDOR_DIR not in sys.path:
    sys.path.insert(0, _VENDOR_DIR)
    _USING_BUNDLED_DEPS = True

from app import db
from app.blive import (BliveClient, RoomDanmakuClient, CMD_DANMAKU, CMD_SUPER_CHAT,
                       CMD_INTERACTION_END, configure_openlive_credentials,
                       openlive_credentials_configured)
from app.config import APP_VERSION, load_config, load_room_login_cookies
from app.logging_config import configure_logging

BASE_DIR = _BASE_DIR
FRONTEND_DIR = db.program_path("web")

# 首次使用程序旁的 config/ 时复制已有运行数据，并保留源文件作为回退。
# 使用 SQLite backup 读取 WAL 数据库，避免复制到不一致的数据快照。
try:
    _legacy_migration = db.migrate_legacy_runtime_data()
except Exception as exc:  # noqa: BLE001
    _legacy_migration = {"migrated": False, "reason": "error", "error": str(exc)}

configure_logging(os.path.join(db.DATA_DIR, "logs"))
log = logging.getLogger("main")

if hasattr(sys, "_MEIPASS"):
    # 只在首次运行时放入随包主题，升级和重新启动均不覆盖用户主题或恢复已删除的主题。
    import shutil
    bundled_themes = os.path.join(sys._MEIPASS, "initial-themes")
    themes = os.path.join(db.DATA_DIR, "theme")
    if not os.path.exists(db.DB_PATH) and not os.path.lexists(themes) and os.path.isdir(bundled_themes):
        try:
            shutil.copytree(bundled_themes, themes)
        except OSError:
            log.exception("初始化内置主题失败")


@dataclass(frozen=True)
class ServicePorts:
    # 本实例实际监听的端口。管理 API 永远本机绑定，舞台端口供 OBS 使用。

    management: int
    stage: int


class StageApp:
    def __init__(self, stage_port=32768):
        # ``stage_port`` 是用户配置的 OBS 舞台首选端口；管理 GUI 不再占用它。
        self.requested_stage_port = stage_port
        self.management_port = None
        self.stage_port = None
        self._servers = []
        self._server_threads = []
        cfg = load_config()
        self._openlive_credentials = (
            str(cfg.get("openlive_app_id") or "").strip(),
            str(cfg.get("openlive_access_key_id") or "").strip(),
            str(cfg.get("openlive_access_key_secret") or "").strip(),
        )
        configure_openlive_credentials(*self._openlive_credentials)
        self.blive = BliveClient(
            on_message=lambda cmd, data: self._on_blive_message(cmd, data, "openlive"),
            on_connect=lambda: log.info("开放平台鉴权成功"),
            on_disconnect=self._on_blive_disconnect,
        )
        self.danmu = RoomDanmakuClient(
            on_message=lambda cmd, data: self._on_blive_message(cmd, data, "room"),
            on_connect=lambda: log.info("房间号弹幕通道已建立"),
            on_disconnect=self._on_blive_disconnect,
        )
        self._reload_guard = threading.Lock()
        self._retry_lock = threading.RLock()
        self._retry_timer = None
        self._retry_at = 0.0
        self._reload_pending = False
        self._reload_requested = False
        self._connection_stopped = False
        self._attempt_generation = 0
        self._manual_retry_at = 0.0
        self._connected_openlive_code = None

    @property
    def live_client(self):
        # 当前生效的读取通道客户端（按 blive_source 切换）
        try:
            source = load_config().get("blive_source") or "openlive"
        except Exception:
            source = "openlive"
        return (self.danmu if source == "room" else self.blive)

    # ---- 直播间消息入口（两个通道共用；source: openlive=官方身份码 / room=房间号弹幕） ----
    def _on_blive_message(self, cmd, data, source="openlive"):
        from app import manager, events
        from app.config import load_config
        cfg = load_config()
        try:
            if (cmd == CMD_DANMAKU or cmd == CMD_SUPER_CHAT) and data:
                # 弹幕监视面板：记录读到的每条原始消息（含守卫/粉丝牌状态）
                events.add_live_watch(source, "sc" if cmd == CMD_SUPER_CHAT else "dm", data)
                if cmd == CMD_DANMAKU:
                    manager.process_danmaku(data, cfg)
                else:
                    manager.process_superchat(data, cfg)
            elif cmd == CMD_INTERACTION_END:
                log.info("开放平台互动结束，重新连接")
                self.reload_config_in_background()
        except Exception:
            log.exception("处理直播间消息失败")

    def _on_blive_disconnect(self):
        self._schedule_retry()

    def _schedule_retry(self):
        # 所有失败入口共用一个可取消的等待任务，避免心跳、断线和手动请求各自排队重连。
        with self._retry_lock:
            if self._connection_stopped or self._retry_timer is not None:
                return
            self._retry_at = time.monotonic() + 30
            def retry():
                with self._retry_lock:
                    if self._retry_timer is not timer:
                        return
                    self._retry_timer = None
                    self._retry_at = 0.0
                self.reload_config_in_background()
            timer = threading.Timer(30, retry)
            self._retry_timer = timer
            self._retry_timer.daemon = True
            self._retry_timer.start()

    def connection_retry_status(self):
        import math
        with self._retry_lock:
            return {"retry_seconds": max(0, math.ceil(self._retry_at - time.monotonic())) if self._retry_at else 0,
                    "connecting": self._reload_pending,
                    "manual_retry_seconds": max(0, math.ceil(self._manual_retry_at - time.monotonic()))}

    def reload_config_in_background(self, force=False):
        with self._retry_lock:
            if force and time.monotonic() < self._manual_retry_at:
                return False
            if self._connection_stopped or (self._reload_pending and not force):
                if not force and not self._connection_stopped:
                    self._reload_requested = True
                return False
            if force:
                self._manual_retry_at = time.monotonic() + 5
                self.danmu.disconnect()
                old = self.blive
                old.on_disconnect = old.on_message = old.on_connect = None
                threading.Thread(target=old.disconnect, daemon=True, name="blive-close").start()
                self.blive = BliveClient(
                    on_message=lambda cmd, data: self._on_blive_message(cmd, data, "openlive"),
                    on_connect=lambda: log.info("开放平台鉴权成功"), on_disconnect=self._on_blive_disconnect)
                self._reload_guard = threading.Lock()
                self._reload_requested = False
            self._attempt_generation += 1
            generation = self._attempt_generation
            attempt_lock = self._reload_guard
            blive = self.blive
            self._reload_pending = True
            if self._retry_timer is not None:
                self._retry_timer.cancel()
                self._retry_timer = None
            self._retry_at = 0.0
        def run():
            try:
                with attempt_lock:
                    if generation != self._attempt_generation or self._connection_stopped:
                        return
                    cfg = load_config()
                    if generation != self._attempt_generation:
                        return
                    credentials = (
                        str(cfg.get("openlive_app_id") or "").strip(),
                        str(cfg.get("openlive_access_key_id") or "").strip(),
                        str(cfg.get("openlive_access_key_secret") or "").strip(),
                    )
                    credential_changed = credentials != self._openlive_credentials
                    if credential_changed and blive.is_connected:
                        blive.disconnect()
                    configure_openlive_credentials(*credentials)
                    self._openlive_credentials = credentials
                    if (cfg.get("blive_source") or "openlive") == "room":
                        room_id = str(cfg.get("room_id") or "").strip()
                        # 保存新房号或清空房号时必须断开旧目标，否则界面已变更但仍在读取原房间。
                        with self._retry_lock:
                            if generation != self._attempt_generation:
                                return
                            if self.danmu.is_connected and self.danmu._room_input != room_id:
                                self.danmu.disconnect()
                        if room_id and not self.danmu.is_connected:
                            started = self.danmu.connect(room_id, cancelled=lambda: generation != self._attempt_generation or self._connection_stopped)
                            if generation != self._attempt_generation:
                                return
                            if started:
                                # 启动 WS 线程不代表鉴权成功；鉴权不响应时必须释放半连接再按失败重试。
                                deadline = time.monotonic() + 15
                                while generation == self._attempt_generation and not self._connection_stopped and not self.danmu.is_connected and self.danmu._ws is not None and time.monotonic() < deadline:
                                    threading.Event().wait(0.1)
                                with self._retry_lock:
                                    if generation != self._attempt_generation:
                                        return
                                    if not self.danmu.is_connected:
                                        self.danmu.disconnect()
                        # 房间号模式下关闭开放平台长连，避免双通道抢消息
                        if blive.is_connected:
                            blive.disconnect()
                    else:
                        code = cfg.get("room_code")
                        if blive.is_connected and self._connected_openlive_code != code:
                            blive.disconnect()
                        if code and openlive_credentials_configured() and not blive.is_connected:
                            if blive.connect(code) and generation == self._attempt_generation:
                                self._connected_openlive_code = code
                        elif not openlive_credentials_configured() and blive.is_connected:
                            blive.disconnect()
                        with self._retry_lock:
                            if generation != self._attempt_generation:
                                return
                            if self.danmu.is_connected:
                                self.danmu.disconnect()
            except Exception:
                log.exception("直播间连接失败")
            finally:
                with self._retry_lock:
                    if generation != self._attempt_generation:
                        db.close_conn()
                        return
                    self._reload_pending = False
                    reload_requested = getattr(self, "_reload_requested", False)
                    self._reload_requested = False
                try:
                    cfg = load_config()
                    target = cfg.get("room_id") if cfg.get("blive_source") == "room" else cfg.get("room_code")
                    if target and not self.live_client.is_connected:
                        self._schedule_retry()
                except Exception:
                    log.exception("更新重连状态失败")
                db.close_conn()  # 回收本线程的 SQLite 连接
                if reload_requested:
                    self.reload_config_in_background()
        threading.Thread(target=run, daemon=True, name="blive-reload").start()
        return True

    def heartbeat_loop(self):
        # API 心跳（10s）：openlive 互动心跳；双通道断开时按 30s 周期尝试重连（降低失败日志频率）
        while True:
            time.sleep(10)
            try:
                if self.blive.is_connected:
                    game_id = (self.blive.info.get("data") or {}).get("game_info", {}).get("game_id")
                    if game_id:
                        from app.blive import heartbeat_interactive_play
                        r = heartbeat_interactive_play(game_id)
                        if r.get("code") != 0:
                            log.warning("互动长连异常 %s", r)
                            self.blive.disconnect()
                            self.reload_config_in_background()
                    continue
                if self.danmu.is_connected:
                    continue
                # 未连接：按 30s 周期尝试（仅当配置了房间身份码或房间号，避免无配置时高频刷日志）
                cfg = load_config()
                if (cfg.get("room_code") and openlive_credentials_configured()) or str(cfg.get("room_id") or "").strip():
                    with self._retry_lock:
                        if not self._reload_pending:
                            self._schedule_retry()
            except Exception:
                pass

    def start_services(self):
        # 启动隔离的管理 API 与可配置的舞台服务，并同步返回实际端口。
        #
        # 管理 GUI 必须只连接本实例的 loopback 服务，因此管理端口始终由系统分配。
        # OBS 舞台则保留用户配置的端口；冲突时按既有避让规则选取实际可用端口。
        # 两个 HTTP 服务器共享同一 Flask 应用与进程内业务状态，不会复制队列或直播连接。
        from app.api import create_app
        from werkzeug.serving import make_server

        # 登录会话独立于舞台主题；启动时恢复，失效时用户仍可在“直播间”主动退出或重新扫码。
        saved_login = load_room_login_cookies()
        if saved_login:
            self.danmu.set_login_cookies(saved_login, persistent=True)
        app = create_app(FRONTEND_DIR, self, version=APP_VERSION)
        threading.Thread(target=self.heartbeat_loop, daemon=True, name="api-heartbeat").start()
        self.reload_config_in_background()

        # 管理端完全交给系统挑选一个仅本机可访问的端口。它不会与 OBS 的用户可见舞台地址竞争，也不会因为另一份客户端使用 32768 而连接到错误实例。
        try:
            management_server = make_server("127.0.0.1", 0, app, threaded=True)
        except OSError as exc:
            log.error("启动本机管理服务失败：%s", exc)
            return None

        # 舞台端口占用时自动避让（+1234 序列，最多 6 次；仍失败则扫描空闲端口）。
        # Windows 下 SO_REUSEADDR 可能让 make_server 在端口被占时"假绑定成功"，所以必须保留普通 socket 的真实 bind 预检。
        port = self.requested_stage_port
        stage_server = None
        while True:
            if find_free_port(port) != port:
                port = self._avoid_port(port)
                if port is None:
                    log.error("启动舞台服务错误：无可用端口")
                    management_server.server_close()
                    return None
                continue
            try:
                stage_server = make_server("0.0.0.0", port, app, threaded=True)
            except OSError:
                port = self._avoid_port(port)
                if port is None:
                    log.error("启动舞台服务错误（多次重试失败）")
                    management_server.server_close()
                    return None
                continue
            break

        self.management_port = int(management_server.server_port)
        self.stage_port = int(port)
        self._servers = [management_server, stage_server]
        update_lock_ports(self.management_port, self.stage_port)
        for name, server in (("management-api", management_server), ("stage-web", stage_server)):
            thread = threading.Thread(target=server.serve_forever, daemon=True, name=name)
            thread.start()
            self._server_threads.append(thread)
        log.info("管理 API 运行于 http://127.0.0.1:%d", self.management_port)
        log.info("OBS 舞台运行于 http://0.0.0.0:%d/stage", self.stage_port)
        return ServicePorts(management=self.management_port, stage=self.stage_port)

    def wait_for_services(self):
        # 无 GUI 模式下保持进程存活，直到收到 Ctrl+C 等终止信号。
        while any(thread.is_alive() for thread in self._server_threads):
            time.sleep(0.5)

    def stop_services(self):
        with self._retry_lock:
            self._connection_stopped = True
            if self._retry_timer:
                self._retry_timer.cancel()
                self._retry_timer = None
            self._retry_at = 0.0
        self.danmu.disconnect()
        self.blive.disconnect()
        # 正常关闭时释放两个监听端口，避免遗留服务影响下一次启动。
        servers, self._servers = self._servers, []
        for server in servers:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        self._server_threads = []
        cfg = load_config()
        self._openlive_credentials = (
            str(cfg.get("openlive_app_id") or "").strip(),
            str(cfg.get("openlive_access_key_id") or "").strip(),
            str(cfg.get("openlive_access_key_secret") or "").strip(),
        )
        configure_openlive_credentials(*self._openlive_credentials)

    def _avoid_port(self, port):
        # 端口避让：按 +1234 序列找空闲端口，序列用尽则扫描。返回新端口或 None。
        owner = check_port_owner(port)
        if owner:
            hint = "（疑似残留的 python 进程）" if "python" in owner.get("name", "").lower() else ""
            log.warning("舞台端口 %d 被进程 %s(PID %d) 占用%s，执行端口避让", port, owner.get("name"), owner.get("pid"), hint)
        else:
            log.warning("舞台端口 %d 被占用，执行端口避让", port)
        # 端口占用时按 +1234 序列避让，序列用尽后再扫描空闲端口。
        for i in range(1, 7):
            candidate = port + 1234 * i
            if candidate > 65535:
                break
            if find_free_port(candidate) == candidate:
                log.warning("避让至端口 %d", candidate)
                return candidate
        # 兜底：从当前端口起扫描空闲
        free = find_free_port(port + 1)
        if free:
            log.warning("避让序列用尽，改用空闲端口 %d", free)
            return free
        return None


LOCK_PATH = os.path.join(db.DATA_DIR, "instance.lock")
INFO_PATH = os.path.join(db.DATA_DIR, "instance.json")
_LOCK_FD = None  # 持有锁的文件描述符（进程生命周期持有）


def check_port_owner(port):
    # 检测端口被哪个进程占用（Windows：netstat + tasklist）。返回 {pid, name} 或 None
    try:
        import subprocess
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True, timeout=8, creationflags=flags).stdout
        pid = None
        for line in out.splitlines():
            if f":{port} " in line and "LISTENING" in line.upper():
                parts = line.split()
                if parts:
                    pid = parts[-1]
                    break
        if not pid or not pid.isdigit():
            return None
        out2 = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                              capture_output=True, text=True, timeout=8, creationflags=flags).stdout
        name = out2.strip().split('","')[0].strip('"') if out2.strip() else "?"
        return {"pid": int(pid), "name": name}
    except Exception:
        return None


def find_free_port(start_port):
    # 从 start_port 起扫描空闲端口（避让序列用尽时兜底）
    for p in range(start_port, 65536):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("0.0.0.0", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    return None


def acquire_single_instance(stage_port):
    # 单实例锁：返回 True=本实例持有；False=已有实例在运行。
    #
    # msvcrt 文件锁在进程退出/句柄关闭时由 OS 自动释放，故不存在陈旧锁，直接以锁占有判定。
    # 锁文件仅作锁用途；实例信息（PID/端口/启动时间）写入独立的 instance.json 供任意进程读取。
    global _LOCK_FD
    try:
        os.makedirs(db.DATA_DIR, exist_ok=True)
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o644)
        import msvcrt
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            os.close(fd)
            return False  # 锁被持有 = 已有实例
        _LOCK_FD = fd
        write_lock_info(stage_port=stage_port)
        return True
    except Exception:
        return True  # 锁不可用时放行（不阻断启动）


def release_single_instance():
    # 正常退出时释放文件锁，并只删除本进程写入的实例记录。
    global _LOCK_FD
    # instance.json 只是一份运行状态，不应在正常关闭后误报“上次运行残留”。
    try:
        info = read_lock_info()
        if info and int(info.get("pid") or -1) == os.getpid() and os.path.exists(INFO_PATH):
            os.remove(INFO_PATH)
    except Exception:
        pass
    fd, _LOCK_FD = _LOCK_FD, None
    if fd is None:
        return
    try:
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except Exception:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def write_lock_info(stage_port=None, management_port=None):
    # 写入实例信息（无锁文件，任何进程可读）
    try:
        with open(INFO_PATH, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "management_port": management_port,
                       "stage_port": stage_port,
                       "start_time": time.strftime("%Y-%m-%d %H:%M:%S")}, f, ensure_ascii=False)
    except Exception:
        pass


def read_lock_info():
    # 读取实例信息（用于定位已有实例端口/残留检测）；无信息返回 None
    try:
        with open(INFO_PATH, encoding="utf-8") as f:
            info = json.load(f)
        return info if isinstance(info, dict) else None
    except Exception:
        return None


def update_lock_ports(management_port, stage_port):
    # 绑定成功后记录本实例实际端口，供诊断与同目录二次启动定位。
    try:
        info = read_lock_info() or {}
        info["management_port"] = management_port
        info["stage_port"] = stage_port
        with open(INFO_PATH, "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False)
    except Exception:
        pass


def focus_existing_gui(pid):
    # 尽力把同目录已运行实例的桌面窗口恢复并置前（Windows）。
    if sys.platform != "win32" or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @callback_type
        def each_window(hwnd, _lparam):
            window_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
            if (window_pid.value == pid and user32.IsWindowVisible(hwnd)
                    and user32.GetWindow(hwnd, 4) == 0):  # GW_OWNER=4，只选主窗口
                found.append(hwnd)
                return False
            return True

        user32.EnumWindows(each_window, 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        return bool(user32.SetForegroundWindow(hwnd)) or True
    except Exception:
        return False


def notify_existing_instance(info):
    # 明确拒绝同目录第二实例，并通知用户是否已成功唤起原窗口。
    pid = info.get("pid") if isinstance(info, dict) else None
    focused = focus_existing_gui(pid)
    text = "此目录的点歌姬已经在运行，不能重复启动。"
    text += "\n已切换到已启动的管理窗口。" if focused else "\n请在任务栏中查看已启动的管理窗口。"
    log.warning(text.replace("\n", " "))
    print(text)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, "点歌姬", 0x30)
        except Exception:
            pass


def get_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("223.5.5.5", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def run_gui(management_port, stage_port):
    # PySide6 桌面 GUI。import 全部放在函数内，保证 --no-gui 无显示环境也能运行；
    # 启动失败时回退打印日志，Web 线程继续运行。
    try:
        from PySide6.QtWidgets import QApplication
        from gui.main_window import MainWindow
    except Exception:
        log.exception("GUI 启动失败（PySide6 不可用或初始化异常），仅运行 Web 服务")
        print("GUI 启动失败：PySide6 不可用。已回退为仅 Web 服务模式，"
              "请通过浏览器访问 http://127.0.0.1:%d/stage" % stage_port)
        return False
    try:
        app = QApplication.instance() or QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(True)
        win = MainWindow(management_port, stage_port)
        win.show()
        app.exec()
        return True
    except Exception:
        log.exception("GUI 运行异常退出，仅运行 Web 服务")
        print("GUI 运行异常退出，已回退为仅 Web 服务模式，"
              "请通过浏览器访问 http://127.0.0.1:%d/stage" % stage_port)
        return False


def main():
    parser = argparse.ArgumentParser(description="点歌姬")
    parser.add_argument("--port", type=int, default=None,
                        help="本次启动使用的 OBS 舞台端口；省略时读取“直播间”的舞台端口设置")
    parser.add_argument("--no-gui", action="store_true", help="不显示桌面壳窗口")
    parser.add_argument("--system-deps", action="store_true",
                        help="跳过项目 vendor/，只使用已按 requirements.txt 安装的环境依赖")
    args = parser.parse_args()
    if getattr(sys, "frozen", False):
        log.info("依赖来源：单文件内置运行环境")
    elif _USING_BUNDLED_DEPS:
        log.info("依赖来源：项目内置 vendor/")
    else:
        log.info("依赖来源：当前 Python 环境（vendor/ 已跳过或不存在）")
    if _legacy_migration.get("migrated"):
        log.info("已将旧运行数据复制到 config/（数据库及：%s）",
                 "、".join(_legacy_migration.get("assets") or []) or "无附加目录")
    elif _legacy_migration.get("reason") == "error":
        log.warning("未能自动迁移旧运行数据：%s", _legacy_migration.get("error"))
    # StageApp 构造时即读取配置，指定端口与默认启动均须先建表，服务启动时无需重复迁移。
    db.init_db()
    if args.port is None:
        try:
            args.port = int(load_config().get("stage_port", 32768) or 32768)
        except Exception:
            log.exception("读取本地服务端口失败，使用默认端口 32768")
            args.port = 32768
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1 到 65535 之间")

    # 先读旧实例记录（acquire 会覆盖写入自己的记录，须在 acquire 前读取以做残留检测）
    old_info = read_lock_info()

    if not acquire_single_instance(args.port):
        notify_existing_instance(read_lock_info() or {})
        return
    # 无论 GUI 正常关闭、--no-gui 服务结束或启动过程抛异常，都清理本实例记录。
    atexit.register(release_single_instance)

    # 残留检测：锁可用（无存活实例）但旧记录存在 → 上次异常退出；端口被 python 占用 → 提示疑似残留
    if old_info and old_info.get("pid") != os.getpid():
        log.info("检测到上次运行残留：PID=%s 启动于 %s（进程已不在；若属异常退出可忽略，端口冲突将自动避让）",
                 old_info.get("pid"), old_info.get("start_time"))
        print(f"检测到上次运行残留记录（PID {old_info.get('pid')}，进程已不在），可忽略")
    owner = check_port_owner(args.port)
    if owner and "python" in owner.get("name", "").lower():
        log.warning("舞台端口 %d 被 python 进程 PID %d 占用；将自动避让至其他端口。"
                    "如需复用原端口，可在任务管理器中结束该进程", args.port, owner.get("pid"))

    app = StageApp(stage_port=args.port)
    ports = app.start_services()
    if ports is None:
        release_single_instance()
        return
    try:
        if args.no_gui:
            app.wait_for_services()
        else:
            if run_gui(ports.management, ports.stage) is False:
                app.wait_for_services()
    except KeyboardInterrupt:
        pass
    except Exception:
        log.exception("运行时异常退出")
    finally:
        app.stop_services()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("程序启动或运行失败")
        raise
