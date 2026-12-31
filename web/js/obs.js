/* 点歌姬 OBS 浏览器源页（/stage 舞台）—— 从管理 SPA 拆出的自包含脚本
   DOM 结构：.stage-* / .stage-recent-* 类 + data 属性 + CSS 变量
   发布级优化：无闪烁主题切换 / 轮询降频 / 状态规则条分层固定 / 置顶置低独立区 / 独立公告栏 */
const Obs = (() => {
  function el(html) {
    const t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstChild;
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }
  function toast(msg, type = "") {
    let wrap = document.querySelector(".toast-wrap");
    if (!wrap) { wrap = document.createElement("div"); wrap.className = "toast-wrap"; document.body.appendChild(wrap); }
    const t = document.createElement("div");
    t.className = "toast " + type;
    t.textContent = msg;
    wrap.appendChild(t);
    while (wrap.children.length > 5) wrap.firstElementChild.remove();  // 堆叠上限：超 5 条移除最旧
    setTimeout(() => t.remove(), 3000);
  }

  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

  // 读取 CSS transition / animation 正在进行时的实际视觉位移，而不是 style 中的
  // 目标值。窗口缩放前靠它保存“刚刚滚出可视区的内容位置”。
  function translateOf(node) {
    if (!node || !node.isConnected) return { x: 0, y: 0 };
    const value = getComputedStyle(node).transform;
    if (!value || value === "none") return { x: 0, y: 0 };
    try {
      const matrix = new DOMMatrixReadOnly(value);
      return { x: matrix.m41 || 0, y: matrix.m42 || 0 };
    } catch (_) {
      const values = value.match(/matrix(?:3d)?\(([^)]+)\)/);
      if (!values) return { x: 0, y: 0 };
      const parts = values[1].split(",").map(Number);
      return values[0].startsWith("matrix3d")
        ? { x: parts[12] || 0, y: parts[13] || 0 }
        : { x: parts[4] || 0, y: parts[5] || 0 };
    }
  }

  // 直播姬内置浏览器对“transform 中的超长列表 + clip-path 合成层”存在漏绘：DOM
  // 已布局，但中间行直到靠近边缘才被栅格化。普通队列仍用 relative top；长列表
  // 的虚拟轨道只包含可见行与缓冲行，可安全使用短 transform 合成层来避免每帧布局。
  function queueVerticalOffsetOf(track) {
    const value = Number(track && track._queueVerticalOffset);
    return Number.isFinite(value) ? value : translateOf(track).y;
  }
  function setQueueVerticalOffset(track, offset) {
    if (!track) return;
    const value = Number.isFinite(Number(offset)) ? Number(offset) : 0;
    track._queueVerticalOffset = value;
    track.style.top = `${Math.round(value * 100) / 100}px`;
  }
  function resetQueueVerticalOffset(track) {
    if (!track) return;
    track._queueVerticalOffset = 0;
    track.style.transition = "none";
    track.style.transform = "none";
    track.style.top = "0px";
    track.style.willChange = "";
  }

  // 直播姬的 Chromium 对“overflow 裁切 + 很长的相对定位轨道”会错误丢弃
  // 远离首屏的图层，表现为列表滚至中段后末尾出现一大片空白。不要每帧重绘全表：
  // 先以完整节点测一次真实几何，再把轨道替换为仅覆盖当前可视区的小窗口。窗口仅
  // 越过相邻行时才更新 DOM，既保证后续条目被重新栅格化，也避免长列表的绘制压力。
  function queueTrackLayout(track) {
    const nodes = Array.from(track ? track.children : []);
    if (!track || !nodes.length) return null;
    const entries = nodes.map((node, index) => {
      const next = nodes[index + 1];
      const marginBottom = parseFloat(getComputedStyle(node).marginBottom) || 0;
      const top = node.offsetTop;
      const height = node.offsetHeight;
      return {
        html: node.outerHTML,
        top,
        height,
        // 下一节点的起点包含行间距；末条用实际底边和 margin 兜底。
        bottom: next ? next.offsetTop : top + height + marginBottom,
      };
    });
    const last = entries[entries.length - 1];
    const height = Math.max(track.scrollHeight, last.bottom);
    return { entries, height: Math.max(1, height) };
  }

  // 用窗口的 CSS 盒模型标定 rect 坐标比例，兼容包含或不包含 CSS zoom 的内核，避免重复缩放终点和恢复位置。
  function queueViewportGeometry(list) {
    const rect = list && list.getBoundingClientRect ? list.getBoundingClientRect() : null;
    const style = list ? getComputedStyle(list) : null;
    const borders = style ? (parseFloat(style.borderTopWidth) || 0) + (parseFloat(style.borderBottomWidth) || 0) : 0;
    const padding = style ? (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0) : 0;
    const cssHeight = style ? parseFloat(style.height) : NaN;
    const borderHeight = Number.isFinite(cssHeight)
      ? cssHeight + (style.boxSizing === "border-box" ? 0 : padding + borders)
      : Number(list && list.offsetHeight) || Number(list && list.clientHeight) + borders || 0;
    const scale = rect && rect.height > 0 && borderHeight > 0 ? rect.height / borderHeight : 1;
    return { rect, scale, height: Math.max(1, borderHeight - borders) };
  }

  function queueViewportHeight(track, list) {
    return queueViewportGeometry(list).height;
  }

  function createQueueViewportRenderer(track, list, layout, repeat, onWindowChanged, onBeforeRowRemove = null) {
    if (!track || !list || !layout || !layout.entries.length) return null;
    const cycleHeight = layout.height;
    const cycleCount = repeat ? 2 : 1;
    const totalHeight = cycleHeight * cycleCount;
    let renderedRange = null;
    let lastViewportHeight = 0;
    let cachedViewportHeight = null;
    let cachedScale = null;
    const stageRoot = track.closest(".stage-root");
    const invalidateViewport = () => { cachedViewportHeight = null; };
    // 虚拟窗口的逻辑锚点。轨道不再承载整个列表的长位移：锚点只在越过一行
    // 时更新，实际 CSS top 因而始终小于一行高度，规避直播姬裁掉长轨道下半段的
    // 绝对定位子项。
    let originOffset = 0;
    const rowNodes = new Map();
    // 首次虚拟化清理测量用的整表节点，后续窗口更新保留重叠行及其横向动画。
    track.querySelectorAll(".stage-song-list-item-song-name-track, .stage-song-list-item-user-name-track")
      .forEach(stopSongNameScroll);
    track.innerHTML = "";
    const renderAt = (offset) => {
      const scale = Number(stageRoot && stageRoot.dataset.nativeScale) || 1;
      // 尺寸由舞台的 ResizeObserver、配置更新及窗口缩放失效；普通滚动帧不读取布局。
      // 缺少 ResizeObserver 的内核继续逐帧测量，保留兼容路径。
      if (cachedViewportHeight == null || cachedScale !== scale || typeof ResizeObserver === "undefined") {
        cachedViewportHeight = queueViewportHeight(track, list);
        cachedScale = scale;
      }
      const viewportHeight = cachedViewportHeight;
      const position = Math.max(0, Number(offset) || 0);
      // 直播姬会在载入源、调整画布以及显示/隐藏周边组件后延迟更新实际可视高度。
      // 向前多预渲染半个窗口（上侧保持较小缓冲），即使这一帧拿到的是旧高度，
      // 仍不会在下沿露出舞台背景；最多额外保留约十行，远小于常驻整个长列表。
      const backBuffer = Math.max(72, Math.min(192, viewportHeight * 0.2));
      const forwardBuffer = Math.max(160, Math.min(420, viewportHeight * 0.55));
      // 普通滚动帧只应更新短轨道的合成层位移。只有即将离开已经渲染的缓冲窗口，或
      // 可视区高度变更时，才扫描列表并重建小窗口；长列表由此不会在每帧进行
      // 全表遍历/字符串拼接，直播姬内核可以稳定接近 30fps。
      const viewportChanged = Math.abs(viewportHeight - lastViewportHeight) > 1;
      const needsWindow = !renderedRange || viewportChanged
        || (renderedRange.from > 0 && position < renderedRange.from + backBuffer * 0.45)
        || (renderedRange.to < totalHeight
          && position + viewportHeight > renderedRange.to - forwardBuffer * 0.45);
      let addedNodes = null;
      if (needsWindow) {
        addedNodes = [];
        const from = Math.max(0, position - backBuffer);
        const to = Math.min(totalHeight, position + viewportHeight + forwardBuffer);
        const rows = [];
        for (let copy = 0; copy < cycleCount; copy += 1) {
          const base = copy * cycleHeight;
          for (let index = 0; index < layout.entries.length; index += 1) {
            const entry = layout.entries[index];
            const rowTop = base + entry.top;
            const rowBottom = base + entry.bottom;
            if (rowBottom < from || rowTop > to) continue;
            rows.push({ index, copy, top: rowTop, entry });
          }
        }
        originOffset = position;
        renderedRange = { from, to };
        lastViewportHeight = viewportHeight;
        // 按循环副本和行号复用重叠节点，避免窗口跨行时重启动画或先绘制其终点。
        const visibleKeys = new Set(rows.map((row) => `${row.copy}:${row.index}`));
        rowNodes.forEach((node, key) => {
          if (visibleKeys.has(key)) return;
          if (typeof onBeforeRowRemove === "function") onBeforeRowRemove(node);
          node.querySelectorAll(".stage-song-list-item-song-name-track, .stage-song-list-item-user-name-track")
            .forEach(stopSongNameScroll);
          node.remove();
          rowNodes.delete(key);
        });
        let cursor = track.firstElementChild;
        rows.forEach((row) => {
          const key = `${row.copy}:${row.index}`;
          let node = rowNodes.get(key);
          if (!node) {
            node = document.createElement("div");
            node.className = "stage-song-list-virtual-row";
            node.dataset.stageScrollCopy = String(row.copy);
            node.style.height = `${row.entry.height}px`;
            node.innerHTML = row.entry.html;
            rowNodes.set(key, node);
            addedNodes.push(node);
          }
          node.style.top = `${row.top - originOffset}px`;
          if (node !== cursor) track.insertBefore(node, cursor);
          cursor = node.nextElementSibling;
        });
      }
      // 外层 list 已是固定的裁切窗口；短轨道的高度只需覆盖这一窗口。逻辑滚动
      // 位置仍保留在 track._queueVerticalOffset 供缩放恢复使用，视觉上只移动锚点
      // 与当前帧的差值（通常不足一行）。短轨道不会触发直播姬的长纹理漏绘问题，
      // 因此使用 translate3d 交给合成器，避免滚动时反复触发布局与绘制。
      if (viewportChanged || !lastViewportHeight) {
        track.style.height = `${Math.ceil(viewportHeight)}px`;
      }
      track._queueVerticalOffset = -position;
      track.style.top = "0px";
      track.style.willChange = "transform";
      track.style.transform = `translate3d(0, ${Math.round((originOffset - position) * 100) / 100}px, 0)`;
      // 新进入窗口的行必须在同一绘制帧完成测量和动画初始化，避免显示缓存的目标位移。
      if (needsWindow && typeof onWindowChanged === "function") {
        onWindowChanged(viewportChanged ? null : addedNodes);
      }
    };
    track.classList.add("stage-song-list-track-virtual");
    renderAt(0);
    return { cycleHeight, renderAt, invalidateViewport };
  }

  /* ================= 主题注入（无闪烁切换 + meta 缓存） =================
     新 link 先 append，等 link.onload（或 300ms 兜底）后再 remove 旧 link，
     消除“旧样式已移除、新样式未生效”空白帧导致的闪回。
     主题 meta（/api/theme?id=）含 options，仅主题变化时请求一次并缓存。 */
  function makeThemeApplier(host, linkId) {
    let lastLinkSig = null;
    let activeLink = document.getElementById(linkId);
    let pendingLink = null;
    let linkGeneration = 0;
    let meta = null;         // {id, options}
    let metaFor = null;      // meta 归属的主题 id + 修订号（"" = 无主题）
    let lastMetaSig = null;  // 最近一次 options 签名（变化时通知上层重渲）

    // 标题与公告属于主题快照；旧主题没有保存这些字段时自然回退到当前配置。
    const OPTION_KEYS = [];

    function optRaw(id) {
      if (meta && Array.isArray(meta.options)) {
        const o = meta.options.find((x) => x && x.id === id);
        if (o) return (o.default !== undefined ? o.default : o.value);
      }
      return undefined;
    }
    function optText(id) {
      const v = optRaw(id);
      return (v === undefined || v === null) ? "" : String(v).trim();
    }
    function optBool(id, dflt) {
      const v = optRaw(id);
      if (v === undefined || v === null || v === "") return dflt;
      if (v === true || v === 1 || v === "1" || v === "true") return true;
      if (v === false || v === 0 || v === "0" || v === "false") return false;
      return dflt;
    }
    function optSig() { return OPTION_KEYS.map((k) => String(optRaw(k) ?? "")).join("\u0001"); }

    function applyLink(cfg) {
      const themeId = (cfg && cfg.style_use_theme && cfg.style_theme_id) ? String(cfg.style_theme_id) : "";
      // 编辑器实时预览会复用一个临时主题 ID；把修订号纳入签名，才能在
      // ID 不变时重新加载刚写入的 CSS，而不是等保存或手动刷新浏览器源。
      const revision = (cfg && cfg.style_theme_revision) || 0;
      const sig = JSON.stringify([themeId, cfg && cfg.style_custom_font, revision]);
      if (sig === lastLinkSig) return;
      lastLinkSig = sig;
      const generation = ++linkGeneration;
      if (pendingLink && pendingLink.parentNode) pendingLink.remove();
      pendingLink = null;
      const old = activeLink;
      if (themeId) {
        const link = document.createElement("link");
        link.id = linkId;
        link.rel = "stylesheet";
        pendingLink = link;
        // 用户主题可在运行期间由编辑器修改；附带版本参数避免浏览器继续复用旧 CSS。
        link.href = `/theme/${encodeURIComponent(themeId)}/style.css?v=${encodeURIComponent(revision || Date.now())}`;
        let swapped = false;
        const swap = () => {
          if (swapped || generation !== linkGeneration || pendingLink !== link) return;
          swapped = true;
          if (old && old !== link && old.parentNode) old.remove();
          activeLink = link;
          pendingLink = null;
          window.dispatchEvent(new Event("stage-theme-ready"));
        };
        link.onload = swap;
        link.onerror = () => {
          if (link.parentNode) link.remove();
          if (generation === linkGeneration && pendingLink === link) {
            pendingLink = null;
            lastLinkSig = null;
          }
        };
        document.head.appendChild(link);
        // 仅在样式表确实可用时兜底切换；加载缓慢或失败不能移除仍可用的主题。
        setTimeout(() => { if (link.sheet) swap(); }, 300);
        host.dataset.theme = themeId;
      } else {
        if (old && old.parentNode) old.remove();
        activeLink = null;
        delete host.dataset.theme;
      }
      if (cfg) {
        host.style.setProperty("--custom-font-list",
          (cfg.style_custom_font || "").split(/[,，]/).map((f) => `"${f.trim()}"`).join(","));
      }
    }

    // 主题变化或编辑器实时预览的修订号变化时拉一次 meta（含 options）；这样标题、
    // 公告开关等 options 也会在保存前同步到舞台，不只刷新 CSS。
    function syncMeta(cfg, onChange) {
      const themeId = (cfg && cfg.style_use_theme && cfg.style_theme_id) ? String(cfg.style_theme_id) : "";
      const revision = (cfg && cfg.style_theme_revision) || 0;
      const metaKey = themeId ? `${themeId}@${revision}` : "";
      if (metaFor === metaKey) return;
      meta = null;
      metaFor = metaKey;
      const s = optSig();
      if (s !== lastMetaSig) { lastMetaSig = s; if (onChange) onChange(); }
      if (!themeId) return;
      Api.get("/api/theme", { params: { id: themeId }, etag: false })
        .then((m) => {
          if (metaFor !== metaKey) return;
          meta = (m && m.id === themeId) ? m : null;
          const s2 = optSig();
          if (s2 !== lastMetaSig) { lastMetaSig = s2; if (onChange) onChange(); }
        })
        .catch(() => { /* 主题 meta 拉取失败：保持默认 options，仅请求一次 */ });
    }

    return { applyLink, syncMeta, optText, optBool };
  }

  // 横向文字/单行内容滚动：一轮移动完成后停留，再在两份相同内容的交界处无缝复位。
  // 使用真实 DOM 边界而不是 scrollWidth / 2，避免 gap、margin 让循环距离失准。
  function stopHorizontalMarquee(track) {
    if (track && track._marqueeStop) track._marqueeStop();
  }
  function startHorizontalMarquee(track, firstCopyCount, duration, pause, direction = "left", resume = null) {
    if (!track || firstCopyCount < 1) return;
    const first = track.firstElementChild;
    const repeatStart = track.children[firstCopyCount];
    const distance = first && repeatStart ? (repeatStart.offsetLeft - first.offsetLeft) : 0;
    if (distance <= 1) { stopHorizontalMarquee(track); return; }
    const dur = Math.max(0.1, Number(duration) || 1);
    const wait = Math.max(0, Number(pause) || 0);
    const sig = `${firstCopyCount}|${distance}|${dur}|${wait}|${direction}`;
    if (!resume && track._marqueeSig === sig && track._marqueeStop) return;
    stopHorizontalMarquee(track);

    let stopped = false;
    let timer = null;
    let frame = null;
    const right = direction === "right";
    const startX = right ? -distance : 0;
    const endX = right ? 0 : -distance;
    const resumeProgress = resume && Number.isFinite(Number(resume.progress))
      ? clamp(Number(resume.progress), 0, 1) : null;
    let firstRun = true;
    const stop = () => {
      stopped = true;
      if (timer) { clearTimeout(timer); timer = null; }
      track.style.transition = "none";
      track.style.transform = "";
      if (track._marqueeStop === stop) {
        track._marqueeStop = null;
        track._marqueeSig = null;
        track._marqueeDistance = null;
        track._marqueeDirection = null;
      }
    };
    const run = () => {
      if (stopped || !track.isConnected) return;
      const from = firstRun && resumeProgress !== null ? -distance * resumeProgress : startX;
      const moveDuration = Math.max(0.01, dur * Math.abs(endX - from) / distance);
      firstRun = false;
      // 两份内容在这两个坐标视觉相同，复位不会闪回。
      track.style.transition = "none";
      track.style.transform = `translateX(${from}px)`;
      void track.offsetWidth;
      track.style.transition = `transform ${moveDuration}s linear`;
      track.style.transform = `translateX(${endX}px)`;
      timer = setTimeout(() => {
        if (stopped || !track.isConnected) return;
        // 保持终点 pause 秒，之后才开始下一轮。
        track.style.transition = "none";
        track.style.transform = `translateX(${endX}px)`;
        timer = setTimeout(run, Math.round(wait * 1000));
      }, Math.round(moveDuration * 1000) + 60);
    };
    track._marqueeSig = sig;
    track._marqueeStop = stop;
    track._marqueeDistance = distance;
    track._marqueeDirection = direction;
    run();
  }

  // 单份“卷轴”滚动：不复制文字，滚到一端后停留并回到起点重新开始。
  // 用于公告栏的非无缝模式，效果与队列逐段滚动一致。
  function stopReelTicker(track) {
    if (track && track._reelStop) track._reelStop();
  }
  function startReelTicker(track, distance, duration, pause, direction = "left", resume = null) {
    if (!track || distance <= 1) { stopReelTicker(track); return; }
    const dur = Math.max(0.1, Number(duration) || 1);
    const wait = Math.max(0, Number(pause) || 0);
    const sig = `${distance}|${dur}|${wait}|${direction}`;
    if (!resume && track._reelSig === sig && track._reelStop) return;
    stopReelTicker(track);
    let stopped = false;
    let timer = null;
    const resumeProgress = resume && Number.isFinite(Number(resume.progress))
      ? clamp(Number(resume.progress), 0, 1) : null;
    let firstRun = true;
    const stop = () => {
      stopped = true;
      if (timer) { clearTimeout(timer); timer = null; }
      track.style.transition = "none";
      track.style.transform = "";
      if (track._reelStop === stop) {
        track._reelStop = null;
        track._reelSig = null;
        track._reelDistance = null;
        track._reelDirection = null;
      }
    };
    const run = () => {
      if (stopped || !track.isConnected) return;
      const from = direction === "right" ? -distance : 0;
      const to = direction === "right" ? 0 : -distance;
      const current = firstRun && resumeProgress !== null ? -distance * resumeProgress : from;
      const moveDuration = Math.max(0.01, dur * Math.abs(to - current) / distance);
      firstRun = false;
      track.style.transition = "none";
      track.style.transform = `translateX(${current}px)`;
      void track.offsetWidth;
      track.style.transition = `transform ${moveDuration}s linear`;
      track.style.transform = `translateX(${to}px)`;
      timer = setTimeout(() => {
        if (stopped || !track.isConnected) return;
        timer = setTimeout(run, Math.round(wait * 1000));
      }, Math.round(moveDuration * 1000) + 60);
    };
    track._reelSig = sig;
    track._reelStop = stop;
    track._reelDistance = distance;
    track._reelDirection = direction;
    run();
  }

  // 垂直往复滚动：不复制列表，在起点与终点之间以固定像素速度线性移动。
  // “一首歌滚动时长”用于换算速度；circle pause 在顶部、底部均会停留。
  function stopVerticalPingPong(track) {
    if (track && track._verticalPingPongStop) track._verticalPingPongStop();
  }
  // B 规则：保持中段速度，用两段匀加减速增加总时长；短距离缩短加速段，确保不越界。
  function verticalMotion(distance, speed, ramp = 0) {
    const linear = distance / Math.max(0.001, speed);
    const a = Math.min(Math.max(0, Number(ramp) || 0), linear);
    const duration = linear + a;
    const at = (seconds) => {
      const t = clamp(seconds, 0, duration);
      if (!a) return Math.min(distance, t * speed);
      if (t < a) return speed * t * t / (2 * a);
      if (t > duration - a) return distance - speed * (duration - t) ** 2 / (2 * a);
      return speed * (t - a / 2);
    };
    const timeAt = (value) => {
      const x = clamp(value, 0, distance);
      if (!a) return x / speed;
      if (x < speed * a / 2) return Math.sqrt(2 * a * x / speed);
      if (x > distance - speed * a / 2) return duration - Math.sqrt(2 * a * (distance - x) / speed);
      return x / speed + a / 2;
    };
    return { duration, at, timeAt };
  }
  function startVerticalPingPong(track, distance, duration, pause, resume = null, onOffset = null, ramp = 0) {
    if (!track || distance <= 1) { stopVerticalPingPong(track); return; }
    const dur = Math.max(0.01, Number(duration) || 1);
    const wait = Math.max(0, Number(pause) || 0);
    const sig = `${Math.round(distance * 100) / 100}|${dur}|${wait}|${ramp}`;
    if (!resume && track._verticalPingPongSig === sig && track._verticalPingPongStop) return;
    stopVerticalPingPong(track);

    let stopped = false;
    let timer = null;
    let frame = null;
    let towardBottom = !(resume && resume.towardBottom === false);
    let offset = resume && Number.isFinite(resume.offset) ? clamp(resume.offset, 0, distance)
      : resume && Number.isFinite(Number(resume.progress))
      ? clamp(Number(resume.progress), 0, 1) * distance : 0;
    const speed = distance / dur;
    const motion = verticalMotion(distance, speed, ramp);
    let elapsed = motion.timeAt(towardBottom ? offset : distance - offset);
    const stop = () => {
      stopped = true;
      if (timer) { clearTimeout(timer); timer = null; }
      if (frame) { cancelAnimationFrame(frame); frame = null; }
      resetQueueVerticalOffset(track);
      if (track._verticalPingPongStop === stop) {
        track._verticalPingPongStop = null;
        track._verticalPingPongSig = null;
        track._verticalPingPongDistance = null;
        track._verticalPingPongDirection = null;
      }
    };
    let lastFrameTime = null;
    const run = (now) => {
      if (stopped || !track.isConnected) return;
      if (lastFrameTime == null) lastFrameTime = now;
      // 每个实际绘制帧最多前进 100ms，窗口恢复后不会发生跳帧穿透。
      const dt = Math.min(0.1, Math.max(0, (now - lastFrameTime) / 1000));
      lastFrameTime = now;
      if (ramp > 0) {
        elapsed = Math.min(motion.duration, elapsed + dt);
        offset = towardBottom ? motion.at(elapsed) : distance - motion.at(elapsed);
      } else offset = clamp(offset + (towardBottom ? 1 : -1) * speed * dt, 0, distance);
      track._verticalPingPongDirection = towardBottom;
      if (typeof onOffset === "function") onOffset(offset);
      else setQueueVerticalOffset(track, -offset);
      const reachedEnd = towardBottom ? offset >= distance : offset <= 0;
      if (!reachedEnd) {
        frame = requestAnimationFrame(run);
        return;
      }
      const reverse = () => {
        if (stopped || !track.isConnected) return;
        towardBottom = !towardBottom;
        elapsed = 0;
        lastFrameTime = null;
        frame = requestAnimationFrame(run);
      };
      // 同一个“完整一圈后延迟”同时用作顶部、底部的端点停留时间；移动阶段保持线性匀速。
      if (wait > 0) {
        track._verticalPauseUntil = performance.now() + wait * 1000;
        track._verticalPauseReverse = true;
        timer = setTimeout(() => { track._verticalPauseUntil = 0; track._verticalPauseReverse = false; reverse(); }, Math.round(wait * 1000));
      }
      else reverse();
    };
    track._verticalPingPongSig = sig;
    track._verticalPingPongStop = stop;
    track._verticalPingPongDistance = distance;
    track._verticalPingPongDirection = towardBottom;
    resetQueueVerticalOffset(track);
    if (typeof onOffset === "function") onOffset(offset);
    else setQueueVerticalOffset(track, -offset);
    const initialWait = resume ? Math.max(0, Number(resume.pauseRemaining) || 0) : wait * 1000;
    track._verticalPauseUntil = performance.now() + initialWait;
    track._verticalPauseReverse = !!(resume && resume.pauseReverse);
    const begin = () => {
      if (stopped || !track.isConnected) return;
      if (track._verticalPauseReverse) towardBottom = !towardBottom;
      elapsed = motion.timeAt(towardBottom ? offset : distance - offset);
      track._verticalPauseUntil = 0;
      track._verticalPauseReverse = false;
      frame = requestAnimationFrame(run);
    };
    if (initialWait > 0) timer = setTimeout(begin, initialWait);
    else begin();
  }

  // 超宽歌名是往返滚动；每完成一次单程后保留终点，再开始反向单程。
  function stopSongNameScroll(track) {
    if (!track) return;
    if (track._songScrollStop) track._songScrollStop();
    const span = track.firstElementChild;
    if (span) {
      span.style.animation = "none";
      span.style.animationDirection = "";
      span.style.transition = "none";
      span.style.transform = "";
    }
    track.classList.remove("pp-active");
  }
  function startSongNameScroll(track, distance, duration, pause, resume = null, initialStarts = null) {
    const span = track && track.firstElementChild;
    if (!span || distance <= 2) { stopSongNameScroll(track); return; }
    const dur = Math.max(0.1, Number(duration) || 1);
    const wait = Math.max(0, Number(pause) || 0);
    const sig = `${distance}|${dur}|${wait}`;
    if (!resume && track._songScrollSig === sig && track._songScrollStop) return;
    stopSongNameScroll(track);

    let stopped = false;
    let timer = null;
    let forward = !(resume && resume.forward === false);
    let offset = resume && Number.isFinite(Number(resume.progress))
      ? clamp(Number(resume.progress), 0, 1) * distance : 0;
    const stop = () => {
      stopped = true;
      if (timer) { clearTimeout(timer); timer = null; }
      span.removeEventListener("transitionend", onEnd);
      span.style.transition = "none";
      if (track._songScrollStop === stop) {
        track._songScrollStop = null;
        track._songScrollSig = null;
        track._songScrollDistance = null;
        track._songScrollForward = null;
      }
    };
    const onEnd = (event) => {
      if (event.target !== span || event.propertyName !== "transform" || stopped) return;
      offset = forward ? distance : 0;
      span.style.transition = "none";
      span.style.transform = `translateX(${-offset}px)`;
      timer = setTimeout(() => {
        if (stopped || !track.isConnected) return;
        forward = !forward;
        run();
      }, Math.round(wait * 1000));
    };
    const run = (batch = null) => {
      if (stopped || !track.isConnected) return;
      const from = -offset;
      const to = forward ? -distance : 0;
      const moveDuration = Math.max(0.01, dur * Math.abs(to - from) / distance);
      track._songScrollForward = forward;
      span.style.animation = "none";
      span.style.transition = "none";
      span.style.transform = `translateX(${from}px)`;
      const begin = () => {
        span.style.transition = `transform ${moveDuration}s ease-in-out`;
        span.style.transform = `translateX(${to}px)`;
      };
      if (Array.isArray(batch)) batch.push({ span, begin });
      else { void span.offsetWidth; begin(); }
    };
    track._songScrollSig = sig;
    track._songScrollStop = stop;
    track._songScrollDistance = distance;
    track._songScrollForward = forward;
    track.classList.add("pp-active");
    span.addEventListener("transitionend", onEnd);
    run(initialStarts);
  }

  // 主题保存完整舞台快照。预览时只在浏览器内合并，绝不写回正在直播的配置；
  // 点歌规则、直播间与账号状态不属于主题，因此不会出现在快照中。
  function withThemeAppearance(base, snapshot) {
    const cfg = Object.assign({}, base || {});
    const saved = snapshot && (snapshot.config || snapshot);
    if (!saved || typeof saved !== "object") return cfg;
    for (const [key, value] of Object.entries(saved)) {
      if (key === "style_use_theme" || key === "style_theme_id" || key === "style_theme_revision") continue;
      if (!(key.startsWith("style_") || key.startsWith("board_notice_") || key === "board_title")) continue;
      cfg[key] = value;
    }
    return cfg;
  }

  /* ================= 舞台页 /stage ================= */
  function stage() {
    const host = el(`<div class="stage-root">
        <div class="stage-song-list-root">
          <div class="stage-zones-root" id="st-zones">
            <section class="stage-section stage-section-title" id="st-section-title" data-section-id="title">
              <div class="stage-song-list-root-top"><div class="stage-song-list-root-top-content"></div></div>
            </section>
            <section class="stage-section stage-section-rules" id="st-section-rules" data-section-id="rules">
              <div class="stage-song-list-quest-rule-container" id="st-rule-slot"><div class="stage-song-list-quest-rule-root" id="st-rule"></div></div>
            </section>
            <section class="stage-section stage-section-queue" id="st-section-queue" data-section-id="queue">
              <div class="stage-pin-top-zone" id="st-pin-top"></div>
              <div class="stage-song-list-container" id="st-list"><div class="stage-song-list-track" id="st-track"></div></div>
              <div class="stage-pin-bottom-zone" id="st-pin-bottom"></div>
            </section>
          </div>
      </div>
    </div>`);
    document.getElementById("obs").appendChild(host);
    const noticeRoots = new Map();

    let songs = [], cfg = null, finished = 0, scrollTimer = null, scrollFrame = null, lastTitle = null;
    let queueViewportResizeObserver = null, queueViewportRefreshFrame = null, measurementFrame = null;
    const stageQuery = new URLSearchParams(location.search);
    const previewThemeId = stageQuery.get("theme_preview");
    let previewThemeMeta = null, previewThemeLoading = null;
    // 定时轮询、SSE 和窗口恢复都可能在同一时段要求刷新。合并正在飞行的请求，
    // 让下一次只补取一轮最新状态，避免慢设备上并行刷新相互打断滚动动画。
    let refreshInFlight = false, refreshQueued = false;
    const timers = [];
    const isOBS = /OBS\//.test(navigator.userAgent);
    document.body.style.background = "transparent";
    document.body.classList.add("stage-body");

    const theme = makeThemeApplier(host, "theme-css");

    // 直播姬调整来源画布时并非总会触发 window.resize；不过列表的实际高度会变化。
    // 只在容器尺寸确实改变后、下一绘制帧刷新虚拟窗口，不重建列表、不改变滚动进度。
    function refreshQueueViewportWindow() {
      queueViewportRefreshFrame = null;
      const track = host.querySelector("#st-track");
      const virtualizer = track && track._queueVirtualizer;
      if (!virtualizer || typeof virtualizer.renderAt !== "function") return;
      const cycle = Number(virtualizer.cycleHeight) || 0;
      let offset = Math.max(0, -queueVerticalOffsetOf(track));
      if (cycle > 1) offset = ((offset % cycle) + cycle) % cycle;
      virtualizer.renderAt(offset);
      applyMeasurements();
    }

    function invalidateQueueViewport() {
      const track = host.querySelector("#st-track");
      const virtualizer = track && track._queueVirtualizer;
      if (virtualizer) virtualizer.invalidateViewport();
      if (!queueViewportRefreshFrame) {
        queueViewportRefreshFrame = requestAnimationFrame(refreshQueueViewportWindow);
      }
    }

    function scheduleMeasurements() {
      if (measurementFrame) return;
      measurementFrame = requestAnimationFrame(() => {
        measurementFrame = null;
        applyMeasurements();
      });
    }

    const queueViewport = host.querySelector("#st-list");
    if (queueViewport && typeof ResizeObserver !== "undefined") {
      let observedSize = null;
      queueViewportResizeObserver = new ResizeObserver((entries) => {
        const rect = entries[0] && entries[0].contentRect;
        if (rect) {
          const size = [rect.width, rect.height];
          // 周边区块变化也会改变队列窗口；只在真实尺寸变化后恢复位置并重算终点。
          if (observedSize && size.some((value, index) => Math.abs(value - observedSize[index]) > 0.5)) onResize();
          observedSize = size;
        }
        invalidateQueueViewport();
      });
      queueViewportResizeObserver.observe(queueViewport);
    }

    function applyTheme() {
      theme.applyLink(cfg);
      theme.syncMeta(cfg, render);
    }

    // 每条公告是独立舞台区块。旧配置没有 lanes 时仍可直接渲染，避免浏览器源
    // 在程序升级与配置迁移之间短暂丢失公告。
    function noticeLanesOf(p) {
      const hex = (value, fallback) => {
        const raw = String(value || "").replace(/^#/, "");
        return /^[0-9a-fA-F]{6}$/.test(raw) ? `#${raw}` : fallback;
      };
      const opacity = (value) => {
        const parsed = Number(value);
        return Number.isFinite(parsed) ? Math.max(0, Math.min(100, parsed)) : 62;
      };
      const raw = p && p.board_notice_lanes;
      if (Array.isArray(raw) && raw.length) {
        const used = new Set();
        return raw.filter((item) => item && typeof item === "object").map((item, index) => {
          const base = String(item.id || `notice-${index + 1}`).replace(/[^A-Za-z0-9_-]/g, "") || `notice-${index + 1}`;
          let id = base;
          let serial = 2;
          while (used.has(id)) id = `${base}-${serial++}`;
          used.add(id);
          return {
          id,
          name: String(item.name || `公告 ${index + 1}`),
          enabled: item.enabled !== undefined ? !!item.enabled : !!(p && p.board_notice_enable),
          box: item.box !== false,
          backgroundOpacity: opacity(item.background_opacity),
          text: String((item && item.text) || ""),
          singleLine: item.single_line !== undefined ? !!item.single_line : !!(p && p.board_notice_single_line),
          mode: item && item.scroll_mode === "reel" ? "reel" : "loop",
          direction: item && item.direction === "right" ? "right" : "left",
          align: item && ["center", "right"].includes(item.align) ? item.align : "left",
          speed: Math.max(0.1, Number(item && item.speed) || 20),
          pause: Math.max(0, Number(item && item.pause) || 0),
          fontSize: Math.max(1, Math.min(999, Number(item && item.font_size) || 13.5)),
          color: hex(item && item.color, "#f8fafc"),
          outlineEnable: !!(item && item.outline_enable),
          outlineColor: hex(item && item.outline_color, "#000000"),
          outlineWidth: Math.max(0, Math.min(999, Number(item && item.outline_width) || 0)),
          shadowEnable: !!(item && item.shadow_enable),
          shadowColor: hex(item && item.shadow_color, "#000000"),
          shadowBlur: Math.max(0, Math.min(999, Number(item && item.shadow_blur) || 0)),
          };
        });
      }
      return [{
        id: "notice-1", name: "公告 1", enabled: !!(p && p.board_notice_enable), box: true,
        backgroundOpacity: 62,
        text: String((p && p.board_notice_text) || ""),
        singleLine: !!(p && p.board_notice_single_line),
        mode: p && p.board_notice_scroll_mode === "reel" ? "reel" : "loop",
        direction: p && p.board_notice_direction === "right" ? "right" : "left",
        align: "left",
        speed: Math.max(0.1, Number(p && p.board_notice_speed) || 20),
        pause: Math.max(0, Number(p && p.board_notice_marquee_pause) || 0),
        fontSize: 13.5, color: "#f8fafc", outlineEnable: false, outlineColor: "#000000",
        outlineWidth: 0, shadowEnable: false, shadowColor: "#000000", shadowBlur: 0,
      }];
    }

    let fullSnapshotNeeded = true;
    async function refresh() {
      if (refreshInFlight) {
        refreshQueued = true;
        return;
      }
      refreshInFlight = true;
      try {
        const forceFull = fullSnapshotNeeded || !cfg;
        fullSnapshotNeeded = false;
        const [r, c] = await Promise.all([
          Api.get("/api/song/active", { etag: !forceFull }),
          Api.get("/api/stage/config", { etag: !forceFull }),
        ]);
        const serverChanged = !!r || !!c;
        if (r) { songs = r.songs || []; finished = r.finished; }
        cfg = c ? c.config : cfg;
        if (!cfg) return;
        let previewChanged = false;
        if (previewThemeId) {
          if (!previewThemeLoading) {
            previewThemeLoading = Api.get("/api/theme", { params: { id: previewThemeId } })
              .then((meta) => {
                if (meta && meta.id === previewThemeId) {
                  previewThemeMeta = meta;
                  previewChanged = true;
                }
              })
              .catch(() => { /* 临时资源清理瞬间保留最后一帧，避免闪白 */ })
              .finally(() => { previewThemeLoading = null; });
          }
          if (previewThemeLoading) await previewThemeLoading;
          if (previewThemeMeta) {
            cfg = withThemeAppearance(cfg, previewThemeMeta.appearance);
            cfg.style_use_theme = true;
            cfg.style_theme_id = previewThemeId;
            cfg.style_theme_revision = `preview-${previewThemeId}-${previewThemeMeta.preview_revision || 0}`;
          }
        }
        // API 的 304 说明浏览器已有相同数据。此前仍会写入所有内联样式、排队
        // requestAnimationFrame 测量并触碰滚动节点，造成无需的合成/布局开销。
        // 预览主题例外：其 meta 的 preview_revision 变化时仍需立即重绘。
        if (!serverChanged && !previewChanged) return;
        applyTheme();
        render();
      } catch (error) {
        fullSnapshotNeeded = true;
        throw error;
      } finally {
        refreshInFlight = false;
        if (refreshQueued) {
          refreshQueued = false;
          refresh();
        }
      }
    }

    function queueIndexMode(p) {
      return ["plain", "circled", "list"].includes(p && p.style_stage_index_mode)
        ? p.style_stage_index_mode : "badge";
    }

    function queueIndexText(value, mode) {
      const num = Math.max(1, Number.parseInt(value, 10) || 1);
      return mode === "list" ? `${num}、` : String(num);
    }

    // 四项列表文字均使用配置中的实际 px 值。旧版虽然保存了 custom_font_size，
    // 但渲染始终沿用 CSS 的 em 比例，导致“自定义字号”看似可改却完全不生效。
    // 现在全局字号负责写入四项默认值；用户单独改某项时，只影响这一项。
    function listHexColor(value, fallbackColor) {
      const raw = String(value || "").replace(/^#/, "");
      const fallback = String(fallbackColor || "ffffff").replace(/^#/, "");
      return /^[0-9a-fA-F]{6}$/.test(raw) ? raw : (/^[0-9a-fA-F]{6}$/.test(fallback) ? fallback : "ffffff");
    }

    function listRgba(value, opacity, fallbackColor) {
      const hex = listHexColor(value, fallbackColor);
      const alpha = Math.max(0, Math.min(100, Number(opacity) || 0)) / 100;
      return `rgba(${parseInt(hex.slice(0, 2), 16)},${parseInt(hex.slice(2, 4), 16)},${parseInt(hex.slice(4, 6), 16)},${alpha})`;
    }

    function listTextStyle(p, style, fallbackColor) {
      const globalSize = Math.max(1, Math.min(999, Number(p.style_font_size) || 18));
      const requested = Number(style && style.font_size);
      const fontSize = Number.isFinite(requested) && requested > 0
        ? Math.max(1, Math.min(999, requested)) : globalSize;
      const rawColor = listHexColor(style && style.color, fallbackColor);
      // 主题 CSS 可能定义同名颜色/字号；用户在外观面板的直接选择必须始终优先。
      return `font-size:${fontSize}px !important;color:#${rawColor} !important;`;
    }

    // 单条舞台歌曲（契约类名 + data 属性 + 配置开关/TextStyle）
    // idxMode: "num"=滚动区序号 / "top"/"bottom"=置顶/置底区三角标记。
    // 三角标记仍继承所选序号框样式，保证置顶/置底与标准队列的外观同步。
    function songItemHtml(s, i, idxMode) {
      const guard = s.guard_level || 0;
      const p = cfg || {};
      // B 站醒目留言价格档位及其官方底栏/价格色：30 / 50 / 100 / 500 / 1000 / 2000 元。
      const scPrice = Number(s.superchat_price) || 0;
      const scAppearance = scPrice >= 2000
        ? { bottom: "ab1a32", price: "c86a7a" }
        : scPrice >= 1000 ? { bottom: "e54d4d", price: "ee8b8b" }
        : scPrice >= 500 ? { bottom: "e09443", price: "e8af79" }
        : scPrice >= 100 ? { bottom: "e2b52b", price: "eccf75" }
        : scPrice >= 50 ? { bottom: "427d9e", price: "7da4bd" }
        : { bottom: "2a60b2", price: "7497cd" };
      // B 站大航海标识色：舰长蓝、提督紫、总督金。
      // 与粉丝牌同时存在时，粉丝牌等级并入大航海徽章并继承同一身份色，
      // 避免两个绝对定位的徽章彼此覆盖。
      const guardAppearance = {
        3: { name: "舰长", color: "6eb9ff", background: "rgba(110,185,255,.18)" },
        2: { name: "提督", color: "a068f1", background: "rgba(160,104,241,.18)" },
        1: { name: "总督", color: "d6aa36", background: "rgba(214,170,54,.20)" },
      }[guard] || null;
      const attrs = [`data-dbid="${s.db_id || 0}"`];
      if (guard > 0 && guard < 4) attrs.push(`data-guard-level="${guard}"`);
      if (s.is_superchat) attrs.push('data-is-superchat="true"');
      if (s.is_singing) attrs.push('data-is-singing="true"');
      const replaced = (s.replaced_usernames || []).map((u) => `🐮${esc(u)}`).join(" ");
      const showGuard = p.style_show_guard !== false && !!guardAppearance;
      // 同时佩戴粉丝牌的大航海用户将等级并入大航海徽章；普通粉丝牌则单独展示。
      // 两种徽章都会作为点歌人信息的一部分，不能再占用右侧状态列。
      const showMedal = p.style_show_medal !== false && s.has_fan_medal && !showGuard;
      const medalName = p.style_show_medal_name ? `${esc(s.fan_medal_name || "")} ` : "";
      const useGuardRoleColors = p.style_stage_guard_role_colors !== false;
      const guardColor = useGuardRoleColors && guardAppearance
        ? guardAppearance.color : listHexColor(p.style_stage_guard_badge_color, "3730a3");
      const guardBackground = useGuardRoleColors && guardAppearance
        ? guardAppearance.background : `#${listHexColor(p.style_stage_guard_badge_background_color, "e0e7ff")}`;
      const guardLabel = guardAppearance
        ? `${guardAppearance.name}${s.has_fan_medal ? ` ${esc(s.fan_medal_level || 0)}` : ""}` : "";
      const related = s.related_playlist_entry;
      const scFirst = p.style_show_superchat_first && s.is_superchat;
      const nameStyle = listTextStyle(p, p.style_stage_song_name, "818cf8");
      const idxStyle = listTextStyle(p, p.style_stage_index, "e5e7eb");
      const userStyle = listTextStyle(p, p.style_stage_user_name, "cbd5e1");
      const replacedStyle = listTextStyle(p, p.style_stage_replaced_user_name, "6ee7b7");
      const relatedStyle = `color:#${listHexColor(p.style_stage_related_name_color, "bfdbfe")} !important;`;
      const statusTextColor = listHexColor(p.style_stage_status_tag_color, "ffffff");
      // 未指定字号时不注入 font-size，继续使用主题；显式字号只覆盖对应徽章文字。
      const badgeFontStyle = (key) => {
        const size = Number(p[key]);
        return Number.isFinite(size) && size > 0 ? `font-size:${clamp(size, 1, 999)}px !important;` : "";
      };
      const useScPriceColors = p.style_stage_sc_tag_price_colors !== false;
      const indexBackgroundOn = !!p.style_stage_index_background_enable;
      const indexBackgroundStyle = indexBackgroundOn
        ? ` style="--stage-index-background:${listRgba(p.style_stage_index_background_color, p.style_stage_index_background_opacity, "ffffff")};"`
        : "";
      const indexBackgroundClass = indexBackgroundOn ? " index-custom-background" : "";
      const scTagPosition = ["song-left", "song-right", "item-right"].includes(p.style_stage_sc_tag_position)
        ? p.style_stage_sc_tag_position : "item-right";
      const scTag = (p.style_show_sc_tag !== false && s.is_superchat)
        ? `<div class="stage-song-list-item-superchat-root${scTagPosition === "item-right" ? "" : " sc-tag-inline"}"><span class="stage-song-list-item-superchat-price" style="color:${useScPriceColors ? "#ffffff" : "#" + listHexColor(p.style_stage_sc_tag_color, "f0abfc")} !important;background:${useScPriceColors ? "#" + scAppearance.bottom : listRgba(p.style_stage_sc_tag_background_color, p.style_stage_sc_tag_background_opacity, "f0abfc")} !important;${useScPriceColors ? "border:1px solid #" + scAppearance.price + " !important;" : ""}">SC ￥${s.superchat_price}</span></div>` : "";
      const reverseCls = p.style_stage_reverse ? " stage-song-list-item-reverse" : "";
      const contentReverseCls = p.style_stage_content_reverse ? " stage-song-list-item-content-reverse" : "";
      const relatedNameHtml = p.style_stage_show_related_name && related
        ? ` <span class="stage-song-list-item-related-name" style="${relatedStyle}">（${esc(related.song_name)}）</span>` : "";
      // data 属性只承载基础歌名，供外描边的底层副本使用。关联歌名继续保留自己的
      // 颜色和字号，避免伪元素把它误渲染成主歌名样式。
      const nameEl = `<span class="stage-song-list-item-song-name" data-stage-song-outline-text="${esc(s.song_name)}" style="${nameStyle}">${esc(s.song_name)}${relatedNameHtml}</span>`;
      // 序号仅滚动区显示（current_queue_order 仅滚动区使用）；置顶/置底区显示固定图标。
      // 圆圈样式使用 CSS 描边而非 Unicode ①，确保两位数（最多 99）仍清晰可读。
      const numericIndexMode = queueIndexMode(p);
      const idxText = idxMode === "top" ? "▲" : idxMode === "bottom" ? "▼"
        : queueIndexText(s.current_queue_order > 0 ? s.current_queue_order : i + 1, numericIndexMode);
      const idxCls = idxMode === "top" ? " stage-song-list-item-index-pin-top" : idxMode === "bottom" ? " stage-song-list-item-index-pin-bottom" : "";
      const idxRootCls = ` index-mode-${numericIndexMode}`;
      const showStatusTags = p.style_show_status_tags !== false;
      // 右侧状态统一由一个居中容器管理。置顶/置底在上，暂离固定排在下一行，
      // 因而二者共存时占用同一列，不会相互覆盖或横向挤占。
      const statusTags = [
        showStatusTags && s.is_singing ? `<div class="stage-song-list-item-is-singing stage-song-list-item-status-tag" style="color:#${statusTextColor} !important;background:#${listHexColor(p.style_stage_live_tag_background_color, "dc2626")} !important;">LIVE</div>` : "",
        showStatusTags && s.is_manual_top ? `<div class="stage-song-list-item-is-top stage-song-list-item-status-tag" style="color:#${statusTextColor} !important;background:#${listHexColor(p.style_stage_top_tag_background_color, "be123c")} !important;${badgeFontStyle("style_stage_pin_tag_font_size")}">置顶</div>` : "",
        showStatusTags && s.is_manual_bottom ? `<div class="stage-song-list-item-is-bottom stage-song-list-item-status-tag" style="color:#${statusTextColor} !important;background:#${listHexColor(p.style_stage_bottom_tag_background_color, "0369a1")} !important;${badgeFontStyle("style_stage_pin_tag_font_size")}">置底</div>` : "",
        showStatusTags && s.is_halted ? `<div class="stage-song-list-item-is-halted stage-song-list-item-status-tag" style="color:#${statusTextColor} !important;background:#${listHexColor(p.style_stage_halted_tag_background_color, "b45309")} !important;">暂离</div>` : "",
      ].filter(Boolean);
      const statusColumn = statusTags.length
        ? `<div class="stage-song-list-item-status-column">${statusTags.join("")}</div>` : "";
      const hasRightSc = !!scTag && scTagPosition === "item-right";
      const sideTags = (statusColumn || hasRightSc)
        ? `<div class="stage-song-list-item-side-tags">${statusColumn}${hasRightSc ? scTag : ""}</div>` : "";
      const sideTagCls = !sideTags ? ""
        : ` has-side-tags${hasRightSc ? " has-right-sc" : ""}${statusColumn ? " has-status-tags" : ""}`;
      // 身份徽章始终跟随点歌人。默认的整体滚动模式会将其与歌名、点歌人一起测宽；
      // 即使用户关闭整体滚动，徽章也仍紧贴用户名而不会回到右侧状态列。
      const scrollWithMeta = p.style_stage_song_scroll_with_meta !== false
        && p.style_stage_user_name_scroll !== true && p.style_stage_user_name_position !== "bottom";
      const userNameScrollOn = p.style_stage_user_name_scroll === true && !scrollWithMeta;
      const userNameScrollWidth = Math.max(8, Math.min(99, Number(p.style_stage_user_name_scroll_width) || 8));
      const userPosCls = (!scrollWithMeta && p.style_stage_user_name_position === "bottom")
        ? " username-bottom" : " username-right";
      const userNameHtml = !p.style_stage_keep_username_show
        ? `<span class="stage-song-list-item-user-name" style="${userStyle}">${esc(s.user_name)}</span>` : "";
      const replacedHtml = p.style_show_replaced !== false && replaced
        ? `<span class="stage-song-list-item-user-name-replaced" style="${replacedStyle}">${replaced}</span>` : "";
      const guardHtml = showGuard
        ? `<div class="stage-song-list-item-guard-level-root"><span class="stage-song-list-item-guard-level-name" style="color:#${guardColor} !important;background:${guardBackground} !important;${badgeFontStyle("style_stage_identity_badge_font_size")}">${guardLabel}</span></div>` : "";
      const medalHtml = showMedal
        ? `<div class="stage-song-list-item-fan-medal-root" style="color:#${listHexColor(p.style_stage_medal_badge_color, "92400e")} !important;background:#${listHexColor(p.style_stage_medal_badge_background_color, "fef3c7")} !important;${badgeFontStyle("style_stage_identity_badge_font_size")}">${medalName}${s.fan_medal_level}</div>` : "";
      const userInfoHtml = `${userNameHtml}${replacedHtml}${guardHtml}${medalHtml}`;
      const userNameContent = userNameScrollOn && userInfoHtml
        ? `<div class="stage-song-list-item-user-name-track"><span class="stage-song-list-item-user-name-scroll-content">${userInfoHtml}</span></div>`
        : userInfoHtml;
      const userHtml = `<div class="stage-song-list-item-user-name-root${userNameScrollOn && userInfoHtml ? " independent-user-scroll" : ""}" style="--stage-user-min-chars:${userNameScrollWidth}">${userNameContent}</div>`;
      const songAndMetaHtml = scrollWithMeta
        ? `<div class="stage-song-meta-scroll-content">${nameEl}${userHtml}</div>`
        : nameEl;
      const mainMetaCls = scrollWithMeta ? " song-meta-scroll-layout" : "";
      return `<div class="stage-song-list-item-root${reverseCls}${contentReverseCls}" ${attrs.join(" ")}>
        ${p.style_show_index !== false ? `<div class="stage-song-list-item-index-root${idxRootCls}${indexBackgroundClass}"${indexBackgroundStyle}><span class="stage-song-list-item-index${idxCls}" style="${idxStyle}">${idxText}</span></div>` : ""}
        <div class="stage-song-list-item-main-content-root${userPosCls}${mainMetaCls}${sideTagCls}">
          ${scTagPosition === "song-left" ? scTag : ""}
          <div class="stage-song-list-item-song-name-track">${songAndMetaHtml}</div>
          ${scTagPosition === "song-right" ? scTag : ""}
          ${scrollWithMeta ? "" : userHtml}
        </div>
        ${sideTags}
      </div>`;
    }

    function render() {
      const p = cfg;
      if (!p) return;
      // 渲染分层：标题/规则条/列表/公告栏各自独立签名；
      // finished（已唱数）变化只重写规则条，不重建列表、不重开滚动动画
      applyStageAppearance(p);
      applyNativeStageScale(p);
      applyStageSafeMargin(p);
      host.style.fontSize = (p.style_font_size || 18) + "px";
      const rulesFontSize = Number(p.style_stage_rules_font_size);
      host.style.setProperty("--stage-rules-font-size",
        `${Number.isFinite(rulesFontSize) ? clamp(rulesFontSize, 1, 999) : 14.5}px`);
      // 点歌间距（行间距）：值越大越宽，间距约为 (值-4)px。
      host.style.setProperty("--stage-quest-gap", `${Math.max(0, (Number(p.style_quest_spacing) || 9) - 4)}px`);
      const itemWidth = Math.max(30, Math.min(100, Number(p.style_stage_item_width) || 100));
      const itemHeight = Math.max(0, Math.min(999, Number(p.style_stage_item_min_height) || 0));
      const itemPaddingX = Math.max(0, Math.min(999, Number(p.style_stage_item_padding_x) || 0));
      const itemPaddingY = Math.max(0, Math.min(999, Number(p.style_stage_item_padding_y) || 0));
      const itemGap = Math.max(0, Math.min(999, Number(p.style_stage_item_gap) || 0));
      const itemRadius = p.style_stage_item_rounded === false ? 0
        : Math.max(0, Math.min(999, Number(p.style_stage_item_radius) || 0));
      const itemAlign = p.style_stage_item_align === "left" ? "left"
        : (p.style_stage_item_align === "right" ? "right" : "center");
      const margins = itemAlign === "left" ? ["0", "auto"]
        : (itemAlign === "right" ? ["auto", "0"] : ["auto", "auto"]);
      host.style.setProperty("--stage-item-width", `${itemWidth}%`);
      host.style.setProperty("--stage-item-min-height", `${itemHeight}px`);
      host.style.setProperty("--stage-item-padding-x", `${itemPaddingX}px`);
      host.style.setProperty("--stage-item-padding-y", `${itemPaddingY}px`);
      host.style.setProperty("--stage-item-gap", `${itemGap}px`);
      host.style.setProperty("--stage-item-radius", `${itemRadius}px`);
      host.style.setProperty("--stage-item-margin-left", margins[0]);
      host.style.setProperty("--stage-item-margin-right", margins[1]);
      host.classList.toggle("stage-items-no-box", p.style_stage_item_box === false);
      renderTitle(p);
      renderRules(p);
      renderList(p);
      renderNotice(p);
      invalidateQueueViewport();
      scheduleMeasurements();
    }

    // 舞台以设置中的逻辑画布排版（默认 600×800）。实际浏览器源无论更小或更大，均
    // 以 CSS zoom 缩放这块逻辑画布，而非在阈值处切换为未缩放布局；更高的竖屏源会
    // 只增加逻辑高度，避免底部 letterbox 空区。
    function applyNativeStageScale(p) {
      const root = host.querySelector(".stage-song-list-root");
      if (!root) return;
      const widthValue = Number(p && p.style_stage_logical_width);
      const heightValue = Number(p && p.style_stage_logical_height);
      const designWidth = Number.isFinite(widthValue) ? clamp(widthValue, 320, 3840) : 600;
      const designHeight = Number.isFinite(heightValue) ? clamp(heightValue, 320, 4320) : 800;
      const rawScale = Math.min(window.innerWidth / designWidth, window.innerHeight / designHeight);
      if (!Number.isFinite(rawScale) || rawScale <= 0) {
        root.style.zoom = "";
        root.style.width = "";
        root.style.height = "";
        root.style.maxWidth = "";
        root.style.flex = "";
        host.dataset.nativeScale = "1";
        return;
      }
      const rounded = Math.round(rawScale * 10000) / 10000;
      // 宽度固定为 800 逻辑像素；高度仅在画布比 4:5 更高时扩展，把多出的
      // 物理高度交给内部 flex 队列，不在底部留下空区。
      const logicalWidth = designWidth;
      const logicalHeight = Math.max(designHeight, window.innerHeight / rounded);
      // 输出尺寸刚好等于逻辑画布时不写 zoom：避免某些直播姬内核即使 zoom=1
      // 也创建额外缩放层，造成文字/圆角二次栅格化。
      root.style.zoom = Math.abs(rounded - 1) < 0.0001 ? "" : String(rounded);
      root.style.width = `${logicalWidth}px`;
      root.style.maxWidth = `${logicalWidth}px`;
      root.style.height = `${logicalHeight}px`;
      root.style.flex = `0 0 ${logicalHeight}px`;
      // 不允许主题把缩放后的逻辑画布 stretch 到左边。画布居中后，内部四边
      // padding 才能按相同的实际安全距离呈现，而不是视觉上偏向一侧。
      root.style.setProperty("align-self", "center", "important");
      host.dataset.nativeScale = String(rounded);
    }

    // 不能直接用百分比 padding：纵向百分比会按宽度计算，且高分辨率时根节点还会
    // 经过 CSS zoom。这里换算为根节点的逻辑 px，并明确写入四条边的内边距；
    // 逻辑画布本身不移动，只有内部内容区域按宽、高各自收缩。
    function applyStageSafeMargin(p) {
      const requested = Number(p.style_stage_safe_margin_percent);
      const percent = Number.isFinite(requested) ? clamp(requested, 0, 20) : 2;
      const scale = Math.max(0.001, Number(host.dataset.nativeScale) || 1);
      const width = Math.max(0, window.innerWidth || host.clientWidth || 0);
      const height = Math.max(0, window.innerHeight || host.clientHeight || 0);
      const insetX = `${(width * percent / 100) / scale}px`;
      const insetY = `${(height * percent / 100) / scale}px`;
      const root = host.querySelector(".stage-song-list-root");
      if (!root) return;
      root.style.setProperty("--stage-safe-inset-top", insetY);
      root.style.setProperty("--stage-safe-inset-right", insetX);
      root.style.setProperty("--stage-safe-inset-bottom", insetY);
      root.style.setProperty("--stage-safe-inset-left", insetX);
      // 个别主题会以 !important 覆盖通用 padding。逐边强制写入可确保安全区
      // 永远是四边同时生效，而不是被主题重排成整块画布的偏移。
      root.style.setProperty("padding-top", insetY, "important");
      root.style.setProperty("padding-right", insetX, "important");
      root.style.setProperty("padding-bottom", insetY, "important");
      root.style.setProperty("padding-left", insetX, "important");
      root.style.setProperty("box-sizing", "border-box", "important");
    }

    function appearanceRgba(value, opacity) {
      const raw = String(value || "").replace(/^#/, "");
      const hex = /^[0-9a-fA-F]{6}$/.test(raw) ? raw : "1E293B";
      const n = Math.max(0, Math.min(100, Number(opacity)));
      const r = parseInt(hex.slice(0, 2), 16);
      const g = parseInt(hex.slice(2, 4), 16);
      const b = parseInt(hex.slice(4, 6), 16);
      return `rgba(${r}, ${g}, ${b}, ${Number.isFinite(n) ? n / 100 : .92})`;
    }

    function appearanceImageUrl(p) {
      const rel = String(p.style_stage_background_image || "").replace(/^\/+/, "");
      if (!rel) return "";
      const safe = rel.split("/").filter(Boolean).map(encodeURIComponent).join("/");
      if (!safe) return "";
      const rawOwner = String(p.style_stage_background_image_theme || "__appearance_assets__").trim();
      const owner = !rawOwner || rawOwner === "." || rawOwner === ".." || /[\\/:*?"<>|\u0000-\u001f]/.test(rawOwner)
        ? "__appearance_assets__" : rawOwner;
      return `/theme/${encodeURIComponent(owner)}/${safe}?v=${encodeURIComponent(p.style_stage_background_image_revision || 0)}`;
    }

    // 主界面「点歌板外观」直接控制舞台根节点；主题 CSS 仍可作为老主题的附加资源。
    function applyStageAppearance(p) {
      // 老版自定义主题可能把标题文字直接写死在 style.css。把这条覆盖样式始终挪到
      // 主题 link 之后，保证标题仍由「点歌板外观」里的当前直播内容控制。
      let contentOverride = document.getElementById("appearance-content-override");
      if (!contentOverride) {
        contentOverride = document.createElement("style");
        contentOverride.id = "appearance-content-override";
        contentOverride.textContent =
          ".stage-root[data-appearance-content='1'] .stage-song-list-root-top-content::after{content:none!important;}"
          + ".stage-root[data-appearance-content='1']:not(.stage-title-hidden) .stage-song-list-root-top,"
          + ".stage-root[data-appearance-content='1']:not(.stage-title-hidden) .stage-song-list-root-top-content{display:flex!important;}"
          + ".stage-root[data-appearance-content='1'].stage-title-hidden .stage-song-list-root-top{display:none!important;}"
          // 自定义主题常会将这些元素写死在右下角，甚至在 SC 条目隐藏大航海；
          // 外观设置的统一布局必须在主题之后覆盖该类历史规则。
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-side-tags{position:absolute!important;right:12px!important;left:auto!important;top:50%!important;bottom:auto!important;transform:translateY(-50%)!important;display:flex!important;align-items:center!important;justify-content:flex-end!important;gap:6px!important;width:auto!important;height:auto!important;background:none!important;background-image:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-status-column{position:static!important;display:flex!important;flex-direction:column!important;align-items:flex-end!important;gap:3px!important;width:auto!important;height:auto!important;transform:none!important;background:none!important;background-image:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-status-tag{position:static!important;inset:auto!important;display:inline-flex!important;align-items:center!important;justify-content:center!important;width:auto!important;height:auto!important;transform:none!important;background-image:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-side-tags .stage-song-list-item-superchat-root{position:static!important;inset:auto!important;display:inline-flex!important;align-items:center!important;justify-content:center!important;width:auto!important;height:auto!important;transform:none!important;background:none!important;background-image:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-side-tags .stage-song-list-item-superchat-root::before{content:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-side-tags .stage-song-list-item-superchat-price{position:static!important;display:inline!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-main-content-root .stage-song-list-item-superchat-root.sc-tag-inline{position:static!important;inset:auto!important;display:inline-flex!important;align-items:center!important;width:auto!important;height:auto!important;transform:none!important;background:none!important;background-image:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-main-content-root .stage-song-list-item-superchat-root.sc-tag-inline::before{content:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-main-content-root .stage-song-list-item-superchat-root.sc-tag-inline .stage-song-list-item-superchat-price{position:static!important;display:inline!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-user-name-root .stage-song-list-item-guard-level-root,.stage-root[data-appearance-content='1'] .stage-song-list-item-user-name-root .stage-song-list-item-fan-medal-root{position:static!important;inset:auto!important;display:inline-flex!important;align-items:center!important;width:auto!important;height:auto!important;transform:none!important;flex:0 0 auto!important;background-image:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-user-name-root .stage-song-list-item-guard-level-root::before,.stage-root[data-appearance-content='1'] .stage-song-list-item-user-name-root .stage-song-list-item-guard-level-root::after{content:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-user-name-root .stage-song-list-item-guard-level-name{position:static!important;display:inline!important;transform:none!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-root[data-is-superchat='true'] .stage-song-list-item-user-name-root .stage-song-list-item-guard-level-root{display:inline-flex!important;}"
          // 队列始终独占所有一级模块余下的高度。主题不得把它改回按内容高度收缩，
          // 否则直播姬嵌入画布时会在队列下方留下无法滚动到的背景空区。
          + ".stage-root[data-appearance-content='1'] .stage-zones-root{min-height:0!important;align-self:stretch!important;}"
          + ".stage-root[data-appearance-content='1'] #st-section-queue{display:flex!important;flex:1 1 0!important;min-height:0!important;align-self:stretch!important;}"
          + ".stage-root[data-appearance-content='1'] #st-list{flex:1 1 0!important;min-height:48px!important;align-self:stretch!important;}"
          // 主题的 CSS 仅负责主题自身的配色/装饰；实时外观设置必须始终位于其后。
          // 这里覆盖可配置的几何与舞台背景，避免旧主题的 !important 规则让
          // “背景颜色”“条目宽度/留白/圆角/间距”等控件看似保存却没有视觉效果。
          + ".stage-root[data-appearance-content='1']{background:var(--stage-live-background,transparent)!important;}"
          + ".stage-root[data-appearance-content='1']:not(.stage-background-image)::before{content:none!important;background-image:none!important;}"
          + ".stage-root[data-appearance-content='1'].stage-background-image::before{content:''!important;background-image:var(--stage-background-image)!important;background-position:center!important;background-size:var(--stage-background-size)!important;background-repeat:var(--stage-background-repeat)!important;}"
          + ".stage-root[data-appearance-content='1'] .stage-song-list-item-root{width:var(--stage-item-width)!important;min-height:var(--stage-item-min-height)!important;padding:var(--stage-item-padding-y) var(--stage-item-padding-x)!important;margin-top:var(--stage-item-gap)!important;margin-bottom:var(--stage-item-gap)!important;margin-left:var(--stage-item-margin-left)!important;margin-right:var(--stage-item-margin-right)!important;border-radius:var(--stage-item-radius)!important;box-sizing:border-box!important;}"
          // 主题可以自由提供排版，但外观编辑器明确设置后的要求栏框体必须
          // 具有最高优先级，避免主题的 !important 背景把用户设置盖回去。
          + ".stage-root[data-appearance-content='1']:not(.stage-rules-no-box) .stage-song-list-quest-rule-root{background:var(--stage-rules-background)!important;border:var(--stage-rules-border-width) solid var(--stage-rules-border-color)!important;border-radius:var(--stage-rules-radius)!important;backdrop-filter:var(--stage-rules-backdrop-filter)!important;-webkit-backdrop-filter:var(--stage-rules-backdrop-filter)!important;}";
        // 不支持 inset 简写的内核用四边属性复位主题定位，支持的内核保留原样式。
        if (window.CSS && CSS.supports && !CSS.supports("inset", "auto")) {
          contentOverride.textContent = contentOverride.textContent.replace(/inset:auto!important;/g,
            "top:auto!important;right:auto!important;bottom:auto!important;left:auto!important;");
        }
      }
      // 新主题 link 会追加到 head 末尾。只有它确实排在覆盖层之后时才移动覆盖层，
      // 避免常规轮询每秒产生无意义的 DOM 重排。
      if (document.head.lastElementChild !== contentOverride) document.head.appendChild(contentOverride);
      host.dataset.appearanceContent = "1";
      host.classList.toggle("stage-title-hidden", !String(p.board_title == null ? "点歌姬.py-1.0" : p.board_title));
      const type = ["color", "image"].includes(p.style_stage_background_type)
        ? p.style_stage_background_type : "transparent";
      const image = appearanceImageUrl(p);
      host.classList.toggle("stage-background-image", type === "image" && !!image);
      host.classList.toggle("stage-glass-fast", !!p.style_stage_glass_enable && p.style_stage_glass_type !== "gauss");
      host.classList.toggle("stage-glass-gauss", !!p.style_stage_glass_enable && p.style_stage_glass_type === "gauss");
      host.classList.toggle("stage-title-no-box", p.style_stage_title_box === false);
      host.classList.toggle("stage-rules-no-box", p.style_stage_rules_box === false);
      host.style.setProperty("--stage-live-background", type === "color"
        ? appearanceRgba(p.style_stage_background_color, p.style_stage_background_opacity)
        : "transparent");
      host.style.setProperty("--stage-background-image", image ? `url(\"${image}\")` : "none");
      const imageMode = ["repeat", "contain"].includes(p.style_stage_background_image_mode)
        ? p.style_stage_background_image_mode : "cover";
      host.style.setProperty("--stage-background-size", imageMode);
      host.style.setProperty("--stage-background-repeat", imageMode === "repeat" ? "repeat" : "no-repeat");
      host.style.setProperty("--stage-glass-blur", `${Math.max(0, Math.min(999, Number(p.style_stage_glass_strength) || 0))}px`);
      // 要求栏背景框独立于舞台整体背景和歌曲条目背景。所有默认值与旧版
      // 固定 CSS 一致，因此升级后画面不变，只有在设置页修改时才产生变化。
      const rulesBackground = appearanceRgba(p.style_stage_rules_background_color || "111827",
        p.style_stage_rules_background_opacity == null ? 95 : p.style_stage_rules_background_opacity);
      const rulesBorder = appearanceRgba(p.style_stage_rules_border_color || "FFFFFF",
        p.style_stage_rules_border_opacity == null ? 8 : p.style_stage_rules_border_opacity);
      const rulesBorderWidth = Math.max(0, Math.min(99, Number(p.style_stage_rules_border_width) || 0));
      const rulesRadius = Math.max(0, Math.min(999, Number(p.style_stage_rules_radius) || 0));
      const rulesGlassBlur = Math.max(0, Math.min(999, Number(p.style_stage_rules_glass_blur) || 0));
      const rulesGlass = p.style_stage_rules_glass_enable !== false;
      host.style.setProperty("--stage-rules-background", rulesBackground);
      host.style.setProperty("--stage-rules-border-color", rulesBorder);
      host.style.setProperty("--stage-rules-border-width", `${rulesBorderWidth}px`);
      host.style.setProperty("--stage-rules-radius", `${rulesRadius}px`);
      host.style.setProperty("--stage-rules-backdrop-filter", rulesGlass ? `blur(${rulesGlassBlur}px)` : "none");
      const outlineOn = !!p.style_stage_song_outline_enable;
      const outlineColor = String(p.style_stage_song_outline_color || "000000").replace(/^#/, "");
      const outlineWidth = Math.max(0, Math.min(999, Number(p.style_stage_song_outline_width) || 0));
      host.style.setProperty("--stage-song-outline", outlineOn ? `${outlineWidth}px #${outlineColor}` : "0 transparent");
      // 外描边使用文字的底层副本，而不是在原字形上使用 -webkit-text-stroke。
      // 原字形始终位于最上层，因此不会被描边向内挤压；同时为两侧预留与字号
      // 成比例的安全距离，避免较宽衬底被横向滚动窗口裁掉。
      const outerOutlineOn = !!p.style_stage_song_outer_outline_enable;
      const outerOutlineColor = String(p.style_stage_song_outer_outline_color || "000000").replace(/^#/, "");
      const outerOutlineWidth = Math.max(0, Math.min(999, Number(p.style_stage_song_outer_outline_width) || 0));
      host.classList.toggle("stage-song-outer-outline", outerOutlineOn && outerOutlineWidth > 0);
      host.style.setProperty("--stage-song-outer-outline-width",
        outerOutlineOn ? `${outerOutlineWidth}px` : "0px");
      host.style.setProperty("--stage-song-outer-outline-color", `#${outerOutlineColor}`);
      const shadowOn = !!p.style_stage_song_shadow_enable;
      const shadowColor = String(p.style_stage_song_shadow_color || "000000").replace(/^#/, "");
      const shadowBlur = Math.max(0, Math.min(999, Number(p.style_stage_song_shadow_blur) || 0));
      host.style.setProperty("--stage-song-shadow", shadowOn
        ? `0 0 ${shadowBlur}px #${shadowColor}` : "0 1px 6px rgba(0,0,0,.45)");
    }

    const songNameColorOf = (p) => (p.style_stage_song_name && p.style_stage_song_name.color) ? `#${p.style_stage_song_name.color}` : "#818cf8";
    let lastTitleSig = null, lastRuleSig = null, lastListSig = null, lastOrderSig = null, lastPinSig = null, lastNoticeSig = null;
    let resizeScrollMemory = null, resizeSettleTimer = null;
    // 长队列虚拟化只在跨过缓冲窗口时更换少量行。该映射保存被替换行的横向
    // 滚动进度，消费一次后即删除，避免常规轮询重复重启动画。
    const virtualTextScrollMemory = new Map();

    function songScrollKey(track) {
      const row = track && track.closest(".stage-song-list-item-root");
      if (!row) return "";
      const scope = row.closest("#st-list") ? "queue"
        : (row.closest("#st-pin-top") ? "pin-top" : (row.closest("#st-pin-bottom") ? "pin-bottom" : "other"));
      const field = track.classList.contains("stage-song-list-item-user-name-track") ? "user" : "song";
      const virtualRow = track.closest(".stage-song-list-virtual-row");
      const copy = virtualRow ? `:${virtualRow.dataset.stageScrollCopy || "0"}` : "";
      return `${scope}:${row.dataset.dbid || ""}:${field}${copy}`;
    }

    function captureVirtualTextScrollState(container) {
      if (!container) return;
      container.querySelectorAll(".stage-song-list-item-song-name-track, .stage-song-list-item-user-name-track")
        .forEach((track) => {
          const key = songScrollKey(track);
          const distance = Number(track._songScrollDistance) || 0;
          const span = track.firstElementChild;
          if (!key || !span || distance <= 1) return;
          virtualTextScrollMemory.set(key, {
            progress: clamp(-translateOf(span).x / distance, 0, 1),
            forward: track._songScrollForward !== false,
          });
        });
    }

    function takeVirtualTextScrollState(track) {
      const key = songScrollKey(track);
      if (!key || !virtualTextScrollMemory.has(key)) return null;
      const state = virtualTextScrollMemory.get(key);
      virtualTextScrollMemory.delete(key);
      return state;
    }

    // 尺寸变化会让浏览器取消 transition/animation 的当前帧。重建前记录的是已
    // 消失到裁切区外的内容位置（而不是动画开始时间），因此缩放完成后仍能看到
    // 同一段内容，并按原方向继续移动。
    function captureResizeScrollState() {
      const state = { queue: null, text: new Map(), pins: new Map(), notices: new Map() };
      const queueTrack = host.querySelector("#st-track");
      if (queueTrack) {
        const pos = { y: queueVerticalOffsetOf(queueTrack) };
        const pingDistance = Number(queueTrack._verticalPingPongDistance) || 0;
        const loopDistance = Number(queueTrack._verticalLoopCycle) || 0;
        if (pingDistance > 1) {
          state.queue = {
            type: "pingpong", progress: clamp(-pos.y / pingDistance, 0, 1),
            towardBottom: queueTrack._verticalPingPongDirection !== false,
          };
        } else if (loopDistance > 1) {
          const offset = ((-pos.y % loopDistance) + loopDistance) % loopDistance;
          state.queue = { type: "loop", progress: offset / loopDistance };
        } else if (queueTrack._verticalStepMode) {
          const first = queueTrack.firstElementChild;
          const rowHeight = first ? first.offsetHeight + (parseFloat(getComputedStyle(first).marginTop) || 0) : 0;
          state.queue = {
            type: "step", firstId: first && first.dataset ? first.dataset.dbid || "" : "",
            progress: rowHeight > 1 ? clamp(-pos.y / rowHeight, 0, 1) : 0,
          };
        }
        if (state.queue) {
          state.queue.pauseRemaining = Math.max(0, (queueTrack._verticalPauseUntil || 0) - performance.now());
          state.queue.pauseReverse = !!queueTrack._verticalPauseReverse;
          state.queue.stepIndex = queueTrack._verticalStepIndex || 0;
          const list = host.querySelector("#st-list");
          const geometry = queueViewportGeometry(list);
          const scale = geometry.scale;
          const top = geometry.rect.top;
          state.queue.anchors = Array.from(queueTrack.querySelectorAll(".stage-song-list-item-root[data-dbid]"))
            .map(row => ({ id: row.dataset.dbid, y: (row.getBoundingClientRect().top - top) / scale,
              bottom: (row.getBoundingClientRect().bottom - top) / scale }))
            .sort((a, b) => (a.bottom > 0 ? 0 : 1) - (b.bottom > 0 ? 0 : 1) || Math.abs(a.y) - Math.abs(b.y));
        }
      }
      host.querySelectorAll(".stage-song-list-item-song-name-track, .stage-song-list-item-user-name-track").forEach((track) => {
        const key = songScrollKey(track);
        const distance = Number(track._songScrollDistance) || 0;
        if (!key || distance <= 1) return;
        state.text.set(key, {
          progress: clamp(-translateOf(track.firstElementChild).x / distance, 0, 1),
          forward: track._songScrollForward !== false,
        });
      });
      host.querySelectorAll(".stage-pin-row-track").forEach((track) => {
        const distance = Number(track._marqueeDistance) || 0;
        if (distance <= 1) return;
        const zone = track.closest(".stage-pin-top-zone, .stage-pin-bottom-zone");
        if (zone && zone.id) state.pins.set(zone.id, { progress: clamp(-translateOf(track).x / distance, 0, 1) });
      });
      noticeRoots.forEach((root, id) => {
        const track = root.querySelector(".stage-notice-track");
        if (!track) return;
        const distance = Number(track._marqueeDistance || track._reelDistance) || 0;
        if (distance > 1) state.notices.set(id, { progress: clamp(-translateOf(track).x / distance, 0, 1) });
      });
      return state;
    }

    // 一级模块的可见性和排序完全独立。公告有各自的 enabled；标题、要求栏和
    // 队列使用这一份 map。缺失键按显示处理，保证旧配置升级后舞台不中断。
    function stageSectionVisible(p, sectionId) {
      const visible = p && p.style_stage_section_visible;
      return !(visible && typeof visible === "object" && visible[sectionId] === false);
    }

    // 顶部标题来自当前舞台配置；空串 = 隐藏。
    function renderTitle(p) {
      const sig = JSON.stringify([p.board_title, p.style_stage_section_visible]);
      if (sig === lastTitleSig) return;
      lastTitleSig = sig;
      const boardTitle = (p.board_title == null) ? "点歌姬.py-1.0" : String(p.board_title);
      const topContainer = host.querySelector(".stage-song-list-root-top");
      const topContent = host.querySelector(".stage-song-list-root-top-content");
      const titleSection = host.querySelector("#st-section-title");
      if (boardTitle && stageSectionVisible(p, "title")) {
        if (titleSection) titleSection.style.display = "";
        topContainer.style.display = "";
        topContent.style.display = "";
        topContent.textContent = boardTitle;
      } else {
        // 完全不显示：容器连同整行隐藏，保证直播间零输出
        if (titleSection) titleSection.style.display = "none";
        topContainer.style.display = "none";
        topContent.style.display = "none";
      }
    }

    // 规则条独立渲染：finished/时钟/规则键变化时仅重写规则条容器，不触碰列表与滚动动画
    function renderRules(p) {
      const anyHalted = songs.some((s) => s.is_halted);
      const songNameColor = songNameColorOf(p);
      const sig = JSON.stringify([finished, anyHalted, songNameColor,
        p.style_show_rules_in_recent, p.style_show_finished_song_count, p.style_show_rules_hint_text, p.style_show_current_time,
        p.style_stage_section_visible, p.style_stage_status_align, p.style_stage_rules_width,
        p.style_stage_rules_font_size, p.style_rule_order,
        p.style_stage_section_order,
        p.pred_master, p.pred_normal, p.pred_medal, p.pred_medal_level_min,
        p.pred_guard_jz, p.pred_guard_td, p.pred_guard_zd,
        p.pred_superchat, p.pred_superchat_ignore_master, p.pred_superchat_price_min, p.pred_prefix]);
      if (sig === lastRuleSig) return;
      lastRuleSig = sig;
      // 按 style_rule_order 渲染子项；一级区块位置由 style_stage_section_order 控制，
      // 这里仅保留规则条内部对齐，避免“状态条位置”与一级排序发生冲突。
      const masterStopsAll = !p.pred_master && !(p.pred_superchat && p.pred_superchat_ignore_master);
      const ruleItems = {
        count: () => (p.style_show_finished_song_count ? '<div class="stage-quest-rule-song-count-root"><span class="stage-quest-rule-song-count">' + finished + '</span></div>' : ""),
        title: () => '<div class="stage-quest-rule-title-root">点歌规则</div>',
        sc: () => (p.pred_superchat && p.pred_superchat_price_min > 0 ? `<div class="stage-quest-rule-superchat-root"><span class="stage-quest-rule-superchat-price">￥${p.pred_superchat_price_min}</span></div>` : ""),
        prefix: () => (p.pred_prefix ? `<div class="stage-quest-rule-prefix-root"><span class="stage-quest-rule-prefix-content">${esc(p.pred_prefix)}</span></div>` : ""),
        normal: () => (p.pred_normal ? '<div class="stage-quest-rule-pred-normal-root">所有用户均可弹幕点歌</div>' : ""),
        medal: () => ((!p.pred_normal && p.pred_medal) ? `<div class="stage-quest-rule-pred-medal-root">粉丝牌≥${p.pred_medal_level_min}级</div>` : ""),
        guard: () => (!p.pred_normal ? [
          p.pred_guard_jz ? '<div class="stage-quest-rule-pred-guard-jz-root">舰长</div>' : "",
          p.pred_guard_td ? '<div class="stage-quest-rule-pred-guard-td-root">提督</div>' : "",
          p.pred_guard_zd ? '<div class="stage-quest-rule-pred-guard-zd-root">总督</div>' : "",
        ].join("") : ""),
        time: () => (p.style_show_current_time ? '<div class="stage-quest-rule-time-root" id="st-clock">--:--</div>' : ""),
        halt: () => `<div class="stage-quest-rule-halt-root${anyHalted ? " active" : ""}">暂停中</div>`,
        hint: () => (p.style_show_rules_hint_text ? '<div class="stage-quest-rule-hint-root">发送弹幕/SC 点歌</div>' : ""),
        stop: () => (masterStopsAll ? '<div class="stage-quest-rule-stop-quest-root"><span class="stage-quest-rule-stop-quest"></span>停止点歌</div>' : ""),
      };
      const order = (Array.isArray(p.style_rule_order) && p.style_rule_order.length)
        ? p.style_rule_order
        : ["count", "title", "sc", "prefix", "normal", "medal", "guard", "time"];
      const ruleRoot = host.querySelector("#st-rule");
      const ruleTarget = host.querySelector("#st-rule-slot");
      const ruleSection = host.querySelector("#st-section-rules");
      const align = { left: "flex-start", center: "center", right: "flex-end" }[p.style_stage_status_align] || "center";
      // 主题曾将外层容器设为 fit-content，导致高清画布虽变大，要求栏仍停留在旧的窄宽度。
      // 外层始终占满舞台可用宽度；内层才按用户设置的百分比收缩，并沿用对齐设置定位。
      const configuredWidth = Number(p.style_stage_rules_width);
      const rulesWidth = Number.isFinite(configuredWidth)
        ? Math.max(10, Math.min(100, configuredWidth))
        : 100;
      ruleTarget.style.width = "100%";
      ruleTarget.style.maxWidth = "100%";
      ruleRoot.style.width = `${rulesWidth}%`;
      ruleRoot.style.maxWidth = `${rulesWidth}%`;
      ruleRoot.style.marginLeft = "0";
      ruleRoot.style.marginRight = "0";
      ruleTarget.style.justifyContent = align;
      ruleRoot.style.justifyContent = align;
      if (!stageSectionVisible(p, "rules") || p.style_show_rules_in_recent) {
        // 规则条并入最近页（style_show_rules_in_recent）：舞台侧隐藏
        ruleRoot.innerHTML = "";
        ruleRoot.style.display = "none";
        ruleTarget.style.display = "none";
        if (ruleSection) ruleSection.style.display = "none";
        return;
      }
      if (ruleSection) ruleSection.style.display = "";
      ruleTarget.style.display = "";
      ruleRoot.style.display = "";
      ruleRoot.innerHTML = order.map((id) => (ruleItems[id] || (() => ""))()).join("");
      const songCount = ruleRoot.querySelector(".stage-quest-rule-song-count-root");
      if (songCount) songCount.style.color = songNameColor;
    }

    // 列表独立渲染：sig 只含歌曲数据 + 列表相关样式键（不含 finished → 完成歌曲不重建列表）。
    // 滚动区与置顶/置低区再拆两级签名：仅置顶/置低区变化时只更新分区，滚动动画不回跳、不重开
    function renderList(p) {
      const queueSection = host.querySelector("#st-section-queue");
      const queueVisible = stageSectionVisible(p, "queue");
      if (queueSection) queueSection.style.display = queueVisible ? "" : "none";
      if (!queueVisible) {
        if (scrollTimer) { clearTimeout(scrollTimer); scrollTimer = null; }
        if (scrollFrame) { cancelAnimationFrame(scrollFrame); scrollFrame = null; }
        stopVerticalPingPong(host.querySelector("#st-track"));
        host.querySelectorAll("#st-section-queue .stage-song-list-item-song-name-track")
          .forEach(stopSongNameScroll);
        host.querySelectorAll("#st-section-queue .stage-pin-row-track")
          .forEach(stopHorizontalMarquee);
        // 恢复显示时必须重建，不能沿用隐藏前的滚动/高度测量结果。
        lastListSig = null;
        lastPinSig = null;
        return;
      }
      // 滚动设置：mode=单向循环/匀速往复；stepWait=下一首间隔（0=完全连续）/
      // rowDur=单行滚动时长（>0）/ circlePause=完整一圈后的延迟（往复时为上下端点停留）
      const styleKeys = [
        p.style_font_size, p.style_stage_safe_margin_percent, p.style_stage_section_visible,
        p.style_stage_logical_width, p.style_stage_logical_height,
        p.style_loop_list, p.style_loop_list_mode, p.style_loop_list_step_wait, p.style_loop_list_row_duration,
        p.style_loop_list_circle_pause, p.style_loop_list_gap, p.style_loop_list_elastic, p.style_loop_list_ramp,
        p.style_stage_user_name_position, p.style_stage_song_name_scroll, p.style_stage_song_scroll_with_meta,
        p.style_stage_user_name_scroll, p.style_stage_user_name_scroll_width, p.style_stage_song_name_scroll_speed,
        p.style_stage_song_name_scroll_pause,
        p.style_show_superchat_first, p.style_stage_reverse, p.style_stage_content_reverse,
        p.style_stage_show_related_name, p.style_stage_keep_username_show, p.style_show_replaced,
        p.style_show_medal, p.style_show_medal_name, p.style_show_guard, p.style_stage_guard_role_colors,
        p.style_stage_song_name, p.style_stage_index, p.style_stage_user_name, p.style_stage_replaced_user_name,
        p.style_stage_index_background_enable, p.style_stage_index_background_color, p.style_stage_index_background_opacity,
        p.style_stage_related_name_color, p.style_stage_sc_tag_color, p.style_stage_sc_tag_background_color,
        p.style_stage_sc_tag_background_opacity, p.style_stage_sc_tag_price_colors,
        p.style_stage_guard_badge_color, p.style_stage_guard_badge_background_color,
        p.style_stage_identity_badge_font_size, p.style_stage_pin_tag_font_size,
        p.style_stage_medal_badge_color, p.style_stage_medal_badge_background_color, p.style_stage_status_tag_color,
        p.style_stage_live_tag_background_color, p.style_stage_top_tag_background_color,
        p.style_stage_bottom_tag_background_color, p.style_stage_halted_tag_background_color,
        p.style_stage_item_box, p.style_stage_item_rounded, p.style_stage_item_radius, p.style_stage_item_width,
        p.style_stage_item_align, p.style_stage_item_min_height, p.style_stage_item_padding_x,
        p.style_stage_item_padding_y, p.style_stage_item_gap,
        p.style_stage_index_mode,
        p.style_stage_pin_top, p.style_stage_pin_bottom, p.style_stage_pin_top_box, p.style_stage_pin_bottom_box,
        p.style_show_empty_tip,
        p.style_show_sc_tag, p.style_stage_sc_tag_position, p.style_show_index, p.style_show_status_tags,
        p.style_stage_pin_top_mode, p.style_stage_pin_bottom_mode,
        p.style_stage_pin_scroll_duration, p.style_stage_pin_scroll_pause];
      const itemSig = (s) => [s.db_id, s.song_name || "", s.user_name || "", s.guard_level || 0, s.has_fan_medal,
        s.fan_medal_level || 0, s.fan_medal_name || "", s.is_superchat, s.superchat_price || 0, s.is_singing,
        s.is_manual_top, s.is_manual_bottom, s.is_halted,
        (s.replaced_usernames || []).join(","),
        s.related_playlist_entry ? s.related_playlist_entry.id : null];
      // 状态条开启即意味着该分区独立固定：置顶/置低都不进入标准队列滚动。
      // 关闭状态条时仍保留歌曲本身，随标准队列展示。
      const pinTopList = [], pinBottomList = [], scrollList = [];
      const fixBottom = p.style_stage_pin_bottom !== false;
      for (const s of songs) {
        if (s.is_manual_top && p.style_stage_pin_top !== false) pinTopList.push(s);
        else if (s.is_manual_bottom && fixBottom) pinBottomList.push(s);
        else scrollList.push(s);
      }
      // 滚动区内容签名不含 current_queue_order：置顶/置低变化引起的重编号只做原位序号更新，
      // 不重建列表、不重开滚动动画
      const scrollSig = JSON.stringify([styleKeys, scrollList.map(itemSig)]);
      const orderSig = JSON.stringify(scrollList.map((s) => s.current_queue_order || 0));
      // 固定区和滚动区共用 songItemHtml；任何文本、序号、外框变化均应同步重建固定区。
      const pinSig = JSON.stringify([pinTopList.map(itemSig), pinBottomList.map(itemSig), styleKeys]);
      const scrollChanged = scrollSig !== lastListSig;
      if (scrollChanged) {
        lastListSig = scrollSig;
        lastOrderSig = orderSig;
        const list = host.querySelector("#st-list");
        const track = host.querySelector("#st-track");
        const rebuildGeneration = (track._queueRebuildGeneration || 0) + 1;
        track._queueRebuildGeneration = rebuildGeneration;
        const savedScroll = resizeScrollMemory || captureResizeScrollState();
        const queueResume = savedScroll.queue;
        virtualTextScrollMemory.clear();
        savedScroll.text.forEach((value, key) => virtualTextScrollMemory.set(key, value));
        // 模式切换、内容变化或“列表已放得下”时都必须先停掉旧的往复动画，
        // 否则旧 transitionend 回调会继续驱动新内容。
        stopVerticalPingPong(track);
        track._verticalLoopCycle = null;
        track._verticalStepMode = false;
        track.querySelectorAll(".stage-song-list-item-song-name-track").forEach(stopSongNameScroll);
        track._verticalPauseUntil = 0;
        track._verticalPauseReverse = false;
        const loopMode = p.style_loop_list_mode === "pingpong" ? "pingpong" : "loop";
        // 单向循环的边界空行：最后一条滚出后出现空行，再回到第一条。
        // 往复循环不会接回第一条，因此不能插入空行。
        const gapEm = Number(p.style_loop_list_gap) || 0;
        const loopOn = !!p.style_loop_list && scrollList.length > 1;
        const gap = (loopOn && loopMode === "loop" && gapEm > 0)
          ? `<div class="stage-song-list-item-gap" style="height:${gapEm}em"></div>` : "";
        // 保留不带循环空隙的单份内容：若一屏即可容纳，直接展示这一份，
        // 避免双份列表造成重复歌曲和无意义空转。
        // 关闭状态条的歌曲回到普通队列，因此使用普通序号；三角仅属于已启用的独立区。
        const items = scrollList.map((s, i) => songItemHtml(
          s, i, (s.is_manual_top && p.style_stage_pin_top !== false) ? "top"
            : ((s.is_manual_bottom && p.style_stage_pin_bottom !== false) ? "bottom" : "num")
        )).join("");
        const one = items + gap;
        // rowDur 以“每行移动所需秒数”定义，所有模式均由它换算为固定 px/s 速度。
        const stepWait = Math.max(0, Number(p.style_loop_list_step_wait) || 0);
        const rowDur = Math.max(0.2, Number(p.style_loop_list_row_duration) || 1.5);
        const circlePause = Math.max(0, Number(p.style_loop_list_circle_pause) || 0);
        // 往复模式必须连续线性移动；逐首停顿仅适用于单向循环。
        const stepMode = loopMode === "loop" && stepWait > 0;
        // 先渲染一份再测量。不能用双份 scrollHeight / 2 推断：行的 margin 在首尾和
        // 两份内容的连接处会影响总高度，导致本可容纳的歌单被错误判定为需要循环。
        track.innerHTML = items || (songs.length === 0 && p.style_show_empty_tip !== false
          ? '<div class="stage-song-list-empty"><span class="stage-song-list-empty-icon">♪</span>暂无歌曲，等待点歌中…</div>' : "");
        track.classList.remove("stage-song-list-track-fill");
        track.classList.remove("stage-song-list-track-virtual");
        track.style.height = "";
        track._queueVirtualizer = null;

        if (scrollTimer) { clearTimeout(scrollTimer); scrollTimer = null; }
        if (scrollFrame) { cancelAnimationFrame(scrollFrame); scrollFrame = null; }
        resetQueueVerticalOffset(track);
        if (loopOn) {
          requestAnimationFrame(() => {
            if (track._queueRebuildGeneration !== rebuildGeneration) return;
            if (!track.firstElementChild) return;
            // 按仍存在的歌曲与其屏幕位置恢复位移；删除当前行时优先保持相邻可见行。
            const restoreOffset = (maximum, minimum = 0) => {
              if (!queueResume) return 0;
              const rows = new Map();
              track.querySelectorAll(".stage-song-list-item-root[data-dbid]").forEach(row => {
                if (!rows.has(row.dataset.dbid)) rows.set(row.dataset.dbid, row);
              });
              const geometry = queueViewportGeometry(list);
              const listTop = geometry.rect.top;
              const scale = geometry.scale;
              for (const anchor of queueResume.anchors || []) {
                const row = rows.get(anchor.id);
                if (row) return clamp((row.getBoundingClientRect().top - listTop) / scale - anchor.y, minimum, maximum);
              }
              return clamp((Number(queueResume.progress) || 0) * maximum, 0, maximum);
            };
            allocateRequesterWidths([track]);
            // 主题的行高、边距和固定分区都会影响结果，必须按单份的真实高度判断。
            const lastRow = track.lastElementChild;
            // 垂直 margin 在某些主题/内核中不会完整计入父级 scrollHeight；用末条
            // 的真实几何底边兜底，保证到达底端时整条（含描边、外边距）仍在视窗内。
            const lastBottom = lastRow
              ? lastRow.offsetTop + lastRow.offsetHeight + (parseFloat(getComputedStyle(lastRow).marginBottom) || 0)
              : 0;
            const singleHeight = Math.max(track.offsetHeight, lastBottom);
            const viewportHeight = queueViewportHeight(track, list);
            if (singleHeight <= viewportHeight + 2) {
              track.innerHTML = items;
              track.style.transition = "none";
              track.style.transform = "translateY(0)";
              // 队列放得下时不启动动画。保留自然条目间距，不能把余量强行
              // 分散到每一行之间，否则外观面板里的间距设置会失效。
              track.classList.add("stage-song-list-track-fill");
              scheduleMeasurements();
              return;
            }
            const rowH = () => {
              const r = track.firstElementChild;
              if (!r) return 50;
              return r.offsetHeight + (parseFloat(getComputedStyle(r).marginTop) || 0);  // 行高 + 行间距
            };
            if (loopMode === "pingpong") {
              // 单份列表在可视窗口内往复：最大位移是真实内容高度减窗口高度，
              // 不复制节点，不会在首尾出现跳回或重复歌曲。track 处在容器的
              // padding-top 之后，必须把该真实起点计入距离；否则末条刚到下端
              // 时仍会被裁掉一截。
              // 用真实可视边界计算终点，而非依赖 scrollHeight/clientHeight 的间接差值。
              // 主题边距、固定置顶/置低区和安全边距都会改变可视裁切边界；使用几何
              // 底边可确保最后一条完整抵达列表下沿，不提前留下空白。
              const nativeScale = Math.max(0.001, Number(host.dataset.nativeScale) || 1);
              const lastRect = lastRow.getBoundingClientRect();
              const viewportGeometry = queueViewportGeometry(list);
              const listRect = viewportGeometry.rect;
              // 按当前内核的 rect 比例还原逻辑距离，并用盒模型内容高度校验主题边距，避免重复除以 zoom 后越过底端。
              const geometryDistance = (lastRect.bottom - listRect.bottom) / viewportGeometry.scale;
              // 仅补齐裁切窗口自身的顶部内边距，不混用轨道屏幕坐标，避免缩放测量异常放大终点距离。
              const listPaddingTop = Math.max(0, parseFloat(getComputedStyle(list).paddingTop) || 0);
              const contentDistance = singleHeight - viewportHeight + listPaddingTop;
              // 用一个逻辑像素和一个输出像素补偿取整，避免边框落在裁切线上。
              const distance = Math.max(0, geometryDistance, contentDistance) + 1 + 1 / nativeScale;
              const speed = Math.max(1, rowH()) / rowDur;  // px/s
              const resumed = queueResume && queueResume.type === "pingpong"
                ? { ...queueResume, offset: restoreOffset(distance) } : null;
              const virtualizer = scrollList.length > 12
                ? createQueueViewportRenderer(track, list, queueTrackLayout(track), false,
                  (rows) => applyMeasurements(rows), (row) => captureVirtualTextScrollState(row))
                : null;
              track._queueVirtualizer = virtualizer;
              scheduleMeasurements();
              startVerticalPingPong(track, distance, distance / speed, circlePause,
                resumed,
                virtualizer ? (offset) => virtualizer.renderAt(offset) : null,
                p.style_loop_list_elastic ? Math.max(0, Number(p.style_loop_list_ramp) || 0) : 0);
            } else if (stepMode) {
              // 循环间隔只在确实需要循环后加入，不能影响前面的“是否放得下”判断。
              track.innerHTML = one;
              allocateRequesterWidths([track]);
              scheduleMeasurements();
              // 逐首滚动：滚完一首停下 stepWait 秒再滚下一首；滚满一整圈（含末尾空行）停 circlePause 秒
              let step = queueResume ? queueResume.stepIndex || 0 : 0;
              let firstRun = true;
              const stepResume = queueResume && queueResume.type === "step" ? queueResume : null;
              const resumeId = stepResume && ([stepResume.firstId, ...(stepResume.anchors || []).map(a => a.id)]
                .find(id => scrollList.some(s => String(s.db_id) === id)));
              if (resumeId) {
                const rows = track.children.length;
                for (let i = 0; i < rows; i += 1) {
                  if (track.firstElementChild && track.firstElementChild.dataset.dbid === resumeId) break;
                  track.appendChild(track.firstElementChild);
                }
              }
              track._verticalStepMode = true;
              const stepFrom = stepResume ? -restoreOffset(Infinity, -Infinity) : 0;
              setQueueVerticalOffset(track, stepFrom);
              const advance = () => {
                const first = track.firstElementChild;
                if (!first) { scrollTimer = setTimeout(advance, 500); return; }
                const h = rowH();
                const from = firstRun && stepResume ? stepFrom : 0;
                const moveDuration = Math.max(0.01, rowDur * Math.abs((-h) - from) / h);
                const motion = verticalMotion(Math.abs(-h - from), h / rowDur,
                  p.style_loop_list_elastic ? Math.max(0, Number(p.style_loop_list_ramp) || 0) : 0);
                firstRun = false;
                let startedAt = null;
                const move = (now) => {
                  if (startedAt == null) startedAt = now;
                  const progress = p.style_loop_list_elastic
                    ? (Math.abs(-h - from) > 0 ? motion.at((now - startedAt) / 1000) / Math.abs(-h - from) : 1)
                    : clamp((now - startedAt) / (moveDuration * 1000), 0, 1);
                  setQueueVerticalOffset(track, from + ((-h - from) * progress));
                  if (progress < 1) {
                    scrollFrame = requestAnimationFrame(move);
                    return;
                  }
                  if (first.parentNode === track) {
                    track.appendChild(first);
                    resetQueueVerticalOffset(track);
                  }
                  step = (step + 1) % track.children.length;
                  track._verticalStepIndex = step;
                  track._verticalPauseUntil = performance.now() + (step === 0 ? circlePause : stepWait) * 1000;
                  scrollTimer = setTimeout(advance, Math.round((step === 0 ? circlePause : stepWait) * 1000));
                };
                setQueueVerticalOffset(track, from);
                scrollFrame = requestAnimationFrame(move);
              };
              const initialWait = stepResume ? stepResume.pauseRemaining || 0 : circlePause * 1000;
              track._verticalPauseUntil = performance.now() + initialWait;
              if (initialWait > 0) scrollTimer = setTimeout(advance, initialWait);
              else advance();
            } else {
              // 连续滚动：确认溢出后才补第二份。用第二份首项的真实坐标计算一圈距离，
              // 避免首尾 margin 使 scrollHeight / 2 偏大，从而出现多余的重复条目。
              let cycleHeight = 0;
              let virtualizer = null;
              let restoredOffset = 0;
              if (scrollList.length > 12) {
                // 单份先测高，再按可视区渲染两圈中的必要行；避免长双份轨道在直播姬内漏绘。
                track.innerHTML = one;
                allocateRequesterWidths([track]);
                const layout = queueTrackLayout(track);
                cycleHeight = layout ? layout.height : 0;
                restoredOffset = restoreOffset(cycleHeight);
                virtualizer = createQueueViewportRenderer(track, list, layout, true,
                  (rows) => applyMeasurements(rows), (row) => captureVirtualTextScrollState(row));
              } else {
                const oneChildCount = scrollList.length + (gap ? 1 : 0);
                track.innerHTML = one + one;
                allocateRequesterWidths([track]);
                const first = track.firstElementChild;
                const repeatStart = track.children[oneChildCount];
                cycleHeight = repeatStart && first ? (repeatStart.offsetTop - first.offsetTop) : 0;
                restoredOffset = restoreOffset(cycleHeight);
              }
              if (!cycleHeight) return;
              track._queueVirtualizer = virtualizer;
              scheduleMeasurements();
              const speed = rowH() / rowDur;          // px/s
              const loopResume = queueResume && queueResume.type === "loop" ? queueResume : null;
              let acc = loopResume ? restoredOffset : 0;
              const ramp = p.style_loop_list_elastic && circlePause > 0
                ? Math.max(0, Number(p.style_loop_list_ramp) || 0) : 0;
              const motion = verticalMotion(cycleHeight, speed, ramp);
              let elapsed = motion.timeAt(acc);
              let last = performance.now(), pausedUntil = last + (loopResume ? loopResume.pauseRemaining || 0 : circlePause * 1000);
              track._verticalPauseUntil = pausedUntil;
              track._verticalLoopCycle = cycleHeight;
              if (virtualizer) virtualizer.renderAt(acc);
              else setQueueVerticalOffset(track, -acc);
              const tick = () => {
                const now = performance.now();
                if (now < pausedUntil) {
                  // 暂停期间不轮询：整段停留只保留一个唤醒定时器。恢复前刷新时间
                  // 基准，避免把停留期的位移一次性补上。
                  last = now;
                  scrollTimer = setTimeout(() => {
                    last = performance.now();
                    scrollFrame = requestAnimationFrame(tick);
                  }, Math.max(1, pausedUntil - now));
                  return;
                }
                const dt = Math.min(0.1, (now - last) / 1000);
                last = now;
                if (ramp > 0) {
                  elapsed = Math.min(motion.duration, elapsed + dt);
                  acc = motion.at(elapsed);
                } else acc += dt * speed;
                if (acc >= cycleHeight) {
                  acc -= cycleHeight;                 // 回卷：双份内容相同位置 → 无缝
                  elapsed = 0;
                  pausedUntil = now + circlePause * 1000;
                  track._verticalPauseUntil = pausedUntil;
                }
                if (virtualizer) virtualizer.renderAt(acc);
                else setQueueVerticalOffset(track, -acc);
                scrollFrame = requestAnimationFrame(tick);
              };
              scrollFrame = requestAnimationFrame(tick);
            }
          });
        } else {
          // 即使用户关闭了循环，放得下的静态队列也应占满当前可用区；否则在
          // 小分辨率或临时隐藏上/下方组件后会留下不必要的底部空白。
          requestAnimationFrame(() => {
            if (track._queueRebuildGeneration !== rebuildGeneration) return;
            allocateRequesterWidths([track]);
            const lastRow = track.lastElementChild;
            const lastBottom = lastRow
              ? lastRow.offsetTop + lastRow.offsetHeight + (parseFloat(getComputedStyle(lastRow).marginBottom) || 0)
              : 0;
            if (Math.max(track.scrollHeight, lastBottom) <= list.clientHeight + 2) {
              track.classList.add("stage-song-list-track-fill");
              scheduleMeasurements();
            }
          });
        }
      } else if (orderSig !== lastOrderSig) {
        // 仅队列序号变化（如置顶/置低变动引起重编号）：原位更新序号，不动 DOM 结构、不动动画
        lastOrderSig = orderSig;
        const idxEls = host.querySelectorAll("#st-list .stage-song-list-item-index");
        const n = scrollList.length || 1;
        const songsById = new Map(scrollList.map((song) => [String(song.db_id || ""), song]));
        idxEls.forEach((el, i) => {
          const row = el.closest(".stage-song-list-item-root");
          const s = songsById.get(row && row.dataset ? String(row.dataset.dbid || "") : "")
            || scrollList[i % n];
          el.textContent = s && s.is_manual_top && p.style_stage_pin_top !== false ? "▲"
            : s && s.is_manual_bottom && p.style_stage_pin_bottom !== false ? "▼"
            : (s ? queueIndexText(s.current_queue_order > 0 ? s.current_queue_order : (i % n) + 1,
              queueIndexMode(p)) : "");
        });
      }
      if (pinSig !== lastPinSig) {
        lastPinSig = pinSig;
        const pinTopZone = host.querySelector("#st-pin-top");
        const pinBottomZone = host.querySelector("#st-pin-bottom");
        pinTopZone.querySelectorAll(".stage-pin-row-track").forEach(stopHorizontalMarquee);
        pinBottomZone.querySelectorAll(".stage-pin-row-track").forEach(stopHorizontalMarquee);
        pinTopZone.innerHTML = pinZoneHtml(pinTopList, p, "top");
        pinBottomZone.innerHTML = pinZoneHtml(pinBottomList, p, "bottom");
        pinTopZone.className = "stage-pin-top-zone" + ((p.style_stage_pin_top_mode === "single") ? " single" : "")
          + (p.style_stage_pin_top_box === false ? " stage-pin-no-box" : "");
        pinBottomZone.className = "stage-pin-bottom-zone" + ((p.style_stage_pin_bottom_mode === "single") ? " single" : "")
          + (p.style_stage_pin_bottom_box === false ? " stage-pin-no-box" : "");
        pinTopZone.style.display = pinTopList.length ? "" : "none";
        pinBottomZone.style.display = pinBottomList.length ? "" : "none";
        // 仅固定区变化也会压缩/释放滚动区高度；下一帧重新判断是否仍需循环。
        if (!scrollChanged) {
          requestAnimationFrame(() => {
            lastListSig = null;
            render();
          });
        }
      }
      scheduleMeasurements();
    }

    // 置顶/置低固定区：multi=多行竖排（原行为）；single=单行横向，内容超宽时整体横向无缝滚动
    function pinZoneHtml(list, p, mode) {
      if (!list.length) return "";
      const rowMode = (mode === "top" ? p.style_stage_pin_top_mode : p.style_stage_pin_bottom_mode) || "multi";
      const items = list.map((s) => songItemHtml(s, 0, mode)).join("");
      if (rowMode === "single") {
        // 双份内容无缝循环；是否滚动由 applyMeasurements 按实际宽度判定（未超宽不滚）
        return `<div class="stage-pin-row-track">${items}${items}</div>`;
      }
      return items;
    }

    // 超宽自适应：歌名往返、单行置顶/置低横向滚动，均在每次完成后停留。
    function applyMeasurements(roots = null) {
      const p = cfg;
      if (!p) return;
      if (roots == null && measurementFrame) {
        cancelAnimationFrame(measurementFrame);
        measurementFrame = null;
      }
      const nameScroll = p.style_stage_song_name_scroll !== false;
      // 独立滚动启用时，构建条目已将歌名与点歌人拆成两个轨道。
      const userNameScroll = p.style_stage_user_name_scroll === true;
      const nameDuration = Math.max(0.1, Number(p.style_stage_song_name_scroll_speed) || 6);
      const namePause = Math.max(0, Number(p.style_stage_song_name_scroll_pause) || 0);
      const tracks = (selector) => roots == null ? Array.from(host.querySelectorAll(selector))
        : roots.flatMap((root) => Array.from(root.querySelectorAll(selector)));
      const pendingWrites = [];
      const initialStarts = [];
      const measureText = (selector, enabled) => tracks(selector).forEach((track) => {
        const span = track.firstElementChild;
        if (!span) return;
        const dist = span.scrollWidth - track.clientWidth;
        pendingWrites.push(() => {
          if (enabled && dist > 2) {
            track.style.setProperty("--stage-song-pp-dist", `-${dist}px`);
            const resizeResume = resizeScrollMemory && resizeScrollMemory.text.get(songScrollKey(track));
            const resume = resizeResume || takeVirtualTextScrollState(track);
            startSongNameScroll(track, dist, nameDuration, namePause, resume, initialStarts);
          } else {
            stopSongNameScroll(track);
          }
        });
      });
      const pins = roots == null ? Array.from(host.querySelectorAll(".stage-pin-row-track")) : [];
      pins.forEach((track) => {
        const zone = track.parentElement;
        if (!zone || zone.clientWidth < 2) return;  // 分区隐藏时跳过
        const overflow = track.scrollWidth > zone.clientWidth + 2;
        if (overflow) {
          track.classList.add("scrollable");
          const resume = resizeScrollMemory && resizeScrollMemory.pins.get(zone.id);
          startHorizontalMarquee(track, Math.floor(track.children.length / 2),
            p.style_stage_pin_scroll_duration, p.style_stage_pin_scroll_pause, "left", resume);
        } else {
          track.classList.remove("scrollable");
          stopHorizontalMarquee(track);
        }
      });
      // 单行固定区切换到 max-content 后才能测量其内部文字，避免错误地启动嵌套横滚。
      allocateRequesterWidths(roots);
      measureText(".stage-song-list-item-song-name-track", nameScroll);
      measureText(".stage-song-list-item-user-name-track", userNameScroll);
      // 先完成整批尺寸读取，再设置动画起点；只做一次布局屏障，所有新动画仍在本帧启动。
      pendingWrites.forEach((apply) => apply());
      if (initialStarts.length) {
        void initialStarts[0].span.offsetWidth;
        initialStarts.forEach(({ begin }) => begin());
      }
    }

    function allocateRequesterWidths(roots = null) {
      const tracks = roots == null ? Array.from(host.querySelectorAll(".independent-user-scroll"))
        : roots.flatMap((root) => Array.from(root.querySelectorAll(".independent-user-scroll")));
      // 使用本行字体与实际余量分配宽度，无法并排保留八字时上下排列而不互相覆盖。
      const allocations = tracks.map((user) => {
        const main = user.parentElement;
        const style = getComputedStyle(main);
        if (main._requesterRowGap == null) main._requesterRowGap = parseFloat(style.columnGap) || 0;
        const gap = main._requesterRowGap;
        const siblings = Array.from(main.children).filter((node) => node !== user
          && !node.classList.contains("stage-song-list-item-song-name-track"));
        const available = Math.max(0, main.clientWidth - (parseFloat(style.paddingLeft) || 0)
          - (parseFloat(style.paddingRight) || 0) - siblings.reduce((sum, node) => sum + node.offsetWidth + gap, 0));
        const font = parseFloat(getComputedStyle(user.querySelector(".stage-song-list-item-user-name") || user).fontSize) || 14;
        const minimum = Math.max(8, Number(user.style.getPropertyValue("--stage-user-min-chars")) || 8) * font;
        const below = main.classList.contains("username-bottom") || available < minimum + font * 2 + gap;
        const natural = user.querySelector(".stage-song-list-item-user-name-scroll-content").scrollWidth;
        const width = below ? available : Math.max(minimum, Math.min(natural, (available - gap) / 2));
        return { user, main, below, width };
      });
      allocations.forEach(({user, main, below, width}) => {
        main.classList.toggle("username-auto-bottom", below);
        user.style.width = `${width}px`;
      });
    }

    function orderedStageSections(p, lanes) {
      const valid = new Set(["title", "rules", "queue", ...lanes.map((lane) => `notice:${lane.id}`)]);
      const saved = Array.isArray(p.style_stage_section_order) ? p.style_stage_section_order : [];
      const order = saved.map(String).filter((id, index, list) => valid.has(id) && list.indexOf(id) === index);
      ["title", "rules", "queue", ...lanes.map((lane) => `notice:${lane.id}`)].forEach((id) => {
        if (!order.includes(id)) order.push(id);
      });
      return order;
    }

    // 舞台一级布局：标题、规则、队列（含置顶/置底）和每条公告均为同级区块。
    // 通过移动真实节点而非 transform/absolute 定位排序，主题内的固定坐标仍以原始画布计算。
    function applyStageSectionOrder(p, lanes) {
      const zones = host.querySelector("#st-zones");
      if (!zones) return;
      const sections = new Map([
        ["title", host.querySelector("#st-section-title")],
        ["rules", host.querySelector("#st-section-rules")],
        ["queue", host.querySelector("#st-section-queue")],
      ]);
      lanes.forEach((lane) => sections.set(`notice:${lane.id}`, noticeRoots.get(lane.id)));
      orderedStageSections(p, lanes).forEach((id) => {
        const section = sections.get(id);
        if (section && section.parentElement === zones) zones.appendChild(section);
      });
    }

    // 公告栏：每条公告独立显示、独立裁切和独立滚动，可在一级区块排序中分别移动。
    function renderNotice(p) {
      const sig = JSON.stringify([p.board_notice_enable, p.board_notice_text, p.board_notice_single_line,
        p.board_notice_scroll_mode, p.board_notice_speed, p.board_notice_marquee_pause, p.board_notice_direction,
        p.board_notice_lanes, p.style_stage_section_order]);
      if (sig === lastNoticeSig) return;
      lastNoticeSig = sig;
      const lanes = noticeLanesOf(p);
      const laneIds = new Set(lanes.map((lane) => lane.id));
      noticeRoots.forEach((root, id) => {
        if (laneIds.has(id)) return;
        root.querySelectorAll(".stage-notice-track").forEach(stopHorizontalMarquee);
        root.querySelectorAll(".stage-notice-track").forEach(stopReelTicker);
        root.remove();
        noticeRoots.delete(id);
      });
      const zones = host.querySelector("#st-zones");
      lanes.forEach((lane) => {
        let root = noticeRoots.get(lane.id);
        if (!root) {
          root = el(`<section class="stage-section stage-section-notice stage-notice-root" data-section-id="notice:${esc(lane.id)}" data-notice-id="${esc(lane.id)}"></section>`);
          noticeRoots.set(lane.id, root);
          zones.appendChild(root);
        }
        root.querySelectorAll(".stage-notice-track").forEach(stopHorizontalMarquee);
        root.querySelectorAll(".stage-notice-track").forEach(stopReelTicker);
        root.className = "stage-section stage-section-notice stage-notice-root" + (lane.singleLine
          ? " stage-notice-single" : " stage-notice-multiline") + (lane.box ? "" : " stage-notice-no-box");
        if (!lane.enabled || !lane.text.trim()) {
          root.style.display = "none";
          root.innerHTML = "";
          return;
        }
        root.style.display = "";
        if (!lane.singleLine) {
          root.innerHTML = `<div class="stage-notice-content" style="--stage-notice-bg:${listRgba("0f172a", lane.backgroundOpacity, "0f172a")};font-size:${lane.fontSize}px;color:${lane.color};`
            + (lane.outlineEnable ? `-webkit-text-stroke:${lane.outlineWidth}px ${lane.outlineColor};` : "")
            + (lane.shadowEnable ? `text-shadow:0 1px ${lane.shadowBlur}px ${lane.shadowColor};` : "")
            + `">${esc(lane.text)}</div>`;
          return;
        }
        const line = esc(lane.text.replace(/\s*\r?\n\s*/g, "　"));
        const copies = lane.mode === "loop"
          ? `<span class="stage-notice-track-item">${line}</span><span class="stage-notice-track-item">${line}</span>`
          : `<span class="stage-notice-track-item">${line}</span>`;
        const textStyle = `font-size:${lane.fontSize}px;color:${lane.color};`
          + (lane.outlineEnable ? `-webkit-text-stroke:${lane.outlineWidth}px ${lane.outlineColor};` : "")
          + (lane.shadowEnable ? `text-shadow:0 1px ${lane.shadowBlur}px ${lane.shadowColor};` : "");
        const justify = lane.align === "left" ? "flex-start" : (lane.align === "right" ? "flex-end" : "center");
        root.innerHTML = `<div class="stage-notice-content stage-notice-lanes" style="--stage-notice-bg:${listRgba("0f172a", lane.backgroundOpacity, "0f172a")}"><div class="stage-notice-lane" style="${textStyle}--stage-notice-justify:${justify};" data-mode="${lane.mode}" data-direction="${lane.direction}" data-speed="${lane.speed}" data-pause="${lane.pause}"><div class="stage-notice-track">${copies}</div></div></div>`;
        requestAnimationFrame(() => {
          const noticeLane = root.querySelector(".stage-notice-lane");
          const marquee = noticeLane && noticeLane.querySelector(".stage-notice-track");
          const firstItem = marquee && marquee.firstElementChild;
          const itemStyle = firstItem ? window.getComputedStyle(firstItem) : null;
          const textWidth = firstItem ? Math.max(0, firstItem.scrollWidth
            - (parseFloat(itemStyle.paddingLeft) || 0) - (parseFloat(itemStyle.paddingRight) || 0)) : 0;
          if (!noticeLane || !marquee || textWidth <= noticeLane.clientWidth + 2) {
            if (noticeLane) noticeLane.classList.add("stage-notice-static");
            return;
          }
          const duration = Math.max(0.1, Number(noticeLane.dataset.speed) || 20);
          const pause = Math.max(0, Number(noticeLane.dataset.pause) || 0);
          const direction = noticeLane.dataset.direction === "right" ? "right" : "left";
          const resume = resizeScrollMemory && resizeScrollMemory.notices.get(lane.id);
          if (noticeLane.dataset.mode === "reel") {
            startReelTicker(marquee, marquee.scrollWidth - noticeLane.clientWidth, duration, pause, direction, resume);
          } else {
            startHorizontalMarquee(marquee, 1, duration, pause, direction, resume);
          }
        });
      });
      applyStageSectionOrder(p, lanes);
    }

    // SSE quest 事件：立即触发一次 refresh（200ms 防抖，避免事件风暴连发请求）；
    // 点歌结果 Toast 逻辑不变（受 style_show_quest_result 控制；top-center 固定悬浮）
    let refreshTimer = null;
    const debouncedRefresh = () => {
      if (refreshTimer) return;
      refreshTimer = setTimeout(() => {
        refreshTimer = null;
        refresh();
      }, 200);
    };
    const stopStream = Api.eventStream((e) => {
      debouncedRefresh();
      const q = e.quest_result;
      if (!q) return;
      if (cfg && cfg.style_show_quest_result === false) return;
      let wrap = document.querySelector(".toast-wrap");
      if (!wrap) { wrap = document.createElement("div"); wrap.className = "toast-wrap"; document.body.appendChild(wrap); }
      const t = el(`<div class="toast ${q.succeed ? "ok" : "error"}">${esc(q.user_name)} 点歌 ${esc(q.song_name || "")} ${q.succeed ? "成功" : "失败"} ${q.reason ? "（" + esc(q.reason) + "）" : ""}</div>`);
      wrap.appendChild(t);
      while (wrap.children.length > 5) wrap.firstElementChild.remove();  // 堆叠上限：超 5 条移除最旧
      setTimeout(() => t.remove(), 7000);
    });

    // OBS 标题：仅 stage 需要 /api/status/room —— 初始一次 + 60s 一次，结果变化才写 document.title
    if (isOBS) {
      const updateTitle = () => {
        Api.get("/api/status/room", { silent: true }).then((r) => {
          const room = (r && r.connected) ? r.room_id : ((r && r.room_id) || (cfg && cfg.room_id) || "-");
          const title = `OBS | v${(cfg && cfg.app_version) || "py-1.0"} | ${room}`;
          if (title !== lastTitle) { lastTitle = title; document.title = title; }
        }).catch(() => {
          const title = `OBS | v${(cfg && cfg.app_version) || "py-1.0"} | ${(cfg && cfg.room_id) || "-"}`;
          if (title !== lastTitle) { lastTitle = title; document.title = title; }
        });
      };
      updateTitle();
      timers.push(setInterval(updateTitle, 60000));
    }

    refresh();
    timers.push(setInterval(refresh, previewThemeId ? 700 : 3000));
    const onPageShow = (event) => {
      if (!event.persisted) return;
      fullSnapshotNeeded = true;
      refresh();
    };
    window.addEventListener("pageshow", onPageShow);
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => { if (host.isConnected) scheduleMeasurements(); });
    }
    const clockTimer = setInterval(() => {
      const clock = host.querySelector("#st-clock");
      if (!clock) return;
      const d = new Date();
      const pad = (n) => String(n).padStart(2, "0");
      clock.textContent = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    }, 1000);
    timers.push(clockTimer);
    // OBS 源缩放会改变布局。一次拖拽会连续触发大量 resize：第一帧先记住所有
    // 可滚动条目的真实可见位置，等待尺寸稳定后才统一重排并恢复，避免每一帧都从
    // 起点重新开始。150ms 内的新 resize 属于同一次调整，始终沿用最初的主位置。
    const onResize = () => {
      if (!resizeScrollMemory) resizeScrollMemory = captureResizeScrollState();
      invalidateQueueViewport();
      if (resizeSettleTimer) clearTimeout(resizeSettleTimer);
      resizeSettleTimer = setTimeout(() => {
        resizeSettleTimer = null;
        // 可视区改变会决定队列是否需要循环，尺寸稳定后再重新做一次高度判定。
        lastListSig = null;
        lastNoticeSig = null;
        render();
        requestAnimationFrame(() => requestAnimationFrame(() => {
          // render、公告重建和 applyMeasurements 都已使用同一份恢复状态后再释放。
          resizeScrollMemory = null;
        }));
      }, 150);
    };
    window.addEventListener("resize", onResize);
    window.addEventListener("stage-theme-ready", onResize);
    // 后加载的主题字体会改变字宽和行高，沿用尺寸恢复链路重测并保留可见位置，避免缓存备用字体的测量结果。
    const onFontsChanged = () => { if (host.isConnected) onResize(); };
    if (document.fonts && document.fonts.addEventListener) {
      document.fonts.addEventListener("loadingdone", onFontsChanged);
      document.fonts.addEventListener("loadingerror", onFontsChanged);
    }
    if (isOBS && /Chrome\/(\d+)/.test(navigator.userAgent)) {
      const v = parseInt(navigator.userAgent.match(/Chrome\/(\d+)/)[1]);
      if (v < 84) toast("当前运行环境版本过低，最低要求：Chrome >= 84、OBS >= 27.2.4", "error");
    }
    window.addEventListener("beforeunload", () => {
      timers.forEach(clearInterval);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("stage-theme-ready", onResize);
      window.removeEventListener("pageshow", onPageShow);
      if (document.fonts && document.fonts.removeEventListener) {
        document.fonts.removeEventListener("loadingdone", onFontsChanged);
        document.fonts.removeEventListener("loadingerror", onFontsChanged);
      }
      if (scrollTimer) clearTimeout(scrollTimer);
      if (scrollFrame) cancelAnimationFrame(scrollFrame);
      if (resizeSettleTimer) clearTimeout(resizeSettleTimer);
      if (queueViewportRefreshFrame) cancelAnimationFrame(queueViewportRefreshFrame);
      if (measurementFrame) cancelAnimationFrame(measurementFrame);
      if (queueViewportResizeObserver) queueViewportResizeObserver.disconnect();
      stopVerticalPingPong(host.querySelector("#st-track"));
      if (refreshTimer) clearTimeout(refreshTimer);
      noticeRoots.forEach((root) => {
        root.querySelectorAll(".stage-notice-track").forEach(stopHorizontalMarquee);
        root.querySelectorAll(".stage-notice-track").forEach(stopReelTicker);
      });
      if (stopStream) stopStream();
    });
  }

  function boot() {
    stage();
  }

  return { boot };
})();
