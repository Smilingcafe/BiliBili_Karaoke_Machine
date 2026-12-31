# HTTP API 客户端：所有请求经 QThreadPool 后台线程执行，结果/错误回主线程回调；
# SSE /api/event 由独立守护线程读取，经 Qt 信号转发，断线 3s 重连。
import itertools
import json
import threading
import time

import requests
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

TIMEOUT = 5.0
TIMEOUT_FILE = 60.0
NETWORK_ERR = "网络错误，请确认主程序窗口是否保持开启"


class ApiError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.message = message or "请求失败"
        self.status = status

    def __str__(self):
        return self.message


class _Signals(QObject):
    done = Signal(int, object)
    error = Signal(int, object)


class _Task(QRunnable):
    def __init__(self, job_id, fn, signals):
        super().__init__()
        self.job_id = job_id
        self.fn = fn
        self.signals = signals

    def run(self):
        try:
            try:
                result = self.fn()
            except ApiError as e:
                self.signals.error.emit(self.job_id, e)
                return
            except requests.RequestException:
                self.signals.error.emit(self.job_id, ApiError(NETWORK_ERR))
                return
            except Exception as e:  # noqa: BLE001
                self.signals.error.emit(self.job_id, ApiError("请求异常：%s" % e))
                return
            self.signals.done.emit(self.job_id, result)
        except RuntimeError:
            pass  # 信号宿主已销毁（窗口关闭竞态），静默丢弃


class ApiClient(QObject):
    # 线程安全 HTTP 客户端。on_result(result, error) 回调一律在主线程执行。
    quest_event = Signal(dict)   # SSE 点歌结果事件
    stream_status = Signal(bool)  # SSE 连接状态

    def __init__(self, port, parent=None):
        super().__init__(parent)
        self.port = port
        self.base = "http://127.0.0.1:%d" % port
        self._pool = QThreadPool.globalInstance()
        self._signals = _Signals(self)  # 挂父对象，C++ 生命周期由 ApiClient 持有
        self._signals.done.connect(self._on_done)
        self._signals.error.connect(self._on_error)
        self._callbacks = {}
        self._lock = threading.Lock()
        self._cfg_txn_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._sse_thread = None
        self._sse_alive = False
        self._sse_resp = None
        self._closing = False

    # ---- 任务派发 ----
    def _submit(self, fn, on_result):
        if self._closing:
            return None
        job = next(self._ids)
        with self._lock:
            self._callbacks[job] = on_result
        self._pool.start(_Task(job, fn, self._signals))
        return job

    def _on_done(self, job, result):
        cb = self._callbacks.pop(job, None)
        if cb:
            try:
                cb(result, None)
            except Exception:
                pass

    def _on_error(self, job, err):
        cb = self._callbacks.pop(job, None)
        if cb:
            try:
                cb(None, err)
            except Exception:
                pass

    # ---- 响应处理 ----
    @staticmethod
    def _handle(r):
        if r.status_code == 200:
            ct = r.headers.get("Content-Type") or ""
            if "json" in ct:
                try:
                    result = r.json()
                except ValueError as exc:
                    raise ApiError("服务响应不是有效的 JSON", r.status_code) from exc
                if not isinstance(result, (dict, list)):
                    raise ApiError("服务响应格式无效", r.status_code)
                return result
            return r.content
        try:
            msg = ((r.json() or {}).get("message")) or ("HTTP %d" % r.status_code)
        except Exception:
            msg = "HTTP %d" % r.status_code
        raise ApiError(msg, r.status_code)

    # ---- 通用方法（回调 (result, error)）----
    def get(self, path, params=None, on_result=None, timeout=TIMEOUT):
        def fn():
            r = requests.get(self.base + path, params=params, timeout=timeout)
            return self._handle(r)
        return self._submit(fn, on_result)

    def post(self, path, body=None, on_result=None, timeout=TIMEOUT):
        def fn():
            r = requests.post(self.base + path, json=body, timeout=timeout)
            return self._handle(r)
        return self._submit(fn, on_result)

    def patch(self, path, body=None, on_result=None, timeout=TIMEOUT):
        def fn():
            r = requests.patch(self.base + path, json=body, timeout=timeout)
            return self._handle(r)
        return self._submit(fn, on_result)

    def delete(self, path, params=None, on_result=None, timeout=TIMEOUT):
        def fn():
            r = requests.delete(self.base + path, params=params, timeout=timeout)
            return self._handle(r)
        return self._submit(fn, on_result)

    def upload(self, path, filename, data, on_result=None):
        def fn():
            r = requests.post(self.base + path, files={"file": (filename, data)},
                              timeout=TIMEOUT_FILE)
            return self._handle(r)
        return self._submit(fn, on_result)

    def download(self, path, body=None, method="GET", on_result=None):
        def fn():
            if method == "POST":
                r = requests.post(self.base + path, json=body, timeout=TIMEOUT_FILE)
            else:
                r = requests.get(self.base + path, timeout=TIMEOUT_FILE)
            return self._handle(r)
        return self._submit(fn, on_result)

    def update_config(self, mutate, on_result=None):
        # 配置读-改-写事务（串行化）：先拉取服务端最新配置，套用 mutate（纯 dict修改，在工作线程执行），再整体写回。多个页面的并发配置写入不会互相覆盖。
        # 回调收到 POST 返回的保存后配置。
        def fn():
            with self._cfg_txn_lock:
                r = requests.get(self.base + "/api/config", timeout=TIMEOUT)
                cfg = self._handle(r)["config"]
                mutate(cfg)
                r2 = requests.post(self.base + "/api/config", json={"config": cfg},
                                   timeout=TIMEOUT)
                return self._handle(r2)
        return self._submit(fn, on_result)

    # ---- SSE 事件流 ----
    def start_sse(self):
        if self._closing:
            return
        if self._sse_thread and self._sse_thread.is_alive():
            return
        self._sse_alive = True
        self._sse_thread = threading.Thread(target=self._sse_loop, daemon=True, name="gui-sse")
        self._sse_thread.start()

    def stop_sse(self):
        # 非阻塞地请求 SSE 线程退出。
        #
        # 不从 GUI 主线程调用 Response.close()：requests 正在 iter_lines() 读取时，跨线程关闭 socket 在 Windows 上可能等待底层 I/O 锁，从而卡住右上角关闭按钮。
        # 服务端保活包和有限读超时会让守护线程自行在短时间内退出。
        self._sse_alive = False

    def shutdown(self):
        # 窗口销毁前的非阻塞清理；不等待网络线程或线程池。
        self._closing = True
        self.stop_sse()
        with self._lock:
            self._callbacks.clear()

    def _sse_loop(self):
        while self._sse_alive:
            r = None
            try:
                r = requests.get(self.base + "/api/event", stream=True,
                                 timeout=(3, 5), headers={"Accept": "text/event-stream"})
                if r.status_code != 200:
                    r.close()
                    raise ApiError("SSE HTTP %d" % r.status_code)
                self._sse_resp = r
                try:
                    self.stream_status.emit(True)
                except RuntimeError:
                    return
                # 事件/保活包都很短；按字节迭代可立即处理保活并看到 _sse_alive，避免 requests 默认 512B 缓冲把关闭信号滞留到下一次大块读取。
                for raw in r.iter_lines(chunk_size=1, decode_unicode=True):
                    if not self._sse_alive:
                        return
                    if not raw or not raw.startswith("data:"):
                        continue
                    payload = raw[5:].strip()
                    if not payload:
                        continue
                    try:
                        self.quest_event.emit(json.loads(payload))
                    except RuntimeError:
                        return
                    except Exception:
                        pass
            except Exception:
                if not self._sse_alive:
                    return
                try:
                    self.stream_status.emit(False)
                except RuntimeError:
                    return
            finally:
                self._sse_resp = None
                if r is not None:
                    try:
                        r.close()  # 仅由读取它的 SSE 线程关闭，避免跨线程 I/O 锁竞争
                    except Exception:
                        pass
            if not self._sse_alive:
                return
            time.sleep(3)  # 断线 3s 重连
