/* 点歌姬前端 API 层：REST + ETag 条件轮询 + SSE 事件流。 */
const Api = (() => {
  let etagCache = {}; // url -> etag

  // 全局错误上报：网络失败 / 5xx 时跳转错误页。
  function reportError(msg) {
    window.__stage_error = msg;
    window.dispatchEvent(new CustomEvent("api-error", { detail: msg }));
  }

  async function request(method, url, body, opts = {}) {
    if (opts.params) {
      const qs = new URLSearchParams();
      for (const [k, v] of Object.entries(opts.params)) {
        if (v !== undefined && v !== null && v !== "") qs.set(k, v);
      }
      const q = qs.toString();
      if (q) url += (url.includes("?") ? "&" : "?") + q;
    }
    const headers = { "Content-Type": "application/json" };
    if (method === "GET" && etagCache[url] && opts.etag !== false) {
      headers["X-Json-Cache"] = etagCache[url];
    }
    let timeout = null;
    let timedOut = false;
    let signal = opts.signal;
    // 保留原生超时路径；缺少静态 timeout API 时用可清理的控制器兼容请求和响应体读取。
    if (!signal) {
      if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
        signal = AbortSignal.timeout(15000);
      } else {
        const controller = new AbortController();
        signal = controller.signal;
        timeout = setTimeout(() => { timedOut = true; controller.abort(); }, 15000);
      }
    }
    try {
      let resp;
      try {
        resp = await fetch(url, {
          method,
          headers,
          cache: opts.etag === false ? "no-store" : "default",
          body: body !== undefined ? JSON.stringify(body) : undefined,
          signal,
        });
      } catch (e) {
        const msg = timedOut || e.name === "TimeoutError" ? "请求超时，请检查网络" : "网络错误，请确认主程序窗口是否保持开启";
        if (!opts.silent) reportError(msg);
        throw new Error(msg);
      }
      if (resp.status === 304) return null; // 未变化
      if (resp.status === 200) {
        const etag = resp.headers.get("X-Json-Cache");
        if (etag) etagCache[url] = etag;
        const ct = resp.headers.get("Content-Type") || "";
        if (ct.includes("json")) return await resp.json();
        return resp;
      }
      let msg = `HTTP ${resp.status}`;
      try {
        const j = await resp.json();
        if (j && j.message) msg = j.message;
      } catch (e) { /* ignore */ }
      if (resp.status >= 500 && !opts.silent) reportError(msg);
      const err = new Error(msg);
      err.status = resp.status;
      throw err;
    } finally {
      if (timeout !== null) clearTimeout(timeout);
    }
  }

  const get = (url, opts) => request("GET", url, undefined, opts || {});
  const post = (url, body, opts) => request("POST", url, body, opts || {});
  const patch = (url, body) => request("PATCH", url, body);
  const del = (url, opts) => request("DELETE", url, undefined, opts || {});

  // 清空 ETag 缓存（页面切换时调用，确保新页面首次请求拿到完整数据而非 304）
  function clearCache() {
    etagCache = {};
  }

  // 本地偏好持久化：排序方式、删除确认和预览状态等。
  const Store = {
    get(k, d) {
      try {
        const v = localStorage.getItem("stage:" + k);
        return v == null ? d : JSON.parse(v);
      } catch (e) { return d; }
    },
    set(k, v) {
      try { localStorage.setItem("stage:" + k, JSON.stringify(v)); } catch (e) { /* ignore */ }
    },
  };

  function eventStream(onEvent, onError) {
    let es;
    let stopped = false;
    let timer = null;
    function connect() {
      if (stopped) return;
      es = new EventSource("/api/event");
      es.addEventListener("quest", (e) => {
        try { onEvent(JSON.parse(e.data)); } catch (err) { /* ignore */ }
      });
      es.onerror = () => {
        es.close();
        if (stopped) return;
        clearTimeout(timer);
        timer = setTimeout(connect, 3000); // 断线 3 秒后重连。
      };
    }
    connect();
    return () => { stopped = true; clearTimeout(timer); if (es) es.close(); };
  }

  return { get, post, patch, del, clearCache, eventStream, request, Store };
})();
