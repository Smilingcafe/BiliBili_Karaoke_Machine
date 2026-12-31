# 使用本机 Edge 验证舞台虚拟队列的节点复用和真实 CSS 动画，不连接直播间或读取业务数据。
import argparse
import html
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import uuid


HARNESS = r'''<!doctype html><meta charset="utf-8">
<style>
.stage-root { width: 520px; }
.viewport { height: 180px; overflow: hidden; }
.track { position: relative; }
.stage-song-list-virtual-row { position: absolute; width: 100%; }
.stage-song-list-item-root { height: 60px; }
.stage-song-list-item-song-name-track { width: 220px; overflow: hidden; white-space: nowrap; }
.text { display: inline-block; font: 30px sans-serif; white-space: nowrap; }
</style><script src="obs-test.js"></script><body data-test-state="running"><pre id="result"></pre>
<script>
async function tests() {
  const assert = (value, message) => { if (!value) throw new Error(message); };
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const api = Obs;
  for (const repeat of [false, true]) {
    const root = document.createElement('div'); root.className = 'stage-root';
    root.innerHTML = '<div class="viewport"><div class="track"></div></div>';
    document.body.appendChild(root);
    const list = root.firstElementChild, track = list.firstElementChild;
    const memory = new Map();
    const key = item => item.closest('.stage-song-list-virtual-row').dataset.stageScrollCopy + ':' + item.dataset.song;
    let initialized = 0;
    const measure = () => track.querySelectorAll('.stage-song-list-item-song-name-track').forEach(item => {
      const dist = item.firstElementChild.scrollWidth - item.clientWidth;
      const resume = memory.get(key(item)); memory.delete(key(item));
      const previous = item._songScrollStop;
      api.startSongNameScroll(item, dist, 7.25, 0.6, resume);
      if (previous !== item._songScrollStop) initialized++;
    });
    const layout = { height: 32 * 60, entries: Array.from({length: 32}, (_, index) => ({
      top: index * 60, bottom: (index + 1) * 60, height: 60,
      html: `<div class="stage-song-list-item-root"><div data-song="${index}" class="stage-song-list-item-song-name-track"><span class="text">${'长歌名'.repeat(36)} 测试观众</span></div></div>`
    })) };
    const renderer = api.createQueueViewportRenderer(track, list, layout, repeat, measure, row => {
      (row || track).querySelectorAll('.stage-song-list-item-song-name-track').forEach(item => memory.set(key(item), {
        progress: -api.translateOf(item.firstElementChild).x / item._songScrollDistance,
        forward: item._songScrollForward
      }));
    });
    renderer.renderAt(120);
    measure();
    const active = track.querySelector('[data-song="4"]');
    assert(active && active._songScrollStop, '新行未在绘制前启动横向动画');
    const span = active.firstElementChild;
    getComputedStyle(span).transform;
    const animation = span.getAnimations()[0];
    assert(animation, '未建立真实 CSS transition');
    assert(animation.effect.getComputedTiming().duration === 7250, '配置的单程时长未生效');
    animation.pause(); animation.currentTime = 3625;
    const beforeX = api.translateOf(span).x;
    assert(beforeX < -2 && beforeX > -active._songScrollDistance, '未能定位滚动中间帧');
    const animator = active._songScrollStop;
    const initialCount = initialized;
    for (let n = 0; n < 40; n++) {
      renderer.renderAt(n % 2 ? 120 : 260);
      assert(track.querySelector('[data-song="4"]') === active, 'Visible song DOM replaced during vertical window update');
      assert(active._songScrollStop === animator, '窗口跨行重启了横向动画');
      assert(Math.abs(api.translateOf(span).x - beforeX) < 0.1, '窗口跨行导致歌名位置闪回');
      assert(span.getAnimations()[0] === animation, '窗口跨行取消了 CSS 动画');
      assert(track.children.length <= 16, '虚拟窗口保留了过多离屏条目');
    }
    assert(initialized >= initialCount, '测量计数异常');
    renderer.renderAt(1100);
    assert(Array.from(track.querySelectorAll('.stage-song-list-item-song-name-track')).every(item => item._songScrollStop), 'New rows were not initialized before painting');
    assert(!active.isConnected && !active._songScrollStop, '离屏歌曲的动画未停止清理');
    renderer.renderAt(120);
    const restored = track.querySelector('[data-song="4"]');
    assert(restored && restored._songScrollStop, '返回窗口时歌曲未恢复动画');
    assert(Math.abs(api.translateOf(restored.firstElementChild).x - beforeX) < 0.1, '返回窗口时丢失已保存的歌名进度');
    track.querySelectorAll('.stage-song-list-item-song-name-track').forEach(api.stopSongNameScroll);
    root.remove();
  }
  const item = document.createElement('div');
  item.innerHTML = '<span class="text">完成后延迟测试</span>'; document.body.appendChild(item);
  api.startSongNameScroll(item, 80, 0.2, 0.6);
  item.firstElementChild.dispatchEvent(new TransitionEvent('transitionend', {propertyName: 'transform'}));
  await delay(200);
  assert(item._songScrollForward === true, '尚未结束配置延迟就反向滚动');
  await delay(450);
  assert(item._songScrollForward === false, '配置延迟结束后未反向滚动');
  api.stopSongNameScroll(item); item.remove();
}
async function stageTests() {
  const assert = (ok, message) => { if (!ok) throw new Error(message); };
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const mount = document.createElement('div'); mount.id = 'obs'; document.body.appendChild(mount);
  const style = document.createElement('style');
  style.textContent = '#st-list{height:240px!important;max-height:240px!important;overflow:hidden;position:relative}#st-track{position:relative}.stage-song-list-item-root{height:60px!important;margin:0!important;padding:0!important;box-sizing:border-box}.stage-song-list-item-gap{height:20px!important}';
  document.head.appendChild(style);
  Obs.boot();
  const base = {style_loop_list:true,style_loop_list_gap:1,style_loop_list_row_duration:1,
    style_loop_list_circle_pause:0.5,style_stage_item_height:60,style_stage_song_name_scroll:true,
    style_stage_song_name_scroll_speed:7.25,style_stage_song_name_scroll_pause:0.6};
  const makeSongs = n => Array.from({length:n},(_,i)=>({db_id:i+1,song_name:'歌曲'+i,user_name:'观众'+i,current_queue_order:i+1}));
  const track = document.querySelector('#st-track');
  const offset = () => Math.abs(track._queueVerticalOffset || 0);
  const y = id => {
    const row = Array.from(track.querySelectorAll('[data-dbid]')).find(r=>r.dataset.dbid===String(id));
    return row && (row.getBoundingClientRect().top-document.querySelector('#st-list').getBoundingClientRect().top)/Number(document.querySelector('.stage-root').dataset.nativeScale);
  };
  for (const [mode,n,step] of [['loop',8,0],['pingpong',8,0],['loop',24,0],['pingpong',24,0],['loop',8,0.1]]) {
    // 切换模式先清空测试队列，确保首次启动停留不沿用上一轮状态。
    window.stageTest.update(base,[]); await delay(40);
    let songs=makeSongs(n), cfg={...base,style_loop_list_mode:mode,style_loop_list_step_wait:step};
    window.stageTest.update(cfg,songs); await delay(180);
    assert(offset()<0.1,mode+':首次启动没有等待配置延迟');
    songs=songs.map(s=>({...s,is_halted:s.db_id===2})); window.stageTest.update(cfg,songs); await delay(170);
    assert(offset()<0.1,mode+':挂起变化丢失剩余停留时间');
    await delay(850);
    assert(offset()>2,mode+':初始延迟结束后没有滚动');
    const anchor=step ? Number(track.firstElementChild.dataset.dbid) : 3;
    const before=y(anchor);
    songs=songs.map(s=>({...s,is_halted:false})); window.stageTest.update(cfg,songs); await delay(40);
    assert(Math.abs(y(anchor)-before)<8,mode+':取消挂起重置滚动位置');
    const beforeAdd=y(anchor); songs=[{db_id:100,song_name:'新增',user_name:'测试'},...songs];
    window.stageTest.update(cfg,songs); await delay(40);
    assert(Math.abs(y(anchor)-beforeAdd)<8,mode+':在前方新增歌曲导致位置跳动');
    const beforeDelete=y(anchor); songs=songs.filter(s=>s.db_id!==100);
    window.stageTest.update(cfg,songs); await delay(40);
    assert(Math.abs(y(anchor)-beforeDelete)<8,mode+':删除前方歌曲导致位置跳动');
    {
      const rows=Array.from(track.querySelectorAll('[data-dbid]')).map(r=>({id:Number(r.dataset.dbid),y:y(r.dataset.dbid)}));
      const leading=rows.filter(r=>r.y+60>0).sort((a,b)=>Math.abs(a.y)-Math.abs(b.y))[0];
      const neighbor=rows.filter(r=>r.id!==leading.id&&r.y+60>0).sort((a,b)=>Math.abs(a.y)-Math.abs(b.y))[0];
      const adjacent=neighbor.y; songs=songs.filter(s=>s.db_id!==leading.id); window.stageTest.update(cfg,songs); await delay(40);
      assert(Math.abs(y(neighbor.id)-adjacent)<8,mode+':删除锚点后没有保持相邻行');
    }
  }
}
tests().then(stageTests).then(() => {document.body.dataset.testState='passed'; document.getElementById('result').textContent='PASS: 横向动画与舞台双模式/逐首滚动、初始及剩余延迟、挂起恢复、增删歌曲位置保持';})
.catch(error => {document.body.dataset.testState='failed'; document.getElementById('result').textContent=error.stack;});
</script>'''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parent.parent / 'web/js/obs.js')
    parser.add_argument('--browser', type=Path)
    args = parser.parse_args()
    browser = args.browser or Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
    if not browser.is_file():
        parser.error('找不到 Edge，请通过 --browser 指定本机 Chromium 浏览器')
    source = args.source.read_text(encoding='utf-8')
    marker = 'return { boot };'
    if source.count(marker) != 1:
        raise RuntimeError('舞台脚本测试入口无法唯一定位')
    source = source.replace(marker, 'return { boot, createQueueViewportRenderer, startSongNameScroll, stopSongNameScroll, translateOf, startVerticalPingPong, stopVerticalPingPong, setQueueVerticalOffset };')
    hook = '    refresh();\n    timers.push(setInterval(refresh, previewThemeId ? 700 : 3000));'
    if source.count(hook) != 1:
        raise RuntimeError('舞台隔离测试入口无法唯一定位')
    source = source.replace(hook, '    window.stageTest = {update: (config, items) => {cfg=config;songs=items;render();}};')
    test_dir = Path(tempfile.gettempdir()) / ('stage-scroll-test-' + uuid.uuid4().hex)
    test_dir.mkdir()
    try:
        (test_dir / 'obs-test.js').write_text(source, encoding='utf-8')
        harness = HARNESS.replace('<script src="obs-test.js">', '<script>window.Api={eventStream:()=>()=>{}};window.requestAnimationFrame=fn=>setTimeout(()=>fn(performance.now()),16);window.cancelAnimationFrame=clearTimeout;</script><script src="obs-test.js">')
        (test_dir / 'test.html').write_text(harness, encoding='utf-8')
        completed = subprocess.run([
            str(browser), '--headless', '--disable-gpu', '--no-first-run', '--disable-extensions',
            '--no-default-browser-check', '--allow-file-access-from-files',
            '--user-data-dir=' + str(test_dir / 'profile'), '--dump-dom', '--virtual-time-budget=15000',
            (test_dir / 'test.html').as_uri(),
        ], capture_output=True, timeout=35, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        output = completed.stdout.decode('utf-8', errors='replace')
        if 'data-test-state="passed"' not in output:
            error = re.search(r'<pre id="result">(.*?)</pre>', output, re.S)
            print(html.unescape(error.group(1)) if error else completed.stderr.decode('utf-8', errors='replace')[-2500:])
            return 1
        print('PASS: browser CSS duration, retained rows/animations in both vertical modes, resume, cleanup, pause')
        return 0
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
