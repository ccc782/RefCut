/* RefCut 前端
   -----------
   界面照 ChatCut Desktop 的浅色工作台：左侧栏 + AI 面板一整列 +
   右侧媒体池/预览 + 底部多轨时间线。

   时间线的真身是 Python 内核里的工程文档（core/doc.py）。
   这里不自己改数据：每个动作都发给内核，内核改完把新文档推回来。
*/

const $ = (id) => document.getElementById(id);
const RECENT_KEY = 'refcut.recent-projects';

/* 页面被最小化 / 切到后台时 document.visibilityState === 'hidden'，
   此时 requestAnimationFrame 完全不触发——以前首帧渲染挂在 rAF 上，
   导入素材后预览就是一片空白，直到用户手动动一下窗口才出画。
   这里给所有「必须发生」的渲染加一条 setTimeout 兜底：
   谁先到算谁，重复执行由调用方自己幂等。 */
function soon(fn, ms = 32) {
  let done = false;
  const once = () => { if (done) return; done = true; try { fn(); } catch (e) { console.error(e); } };
  requestAnimationFrame(once);
  setTimeout(once, ms);
}

/* ── 删素材 ────────────────────────────────────────────────
   剪映的媒体池右键有「删除」，删之前会告诉你这条被几段用了。
   两种落法：
     只删素材   → 池子里没了，时间线上的段留着但画面空着（缺失素材）
     一起删     → 引用它的段也一并删掉 */

function forgetAssetCache(ids) {
  for (const id of ids) {
    delete state.thumbs[id];
    delete state.peaks[id];
    delete state.urls[id];
    delete state.proxy[id];
    for (const k of Object.keys(state.strips)) {
      if (k.startsWith(id + ':')) delete state.strips[k];
    }
    for (const k of Object.keys(state.stripAsked)) {
      if (k.startsWith(id + ':')) delete state.stripAsked[k];
    }
    for (const k of Object.keys(state.peakAsked)) {
      if (k === id) delete state.peakAsked[k];
    }
  }
  // 缩略图是一次全量拉的，清掉一条就得让下次 renderMedia 重新问一遍
  state._thumbAsked = false;
}

async function removeAssetsNow(ids, dropClips) {
  if (!ids || !ids.length) return;
  const r = await bridge.op({ op: 'remove_assets', ids, drop_clips: !!dropClips });
  if (!r || !r.ok) { toast((r && r.error) || '删不掉'); return; }
  const gone = (r.removed && r.removed.removed) || ids;
  forgetAssetCache(gone);
  if (gone.includes(state.assetId)) state.assetId = null;
  state.assetMulti = (state.assetMulti || []).filter((x) => !gone.includes(x));
  applyDoc(r);
  const nClip = (r.removed && (r.removed.clips || []).length) || 0;
  toast(dropClips
    ? `已删除 ${gone.length} 条素材${nClip ? `和 ${nClip} 段` : ''}`
    : `已从媒体池删除 ${gone.length} 条`);
}

async function deleteAssets(ids) {
  ids = (ids || []).filter(Boolean);
  if (!ids.length) { toast('先选一条素材'); return; }
  let usage = null;
  try { usage = await bridge.assetUsage(ids); } catch (e) { usage = null; }
  const items = (usage && usage.ok && usage.items) || [];
  const used = items.filter((it) => it.count > 0);
  if (!used.length) { removeAssetsNow(ids, false); return; }

  const total = used.reduce((s, it) => s + it.count, 0);
  const body = $('asset-del-body');
  if (body) {
    body.innerHTML = `
      <p>${used.length > 1 ? `这 ${used.length} 条素材` : '这条素材'}在时间线上被 <b>${total}</b> 段引用：</p>
      <ul class="ad-list">
        ${used.slice(0, 8).map((it) => `<li>${esc(it.name)}<span>${it.count} 段</span></li>`).join('')}
      </ul>
      <p class="ad-note">只删素材：片段留着，画面空着。<br>一起删：引用它的片段也删掉。</p>`;
  }
  const once = (fn) => {
    const wrap = async (e) => {
      e.preventDefault(); e.stopPropagation();
      ['asset-del-cancel', 'asset-del-only', 'asset-del-all'].forEach((id) => {
        const b = $(id); if (b) b.onclick = null;
      });
      closeModal('asset-del-modal');
      await fn();
    };
    return wrap;
  };
  const bc = $('asset-del-cancel'), bo = $('asset-del-only'), ba = $('asset-del-all');
  if (bc) bc.onclick = once(async () => {});
  if (bo) bo.onclick = once(() => removeAssetsNow(ids, false));
  if (ba) ba.onclick = once(() => removeAssetsNow(ids, true));
  openModal('asset-del-modal');
}

const state = {
  doc: null,          // 内核推过来的工程快照
  selected: null,     // 选中的片段 id
  multi: [],          // 多选（剪映框选 / Ctrl 点选）：里面也包含 selected
  assetId: null,      // 媒体池里选中的素材
  assetMulti: [],     // 媒体池多选（Ctrl 点选 / Shift 连选）
  focusArea: '',      // 最后一次点的是哪块：media / timeline（决定 Del 删什么）
  playhead: 0,
  zoom: 18,           // 每秒像素（照 ChatCut 空时间线的默认视野，10 秒一格）
  offset: 0,
  mode: 'edl',
  busy: false,
  agents: [],
  screen: 'home',
  mediaTab: 'pool',
  playing: false,
  // 预览静音：只掐出声，不动轨道 / 片段自己的 muted 标记。
  // 默认开着——AI 这边一按播放，扬声器不出声；用户想听就点喇叭或按 M。
  muted: true,
  recent: [],
  assets: {},         // 本机资产库：设计风格 / 角色 / 产品 / 音色
  assetTab: 'style',
  projView: 'grid',
  projSort: 'recent',
  calView: 'week',
  calAnchor: new Date(),
  connTab: 'find',
  connQ: '',
  aiMore: false,
  fps: 30,
  search: '',
  strips: {},         // assetId -> 缩略图条
  peaks: {},          // assetId -> 波形
  thumbs: {},         // assetId -> 一张缩略图（窄段铺底用）
  urls: {},           // assetId -> file:// 地址
  proxy: {},          // assetId -> 720p 代理地址（预览用，导出仍走原片）
  stripAsked: {},
  peakAsked: {},
};

/* ─────────────────────── 和 Python 的桥 ─────────────────────── */

/* pywebview 把 Python 的方法挂在 window.pywebview.api 上，而且要等
   pywebviewready 事件之后才有。以前这里只认 window.refcut，那个名字
   根本不存在，所以每个按钮点下去都是空响。这里两种都认。 */
const bridge = {
  get api() {
    if (window.pywebview && window.pywebview.api) return window.pywebview.api;
    if (window.refcut) return window.refcut;      // 静态预览页用的假桥
    return null;
  },

  get ready() { return !!this.api; },

  wait(ms = 4000) {
    if (this.ready) return Promise.resolve(true);
    return new Promise((resolve) => {
      let done = false;
      const ok = () => { if (!done) { done = true; resolve(true); } };
      window.addEventListener('pywebviewready', ok, { once: true });
      const t0 = Date.now();
      const tick = setInterval(() => {
        if (this.ready) { clearInterval(tick); ok(); }
        else if (Date.now() - t0 > ms) { clearInterval(tick); done = true; resolve(this.ready); }
      }, 60);
    });
  },

  async call(name, ...args) {
    const api = this.api;
    if (!api || typeof api[name] !== 'function') return null;
    try {
      return await api[name](...args);
    } catch (err) {
      console.error('[bridge]', name, err);
      toast('调用失败：' + name);
      return null;
    }
  },

  async pickMedia()      { return this.call('pick_media'); },
  async addPaths(paths)  { return this.call('add_paths', paths); },
  async assetUsage(ids)  { return this.call('asset_usage', ids || []); },
  async pickRef()        { return this.call('pick_ref'); },
  async docState()       { return this.call('doc_state'); },
  async op(payload)      { return this.call('op', payload); },
  async undo()           { return this.call('undo'); },
  async redo()           { return this.call('redo'); },
  async strip(id, n)     { return this.call('strip', id, n); },
  async peaks(id, n)     { return this.call('peaks', id, n); },
  async thumbs()         { return this.call('thumbs'); },
  async mediaUrl(id)     { return this.call('media_url', id); },
  async imageUrl(p)      { return this.call('image_url', p); },
  async generate(mode)   { return this.call('generate', mode); },
  async exportVideo(q)   { return this.call('export', '', q || 'high'); },
  async previewClip()    { return this.call('preview'); },
  async saveProject()    { return this.call('save_project'); },
  async openProject()    { return this.call('open_project'); },
  async openPath(p)      { return this.call('open_project_path', p); },
  async newProject()     { return this.call('new_project'); },
  async listProjects()   { return this.call('list_projects'); },
  async projectThumb(p)  { return this.call('project_thumb', p); },
  async deleteProject(p) { return this.call('delete_project', p); },
  async pickReferenceTemplate() { return this.call('pick_reference_template'); },
  async saveReferenceTemplate(a) { return this.call('save_reference_template', a); },
  async listAgents()     { return this.call('list_agents'); },
  async agentsScan(deep){ return this.call('agents_scan', !!deep); },
  async testAgent(who)   { return this.call('test_agent', who || ''); },
  async mcpDetect()      { return this.call('mcp_detect'); },
  async mcpConnect(id)   { return this.call('mcp_connect', id); },
  async mcpDisconnect(id){ return this.call('mcp_disconnect', id); },
  async mcpManual()      { return this.call('mcp_manual'); },
  async mcpWriteConfig(id){ return this.call('mcp_write_config', id); },
  async pollMcp()        { return this.call('poll_mcp'); },
  async templates()      { return this.call('templates'); },
  async addPageClip(id, at, dur, params) {
    return this.call('add_page_clip', id, at, dur, params);
  },
  async lintCheck()      { return this.call('lint_check'); },
  async pagePreview(id)  { return this.call('page_preview', id); },
  async agentSend(who, text) { return this.call('agent_send', text, who); },
  async agentCancel()    { return this.call('agent_cancel'); },
  async reportUi(p)      { return this.call('report_ui', p && p.playhead, p && p.muted, p && p.previewReady); },
  async exportProject()  { return this.call('export_project'); },
  async importFilm(path) { return this.call('import_film', path || ''); },
  async exportJianying(reg) { return this.call('export_jianying', reg !== false); },
  async importJianying(path) { return this.call('import_jianying', path || ''); },
  async syncJianying(path) { return this.call('sync_jianying', path || ''); },
  async hfStatus() { return this.call('hf_status'); },
  async renderTitle(t, s, d, tag, at) {
    return this.call('render_title', t, s || '', d || 3.0, tag || '', at == null ? null : at);
  },
  async exportFcpxml() { return this.call('export_fcpxml'); },
  async exportOtio() { return this.call('export_otio'); },
  async exportXmeml() { return this.call('export_xmeml'); },
  async asrEngine() { return this.call('asr_engine'); },
  async asrEnsure(id) { return this.call('asr_ensure', id); },
  async setAsrEngine(name) { return this.call('set_asr_engine', name); },
  async library()        { return this.call('library'); },
  async transcribe(id)   { return this.call('transcribe', id || ''); },
  async recoverable()    { return this.call('recoverable'); },
  async recover(path)    { return this.call('recover', path); },
  async discardRecovery(p){ return this.call('discard_recovery', p); },
  async appInfo()        { return this.call('app_info'); },
  async openDataDir(w)   { return this.call('open_data_dir', w || 'data'); },
  async openExternal(u)  { return this.call('open_external', u || ''); },
  async proxyUrl(id)     { return this.call('proxy_url', id || ''); },
  async transcript(id)   { return this.call('transcript', id || ''); },
  async setSegmentText(o) { return this.call('set_segment_text', o || {}); },
  async cutFillers(ranges) { return this.call('cut_fillers', ranges || []); },
  async detectFillers(id)  { return this.call('detect_fillers', id || ''); },
  async skills()        { return this.call('skills'); },
  async runSkill(id, params) { return this.call('run_skill', id || '', params || {}); },
  async rules()         { return this.call('rules'); },
  async rulesMine()     { return this.call('rules_mine'); },
  async prefAdd(t)      { return this.call('pref_add', t || ''); },
  async prefDel(id)     { return this.call('pref_del', id || ''); },
  async prefClear()     { return this.call('pref_clear'); },
  async memoryClear()   { return this.call('memory_clear'); },
  async memAdd(o)       { return this.call('mem_add', o); },
  async memDel(o)       { return this.call('mem_del', o); },
  async cancelTranscribe() { return this.call('cancel_transcribe'); },
  async understand(id)   { return this.call('understand', id || ''); },
  async scene(id)        { return this.call('scene', id || ''); },
  async editPlan(id)     { return this.call('edit_plan', id || ''); },
  async plan(id)         { return this.call('plan', id || ''); },
};

/* ─────────────────────── 提示 ─────────────────────── */

let toastTimer = null;
function toast(text, ms = 2200) {
  const el = $('toast');
  el.textContent = text;
  el.classList.add('show');
  clearTimeout(toastTimer);
  /* 淡出后把文字也清掉：以前只摘 show，文本还留在 DOM 里，
     无障碍树/自动化一直读得到「正在导出……」，看起来像任务没结束。 */
  toastTimer = setTimeout(() => {
    el.classList.remove('show');
    el.textContent = '';
  }, ms);
}

function progress(pct) {
  $('progress-bar').style.width = pct > 0 ? pct + '%' : '0%';
}

/* ─────────────────────── 时间格式 ─────────────────────── */

function fmt(t) {
  t = Math.max(0, t || 0);
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  if (t < 60) return (t % 1 ? t.toFixed(1) : t.toFixed(0)) + 's';
  return `${m}:${s.toFixed(1).padStart(4, '0')}`;
}

/* mm:ss:ff，和 ChatCut 时间线标尺一致 */
function timecode(t, ms) {
  t = Math.max(0, t || 0);
  const fps = state.fps || 30;
  const p = (n) => String(n).padStart(2, '0');
  if (ms) {
    const m = Math.floor(t / 60);
    const s = t - m * 60;
    return `${p(m)}:${s.toFixed(3).padStart(6, '0')}`;
  }
  const total = Math.floor(t * fps + 1e-6);
  const ff = total % fps;
  const totalSec = Math.floor(total / fps);
  const ss = totalSec % 60;
  const mm = Math.floor(totalSec / 60);
  return `${p(mm)}:${p(ss)}:${p(ff)}`;
}

/* ─────────────────────── 屏幕切换 ─────────────────────── */

const PAGE_NAMES = ['projects', 'assets', 'tasks', 'connectors', 'skills'];

function showScreen(name) {
  const isPages = PAGE_NAMES.includes(name);
  state.screen = name;
  document.body.classList.toggle('screen-home', name === 'home');
  document.body.classList.toggle('screen-editor', name === 'editor');
  document.body.classList.toggle('screen-pages', isPages);
  $('home').hidden = name !== 'home';
  $('editor').hidden = name !== 'editor';
  const pages = $('pages');
  if (pages) pages.hidden = !isPages;
  PAGE_NAMES.forEach((p) => {
    const sec = $('page-' + p);
    if (sec) sec.hidden = p !== name;
  });

  const navMap = {
    projects: 'nav-projects',
    assets: 'nav-assets',
    tasks: 'nav-tasks',
    connectors: 'nav-agents',
    skills: 'nav-skills',
  };
  ['nav-new', 'nav-projects', 'nav-assets', 'nav-tasks', 'nav-agents', 'nav-skills'].forEach((id) => {
    const b = $(id);
    if (b) b.classList.toggle('on', navMap[name] === id);
  });

  if (name === 'projects') renderProjectsPage();
  if (name === 'assets') renderAssetsPage();
  if (name === 'tasks') renderTasksPage();
  if (name === 'connectors') renderConnectorsPage();
  if (name === 'skills') renderSkillsPage();
  if (name === 'editor') soon(() => renderTimeline());
}

function showEditor() { showScreen('editor'); }
function showHome() { showScreen('home'); renderRecent(); }

/* ─────────────────────── 崩溃恢复 / 引导 / 关于 ─────────────────────── */

function openModal(id) { const m = $(id); if (m) m.hidden = false; }
function closeModal(id) { const m = $(id); if (m) m.hidden = true; if (id === 'filler-modal') document.body.classList.remove('filler-open'); }

async function checkRecovery() {
  const r = await bridge.recoverable();
  if (!r || !r.ok || !r.items || !r.items.length) return;

  const list = $('recover-list');
  list.innerHTML = r.items.map((it, i) => `
    <div class="recover-item${i === 0 ? ' on' : ''}" data-path="${escAttr(it.path)}">
      <div class="ri-main">
        <div class="ri-name">${esc(it.name)}</div>
        <div class="ri-meta">${it.clips} 个片段 · ${it.ageText}自动保存</div>
      </div>
    </div>`).join('');

  list.querySelectorAll('.recover-item').forEach((el) => {
    el.onclick = () => {
      list.querySelectorAll('.recover-item').forEach((x) => x.classList.remove('on'));
      el.classList.add('on');
    };
  });

  $('recover-yes').onclick = async () => {
    const sel = list.querySelector('.recover-item.on');
    if (!sel) return;
    const res = await bridge.recover(sel.dataset.path);
    closeModal('recover-modal');
    if (res && res.ok) {
      applyDoc(res, true);
      toast('已恢复上次的工程');
    } else {
      toast('恢复失败');
    }
  };

  $('recover-skip').onclick = async () => {
    const sel = list.querySelector('.recover-item.on');
    if (sel) await bridge.discardRecovery(sel.dataset.path);
    closeModal('recover-modal');
  };

  openModal('recover-modal');
  // 20 秒后自动收起，绝不长时间挡画面（存档文件还在，下次还能恢复）
  clearTimeout(checkRecovery._timer);
  checkRecovery._timer = setTimeout(() => closeModal('recover-modal'), 20000);
}

async function showAbout() {
  const info = await bridge.appInfo();
  if (!info) return;
  $('about-body').innerHTML = `
    <div class="info-row"><span class="k">版本</span><span class="v">${esc(info.version)}</span></div>
    <div class="info-row"><span class="k">数据目录</span><span class="v">${esc(info.dataDir)}</span></div>
    <div class="info-row"><span class="k">自动保存</span><span class="v">${esc(info.autosaveDir)}</span></div>
    <div class="info-row"><span class="k">备份</span><span class="v">${esc(info.backupDir)}</span></div>
    <div class="info-row"><span class="k">日志</span><span class="v">${esc(info.logDir)}</span></div>
    <div class="info-row"><span class="k">Python</span><span class="v">${esc(info.python)}</span></div>`;
  openModal('about-modal');
}

/* ─────────────────────── Agent 接入 ─────────────────────── */

const AGENT_ICON = { 'claude-code': 'C', 'codex': 'X', 'hermes-agent': 'H' };

async function openAgentModal() {
  const list = $('agent-list');
  if (!list) return;

  // 先把面板弹出来，再等检测——不能点了一下什么都没发生
  list.innerHTML = '<span class="agent-loading">正在检测本机 Agent…</span>';
  openModal('agent-modal');

  const r = await bridge.mcpDetect();
  if (!r || !r.ok) {
    list.innerHTML = `<span style="font-size:12px;color:#8b8880">检测失败</span>`;
    return;
  }

  const agents = r.agents || {};

  // 照 ChatCut：一排圆形 chip，已连的变绿
  const ICONS = {
    'claude-code': { cls: 'claude', mark: 'C', name: 'Claude Code' },
    'codex': { cls: 'codex', mark: 'X', name: 'Codex' },
    'hermes-agent': { cls: 'hermes', mark: 'H', name: 'Hermes' },
    'generic': { cls: 'generic', mark: '?', name: '其他 Agent' },
  };

  const order = ['claude-code', 'codex', 'hermes-agent', 'generic'];
  const chips = order.map((id) => {
    const a = agents[id] || {};
    const icon = ICONS[id] || { cls: 'generic', mark: '?', name: id };
    const connected = !!a.connected;
    const installed = a.installed !== false;
    const cls = connected ? 'on' : (installed ? '' : 'miss');
    const state = connected ? '已连接' : (installed ? '' : '未安装');
    return `
      <button class="agent-chip ${cls}" data-id="${escAttr(id)}"
              title="${escAttr(a.path || a.configPath || '')}">
        <span class="agent-chip-icon ${icon.cls}">${icon.mark}</span>
        <span>${esc(icon.name)}</span>
        ${state ? `<span class="agent-chip-state">${state}</span>` : ''}
      </button>`;
  }).join('');

  list.innerHTML = chips;

  list.querySelectorAll('.agent-chip').forEach((el) => {
    if (el.classList.contains('miss')) return;
    el.onclick = async () => {
      const id = el.dataset.id;
      const wasOn = el.classList.contains('on');
      if (el.classList.contains('busy')) return;   // 已经点过了，别叠加
      el.classList.add('busy');
      el.style.pointerEvents = 'none';
      // 后端已经改成后台线程 + 事件回推：这里 await 只等"已受理"，
      // 真正结果走 RefCutUI.mcpResult，界面不会卡住。
      const res = wasOn
        ? await bridge.mcpDisconnect(id)
        : await bridge.mcpConnect(id);
      if (res && res.pending) return;              // 等事件
      el.classList.remove('busy');
      el.style.pointerEvents = '';
      if (res && res.ok) {
        toast(res.message || (wasOn ? '已断开' : '已接入'));
        await openAgentModal();
        return;
      }
      // CLI 注册失败，试直接写配置文件
      const w = await bridge.mcpWriteConfig(id);
      if (w && w.ok) {
        toast(w.message || '已写入配置');
        await openAgentModal();
      } else {
        toast('失败：' + ((res && res.error) || (w && w.error) || ''));
      }
    };
  });

  openModal('agent-modal');
}

async function showManualCommands() {
  const box = $('agent-manual');
  const r = await bridge.mcpManual();
  if (!r || !r.ok) return;
  box.innerHTML = (r.items || []).map((it) => `
    <div class="cmd-label">${esc(it.agent)}</div>
    <div>${esc(it.command)}</div>`).join('');
  openModal('agent-manual-modal');
}

function bindModals() {
  const aDone = $('agent-ok');
  if (aDone) aDone.onclick = () => closeModal('agent-modal');
  const aManualOk = $('agent-manual-ok');
  if (aManualOk) aManualOk.onclick = () => closeModal('agent-manual-modal');
  const aAny = $('agent-any');
  if (aAny) aAny.onclick = showManualCommands;
  const aOk = $('about-ok');
  if (aOk) aOk.onclick = () => closeModal('about-modal');
  const aLog = $('about-log');
  if (aLog) aLog.onclick = () => bridge.openDataDir('log');

  const pOk = $('projects-ok');
  if (pOk) pOk.onclick = () => closeModal('projects-modal');
  const pFile = $('projects-open-file');
  if (pFile) pFile.onclick = async () => {
    closeModal('projects-modal');
    await openProject();
  };

  // 点空白处收起浮层
  for (const id of ['agent-modal', 'projects-modal']) {
    const m = $(id);
    if (m) m.addEventListener('click', (e) => { if (e.target === m) closeModal(id); });
  }
}

/* ─────────────────────── 最近项目 ─────────────────────── */

function loadRecent() {
  try {
    const raw = localStorage.getItem(RECENT_KEY);
    state.recent = raw ? JSON.parse(raw) : [];
  } catch (e) {
    state.recent = [];
  }
  if (!Array.isArray(state.recent)) state.recent = [];
}

/* 把磁盘上 projects/*.refcut 并进「最近」列表。
   前端最近是 localStorage，清缓存就空；磁盘上的工程才是真的。
   两边按 path 去重，磁盘的 at 用文件修改时间，比 localStorage 里的旧记录准。 */
async function syncDiskProjects() {
  let r = null;
  try { r = await bridge.listProjects(); } catch (e) { return; }
  if (!r || !r.ok || !Array.isArray(r.items)) return;
  const byPath = new Map();
  for (const it of (state.recent || [])) byPath.set(it.path, it);
  for (const it of r.items) {
    const old = byPath.get(it.path);
    if (!old) { byPath.set(it.path, { name: it.name, path: it.path, at: it.at }); continue; }
    // 磁盘上的时间更新（用户真的改过这个工程）
    if ((it.at || 0) > (old.at || 0)) old.at = it.at;
    if (!old.name) old.name = it.name;
  }
  const merged = Array.from(byPath.values()).sort((a, b) => (b.at || 0) - (a.at || 0));
  state.recent = merged.slice(0, 60);
  saveRecent();
  renderRecent();
  renderProjectsPage();
  renderHomeSections();
}

function saveRecent() {
  try { localStorage.setItem(RECENT_KEY, JSON.stringify(state.recent.slice(0, 60))); }
  catch (e) { /* 无痕模式就只放内存里 */ }
}

function addRecent(name, path) {
  if (!path) return;
  state.recent = state.recent.filter((r) => r.path !== path);
  state.recent.unshift({ name: name || '未命名项目', path, at: Date.now() });
  state.recent = state.recent.slice(0, 60);
  saveRecent();
  renderRecent();
  if (typeof renderHomeSections === 'function') renderHomeSections();
}

function renderRecent() {
  const box = $('recent-list');
  const wrap = $('rail-recent');
  if (!box || !wrap) return;
  if (!state.recent.length) {
    // 没有工程时整段「最近」都不出现，连占位文字也不要
    wrap.hidden = true;
    box.innerHTML = '';
    renderProjectsList();
    return;
  }
  wrap.hidden = false;
  box.innerHTML = state.recent.map((r) => `
    <button class="recent-row" data-path="${escAttr(r.path)}" title="${escAttr(r.path)}">
      <span class="dot"></span><span>${esc(r.name)}</span>
    </button>`).join('');
  renderProjectsList();
}

function renderProjectsList() {
  const box = $('projects-list');
  if (!box) return;
  if (!state.recent.length) {
    box.innerHTML = '<div class="pj-empty">还没有项目。点「新建项目」开始。</div>';
    return;
  }
  box.innerHTML = state.recent.map((r) => `
    <div class="pj-row">
      <button class="pj-open" data-path="${escAttr(r.path)}" title="${escAttr(r.path)}">
        <span class="pj-dot"></span>
        <span class="pj-name">${esc(r.name)}</span>
        <span class="pj-time">${fmtDate(r.at)}</span>
      </button>
      <button class="pj-del" data-del="${escAttr(r.path)}" title="从最近里移除">×</button>
    </div>`).join('');
  box.querySelectorAll('.pj-open').forEach((el) => {
    el.onclick = async () => {
      closeModal('projects-modal');
      await openPath(el.dataset.path);
    };
  });
  box.querySelectorAll('.pj-del').forEach((el) => {
    el.onclick = () => {
      state.recent = state.recent.filter((r) => r.path !== el.dataset.del);
      saveRecent();
      renderRecent();
    };
  });
}

function openProjectsModal() {
  renderProjectsList();
  openModal('projects-modal');
}

function fmtDate(ts) {
  const d = new Date(ts || Date.now());
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}月${d.getDate()}日 ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/* ═══════════════════════════════════════════════════════════
   左栏四个页面：项目 / 我的资产 / 定时任务 / 连接器
   数据都来自本机：项目用「最近」记录，资产用 localStorage，
   定时任务和连接器先把界面立起来，等本机能力接上再落数据。
   ═══════════════════════════════════════════════════════════ */

const P2 = (n) => String(n).padStart(2, '0');
const DOW = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function dayStart(ts) {
  const d = new Date(ts || Date.now());
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}
function isToday(d) {
  return dayStart(d.getTime()) === dayStart(Date.now());
}
function relTime(ts) {
  const diff = Date.now() - (ts || Date.now());
  if (diff < 60e3) return '刚刚';
  if (diff < 3600e3) return `${Math.floor(diff / 60e3)} 分钟前`;
  if (diff < 86400e3) return `${Math.floor(diff / 3600e3)} 小时前`;
  if (diff < 172800e3) return '昨天';
  return fmtDate(ts).split(' ')[0];
}

/* ── 项目 ─────────────────────────────────────────────── */

let _cardMenu = null;
function closeCardMenu() {
  if (_cardMenu) { _cardMenu.remove(); _cardMenu = null; }
}
function onCardMenuOutside(e) {
  if (!_cardMenu) return;
  if (_cardMenu.contains(e.target)) {
    document.addEventListener('mousedown', onCardMenuOutside, { once: true });
    return;
  }
  closeCardMenu();
}
/* 真删：工程文件挪进 RefCut\trash（素材原文件不动），列表同时清掉。 */
async function deleteProject(path) {
  const rec = (state.recent || []).find((x) => x.path === path) || {};
  const name = rec.name || '这个项目';
  if (!confirm('删除「' + name + '」？\n工程文件会删掉，素材原文件不动。')) return;
  let res = null;
  try { res = await bridge.deleteProject(path); } catch (e) { res = { ok: false, error: String(e) }; }
  if (!res || !res.ok) { toast('删不掉：' + ((res && res.error) || '未知')); return; }
  state.recent = (state.recent || []).filter((x) => x.path !== path);
  try { delete _thumbCache[path]; } catch (e) {}
  saveRecent();
  renderRecent();
  renderProjectsPage();
  if (typeof renderHomeSections === 'function') renderHomeSections();
  toast('项目已删除');
}

function openCardMenu(btn, path) {
  closeCardMenu();
  const m = document.createElement('div');
  m.className = 'pop-menu';
  m.style.position = 'fixed';
  m.style.right = 'auto';
  const r = btn.getBoundingClientRect();
  m.style.left = Math.max(8, Math.round(r.right - 150)) + 'px';
  m.style.top = Math.round(r.bottom + 4) + 'px';
  m.innerHTML = '<button data-act="open">打开项目</button>'
    + '<button data-act="remove">从最近移除</button>'
    + '<button data-act="del" class="danger">删除项目</button>';
  document.body.appendChild(m);
  _cardMenu = m;
  m.addEventListener('click', async (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    closeCardMenu();
    const act = b.dataset.act;
    if (act === 'open') { openPath(path); return; }
    if (act === 'del') { await deleteProject(path); return; }
    state.recent = state.recent.filter((x) => x.path !== path);
    saveRecent();
    renderRecent();
    renderProjectsPage();
    if (typeof renderHomeSections === 'function') renderHomeSections();
  });
  setTimeout(() => document.addEventListener('mousedown', onCardMenuOutside, { once: true }), 0);
}

function renderProjectsPage() {
  const body = $('projects-body');
  if (!body) return;
  const q = (($('proj-search') || {}).value || '').trim().toLowerCase();
  const sort = state.projSort || 'recent';
  body.classList.toggle('list', state.projView === 'list');

  let list = (state.recent || []).slice();
  if (q) list = list.filter((r) => (r.name || '').toLowerCase().includes(q));
  if (sort === 'name') list.sort((a, b) => String(a.name || '').localeCompare(String(b.name || ''), 'zh'));
  else if (sort === 'created') list.sort((a, b) => (a.at || 0) - (b.at || 0));
  else list.sort((a, b) => (b.at || 0) - (a.at || 0));

  const seg = $('proj-view');
  if (seg) seg.querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.view === state.projView));

  if (!list.length) {
    body.innerHTML = q
      ? '<div class="pj-empty">没有找到匹配的项目。</div>'
      : '<div class="pj-empty">还没有项目。点右上角「新建项目」开始。</div>';
    return;
  }

  const today = dayStart(Date.now());
  const groups = [];
  list.forEach((r) => {
    const k = dayStart(r.at);
    const label = k === today ? '今天' : k === today - 86400000 ? '昨天' : fmtDate(r.at).split(' ')[0];
    let g = groups.find((x) => x.label === label);
    if (!g) { g = { label, items: [] }; groups.push(g); }
    g.items.push(r);
  });

  body.innerHTML = groups.map((g) => `
    <div class="pj-group">
      <div class="pj-group-label">${esc(g.label)}</div>
      <div class="pj-grid">
        ${g.items.map((r) => `
          <div class="pj-card" data-path="${escAttr(r.path)}">
            <div class="pj-thumb" data-open="${escAttr(r.path)}" title="${escAttr(r.path)}">
              ${r.thumb ? `<img src="${escAttr(r.thumb)}" alt="">` : '<svg><use href="#i-film"/></svg>'}
            </div>
            <div class="pj-card-main">
              <div class="pj-row">
                <span class="pj-dot"></span>
                <span class="pj-name">${esc(r.name || '未命名项目')}</span>
                <button class="pj-kebab" data-menu="${escAttr(r.path)}" title="更多"><svg><use href="#i-more"/></svg></button>
              </div>
              <div class="pj-time">${esc(relTime(r.at))}</div>
            </div>
          </div>`).join('')}
      </div>
    </div>`).join('');

  body.querySelectorAll('[data-open]').forEach((el) => {
    el.onclick = () => openPath(el.dataset.open);
  });
  body.querySelectorAll('[data-menu]').forEach((el) => {
    el.onclick = (e) => { e.stopPropagation(); openCardMenu(el, el.dataset.menu); };
  });

  fillProjectThumbs(body);
}

const _thumbCache = {};
const _thumbFlight = {};

/* 取一张工程缩略图。
   坑在 2026-12 被发现：boot() 里 renderRecent()/renderHomeSections() 跑在
   bridge.wait() 之前，这时 bridge.api 还是 null，call() 直接返回 null，
   旧代码把 null 当成「这个工程没有缩略图」写进 _thumbCache，永不过期。
   结果是整页项目卡永远是灰底空块，重启也一样 —— 看起来像缩略图功能坏了。

   现在：桥没就绪就先等；失败不缓存（只缓存成功拿到的 uri）；同一个工程
   并发请求只打一次后端。 */
async function projectThumbUri(path) {
  if (_thumbCache[path] !== undefined) return _thumbCache[path];
  if (_thumbFlight[path]) return _thumbFlight[path];
  _thumbFlight[path] = (async () => {
    if (!bridge.ready) await bridge.wait(8000);
    if (!bridge.ready) return '';
    const r = await bridge.projectThumb(path);
    const uri = r && r.ok && r.uri ? r.uri : '';
    if (uri) _thumbCache[path] = uri;
    return uri;
  })();
  try {
    return await _thumbFlight[path];
  } finally {
    delete _thumbFlight[path];
  }
}

async function fillProjectThumbs(root) {
  const cards = Array.from(root.querySelectorAll('.pj-card'));
  for (const card of cards) {
    const path = card.dataset.path;
    if (!path) continue;
    const uri = await projectThumbUri(path);
    if (!uri) continue;
    const thumb = card.querySelector('.pj-thumb');
    if (thumb && !thumb.querySelector('img')) {
      thumb.innerHTML = `<img src="${escAttr(uri)}" alt="">`;
    }
  }
}

/* ── 我的资产 ─────────────────────────────────────────── */

const ASSET_KEY = 'refcut.assets.v1';
const ASSET_TABS = [
  { id: 'style', label: '设计风格', newLabel: '新建设计风格' },
  { id: 'role', label: '角色', newLabel: '新建角色' },
  { id: 'product', label: '产品', newLabel: '新建产品' },
  { id: 'voice', label: '音色', newLabel: '新建音色' },
];

function loadAssets() {
  try {
    const raw = localStorage.getItem(ASSET_KEY);
    state.assets = raw ? JSON.parse(raw) : {};
  } catch (e) { state.assets = {}; }
  if (!state.assets || typeof state.assets !== 'object') state.assets = {};
  ASSET_TABS.forEach((t) => {
    if (!Array.isArray(state.assets[t.id])) state.assets[t.id] = [];
  });
}
function saveAssets() {
  try { localStorage.setItem(ASSET_KEY, JSON.stringify(state.assets)); } catch (e) { /* 内存里也能用 */ }
}

function renderAssetsPage() {
  const grid = $('asset-grid');
  if (!grid) return;
  const tab = state.assetTab || 'style';
  const meta = ASSET_TABS.find((t) => t.id === tab) || ASSET_TABS[0];
  const items = state.assets[tab] || [];

  const tabs = $('asset-tabs');
  if (tabs) tabs.querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.atab === tab));

  grid.innerHTML = items.map((it, i) => `
    <div class="asset-card">
      <div class="asset-card-add asset-card-filled">
        <span>${esc(it.name || '未命名')}</span>
        <button class="asset-del" data-del="${i}" title="删除">×</button>
      </div>
      <div class="asset-card-label">${esc(it.name || '未命名')}</div>
    </div>`).join('') + `
    <div class="asset-card">
      <div class="asset-card-add" id="asset-add"><svg><use href="#i-plus"/></svg></div>
      <div class="asset-card-label">${esc(meta.newLabel)}</div>
    </div>`;

  grid.querySelectorAll('[data-del]').forEach((b) => {
    b.onclick = (e) => {
      e.stopPropagation();
      state.assets[tab].splice(Number(b.dataset.del), 1);
      saveAssets();
      renderAssetsPage();
    };
  });

  const add = $('asset-add');
  if (!add) return;
  add.onclick = () => {
    add.innerHTML = '<input class="asset-new-input" placeholder="起个名字，回车保存" maxlength="40">';
    const inp = add.querySelector('input');
    inp.focus();
    let done = false;
    const commit = (keep) => {
      if (done) return;
      done = true;
      const v = inp.value.trim();
      if (keep && v) {
        state.assets[tab].push({ name: v, at: Date.now() });
        saveAssets();
      }
      renderAssetsPage();
    };
    inp.onkeydown = (e) => {
      if (e.key === 'Enter') commit(true);
      else if (e.key === 'Escape') commit(false);
    };
    inp.onblur = () => commit(true);
  };
}

/* ── 定时任务 ─────────────────────────────────────────── */

const TASK_SUGGESTS = [
  { icon: 'i-bulb', title: '每周选题研究', desc: '看最近哪些作品好，给出下周 3 个选题' },
  { icon: 'i-film', title: '素材剪成短视频', desc: '把项目里新导入的素材剪成 30–60 秒竖屏短片' },
  { icon: 'i-external', title: '定时发布成片', desc: '到点把成片发到已连接的账号，按平台挑合适的比例' },
  { icon: 'i-chart', title: '每周数据复盘', desc: '汇总本周各平台数据，给下周建议' },
];

function startOfWeek(d) {
  const x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  x.setDate(x.getDate() - x.getDay());
  return x;
}

function calRangeText() {
  const a = state.calAnchor || new Date();
  if (state.calView === 'day') return `${a.getFullYear()}年${a.getMonth() + 1}月${a.getDate()}日`;
  if (state.calView === 'month') return `${a.getFullYear()}年${a.getMonth() + 1}月`;
  const s = startOfWeek(a);
  const e = new Date(s);
  e.setDate(s.getDate() + 6);
  if (s.getMonth() === e.getMonth()) {
    return `${s.getFullYear()}年${s.getMonth() + 1}月${s.getDate()}日 – ${e.getDate()}日`;
  }
  return `${s.getFullYear()}年${s.getMonth() + 1}月${s.getDate()}日 – ${e.getMonth() + 1}月${e.getDate()}日`;
}

function calNowLine(days, cols) {
  const now = new Date();
  const idx = days.findIndex((d) => isToday(d));
  if (idx < 0) return '';
  const top = (now.getHours() + now.getMinutes() / 60) * 48;
  if (cols === 1) {
    return `<div class="cal-now" style="top:${top}px;left:56px;width:calc(100% - 56px)"></div>`;
  }
  return `<div class="cal-now" style="top:${top}px;left:calc(56px + (100% - 56px) / 7 * ${idx});width:calc((100% - 56px) / 7)"></div>`;
}

function renderCal() {
  const head = $('cal-head');
  const allday = $('cal-allday');
  const body = $('cal-body');
  const month = $('cal-month');
  const scroll = $('cal-scroll');
  if (!head || !body || !month) return;

  const view = state.calView || 'week';
  const rangeText = $('cal-range-text');
  if (rangeText) rangeText.textContent = calRangeText();
  const seg = $('cal-view');
  if (seg) seg.querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.cv === view));

  const isMonth = view === 'month';
  month.hidden = !isMonth;
  head.hidden = isMonth;
  if (allday) allday.hidden = isMonth;
  body.hidden = isMonth;
  if (scroll) scroll.classList.toggle('day-view', view === 'day');

  if (isMonth) {
    renderCalMonth();
    return;
  }

  let days;
  if (view === 'day') days = [new Date(state.calAnchor)];
  else {
    const s = startOfWeek(state.calAnchor);
    days = Array.from({ length: 7 }, (_, i) => {
      const d = new Date(s);
      d.setDate(s.getDate() + i);
      return d;
    });
  }
  const cols = days.length;

  head.innerHTML = '<div class="cal-corner"><span>GMT+8</span></div>' + days.map((d) => `
    <div class="cal-day${isToday(d) ? ' today' : ''}">
      <span class="cd-name">${DOW[d.getDay()]}</span>
      <span class="cd-num">${d.getDate()}</span>
    </div>`).join('');

  if (allday) {
    allday.innerHTML = '<div class="cal-gutter-cell"></div>' + days.map(() => '<div class="cal-day-cell"></div>').join('');
  }

  let rows = '';
  for (let h = 0; h < 24; h++) {
    rows += `<div class="cal-week-row"><div class="cal-time">${P2(h)}:00</div>` +
      days.map((d) => `<div class="cal-cell${isToday(d) ? ' today' : ''}"></div>`).join('') +
      '</div>';
  }
  body.innerHTML = rows + calNowLine(days, cols);

  if (scroll) {
    const now = new Date();
    const target = Math.max(0, (now.getHours() + now.getMinutes() / 60 - 6) * 48);
    scroll.scrollTop = Math.min(target, Math.max(0, scroll.scrollHeight - scroll.clientHeight));
  }
}

function renderCalMonth() {
  const box = $('cal-month');
  if (!box) return;
  const a = state.calAnchor || new Date();
  const first = new Date(a.getFullYear(), a.getMonth(), 1);
  const s = startOfWeek(first);
  const today = dayStart(Date.now());
  let html = DOW.map((d) => `<div class="cm-dow">${d}</div>`).join('');
  for (let i = 0; i < 42; i++) {
    const d = new Date(s);
    d.setDate(s.getDate() + i);
    const dim = d.getMonth() !== a.getMonth();
    const on = dayStart(d.getTime()) === today;
    html += `<div class="cm-cell${dim ? ' dim' : ''}${on ? ' today' : ''}"><span class="cm-num">${d.getDate()}</span></div>`;
  }
  box.innerHTML = html;
}

function renderTasksPage() {
  const suggests = $('task-suggests');
  if (suggests && !suggests.dataset.done) {
    suggests.dataset.done = '1';
    suggests.innerHTML = TASK_SUGGESTS.map((s) => `
      <button class="task-suggest" data-task="${escAttr(s.title)}">
        <span class="ts-head"><svg><use href="#${s.icon}"/></svg>${esc(s.title)}</span>
        <span class="ts-desc">${esc(s.desc)}</span>
      </button>`).join('');
    suggests.querySelectorAll('[data-task]').forEach((b) => {
      b.onclick = () => toast(`「${b.dataset.task}」要等本机任务接上后才能跑。`);
    });
  }
  renderCal();
}

/* ── 连接器 ───────────────────────────────────────────── */

const CONNECTORS = [
  {
    group: '你的素材',
    items: [
      { id: 'gdrive', name: 'Google Drive', desc: '将 Drive 中的素材用于下一条视频。', icon: 'i-gdrive', cls: 'gdrive' },
      { id: 'dropbox', name: 'Dropbox', desc: '找到你的素材，导入 RefCut。', icon: 'i-dropbox', cls: 'dropbox' },
    ],
  },
  {
    group: '发布与表现',
    items: [
      { id: 'youtube', name: 'YouTube', desc: '上传成片，并查看频道表现。', icon: 'i-youtube', cls: 'youtube' },
      { id: 'tiktok', name: 'TikTok', desc: '准备 TikTok 视频，并跟踪发布状态。', icon: 'i-tiktok', cls: 'tiktok' },
      { id: 'x', name: 'X', desc: '将视频发布到 X，并查看帖子表现。', icon: 'i-x', cls: 'x' },
    ],
  },
];

function renderConnectorsPage() {
  const body = $('conn-body');
  if (!body) return;
  const tab = state.connTab || 'find';
  const tabs = $('conn-tabs');
  if (tabs) tabs.querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.ctab === tab));
  const count = $('conn-count');
  if (count) count.textContent = '0';

  if (tab === 'linked') {
    body.innerHTML = '<div class="conn-empty">还没有连接任何账号。到「发现」里挑一个连接器。</div>';
    return;
  }

  const q = (state.connQ || '').toLowerCase();
  const groups = CONNECTORS.map((g) => ({
    ...g,
    items: g.items.filter((it) => !q || it.name.toLowerCase().includes(q) || it.desc.toLowerCase().includes(q)),
  })).filter((g) => g.items.length);

  if (!groups.length) {
    body.innerHTML = '<div class="conn-empty">没有找到匹配的连接器。</div>';
    return;
  }

  body.innerHTML = groups.map((g) => `
    <div class="conn-group">
      <div class="conn-group-title">${esc(g.group)}</div>
      <div class="conn-grid">
        ${g.items.map((it) => `
          <div class="conn-item">
            <div class="conn-ico ${it.cls}"><svg><use href="#${it.icon}"/></svg></div>
            <div class="conn-txt">
              <div class="conn-name">${esc(it.name)}</div>
              <div class="conn-desc">${esc(it.desc)}</div>
            </div>
            <button class="conn-add" data-conn="${it.id}" title="连接 ${escAttr(it.name)}"><svg><use href="#i-plus"/></svg></button>
          </div>`).join('')}
      </div>
    </div>`).join('');

  body.querySelectorAll('[data-conn]').forEach((b) => {
    b.onclick = () => toast(`${b.title.replace('连接 ', '')}：连接器要接上账号后才能用。`);
  });
}

/* ── 页面事件绑定 ─────────────────────────────────────── */

function bindPages() {
  const ps = $('proj-search');
  if (ps) ps.oninput = renderProjectsPage;

  const pv = $('proj-view');
  if (pv) pv.querySelectorAll('button').forEach((b) => {
    b.onclick = () => { state.projView = b.dataset.view; renderProjectsPage(); };
  });

  const sortBtn = $('proj-sort');
  const sortMenu = $('proj-sort-menu');
  if (sortBtn && sortMenu) {
    sortBtn.onclick = (e) => {
      e.stopPropagation();
      sortMenu.hidden = !sortMenu.hidden;
      sortMenu.querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.sort === state.projSort));
    };
    sortMenu.querySelectorAll('button').forEach((b) => {
      b.onclick = () => {
        state.projSort = b.dataset.sort;
        sortMenu.hidden = true;
        renderProjectsPage();
      };
    });
  }
  document.addEventListener('mousedown', (e) => {
    if (sortMenu && !sortMenu.hidden && !e.target.closest('#proj-sort-menu') && !e.target.closest('#proj-sort')) {
      sortMenu.hidden = true;
    }
  });

  const pnew = $('proj-new');
  if (pnew) pnew.onclick = async () => {
    const r = await startNewProject();
    if (r) applyDoc(r, true);
    showEditor();
  };
  const pimp = $('proj-import');
  if (pimp) pimp.onclick = () => openProject();

  const pref = $('proj-ref');
  if (pref) pref.onclick = referenceToTemplate;
  const refCancel = $('ref-cancel');
  if (refCancel) refCancel.onclick = () => closeModal('ref-modal');
  const refSave = $('ref-save');
  if (refSave) refSave.onclick = saveRefTemplate;

  const at = $('asset-tabs');
  if (at) at.querySelectorAll('button').forEach((b) => {
    b.onclick = () => { state.assetTab = b.dataset.atab; renderAssetsPage(); };
  });

  const tn = $('task-new');
  if (tn) tn.onclick = () => toast('新建任务要等本机任务接上后才能跑。');

  const calView = $('cal-view');
  if (calView) calView.querySelectorAll('button').forEach((b) => {
    b.onclick = () => { state.calView = b.dataset.cv; renderCal(); };
  });
  const calToday = $('cal-today');
  if (calToday) calToday.onclick = () => { state.calAnchor = new Date(); renderCal(); };
  const calPrev = $('cal-prev');
  if (calPrev) calPrev.onclick = () => shiftCal(-1);
  const calNext = $('cal-next');
  if (calNext) calNext.onclick = () => shiftCal(1);

  const ct = $('conn-tabs');
  if (ct) ct.querySelectorAll('button').forEach((b) => {
    b.onclick = () => { state.connTab = b.dataset.ctab; renderConnectorsPage(); };
  });
  const cs = $('conn-search');
  if (cs) cs.oninput = () => { state.connQ = cs.value.trim(); renderConnectorsPage(); };
}

function shiftCal(dir) {
  const d = new Date(state.calAnchor);
  if (state.calView === 'day') d.setDate(d.getDate() + dir);
  else if (state.calView === 'month') d.setMonth(d.getMonth() + dir);
  else d.setDate(d.getDate() + dir * 7);
  state.calAnchor = d;
  renderCal();
}

/* ── 参考视频 → 模板 ─────────────────────────────────── */

function fmtDur(sec) {
  sec = Math.max(0, sec || 0);
  const m = Math.floor(sec / 60);
  const s = Math.round(sec - m * 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

async function referenceToTemplate() {
  const r = await bridge.pickReferenceTemplate();
  if (!r) return;
  if (!r.ok) { toast(r.error || '分析失败'); return; }
  state.refAnalysis = r.analysis;
  state.refConcept = 0;
  renderRefBody();
  openModal('ref-modal');
}

function renderRefBody() {
  const a = state.refAnalysis;
  const body = $('ref-body');
  if (!a || !body) return;
  const style = a.style || {};
  const scenes = a.scenes || [];
  const srcName = String(a.source || '').split(/[\\/]/).pop() || '参考视频';
  const palette = (style.palette || []).map((c) => `<span class="ref-swatch" style="background:${escAttr(c)}"></span>`).join('');

  body.innerHTML = `
    <div class="ref-meta">
      <span class="ref-chip">${esc(srcName)}</span>
      <span class="ref-chip">${a.width || 0}×${a.height || 0}</span>
      <span class="ref-chip">${fmtDur(a.duration)}</span>
      <span class="ref-chip">${scenes.length} 个镜头</span>
      <span class="ref-chip">平均 ${(Number(style.avg_shot) || 0).toFixed(1)} 秒/镜</span>
      <span class="ref-chip">${Math.round(Number(style.cuts_per_min) || 0)} 切/分</span>
    </div>
    <div class="ref-cols">
      <div>
        <div class="ref-section-title">保留</div>
        <div class="ref-list">${(a.kept || []).map((x) => `<span class="ref-tag kept">${esc(x)}</span>`).join('')}</div>
      </div>
      <div>
        <div class="ref-section-title">改变</div>
        <div class="ref-list">${(a.changed || []).map((x) => `<span class="ref-tag changed">${esc(x)}</span>`).join('')}</div>
      </div>
    </div>
    <div class="ref-section-title">配色</div>
    <div class="ref-palette">${palette || '<span class="ref-note">没抽到颜色</span>'}</div>
    <div class="ref-section-title">选一个方向</div>
    <div class="ref-concepts" id="ref-concepts">
      ${(a.concepts || []).map((c, i) => `
        <div class="ref-concept${i === state.refConcept ? ' on' : ''}" data-c="${i}">
          <div class="ref-concept-name">${esc(c.name)}</div>
          <div class="ref-concept-angle">${esc(c.angle || '')}</div>
          <div class="ref-concept-meta">${esc(c.cost_estimate || '')}</div>
        </div>`).join('')}
    </div>
    <div class="ref-note">只测量画面切点、镜头长度、节奏和主色，不猜剧情。存成模板后，场景切点和风格会写进 template.json。</div>`;

  body.querySelectorAll('[data-c]').forEach((el) => {
    el.onclick = () => {
      state.refConcept = Number(el.dataset.c);
      body.querySelectorAll('.ref-concept').forEach((x) => x.classList.remove('on'));
      el.classList.add('on');
    };
  });
}

async function saveRefTemplate() {
  const a = state.refAnalysis;
  if (!a) return;
  const chosen = (a.concepts || [])[state.refConcept] || null;
  const payload = Object.assign({}, a, { chosen_concept: chosen });
  const r = await bridge.saveReferenceTemplate(payload);
  if (!r || !r.ok) {
    toast('保存失败：' + ((r && r.error) || ''));
    return;
  }
  closeModal('ref-modal');
  const srcName = String(a.source || '').split(/[\\/]/).pop() || '参考模板';
  state.assets.style.push({ name: '模板 · ' + srcName, at: Date.now(), path: r.path });
  saveAssets();
  state.assetTab = 'style';
  showScreen('assets');
  toast('模板已存到 ' + r.path);
}

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
function escAttr(s) { return esc(s).replace(/`/g, '&#96;'); }

/* ─────────────────────── 首页 ─────────────────────── */

/* 工作台 AI 面板里的八宫格，照 ChatCut 的入口排 */
const AI_HERO_CARDS = [
  { name: '口播剪辑', tone: 'tone-1', prompt: '帮我做口播剪辑：去掉停顿和口误，按说话的地方切好。' },
  { name: 'MG动画', tone: 'tone-6', prompt: '用 MG 动画给这条片子做包装。' },
  { name: '智能字幕', tone: 'tone-8', badge: 'BETA', prompt: '给这条片子听台词、铺字幕。' },
  { name: '去停顿', tone: 'tone-5', badge: 'NEW', prompt: '把片子里的停顿、嗯啊、重复句去掉。' },
  { name: '去背景', tone: 'tone-7', badge: 'NEW', prompt: '把人物背景去掉，换成干净的背景。' },
  { name: '带货视频', tone: 'tone-2', prompt: '按带货视频的节奏剪：卖点前置，产品特写。' },
  { name: '爆款视频复刻', tone: 'tone-3', prompt: '照着参考视频的节奏和包装复刻一条。' },
  { name: 'AI 短片工作室', tone: 'tone-10', prompt: '把这条片子做成一支有开头、有转折、有落点的短片。' },
  { name: '一键对齐', tone: 'tone-12', prompt: '把画面和声音一键对齐。' },
  { name: '封面截帧', tone: 'tone-14', prompt: '从片子里挑一帧做封面。' },
  { name: '音频降噪', tone: 'tone-16', prompt: '把底噪和回声降掉，保留干净的人声。' },
  { name: '字幕翻译', tone: 'tone-13', prompt: '把字幕翻译成另一种语言。' },
];

/* 首页：和 ChatCut 一样的灵感区。点卡片只是把需求填进输入框，
   不会偷偷跑云端任务——本地软件只做本地能做的事。 */
const HOME_CHIPS = [
  { label: '口播剪辑', prompt: '帮我做口播剪辑：去掉停顿和口误，按说话的地方切好。' },
  { label: 'MG动画', prompt: '用 MG 动画给这条片子做包装：标题、数据、重点都动起来。' },
  { label: '智能字幕', beta: true, prompt: '给这条片子听台词、铺字幕，按说话节奏对齐。' },
  { label: '去停顿', prompt: '把片子里的停顿、嗯啊、重复句去掉，保留自然的呼吸。' },
  { label: '去背景', prompt: '把人物背景去掉，换成干净的纯色或虚化背景。' },
  { label: '带货视频', prompt: '按带货视频的节奏剪：卖点前置，产品特写，口播和画面交替。' },
];


function renderHomeChips() {
  const box = $('home-chips');
  if (!box) return;
  box.innerHTML = HOME_CHIPS.map((c) => `
    <button class="home-chip" data-prompt="${escAttr(c.prompt)}">
      <span>${esc(c.label)}</span>
      ${c.beta ? '<span class="chip-beta">BETA</span>' : ''}
    </button>`).join('');
  box.querySelectorAll('.home-chip').forEach((chip) => {
    chip.onclick = () => {
      const input = $('home-input');
      input.value = chip.dataset.prompt || '';
      input.focus();
      updateHomeSend();
    };
  });
}

/* 首页内容：项目缩略图。
   这里以前是「热门推荐 / 口播包装 / 带货视频 / 商品广告」四排假卡片 ——
   ChatCut 没有这些，全是我编的，点一下只是往输入框塞一句话。
   现在换成磁盘上真实的工程卡片：新建即出现，点开就继续剪。 */
function renderHomeSections() {
  const box = $('home-sections');
  if (!box) return;
  const list = (state.recent || []).slice(0, 24);
  if (!list.length) {
    box.innerHTML = '<div class="pj-empty">还没有项目。点左上角「从空项目开始」，或在下面直接说你要剪什么。</div>';
    return;
  }
  box.innerHTML =
    '<section class="home-section">' +
      '<div class="home-section-head">最近项目</div>' +
      '<div class="pj-grid">' +
      list.map((r) => `
        <div class="pj-card" data-path="${escAttr(r.path)}">
          <div class="pj-thumb" data-open="${escAttr(r.path)}" title="${escAttr(r.path)}">
            ${r.thumb ? `<img src="${escAttr(r.thumb)}" alt="">` : '<svg><use href="#i-film"/></svg>'}
          </div>
          <div class="pj-card-main">
            <div class="pj-row">
              <span class="pj-dot"></span>
              <span class="pj-name">${esc(r.name || '未命名项目')}</span>
              <button class="pj-kebab" data-menu="${escAttr(r.path)}" title="更多"><svg><use href="#i-more"/></svg></button>
            </div>
            <div class="pj-time">${esc(relTime(r.at))}</div>
          </div>
        </div>`).join('') +
      '</div>' +
    '</section>';
  box.querySelectorAll('[data-open]').forEach((el) => {
    el.onclick = () => openPath(el.dataset.open);
  });
  box.querySelectorAll('[data-menu]').forEach((el) => {
    el.onclick = (e) => { e.stopPropagation(); openCardMenu(el, el.dataset.menu); };
  });
  box.querySelectorAll('.pj-card').forEach((card) => {
    card.oncontextmenu = (e) => {
      e.preventDefault();
      openCardMenu(card.querySelector('.pj-kebab') || card, card.dataset.path);
    };
  });
  fillProjectThumbs(box);
}

function updateHomeSend() {
  const input = $('home-input');
  const btn = $('home-send');
  if (!input || !btn) return;
  btn.classList.toggle('ready', !!input.value.trim());
}

function bindHome() {
  $('btn-new-project').onclick = async () => {
    const r = await startNewProject();
    if (r) applyDoc(r, true);
    showEditor();
  };
  $('home-attach').onclick = importMedia;
  const homeModel = $('home-model');
  if (homeModel) homeModel.onclick = openAgentModal;
  $('home-input').addEventListener('input', updateHomeSend);
  $('home-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); homeSubmit(); }
  });
  $('home-send').onclick = homeSubmit;

  $('home').addEventListener('click', async (e) => {
    const row = e.target.closest('[data-path]');
    if (row) await openPath(row.dataset.path);
  });

  $('recent-list').addEventListener('click', async (e) => {
    const row = e.target.closest('[data-path]');
    if (row) await openPath(row.dataset.path);
  });
}

/* 窗口导航护栏：这个软件不是浏览器。
   点外链、拖网址、脚本跳转，一律拦下来 —— 外链交给系统浏览器，主窗口永远停在 RefCut。 */
function installNavGuard() {
  if (window.__navGuard) return;
  window.__navGuard = true;
  const isHttp = (u) => /^https?:\/\//i.test(String(u || '').trim());
  const openOut = (u) => {
    const href = String(u || '').trim().split(/\s+/)[0];
    if (!isHttp(href)) return;
    try { bridge.openExternal(href); } catch (e) {}
    toast('链接已用系统浏览器打开');
  };
  const grab = (e) => {
    const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
    if (!a) return false;
    const href = a.getAttribute('href') || '';
    if (isHttp(href)) { e.preventDefault(); e.stopPropagation(); openOut(href); return true; }
    if (/^(mailto:|tel:)/i.test(href)) { e.preventDefault(); e.stopPropagation(); toast('联系方式请复制到系统应用里用'); return true; }
    if (/^file:/i.test(href)) { e.preventDefault(); e.stopPropagation(); return true; }
    return false;
  };
  document.addEventListener('click', grab, true);
  document.addEventListener('auxclick', grab, true);
  // 从浏览器拖一个网址进来，也不许把窗口带走
  document.addEventListener('dragover', (e) => {
    const t = e.dataTransfer && e.dataTransfer.types;
    if (t && [...t].includes('text/uri-list')) e.preventDefault();
  }, true);
  document.addEventListener('drop', (e) => {
    const uri = (e.dataTransfer && e.dataTransfer.getData('text/uri-list')) || '';
    if (!uri) return;
    const first = uri.split(/\r?\n/).map((x) => x.trim()).filter(Boolean)[0] || '';
    if (!isHttp(first)) return;
    e.preventDefault();
    e.stopPropagation();
    openOut(first);
  }, true);
}

/* 拖文件进来 */
function bindDrop() {
  const zone = document.body;
  let depth = 0;
  zone.addEventListener('dragenter', (e) => { e.preventDefault(); depth++; zone.classList.add('dropping'); });
  zone.addEventListener('dragover', (e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; });
  zone.addEventListener('dragleave', (e) => {
    e.preventDefault();
    if (--depth <= 0) { depth = 0; zone.classList.remove('dropping'); }
  });
  zone.addEventListener('drop', async (e) => {
    e.preventDefault();
    depth = 0;
    zone.classList.remove('dropping');
    const paths = [];
    for (const f of [...(e.dataTransfer.files || [])]) if (f.path) paths.push(f.path);
    if (!paths.length) {
      const uri = e.dataTransfer.getData('text/uri-list') || '';
      for (const line of uri.split(/\r?\n/)) {
        if (line.startsWith('file://')) {
          let p = decodeURIComponent(line.slice(7)).replace(/^\//, '');
          paths.push(p);
        }
      }
    }
    if (!paths.length) { toast('拖进来的文件拿不到路径，用左上角「导入素材」选'); return; }
    await addPaths(paths);
  });
}

/* 导入即转录：ChatCut 的第一眼体验——文件一进来就开始听台词。
   不弹窗、不阻塞，转完在文字稿页直接铺好。 */
function asrCardStart(name) {
  const card = $('asr-card');
  if (!card) return;
  card.hidden = false;
  const n = $('asr-file-name');
  if (n) n.textContent = (name || '素材') + ' · 1 个片段';
  const st = $('asr-file-state');
  if (st) st.textContent = '转写中';
  const t = $('asr-state-text');
  if (t) t.textContent = '处理中…';
}

function asrCardEnd() {
  const card = $('asr-card');
  if (card) card.hidden = true;
}

function autoTranscribe() {
  if (state._asrBusy) return;
  const list = Object.values((state.doc && state.doc.assets) || {});
  const a = list.find((x) => x.hasAudio && !(x.transcript && x.transcript.length));
  if (!a) return;
  state._asrBusy = true;
  state._asrCancelled = false;
  setTabBusy('script', true);
  asrCardStart(a.name);
  const hint = $('asr-hint');
  if (hint) hint.textContent = '正在听台词……';
  bridge.transcribe(a.id);
}

function setTabBusy(name, on) {
  const btn = document.querySelector('#media-tabs [data-tab="' + name + '"]');
  if (btn) btn.classList.toggle('busy', !!on);
}

async function addPaths(paths) {
  const r = await bridge.addPaths(paths);
  if (!r) { toast('导入失败：没连上内核'); return; }
  if (r.ok === false) { toast(r.error || '导入失败'); return; }
  applyDoc(r);
  showEditor();
  await ensureOnTimeline();
  toast(`已导入 ${paths.length} 个文件`);
  autoTranscribe();
}

async function homeSubmit() {
  const text = $('home-input').value.trim();
  if (!text) return;
  if (!state.doc) {
    const r = await startNewProject();
    if (r) applyDoc(r, true);
  }
  showEditor();
  $('home-input').value = '';
  updateHomeSend();
  $('input').value = text;
  sendMessage();
}

/* ─────────────────────── 素材 ─────────────────────── */

function assets() { return Object.values(state.doc?.assets || {}); }

/* 媒体池里选中的素材（单选 = 一个，Ctrl 点选 / 框选 = 多个） */
function selectedAssets() {
  const out = (state.assetMulti || []).filter((id) => state.doc && state.doc.assets[id]);
  if (!out.length && state.assetId && state.doc && state.doc.assets[state.assetId]) {
    return [state.assetId];
  }
  return out;
}

function renderMedia() {
  const list = $('media-list');
  if (!list) return;
  const items = assets()
    .filter((a) => a.role !== 'reference')
    .filter((a) => !state.search || (a.name || '').toLowerCase().includes(state.search));
  const foot = $('mp-foot');
  if (!items.length) {
    if (foot) foot.hidden = true;
    list.innerHTML = `
      <div class="empty">
        <div class="empty-title">${state.search ? '没找到匹配的素材' : '这个文件夹是空的'}</div>
        <div class="empty-sub">${state.search ? '换个词再搜' : '导入文件，或把文件拖到这里。'}</div>
      </div>`;
    return;
  }
  if (foot) foot.hidden = false;
  ensureThumbs();
  list.innerHTML = items.map((m) => {
    const on = (state.assetMulti || []).includes(m.id) || m.id === state.assetId;
    return `
    <div class="media-item ${on ? 'sel' : ''}" data-asset="${escAttr(m.id)}">
      <div class="media-thumb" ${(m.thumb || state.thumbs[m.id]) ? `style="background-image:url('${m.thumb || state.thumbs[m.id]}')"` : ''}>
        ${(m.thumb || state.thumbs[m.id]) ? '' : '▶'}
      </div>
      <div class="media-meta">
        <div class="media-name" title="${escAttr(m.name)}">${esc(m.name)}</div>
        <div class="media-info">${m.duration ? fmt(m.duration) : '—'}${m.width ? ` · ${m.width}×${m.height}` : (m.kind === 'audio' ? ' · 音频' : '')}</div>
      </div>
      <button class="media-x" data-del="${escAttr(m.id)}" title="从媒体池删除">
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" fill="none"/></svg>
      </button>
    </div>`;
  }).join('');
}

/* ─────────────── 文字稿 · 逐字时间轴 ───────────────
   剪映「智能剪口播」的做法：一个字一个时间戳，播到哪亮到哪。
   文字照原样显示——不改写、不过滤、不美化，他说什么就显示什么。 */

const FILLER_RE = /^(嗯+|啊+|呃+|额+|哦+|噢+|唉+|哎+|呀+|哈+|那个|这个|就是|然后|所以说|其实|反正|对吧|是吧)$/;

/* 一句拆成字。没有词级时间戳就按字数均分，保证每个字都有时间。 */
function splitWords(seg) {
  if (seg.words && seg.words.length) return seg.words;
  const chars = Array.from(seg.text || '');
  const n = Math.max(1, chars.length);
  const step = (seg.end - seg.start) / n;
  return chars.map((ch, i) => ({
    word: ch,
    start: seg.start + i * step,
    end: seg.start + (i + 1) * step,
  }));
}

function buildWords(segs) {
  const out = [];
  let prev = '';
  for (const seg of segs) {
    for (const w of splitWords(seg)) {
      const text = w.word || '';
      if (!text) continue;
      const t = text.trim();
      let cls = '';
      if (t && FILLER_RE.test(t)) cls = 'filler';
      else if (t && t === prev) cls = 'dup';   // 连着重复：从第二个起标出来
      if (t) prev = t;
      out.push({ s: +w.start, e: +w.end, text, cls, cut: false });
    }
  }
  return out;
}

/* 源时间 ↔ 时间线时间：剪过口癖之后，后面的时间要往前挪。 */
function twToTimeline(ts) {
  let d = 0;
  for (const c of ((state.tw && state.tw.cuts) || [])) {
    if (ts >= c[1]) d += c[1] - c[0];
    else if (ts > c[0]) d += ts - c[0];
    else break;
  }
  return Math.max(0, ts - d);
}

function twToSource(tl) {
  let acc = 0;
  for (const c of ((state.tw && state.tw.cuts) || [])) {
    const before = c[0] - acc;
    const len = c[1] - c[0];
    if (tl < before) return tl + acc;
    if (tl < before + len) return c[0];
    acc += len;
  }
  return tl + acc;
}

function renderTranscript(segs) {
  const box = $('transcript-list');
  if (!box) return;
  const first = !state.transcript || !state.transcript.length;
  state.transcript = segs || [];
  state.filler = null;

  const sl = $('script-list');
  const words = buildWords(state.transcript);
  state.tw = { words, cuts: (state.tw && state.tw.cuts) || [], els: [], active: -1 };

  if (!words.length) {
    box.innerHTML = `
      <div class="empty">
        <div class="empty-title">还没有文字稿</div>
        <div class="empty-sub">点上面的「识别台词」，把说的话一个字一个字对到时间上。</div>
      </div>`;
    if (sl) sl.style.display = '';
    updateFillerBtn();
    return;
  }
  if (sl) sl.style.display = 'none';

  const parts = [];
  let k = 0;
  let si = -1;
  for (const seg of state.transcript) {
    si += 1;
    const n = splitWords(seg).length;
    const slice = words.slice(k, k + n);
    const base = k;
    k += n;
    if (!slice.length) continue;
    const g = seg.gender || '';
    const spans = seg.genderSpans || [];
    const other = g && spans.some((s) => s.gender && s.gender !== g && (s.end - s.start) >= 1.5);
    const who = (g === '混' || other) ? '<span class="tw-who x" title="这句里男女都有人说话">男女</span>'
      : g === '男' ? '<span class="tw-who m">男</span>'
        : g === '女' ? '<span class="tw-who f">女</span>' : '';
    parts.push(
      '<div class="tw-seg" data-t="' + seg.start + '" data-i="' + si + '">' +
        '<span class="tw-time" data-t="' + seg.start + '">' + timecode(seg.start) + '</span>' +
        who +
        '<span class="tw-line">' +
          slice.map((w, j) => '<span class="tw' + (w.cls ? ' ' + w.cls : '') +
            '" data-i="' + (base + j) + '">' + esc(w.text) + '</span>').join('') +
        '</span>' +
      '</div>');
  }
  box.innerHTML = '<div class="tw-hint">双击任意一句就能改字（识别错的人名、口音都在这儿修），改完字幕轨一起改</div>'
    + parts.join('');
  state.tw.els = Array.prototype.slice.call(box.querySelectorAll('.tw'));

  box.querySelectorAll('.tw-time').forEach((el) => {
    el.onclick = () => seekTo(parseFloat(el.dataset.t));
  });
  for (const el of state.tw.els) {
    el.onclick = () => {
      const w = state.tw.words[+el.dataset.i];
      if (w) seekTo(twToTimeline(w.s));
    };
  }
  // 双击一句 → 就地改字（识别错的字、人名、口音，人工修）
  box.querySelectorAll('.tw-seg').forEach((el) => {
    el.ondblclick = (ev) => { ev.preventDefault(); editSegment(el); };
  });
  // 用户自己滚过文字稿，就先别跟他抢滚动条（2.5 秒内不自动跟）
  if (!box.dataset.twBound) {
    box.dataset.twBound = '1';
    const touch = () => { state._twUserAt = Date.now(); };
    box.addEventListener('wheel', touch, { passive: true });
    box.addEventListener('pointerdown', touch);
    box.addEventListener('keydown', touch);
  }
  updateFillerBtn();
  syncTranscript(state.playhead);
  refreshFillerCache();
  initTranscriptSearch();
}

const twSearch = { q: '', hits: [], cur: -1 };

/* 文字稿搜索：输入即高亮，回车 / ↑↓ 换下一处，点命中的字直接跳到那一秒 */
function initTranscriptSearch() {
  const box = $('tw-search');
  if (!box) return;
  const hasText = !!(state.transcript && state.transcript.length);
  box.hidden = !hasText;
  const input = $('tw-search-input');
  if (!input) return;
  if (!input.dataset.wired) {
    input.dataset.wired = '1';
    let timer = 0;
    input.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        twSearch.q = input.value.trim();
        applyTranscriptSearch(true);
      }, 80);
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); jumpHit(e.shiftKey ? -1 : 1); }
      else if (e.key === 'Escape') { e.preventDefault(); input.value = ''; twSearch.q = ''; applyTranscriptSearch(); }
    });
    const prev = $('tw-search-prev'); if (prev) prev.onclick = () => jumpHit(-1);
    const next = $('tw-search-next'); if (next) next.onclick = () => jumpHit(1);
  }
  if (twSearch.q && input.value !== twSearch.q) input.value = twSearch.q;
  applyTranscriptSearch();
}

function applyTranscriptSearch(reset) {
  const box = $('transcript-list');
  if (!box) return;
  const segs = Array.prototype.slice.call(box.querySelectorAll('.tw-seg'));
  segs.forEach((el) => {
    el.classList.remove('dim');
    el.querySelectorAll('.tw').forEach((w) => w.classList.remove('hit', 'cur'));
  });
  twSearch.hits = [];
  const q = twSearch.q;
  const count = $('tw-search-count');
  if (!q) { if (count) count.textContent = ''; twSearch.cur = -1; return; }

  const needle = q.toLowerCase();
  for (const segEl of segs) {
    const spans = Array.prototype.slice.call(segEl.querySelectorAll('.tw'));
    if (!spans.length) continue;
    const text = spans.map((w) => w.textContent).join('');
    const low = text.toLowerCase();
    let from = 0;
    let found = false;
    const ranges = [];
    while (from <= low.length - needle.length) {
      const at = low.indexOf(needle, from);
      if (at < 0) break;
      ranges.push([at, at + needle.length]);
      from = at + needle.length;
    }
    if (!ranges.length) { segEl.classList.add('dim'); continue; }
    // 把字符区间映射回 span
    let pos = 0;
    for (const sp of spans) {
      const len = sp.textContent.length;
      const s0 = pos, s1 = pos + len;
      pos = s1;
      for (const [a, b] of ranges) {
        if (s1 > a && s0 < b) {
          sp.classList.add('hit');
          if (!found) {
            const i = +sp.dataset.i;
            const w = (state.tw && state.tw.words) ? state.tw.words[i] : null;
            twSearch.hits.push({ el: sp, seg: segEl, t: w ? twToTimeline(w.s) : parseFloat(segEl.dataset.t) });
            found = true;
          }
          break;
        }
      }
    }
  }
  if (!twSearch.hits.length) {
    if (count) count.textContent = '没找到';
    twSearch.cur = -1;
    return;
  }
  twSearch.cur = reset ? 0 : Math.min(Math.max(twSearch.cur, 0), twSearch.hits.length - 1);
  updateHitFocus(false);
}

function updateHitFocus(seek) {
  const count = $('tw-search-count');
  twSearch.hits.forEach((h, i) => h.el.classList.toggle('cur', i === twSearch.cur));
  if (count) count.textContent = (twSearch.cur + 1) + '/' + twSearch.hits.length;
  const h = twSearch.hits[twSearch.cur];
  if (!h) return;
  if (h.seg && h.seg.scrollIntoView) {
    state._twUserAt = Date.now();
    h.seg.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
  if (seek) seekTo(h.t);
}

function jumpHit(dir) {
  if (!twSearch.hits.length) { applyTranscriptSearch(true); return; }
  const n = twSearch.hits.length;
  twSearch.cur = (twSearch.cur + dir + n) % n;
  updateHitFocus(true);
}

async function saveSegment(idx, text) {
  const r = await bridge.setSegmentText({ assetId: state.assetId || '', index: idx, text: text });
  if (!r || !r.ok) { toast((r && r.error) || '没改成'); return false; }
  if (r.doc) applyDoc(r);
  await loadTranscript();
  return true;
}

function editSegment(el) {
  const idx = +el.dataset.i;
  const seg = (state.transcript || [])[idx];
  if (!seg) return;
  const line = el.querySelector('.tw-line');
  if (!line || el.querySelector('.tw-edit')) return;
  const old = seg.text || '';
  const inp = document.createElement('input');
  inp.className = 'tw-edit';
  inp.value = old;
  inp.setAttribute('spellcheck', 'false');
  line.innerHTML = '';
  line.appendChild(inp);
  inp.focus();
  inp.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const v = inp.value.trim();
    if (!save || !v || v === old) { await loadTranscript(); return; }
    const ok = await saveSegment(idx, v);
    if (ok) toast('改好了');
  };
  inp.onkeydown = (e) => {
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  };
  inp.onblur = () => finish(true);
}

function updateFillerBtn() {
  // 「智能剪口播」只留媒体池底部那一个入口（btn-plan），文字稿页不再放第二个按钮
  const btn = $('btn-plan');
  if (!btn) return;
  const n = state.tw ? scanFillerItems().length : 0;
  const hasMedia = !!(state.doc && Object.keys(state.doc.assets || {}).length);
  btn.disabled = !hasMedia;
  btn.textContent = n ? ('智能剪口播 ' + n) : '智能剪口播';
}

/* 播放时逐字跟随：只在跨字时动 DOM，不每帧全量重画。 */
function syncTranscript(tl) {
  const tw = state.tw;
  const box = $('transcript-list');
  if (!tw || !tw.words.length || !box || !box.offsetParent) return;
  const src = twToSource(tl);
  const ws = tw.words;
  let lo = 0, hi = ws.length - 1, idx = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (ws[mid].s <= src) { idx = mid; lo = mid + 1; } else hi = mid - 1;
  }
  if (idx === tw.active) return;
  const els = tw.els;
  const old = tw.active;
  if (old >= 0 && els[old]) els[old].classList.remove('on');
  if (idx > old) {
    for (let j = Math.max(0, old); j < idx; j++) {
      if (els[j]) { els[j].classList.remove('on'); els[j].classList.add('done'); }
    }
  } else if (idx < old) {
    for (let j = idx + 1; j <= old; j++) if (els[j]) els[j].classList.remove('done');
  }
  if (idx >= 0 && els[idx]) {
    els[idx].classList.add('on');
    els[idx].classList.remove('done');
    const r = els[idx].getBoundingClientRect();
    const br = box.getBoundingClientRect();
    const out = r.top < br.top + 8 || r.bottom > br.bottom - 8;
    const quiet = Date.now() - (state._twUserAt || 0) > 2500;
    if (out && quiet) {
      box.scrollTo({ top: box.scrollTop + (r.top - br.top) - br.height * 0.38, behavior: 'smooth' });
    }
  }
  tw.active = idx;
}

function resetTwCuts() {
  if (!state.tw) return;
  if (state.tw.cuts && state.tw.cuts.length) {
    state.tw.cuts = [];
    for (const w of state.tw.words) w.cut = false;
    for (const el of state.tw.els) el.classList.remove('cut');
    state.tw.active = -1;
    updateFillerBtn();
  }
}

async function cutFillers() {
  const tw = state.tw;
  if (!tw || !tw.words.length) return;
  const hits = tw.words.filter((w) => !w.cut && (w.cls === 'filler' || w.cls === 'dup'));
  if (!hits.length) { toast('没找到口癖'); return; }

  // 相邻的合并成一段，别为「嗯…啊」切两刀
  const src = [];
  for (const w of hits) {
    const a = Math.max(0, w.s);
    const b = Math.min(w.e, w.s + 1.5);
    if (b - a < 0.04) continue;
    const last = src[src.length - 1];
    if (last && a - last[1] < 0.10) last[1] = Math.max(last[1], b);
    else src.push([a, b]);
  }
  if (!src.length) { toast('这些口癖太短，剪不动'); return; }

  const tlRanges = [];
  for (const [a, b] of src) {
    if ((tw.cuts || []).some((c) => a >= c[0] - 0.01 && b <= c[1] + 0.01)) continue;
    tlRanges.push([twToTimeline(a), twToTimeline(b)]);
  }
  if (!tlRanges.length) { toast('这些口癖已经剪过了'); return; }

  const hint = $('asr-hint');
  if (hint) hint.textContent = '剪口癖……';
  const r = await bridge.cutFillers(tlRanges);
  if (!r || !r.ok) {
    if (hint) hint.textContent = '';
    toast('剪不动：' + ((r && r.error) || '未知'));
    return;
  }
  tw.cuts = (tw.cuts || []).concat(src).sort((x, y) => x[0] - y[0]);
  for (const w of hits) w.cut = true;
  for (const el of tw.els) {
    const w = tw.words[+el.dataset.i];
    if (w && w.cut) el.classList.add('cut');
  }
  tw.active = -1;
  applyDoc(r);
  updateFillerBtn();
  if (hint) hint.textContent = '';
  toast('剪掉 ' + src.length + ' 处口癖 · 不满意 Ctrl+Z');
}

/* ─────────────────────── 智能剪口播（剪映式：整栏 + 全文内联标记） ─────────────────────── */

const FILLER_KIND = { filler: '语气词', dup: '重复', gap: '停顿', retake: '失败重录' };
const FILLER_REASON = {
  F1_interjection: '开口 / 句中语气词',
  F1_tail_particle: '句尾语气词',
  F2_discourse_marker: '口头禅 / 连接词',
  R1_exact_sentence_repeat: '整句原样重说',
  R2_failed_start_prefix: '没说完又从头起',
  R3_restart_same_prefix: '同开头重说',
  R4_failed_start: '说到一半又从头起',
  R5_misspeak_corrected: '口误改口（后一句已说对）',
  R6_repeat_after_pause: '停顿后整句重说',
  A1_audio_pad: '句子里垫的空档（量过音频）',
  L1_local_filler: '本地兜底：语气词',
  L2_local_dup: '本地兜底：重复',
  L3_local_gap: '本地兜底：停顿',
};
let fillerItems = [];
let fillerOn = { filler: true, dup: true, gap: true, retake: true };
let fillerGapMin = 0.8;
let fillerQuery = '';
let fillerBound = false;

/* 判断引擎在 Python（core/filler.py），这里只取结果。
   缓存还没到就先用本地兜底扫一遍，界面不会空着。 */
function scanFillerItems() {
  if (state.filler && state.filler.items && state.filler.items.length) {
    return state.filler.items.filter((it) => {
      if (it.kind === 'gap') return true;
      const wis = it.wis || (it.wi >= 0 ? [it.wi] : []);
      return wis.some((i) => !(state.tw && state.tw.words[i] && state.tw.words[i].cut));
    });
  }
  return scanFillerLocal();
}

/* 兜底：没有 Python 结果时用旧的本地规则，别让按钮变灰。 */
function scanFillerLocal() {
  const tw = state.tw;
  if (!tw || !tw.words || !tw.words.length) return [];
  const items = [];
  tw.words.forEach((w, i) => {
    if (w.cut) return;
    if (w.cls === 'filler' || w.cls === 'dup') {
      items.push({ kind: w.cls, s: w.s, e: w.e, text: w.text, wi: i, wis: [i],
                   reason: w.cls === 'filler' ? 'L1_local_filler' : 'L2_local_dup',
                   conf: 0.6, dur: Math.max(0, w.e - w.s) });
    }
  });
  for (let i = 1; i < tw.words.length; i++) {
    const a = tw.words[i - 1], b = tw.words[i];
    const gap = b.s - a.e;
    if (gap >= 0.15 && gap < 8) {
      items.push({ kind: 'gap', s: a.e, e: b.s, text: gap.toFixed(1) + 's',
                   wi: -1, wis: [], gi: i, dur: gap,
                   reason: 'L3_local_gap', conf: 0.5 });
    }
  }
  items.sort((x, y) => x.s - y.s);
  return items;
}

/* 转写完 / 打开工程时拉一次判断结果。 */
let fillerCacheSeq = 0;
async function refreshFillerCache() {
  const seq = ++fillerCacheSeq;
  if (!state.transcript || !state.transcript.length) {
    state.filler = null;
    return;
  }
  let r = null;
  try {
    r = await bridge.detectFillers(state.assetId || '');
  } catch (e) {
    r = null;
  }
  if (seq !== fillerCacheSeq) return;
  state.filler = (r && r.ok && r.items && r.items.length) ? r : null;
  updateFillerBtn();
}

function fillerGapOk(it) { return it.kind !== 'gap' || it.dur >= fillerGapMin - 1e-6; }

function openFillerModal() {
  const items = scanFillerItems();
  if (!items.length) { toast('没找到可删的水词'); return; }
  fillerItems = items.map((x, i) => ({
    ...x,
    id: i,
    wis: x.wis || (x.wi >= 0 ? [x.wi] : []),
  }));
  fillerOn = { filler: true, dup: true, gap: true, retake: true };
  fillerGapMin = 0.8;
  fillerQuery = '';
  // 剪映默认：语气词默认勾，句尾语气词这种低置信的默认不勾，留给用户自己点。
  for (const it of fillerItems) it.on = fillerGapOk(it) && it.reason !== 'F1_tail_particle';
  const gi = $('fl-gap'); if (gi) gi.value = '0.8';
  const si = $('fl-search'); if (si) si.value = '';
  const box = document.querySelector('.filler-box'); if (box) box.classList.remove('collapsed');
  bindFillerUI();
  renderFillerModal();
  const m = $('filler-modal');
  if (m) m.classList.add('drawer');
  document.body.classList.add('filler-open');
  openModal('filler-modal');
  const doc = $('fl-doc'); if (doc) doc.scrollTop = 0;
}

function renderFillerModal() {
  renderFillerDoc();
  updateFillerCounts();
}

/* 全文铺开：整篇连续往下走，可删词就标在句子里，跟剪映一样能看见上下文。 */
function renderFillerDoc() {
  const box = $('fl-doc');
  if (!box) return;
  const segs = state.transcript || [];
  const words = (state.tw && state.tw.words) || [];
  const byWi = new Map();
  const gapByWi = new Map();
  for (const it of fillerItems) {
    if (it.kind === 'gap') gapByWi.set(it.gi, it);
    else for (const i of (it.wis || [])) byWi.set(i, it);
  }

  const keep = box.scrollTop;
  const q = fillerQuery;

  const paras = [];
  let html = '', chars = 0;
  const flush = () => {
    if (html.trim()) paras.push(`<p class="fl-seg">${html}</p>`);
    html = '';
    chars = 0;
  };

  let wi = 0;
  for (let si = 0; si < segs.length; si++) {
    const seg = segs[si];
    const base = seg.text || '';
    const last = si === segs.length - 1;
    const segWords = [];
    while (wi < words.length && (last || words[wi].s < seg.end - 0.001)) {
      segWords.push(wi);
      wi++;
    }

    let cur = 0;
    for (const i of segWords) {
      const w = words[i];
      const g = gapByWi.get(i);
      if (g) {
        html += `<span class="fl-gap hit${g.on ? '' : ' off'}" data-id="${g.id}" data-kind="gap">[${g.text}]</span>`;
        // 停顿够长、而且这一段已经有点内容，才换行 —— 不然会碎成一行一句
        if (g.dur >= 1.6 && chars >= 24) flush();
      }
      const t = (w.text || '').trim();
      if (!t) continue;
      const at = base.indexOf(t, cur);
      if (at < 0) continue;
      html += esc(base.slice(cur, at));
      const it = byWi.get(i);
      if (it) {
        const tip = (FILLER_KIND[it.kind] || '') + ' · '
          + (FILLER_REASON[it.reason] || it.reason || '')
          + ' · ' + Math.round((it.conf || 0) * 100) + '%';
        html += `<span class="fl-hit ${it.kind}${it.on ? '' : ' off'}" data-id="${it.id}" data-kind="${it.kind}" title="${escAttr(tip)}">${esc(t)}</span>`;
      } else {
        html += esc(t);
      }
      chars += t.length;
      cur = at + t.length;
      if (chars > 240) flush();
    }
    html += esc(base.slice(cur));
    chars += Math.max(0, base.length - cur);
    if (chars > 300) flush();
  }
  flush();

  if (!paras.length) {
    box.innerHTML = q
      ? '<div class="fl-none">没找到包含这个词的句子</div>'
      : '<div class="fl-none">文字稿是空的</div>';
    return;
  }
  box.innerHTML = paras.join('');
  if (q) {
    let hit = markInDoc(box, q);
    if (!hit) {
      // 词被拆在多个 span 里时，退回到整段命中
      hit = Array.from(box.querySelectorAll('.fl-seg'))
        .find((p) => p.textContent.indexOf(q) >= 0) || null;
    }
    box.scrollTop = hit ? Math.max(0, hit.offsetTop - box.clientHeight * 0.3) : keep;
  } else {
    box.scrollTop = keep;
  }
}

/* 在已渲染的文字节点里把关键词包成 <mark>，返回第一个命中。 */
function markInDoc(root, q) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  let first = null;
  for (const n of nodes) {
    const s = n.nodeValue || '';
    let idx = s.indexOf(q);
    if (idx < 0) continue;
    const frag = document.createDocumentFragment();
    let last = 0;
    while (idx >= 0) {
      if (idx > last) frag.appendChild(document.createTextNode(s.slice(last, idx)));
      const m = document.createElement('mark');
      m.className = 'fl-find';
      m.textContent = q;
      frag.appendChild(m);
      if (!first) first = m;
      last = idx + q.length;
      idx = s.indexOf(q, last);
    }
    if (last < s.length) frag.appendChild(document.createTextNode(s.slice(last)));
    n.parentNode.replaceChild(frag, n);
  }
  return first;
}

function fillerCounts() {
  const c = { filler: 0, dup: 0, gap: 0, retake: 0 };
  for (const it of fillerItems) if (fillerGapOk(it)) c[it.kind]++;
  return c;
}

function updateFillerCounts() {
  const c = fillerCounts();
  const total = (fillerOn.filler ? c.filler : 0)
    + (fillerOn.dup ? c.dup : 0)
    + (fillerOn.gap ? c.gap : 0)
    + (fillerOn.retake ? c.retake : 0);
  const cnt = $('fl-count');
  if (cnt) cnt.innerHTML = `识别到 <b>${total}</b> 个无效词 <span class="fl-chev">\u2304</span>`;
  document.querySelectorAll('#fl-kinds .fl-kind-row').forEach((row) => {
    const cb = row.querySelector('input');
    if (!cb) return;
    const k = cb.dataset.k;
    const b = row.querySelector('b');
    if (b) b.textContent = c[k];
    cb.checked = !!fillerOn[k];
    if (row.id === 'fl-kind-retake') row.hidden = !c.retake;
  });
  const picked = fillerItems.filter((x) => x.on);
  const sec = picked.reduce((a, x) => a + Math.max(0, x.dur || 0), 0);
  const btn = $('fl-apply');
  if (btn) {
    btn.textContent = picked.length ? `删除 ${picked.length} 处` : '删除';
    btn.disabled = !picked.length;
  }
  const note = $('fl-note');
  if (note) {
    note.textContent = picked.length
      ? `已选 ${picked.length} 处 · 约 ${sec.toFixed(1)} 秒 · 删完 Ctrl+Z 能全回`
      : '点句子里的彩色词可以单独取消 / 恢复';
  }
  const smart = $('fl-smart');
  if (smart) smart.classList.toggle('off', !(fillerOn.filler || fillerOn.dup || fillerOn.gap));
}

function updateFillerApply() { updateFillerCounts(); }

function bindFillerUI() {
  if (fillerBound) return;
  fillerBound = true;

  const doc = $('fl-doc');
  if (doc) {
    doc.onclick = (e) => {
      const el = e.target.closest('[data-id]');
      if (!el) return;
      const it = fillerItems.find((x) => String(x.id) === el.dataset.id);
      if (!it) return;
      if (it.kind === 'gap' && !fillerGapOk(it)) {
        toast('这个停顿比阈值短，把最短停顿时长调小再删');
        return;
      }
      it.on = !it.on;
      // 一个词可能占好几个字，整项一起变
      doc.querySelectorAll('[data-id="' + it.id + '"]').forEach((s) => {
        s.classList.toggle('off', !it.on);
      });
      seekTo(twToTimeline(it.s));
      updateFillerCounts();
    };
  }

  document.querySelectorAll('#fl-kinds .fl-kind-row input').forEach((cb) => {
    cb.onchange = () => {
      const k = cb.dataset.k;
      fillerOn[k] = cb.checked;
      for (const it of fillerItems) if (it.kind === k) it.on = cb.checked && fillerGapOk(it);
      renderFillerDoc();
      updateFillerCounts();
    };
  });

  const gi = $('fl-gap');
  if (gi) {
    gi.onchange = () => {
      const v = Math.max(0.2, Math.min(5, parseFloat(gi.value) || 0.8));
      fillerGapMin = v;
      gi.value = v.toFixed(1);
      for (const it of fillerItems) if (it.kind === 'gap') it.on = fillerOn.gap && fillerGapOk(it);
      renderFillerDoc();
      updateFillerCounts();
    };
  }

  const si = $('fl-search');
  if (si) si.oninput = () => { fillerQuery = si.value.trim(); renderFillerDoc(); };

  const smart = $('fl-smart');
  if (smart) {
    smart.onclick = () => {
      const anyOn = fillerOn.filler || fillerOn.dup || fillerOn.gap || fillerOn.retake;
      fillerOn = { filler: !anyOn, dup: !anyOn, gap: !anyOn, retake: !anyOn };
      for (const it of fillerItems) it.on = fillerOn[it.kind] && fillerGapOk(it);
      renderFillerDoc();
      updateFillerCounts();
    };
  }

  const cnt = $('fl-count');
  if (cnt) {
    cnt.onclick = () => {
      const box = document.querySelector('.filler-box');
      if (box) box.classList.toggle('collapsed');
    };
  }
}

function toggleFillerAll() {
  const ok = fillerItems.filter(fillerGapOk);
  const allOn = ok.length > 0 && ok.every((x) => x.on);
  for (const it of fillerItems) it.on = !allOn && fillerGapOk(it);
  renderFillerDoc();
  updateFillerCounts();
}

/* 剪映 xml-short-fragments：两个删除点之间夹着的、没有字、短于 2s 的碎片自动带走。
   只在碎片里一个词都没有时才并，避免把真说话的内容吞掉。 */
function sweepWordlessGaps(merged) {
  const allWords = (state.tw && state.tw.words) || [];
  const hasWord = (a, b) => allWords.some((w) => w.s >= a - 0.02 && w.s < b - 0.02);
  const extra = [];
  for (let i = 0; i < merged.length - 1; i++) {
    const a = merged[i][1], b = merged[i + 1][0];
    if (b - a > 0.02 && b - a < 2.0 && !hasWord(a, b)) extra.push([a, b]);
  }
  if (!extra.length) return merged;
  merged.push(...extra);
  merged.sort((x, y) => x[0] - y[0]);
  const flatM = [];
  for (const r of merged) {
    const last = flatM[flatM.length - 1];
    if (last && r[0] <= last[1] + 0.02) last[1] = Math.max(last[1], r[1]);
    else flatM.push([r[0], r[1]]);
  }
  merged.length = 0;
  merged.push(...flatM);
  return merged;
}

async function applyFillerCut() {
  const picked = fillerItems.filter((x) => x.on);
  if (!picked.length) { toast('一处都没选'); return; }

  const src = picked
    .map((x) => [Math.max(0, x.s), Math.min(x.e, x.s + 20)])
    .filter(([a, b]) => b - a > 0.04)
    .sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const r of src) {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1] + 0.02) last[1] = Math.max(last[1], r[1]);
    else merged.push([r[0], r[1]]);
  }

  sweepWordlessGaps(merged);
  if (!merged.length) { toast('这些太短，剪不动'); return; }

  const tlRanges = merged.map(([a, b]) => [twToTimeline(a), twToTimeline(b)]);
  const hint = $('asr-hint');
  if (hint) hint.textContent = '剪口播……';
  const r = await bridge.cutFillers(tlRanges);
  if (hint) hint.textContent = '';
  if (!r || !r.ok) {
    toast('剪不动：' + ((r && r.error) || '未知'));
    return;
  }
  closeModal('filler-modal');
  applyDoc(r);
  state.tw.cuts = (state.tw.cuts || []).concat(merged).sort((a, b) => a[0] - b[0]);
  for (const it of picked) {
    for (const i of (it.wis || [])) {
      if (state.tw.words[i]) state.tw.words[i].cut = true;
    }
  }
  for (const el of state.tw.els) {
    const w = state.tw.words[+el.dataset.i];
    if (w && w.cut) el.classList.add('cut');
  }
  state.tw.active = -1;
  updateFillerBtn();
  refreshFillerCache();
  toast(`剪掉 ${picked.length} 处 · 不满意 Ctrl+Z`);
}

/* 逐字稿原样铺到 T1。技能页的「添加字幕」也走这里。
   opts.silent=true 时由调用方自己给合并提示，这里不单独 toast。 */
function addCaptionTrack(opts) {
  const silent = !!(opts && opts.silent);
  const segs = state.transcript || [];
  if (!segs.length) { if (!silent) toast('还没有文字稿，先点「转录」'); return Promise.resolve(false); }
  const items = segs.map((s) => ({
    start: s.start,
    duration: Math.max(0.4, s.end - s.start),
    srcStart: 0,
    srcEnd: Math.max(0.4, s.end - s.start),
    text: s.text,
  }));
  return bridge.op({ op: 'replace_track', track: 'T1', clips: items })
    .then((r) => {
      if (!r || !r.ok) { if (!silent) toast('铺字幕失败：' + ((r && r.error) || '')); return false; }
      applyDoc(r);
      if (!silent) toast('字幕已铺到 T1 · 原样不改词');
      return true;
    })
    .catch((e) => { if (!silent) toast('铺字幕失败：' + ((e && e.message) || e)); return false; });
}

function renderScript() {
  const box = $('script-list');
  if (!box) return;
  if (state.transcript && state.transcript.length) {
    const t = state.doc && state.doc.tracks ? state.doc.tracks.find((x) => x.kind === 'text') : null;
    const n = t ? clipsOf(t.id).length : 0;
    box.style.display = 'none';
    if (n) box.innerHTML = '<div class="empty" style="padding:14px 12px"><div class="empty-sub">时间线上有 ' + n + ' 条字幕。</div></div>';
    return;
  }
  box.style.display = '';
  const rows = ((state.doc && state.doc.clips) || [])
    .filter((c) => c.text)
    .sort((a, b) => a.start - b.start);
  if (!rows.length) {
    box.innerHTML = `
      <div class="empty">
        <div class="empty-title">还没有文字稿</div>
        <div class="empty-sub">导入带台词的素材，点「识别台词」。</div>
      </div>`;
    return;
  }
  box.innerHTML = rows.map((c) => `
    <button class="script-row" data-id="${escAttr(c.id)}">
      <span class="script-time">${timecode(c.start)}</span>
      <span class="script-text">${esc(c.text || c.reason)}</span>
    </button>`).join('');
}

async function loadTranscript() {
  const r = await bridge.transcript(state.assetId || '');
  if (r && r.ok) {
    renderTranscript(r.segments || []);
    const hint = $('asr-hint');
    if (hint && (r.segments || []).length) hint.textContent = r.segments.length + ' 句';
  }
}

/* ─────────────────────── 技能页 ─────────────────────── */

let skillData = null;
let skillSel = null;

function refName(id) {
  const r = (skillData && skillData.refcut || []).find((x) => x.id === id);
  return r ? r.name : (id || '');
}

function engineById(id) {
  return (skillData && skillData.engines || []).find((e) => e.id === id) || null;
}

function skillById(id) {
  return (skillData && skillData.catalog && skillData.catalog.items || [])
    .find((x) => x.id === id) || null;
}

function skillCard(item) {
  const tag = item.runnable
    ? '<b class="sk-tag">能直接跑</b>'
    : (item.maps_to ? '<b class="sk-tag soft">交给 Agent</b>' : '<b class="sk-tag mute">归档</b>');
  return `
    <div class="skill-card${item.runnable ? ' action' : ''}" data-skill="${escAttr(item.id)}">
      <div class="sk-name">${esc(item.name)}${tag}</div>
      <div class="sk-when">${esc(item.purpose || '')}</div>
      <div class="sk-meta">${esc(item.engine_cn || '')}${item.maps_to ? ' → ' + esc(refName(item.maps_to)) : ''}</div>
    </div>`;
}

async function renderSkillsPage() {
  const body = $('skill-body');
  if (!body) return;
  if (!skillData) {
    body.innerHTML = '<div class="empty"><div class="empty-title">正在加载…</div></div>';
    const r = await bridge.skills();
    if (!r || !r.ok) {
      body.innerHTML = '<div class="empty"><div class="empty-title">读不到技能目录</div></div>';
      return;
    }
    skillData = r;
    const n1 = $('skill-mine-n'); if (n1) n1.textContent = (r.refcut || []).length;
    const n2 = $('skill-cat-n'); if (n2) n2.textContent = (r.catalog && r.catalog.count) || 0;
  }
  const q = (($('skill-search') || {}).value || '').trim().toLowerCase();
  const tab = state.skillTab || 'mine';

  if (tab === 'rules') { renderRulesPage(body, q); return; }

  if (tab === 'mine') {
    const list = (skillData.refcut || []).filter(
      (x) => !q || (x.name + x.when + (x.tools || []).join(' ')).toLowerCase().includes(q));
    body.innerHTML = `<div class="sk-fam"><b>RefCut 底层</b> · ${list.length} 条
      <span class="sk-land">规则在「底层规则」页 · 事实保护永远生效</span></div>` +
      (list.map((x) => `
        <div class="skill-card mine" data-skill="${escAttr(x.id)}">
          <div class="sk-name">${esc(x.name)}</div>
          <div class="sk-when">${esc(x.when || '')}</div>
          <div class="sk-tools">${(x.tools || []).map((t) => `<code>${esc(t)}</code>`).join('')}</div>
        </div>`).join('') ||
      '<div class="empty"><div class="empty-title">没搜到</div></div>');
    body.querySelectorAll('[data-skill]').forEach((el) => {
      el.onclick = () => openSkill(el.dataset.skill);
    });
    return;
  }

  const engs = skillData.engines || [];
  const items = (skillData.catalog && skillData.catalog.items) || [];
  const parts = [];
  for (const e of engs) {
    const list = items.filter((i) => i.engine === e.id &&
      (!q || (i.name + i.purpose + (i.note || '')).toLowerCase().includes(q)));
    if (!list.length) continue;
    const land = (e.maps_to || []).length
      ? '→ 我们的 ' + e.maps_to.map(refName).join(' / ')
      : '暂不做';
    parts.push(`<div class="sk-fam"><b>${esc(e.name)}</b> · ${list.length} 条
      <span class="sk-land">${esc(land)}</span></div>`);
    parts.push(list.map(skillCard).join(''));
  }
  body.innerHTML = parts.join('') || '<div class="empty"><div class="empty-title">没搜到</div></div>';
  body.querySelectorAll('[data-skill]').forEach((el) => {
    el.onclick = () => openSkill(el.dataset.skill);
  });
}

/* ── 底层规则：封印，不是 skill ── */

let ruleData = null;

function ruleHtml(md) {
  return (md || '').split('\n').map((line) => {
    const t = line.trim();
    if (!t) return '';
    if (t.startsWith('## ')) return `<div class="rule-h">${inline(t.slice(3))}</div>`;
    if (t.startsWith('# ')) return `<div class="rule-title">${inline(t.slice(2))}</div>`;
    if (/^\d+\.\s/.test(t) || t.startsWith('- ')) {
      return `<div class="rule-line">${inline(t)}</div>`;
    }
    return `<div class="rule-p">${inline(t)}</div>`;
  }).join('');
}

// 行内 **加粗**、`代码`、R01 编号。其余全部转义，规则正文里的尖括号不会破版。
function inline(s) {
  let h = esc(s);
  h = h.replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');
  h = h.replace(/`([^`]+?)`/g, '<code>$1</code>');
  h = h.replace(/\b(R\d{2})\b/g, '<span class="rule-id">$1</span>');
  return h;
}

async function renderRulesPage(body, q) {
  if (!ruleData) {
    body.innerHTML = '<div class="empty"><div class="empty-title">正在读规则…</div></div>';
    const r = await bridge.rules();
    if (!r || !r.ok) {
      body.innerHTML = '<div class="empty"><div class="empty-title">读不到底层规则</div></div>';
      return;
    }
    ruleData = r;
    const n = $('skill-rules-n');
    if (n) {
      const c = (r.lessons || []).length + (r.prefs || []).length;
      n.textContent = c;
      n.style.display = c ? '' : 'none';
    }
  }
  const md = ruleData.mined || {};
  const st = md.stats || {};
  const prefs = (ruleData.prefs || []).filter(
    (x) => !q || (x.text || '').toLowerCase().includes(q));
  const lessons = (ruleData.lessons || []).filter(
    (x) => !q || ((x.text || '') + (x.kind || '')).toLowerCase().includes(q));

  const mined = (md.rules || []).filter(
    (x) => !q || (x.rule || '').toLowerCase().includes(q) || (x.id || '').toLowerCase().includes(q));
  const maxFiles = Math.max(1, ...mined.map((x) => x.files || 0));
  const mineRows = mined.map((x) => {
    // 条长 = 覆盖了几份材料（共识程度）；后面的数字才是命中处数
    const w = Math.max(4, Math.round(100 * (x.files || 0) / maxFiles));
    const tip = (x.evidence || []).map((e) => e.src).join(' / ');
    return `<div class="rule-mine-row">
      <span class="rule-mine-id">${esc(x.id || '')}</span>
      <span class="rule-mine-t" title="${escAttr(tip)}">${esc(x.rule || '')}</span>
      <span class="rule-mine-bar"><i style="width:${w}%"></i></span>
      <span class="rule-mine-n">${x.hits || 0} 处 · ${x.files || 0} 份${x.kind === 'own' ? ' · 本项目' : (x.kind === 'ref' ? ' · 单源' : '')}</span>
    </div>`;
  }).join('') || '<div class="rule-empty">还没有统计结果，点下面的「重新统计」。</div>';

  const prefRows = prefs.slice().reverse().map((x) => `
    <div class="rule-lesson pref">
      <span class="rule-ts">${esc((x.ts || '').slice(5))}</span>
      <span class="rule-kind">偏好</span>
      <span class="rule-text">${esc(x.text || '')}</span>
      <button class="rule-x" data-pref="${escAttr(x.id || '')}" title="删掉">×</button>
    </div>`).join('') || '<div class="rule-empty">还没有。用户立了新规矩会自动出现在这里。</div>';

  const list = lessons.slice().reverse().map((x) => `
    <div class="rule-lesson">
      <span class="rule-ts">${esc((x.ts || '').slice(5))}</span>
      <span class="rule-kind${x.stable ? ' stable' : ''}">${x.stable ? '稳定' : esc(x.kind === 'correction' ? '纠正' : (x.kind === 'auto' ? '自动' : '经验'))}</span>
      <span class="rule-text">${esc(x.text || '')}${(x.n || 1) > 1 ? ` <em>×${x.n}</em>` : ''}</span>
    </div>`).join('') || '<div class="rule-empty">还没有经验。跑一轮 Agent，收尾写了「经验：…」就会出现在这里。</div>';

  // 记忆：照 ChatCut 的格式——只展示「名字 — 一句话」，细节在 body 里
  const memRows = (ruleData.memories || []).slice().reverse().map((x) => `
    <div class="rule-lesson">
      <span class="rule-kind${x.scope ? '' : ' stable'}">${x.scope ? '本项目' : '长期'}</span>
      <span class="rule-text"><b>${esc(x.name || '')}</b> — ${esc(x.desc || '')}</span>
      <button class="rule-x" data-mem="${escAttr(x.name || '')}" title="删掉">×</button>
    </div>`).join('') || '<div class="rule-empty">还没有记忆。跟 Agent 说「以后都…」它就会记；也可以在这里手写一条。</div>';

  body.innerHTML = `<div class="rule-page">
    <div class="rule-sealed">
      <div class="rule-seal-title">🔒 封印在软件里 · 永远生效</div>
      <div class="rule-seal-sub">这些不是 skill，不能关。优先级：用户当轮要求 &gt; 你的偏好 &gt; 项目记忆 &gt; 底层规则 &gt; 外部技能。</div>
      <div class="rule-body">${ruleHtml(ruleData.base)}</div>
    </div>
    <div class="sk-fam"><b>规则是怎么来的</b> · ${st.files || 0} 份材料 / ${Math.round((st.chars || 0) / 10000)} 万字 · ${st.totalHits || 0} 处命中
      <span class="sk-land">${st.consensus || 0} 条共识 + ${st.own || 0} 条本项目 / ${st.rules || 0}</span></div>
    <div class="rule-mine">${mineRows}</div>
    <div class="rule-mine-foot">
      <span>统计于 ${esc(md.generated || '—')} · 两份以上材料都说到才算共识</span>
      <button class="btn ghost sm" id="rule-mine">重新统计</button>
    </div>
    <div class="sk-fam"><b>你的偏好</b> · ${prefs.length} 条
      <span class="sk-land">压过下面所有规则</span></div>
    <div class="rule-lessons">${prefRows}</div>
    <div class="rule-pref-add">
      <input id="pref-in" placeholder="比如：以后不要自动加字幕" maxlength="60">
      <button class="btn ghost sm" id="pref-add">记住</button>
    </div>
    <div class="sk-fam"><b>记忆</b> · ${(ruleData.memories || []).length} 条
      <span class="sk-land">只记跨视频成立的事 · Agent 自己会写</span></div>
    <div class="rule-lessons">${memRows}</div>
    <div class="rule-pref-add">
      <input id="mem-in" placeholder="比如：片子控制在 90 秒内，钩子放开头" maxlength="80">
      <button class="btn ghost sm" id="mem-add">记住</button>
    </div>
    <div class="rule-foot">
      <span>存在 ${esc(ruleData.memoryDir || '')}</span>
      <button class="btn ghost sm" id="rule-clear">清空旧流水账</button>
    </div></div>`;

  const mine = $('rule-mine');
  if (mine) mine.onclick = async () => {
    mine.disabled = true;
    mine.textContent = '统计中…';
    const r = await bridge.rulesMine();
    if (r && r.ok) { ruleData = null; await renderRulesPage(body, q); toast('统计完成'); }
    else { mine.disabled = false; mine.textContent = '重新统计'; toast('统计失败：' + ((r && r.error) || '未知')); }
  };

  const add = $('pref-add');
  const pin = $('pref-in');
  const doAdd = async () => {
    const t = ((pin && pin.value) || '').trim();
    if (!t) return;
    const r = await bridge.prefAdd(t);
    if (r && r.ok) { ruleData = null; await renderRulesPage(body, q); toast('记住了'); }
  };
  if (add) add.onclick = doAdd;
  if (pin) pin.onkeydown = (e) => { if (e.key === 'Enter') doAdd(); };

  body.querySelectorAll('[data-pref]').forEach((b) => {
    b.onclick = async () => {
      const r = await bridge.prefDel(b.getAttribute('data-pref'));
      if (r && r.ok) { ruleData = null; await renderRulesPage(body, q); toast('偏好已删'); }
    };
  });

  const clear = $('rule-clear');
  if (clear) clear.onclick = async () => {
    const r = await bridge.memoryClear();
    if (r && r.ok) { ruleData = null; renderRulesPage(body, q); toast('经验已清空'); }
  };

  const madd = $('mem-add');
  const min = $('mem-in');
  const doMem = async () => {
    const t = ((min && min.value) || '').trim();
    if (!t) return;
    const name = t.replace(/^(记住|以后|下次|每次)[，,：:\s]*/, '').slice(0, 12) || t.slice(0, 12);
    const r = await bridge.memAdd({ name: name, desc: t, body: '' });
    if (r && r.ok) { ruleData = null; await renderRulesPage(body, q); toast('记住了'); }
  };
  if (madd) madd.onclick = doMem;
  if (min) min.onkeydown = (e) => { if (e.key === 'Enter') doMem(); };
  body.querySelectorAll('[data-mem]').forEach((b) => {
    b.onclick = async () => {
      const r = await bridge.memDel({ name: b.getAttribute('data-mem') });
      if (r && r.ok) { ruleData = null; await renderRulesPage(body, q); toast('已忘掉'); }
    };
  });
}

function renderSkillParams(eng, item) {
  const box = $('sk-params');
  if (!box) return;
  // 引擎参数是整组共用的，但具体技能只用得上自己那几个：
  // 「添加字幕」没有参数，就不该出现「切几条 / 每条多长」。
  const want = (item && item.params) || [];
  const ps = ((eng && eng.params) || []).filter((p) => want.includes(p.key));
  box.hidden = !ps.length;
  if (!ps.length) { box.innerHTML = ''; return; }
  box.innerHTML = ps.map((p) => {
    if (p.type === 'select') {
      return `<label class="sk-field"><span>${esc(p.label)}</span>
        <select data-param="${escAttr(p.key)}">${(p.options || []).map(
          (o) => `<option${o === p.default ? ' selected' : ''}>${esc(o)}</option>`).join('')}</select></label>`;
    }
    return `<label class="sk-field"><span>${esc(p.label)}</span>
      <input data-param="${escAttr(p.key)}" type="number" min="${p.min ?? ''}" max="${p.max ?? ''}" value="${p.default ?? ''}"></label>`;
  }).join('');
}

function collectSkillParams() {
  const out = {};
  const box = $('sk-params');
  if (!box) return out;
  box.querySelectorAll('[data-param]').forEach((el) => {
    out[el.dataset.param] = el.type === 'number' ? Number(el.value) : el.value;
  });
  return out;
}

function openSkill(id) {
  if (!skillData) return;
  const ref = (skillData.refcut || []).find((x) => x.id === id);
  const item = skillById(id);
  skillSel = { id, ref, item };
  const title = $('sk-title'), engEl = $('sk-engine');
  const purpose = $('sk-purpose'), landing = $('sk-landing');
  const run = $('sk-run'), agent = $('sk-agent');

  if (ref) {
    title.textContent = ref.name;
    engEl.textContent = 'RefCut 底层 · 永远可用';
    purpose.textContent = ref.when || '';
    landing.innerHTML = `<div class="sk-body">${esc(ref.body || '')}</div>`;
    $('sk-params').hidden = true;
    $('sk-params').innerHTML = '';
    if (run) run.style.display = 'none';
    if (agent) agent.textContent = '用这个技能';
  } else if (item) {
    const eng = engineById(item.engine) || {};
    title.textContent = item.name;
    engEl.textContent = `${eng.name || item.engine_cn || ''} · 这个引擎收了 ${eng.count || '?'} 条`;
    purpose.textContent = item.purpose || '';
    const mapped = item.maps_to ? refName(item.maps_to) : '';
    landing.innerHTML = mapped
      ? `<div class="sk-land-title">在我们这里 → ${esc(mapped)}</div>
         <div class="sk-land-note">${esc(item.note || '')}</div>`
      : `<div class="sk-land-title">还没落地</div>
         <div class="sk-land-note">${esc(item.note || '先归档，等业务需要再做')}</div>`;
    renderSkillParams(eng, item);
    if (run) run.style.display = item.runnable ? '' : 'none';
    if (agent) agent.textContent = '交给 Agent';
  } else {
    return;
  }
  openModal('skill-modal');
}

function closeSkill() {
  skillSel = null;
  closeModal('skill-modal');
}

function skillPrompt(item, params) {
  const pairs = Object.keys(params || {}).length
    ? Object.entries(params).map(([k, v]) => `${k}=${v}`).join('、')
    : '默认';
  const mapped = item.maps_to ? refName(item.maps_to) : '';
  const landing = mapped
    ? `落到我们的「${mapped}」`
    : '这个能力我们还没做，先说明缺什么，别硬做';
  return `用「${item.name}」这个技能（${item.engine_cn || ''}引擎）。\n`
    + `参数：${pairs}。\n${landing}。\n`
    + '要求：直接改时间线，不要先给方案；改完一句话说清改了哪几段、为什么。';
}

function toAgent(text) {
  showEditor();
  const input = $('input');
  if (!input) return;
  input.value = text;
  input.focus();
  input.scrollTop = 0;
  toast('已经放进输入框，按 Enter 交给 Agent');
}

async function runSkill() {
  const sel = skillSel;
  if (!sel) return;
  if (sel.ref) {
    const p = `按「${sel.ref.name}」来：${sel.ref.when || ''}`;
    closeSkill();
    toAgent(p);
    return;
  }
  const item = sel.item;
  if (!item) return;
  const params = collectSkillParams();

  // 口癖：区间在前端按逐字稿算，后端只负责波纹剪
  if (item.local_op === 'cut_fillers') {
    closeSkill();
    if (!state.tw || !state.tw.words || !state.tw.words.length) {
      toast('还没有文字稿，先导入视频等它转完');
      return;
    }
    showEditor();
    cutFillers();
    return;
  }

  let r = null;
  try { r = await bridge.runSkill(item.id, params); } catch (e) { r = null; }
  if (!r) { toast('内核没连上'); return; }
  if (r.ok && r.mode === 'local') {
    closeSkill();
    applyDoc(r, false);
    showEditor();
    toast(`「${item.name}」执行完了${r.changed ? ' · ' + r.changed + ' 处' : ''}`);
    return;
  }
  if (r.mode === 'agent') {
    closeSkill();
    toAgent(r.prompt || skillPrompt(item, params));
    return;
  }
  toast(r.error || '这个技能现在跑不了');
}

async function skillToAgent() {
  const sel = skillSel;
  if (!sel) return;
  if (sel.ref) {
    const p = `按「${sel.ref.name}」来：${sel.ref.when || ''}`;
    closeSkill();
    toAgent(p);
    return;
  }
  const item = sel.item;
  if (!item) return;
  const params = collectSkillParams();
  let r = null;
  try { r = await bridge.runSkill(item.id, params); } catch (e) { r = null; }
  const prompt = (r && r.mode === 'agent' && r.prompt) ? r.prompt : skillPrompt(item, params);
  closeSkill();
  toAgent(prompt);
}

/* ─────────────────────── 可拖拽分隔线 ─────────────────────── */

let _splitRaf = 0;
function relayoutTimeline() {
  if (_splitRaf) return;
  _splitRaf = requestAnimationFrame(() => { _splitRaf = 0; renderTimeline(); });
}

function makeSplitter(el, opt) {
  if (!el) return;
  const target = $(opt.target);
  if (!target) return;
  const axis = opt.axis;
  const key = opt.key;
  const min = opt.min;
  const max = opt.max;
  const sign = opt.sign || 1;
  const prop = axis === 'x' ? 'width' : 'height';

  try {
    const saved = parseFloat(localStorage.getItem(key) || '');
    if (saved > 0) target.style[prop] = saved + 'px';
  } catch (e) { /* 无痕模式也能用 */ }

  let dragging = false, start = 0, base = 0;

  const onMove = (e) => {
    if (!dragging) return;
    const p = axis === 'x' ? e.clientX : e.clientY;
    const next = Math.max(min, Math.min(max, base + (p - start) * sign));
    target.style[prop] = next + 'px';
    relayoutTimeline();
  };
  const onUp = () => {
    if (!dragging) return;
    dragging = false;
    el.classList.remove('on');
    document.body.classList.remove('split-drag');
    document.body.style.cursor = '';
    window.removeEventListener('mousemove', onMove);
    window.removeEventListener('mouseup', onUp);
    try {
      const r = target.getBoundingClientRect();
      localStorage.setItem(key, String(Math.round(axis === 'x' ? r.width : r.height)));
    } catch (e) { /* ignore */ }
    relayoutTimeline();
  };

  el.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    dragging = true;
    el.classList.add('on');
    document.body.classList.add('split-drag');
    document.body.style.cursor = axis === 'x' ? 'col-resize' : 'row-resize';
    start = axis === 'x' ? e.clientX : e.clientY;
    const r = target.getBoundingClientRect();
    base = axis === 'x' ? r.width : r.height;
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  });

  // 双击回到默认
  el.addEventListener('dblclick', () => {
    target.style[prop] = '';
    try { localStorage.removeItem(key); } catch (e) { /* ignore */ }
    relayoutTimeline();
  });
}

function bindSplitters() {
  // AI 在右边：往左拖 = 变宽，所以 sign 是 -1
  // rc2.* 是新布局的键；rc.* 是旧布局（AI 在左）存的宽度，不能复用
  makeSplitter($('sp-ai'), { axis: 'x', key: 'rc2.aiW', target: 'ai-panel', min: 280, max: 760, sign: -1 });
  makeSplitter($('sp-media'), { axis: 'x', key: 'rc2.mediaW', target: 'media-panel', min: 240, max: 760, sign: 1 });
  makeSplitter($('sp-timeline'), { axis: 'y', key: 'rc.tlH', target: 'timeline', min: 140, max: 760, sign: -1 });
}

/* ─────────────────────── 时间轴 ─────────────────────── */

const TRACK_H = { video: 88, audio: 44, text: 32 };
const TRACK_CLS = { video: 'v', audio: 'a', text: 't' };

/* 轨道标签。剪映里叫「视频/音频/字幕」，不叫 V1/A1/T1。
   V1/A1/T1 是内部的稳定 id，用户看不懂。 */
const TRACK_NAME = { video: '视频', audio: '音频', text: '字幕' };

function trackLabel(t) {
  const kind = TRACK_NAME[t.kind] || '视频';
  // 同类型有多条才编号：视频1、视频2
  const same = tracks().filter((x) => x.kind === t.kind);
  if (same.length <= 1) return kind;
  const i = same.findIndex((x) => x.id === t.id);
  return kind + (i + 1);
}

/* 剪映的轨道顺序：字幕在上、主视频在中、音频在下。
   同一类里保持创建顺序（sort 稳定）。 */
const TRACK_RANK = { text: 0, video: 1, audio: 2 };
function tracks() {
  const list = state.doc?.tracks || [];
  return list.slice().sort((a, b) => (TRACK_RANK[a.kind] ?? 9) - (TRACK_RANK[b.kind] ?? 9));
}
function allClips() { return state.doc?.clips || []; }
function clipsOf(trackId) { return allClips().filter((c) => c.track === trackId); }
function duration() { return state.doc?.duration || 0; }

/* ── 合成口径 ────────────────────────────────────────────────────────────
   几何 / 透明度 / 字号边距 / 音量都从内核的 core/compose.py 来。
   界面只在两次「文档变了」之间做插值，不再自己发明一套坐标。
   两边的曲线公式是同一组：linear / in / out / inout / back / hold。
   ─────────────────────────────────────────────────────────────────────── */
const EASE_FN = {
  linear: (u) => u,
  in: (u) => u * u,
  out: (u) => 1 - (1 - u) * (1 - u),
  inout: (u) => u * u * (3 - 2 * u),
  back: (u) => 1 + 2.70158 * Math.pow(u - 1, 3) + 1.70158 * Math.pow(u - 1, 2),
  hold: () => 0,
};

function kfAt(clip, prop, local, dflt) {
  const keys = (clip.kf && clip.kf[prop]) || null;
  if (!keys || !keys.length) {
    const v = Number(clip[prop]);
    return Number.isFinite(v) ? v : dflt;
  }
  const t = Math.max(0, local || 0);
  if (t <= keys[0].t) return keys[0].v;
  if (t >= keys[keys.length - 1].t) return keys[keys.length - 1].v;
  for (let i = 0; i + 1 < keys.length; i += 1) {
    const a = keys[i];
    const b = keys[i + 1];
    if (t >= a.t && t <= b.t) {
      const span = b.t - a.t;
      const u = span <= 1e-9 ? 1 : (t - a.t) / span;
      const e = EASE_FN[a.e] || EASE_FN.linear;
      return a.v + (b.v - a.v) * e(u);
    }
  }
  return keys[keys.length - 1].v;
}

/* 片段在画布里的矩形：和 render 的 pad 算法逐个数字对齐 */
function layerBox(clip, local) {
  const W = state.plan?.width || state.doc?.width || 1920;
  const H = state.plan?.height || state.doc?.height || 1080;
  /* 视频也会逐帧变换：导出端在 compose.bake_video_clip 里按同一份
     layer_rect 逐帧画成透明视频，所以预览可以放心吃关键帧。 */
  const val = (k, d) => kfAt(clip, k, local, d);
  const s = Math.max(0.05, val('scale', 1));
  const w = Math.max(2, Math.floor((W * s) / 2) * 2);
  const h = Math.max(2, Math.floor((H * s) / 2) * 2);
  const px = Math.max(0, Math.min(1, val('x', 0.5)));
  const py = Math.max(0, Math.min(1, val('y', 0.5)));
  return {
    W, H, w, h,
    x: (W - w) * px,
    y: (H - h) * py,
    opacity: Math.max(0, Math.min(1, val('opacity', 1))),
    rotate: val('rotate', 0),
  };
}

function planClip(id) {
  return (state.plan?.clips || []).find((c) => c.id === id) || null;
}

async function refreshComposePlan() {
  if (!state.doc) { state.plan = null; return; }
  try {
    const r = await bridge.call('compose_plan');
    if (r && r.ok) {
      state.plan = r;
      /* 计划晚于文档到：字幕边距、贴纸矩形都从这份数里取，
         到了就立刻按新数重摆一遍，别等下一次改参数。 */
      subKey = '';
      imgKey = '';
      try { syncVideo(state.playhead, state.playing); } catch (e) {}
      syncVideoLayers(state.playhead, state.playing).catch(() => {});
      syncSubtitle();
      syncPreviewFx();
      syncImageOverlay();
    }
  } catch (e) { /* 计划拿不到就退回文档里的静态值 */ }
}

function clipAt(t) {
  /* 底层那块画面 = 最下面一条视频轨上盖住播放头的段（剪映的 V1）。
     上面的视频轨由 videoLayersAt 单独铺，不再抢这里的位置。 */
  const tracks = (state.doc?.tracks || []).filter((x) => x.kind === 'video' && !x.hidden);
  for (const tr of tracks) {
    const c = allClips().find((x) => x.track === tr.id &&
      x.start <= t + 1e-6 && t < x.start + (x.duration || 0));
    if (!c) continue;
    const k = (state.doc.assets[c.assetId] || {}).kind;
    if (k === 'audio' || k === 'image') continue;
    return c;
  }
  return null;
}

/* 这一刻所有视频轨上的画面段，底层在前 */
function videoLayersAt(t) {
  const out = [];
  const tracks = (state.doc?.tracks || []).filter((x) => x.kind === 'video' && !x.hidden);
  tracks.forEach((tr, zi) => {
    for (const c of clipsOf(tr.id)) {
      const meta = transitionOfClip(c);
      const pre = !!meta && meta.active && t >= meta.start && t < c.start;
      if (!(c.start <= t + 1e-6 && t < c.start + (c.duration || 0)) && !pre) continue;
      const k = (state.doc.assets[c.assetId] || {}).kind;
      if (k === 'audio' || k === 'image') continue;
      out.push({ clip: c, track: tr, z: zi, pre, meta });
    }
  });
  return out;
}

/* ── 胶片 ────────────────────────────────────────────────────────────────
   照 openfilm（studio/ui/src/lib/thumb-cache.ts）：
   格子固定 80px 宽，取帧步长吸附到 1·2·2.5·5×10ⁿ ms 的阶梯上。
   裸步长（80px ÷ 每毫秒像素）每滚一格缩放就变一次，等于每缩放一次就把整条重拍一遍；
   上了阶梯，同一档里的缩放复用同一批图，格子最稀也就 2.5 倍、仍然填满。
   格子按源时间网格排：片段从素材中间开始时，首格被片段左边缘裁掉——这是对的，
   从片段左边缘起算会让每个片段的格子都对不上素材里的真实时刻。
   ─────────────────────────────────────────────────────────────────────── */
/* 一格胶片多宽：视频轨是 16:9 的格子铺满轨高（剪映就是这样），
   所以格子宽度跟着轨道高度走，不是固定 80px —— 固定宽度会把画面压扁。 */
const THUMB_ASPECT = 16 / 9;
function thumbCellPx(kind) {
  const h = Math.max(32, (TRACK_H[kind] || 64) - 8);   // 片段上下各留 4px
  return Math.max(48, Math.round(h * THUMB_ASPECT));
}
const THUMB_LADDER = [1, 2, 2.5, 5];

function ladderStepMs(rawMs) {
  if (!(rawMs > 0)) return rawMs;
  let scale = Math.pow(10, Math.floor(Math.log10(rawMs)));
  for (;;) {
    for (const m of THUMB_LADDER) {
      const v = m * scale;
      if (v >= rawMs - 1e-9) return v;
    }
    scale *= 10;
  }
}

/* 一张雪碧图装多少格。整条素材一张图在深度放大时会「一格重复好几格」——
   220 秒的片子塞进 40 帧，每帧 5.5 秒，放大到 0.2 秒一格时同一张图要铺满一整屏。
   所以按缩放切窗口：一个窗口正好 12 格，窗口跟着可见范围走。
   取帧是 4K 逐点 seek，一格约 1 秒，格数越多等得越久——12 格是清晰度和等待的折中。 */
const STRIP_CELLS = 12;

function filmPlan(c, asset, kind) {
  const ad = asset.duration || c.srcEnd || 1;
  const cellPx = thumbCellPx(kind);
  const cellH = Math.max(24, (TRACK_H[kind] || 64) - 8);
  const step = ladderStepMs((cellPx / state.zoom) * 1000) / 1000;
  const winSec = Math.min(ad, step * STRIP_CELLS);
  return { ad, cellPx, cellH, step, winSec };
}

function ensureStrip(assetId, count, width, height, start, dur) {
  const key = `${assetId}:${start.toFixed(3)}:${dur.toFixed(3)}:${count}:${width}x${height}`;
  if (!assetId || state.strips[key] || state.stripAsked[key]) return;
  state.stripAsked[key] = true;
  stripQueue.push({ key, assetId, count, width, height, start, dur });
  pumpStrip();
}

/* 一次只跑一个取帧任务：4K 上每个任务要十几秒，
   并发或排队几十个会让整个桥接卡住，界面连拖动都没反应。 */
const stripQueue = [];
let stripBusy = false;
function pumpStrip() {
  if (stripBusy) return;
  const job = stripQueue.shift();
  if (!job) return;
  stripBusy = true;
  bridge.strip(job.assetId, job.count, job.width, job.height, job.start, job.dur)
    .then((r) => { if (r && r.uri) state.strips[job.key] = r; })
    .catch(() => {})
    .then(() => { stripBusy = false; renderTimeline(); pumpStrip(); });
}

function ensurePeaks(assetId) {
  if (!assetId || state.peaks[assetId] || state.peakAsked[assetId]) return;
  state.peakAsked[assetId] = true;
  bridge.peaks(assetId, 900).then((r) => {
    if (Array.isArray(r) && r.length) { state.peaks[assetId] = r; renderTimeline(); }
  });
}

/* 媒体池 / 窄段要的那一张缩略图。
   后端 thumbs() 一次返回所有素材的首帧图（带磁盘缓存），
   以前前端从来没调过它，所以 asset.thumb 一直是空的：
   媒体池显示「▶」，窄段只剩一块纯色。 */
function ensureThumbs() {
  if (state._thumbAsked) return;
  state._thumbAsked = true;
  bridge.thumbs().then((r) => {
    if (!r || typeof r !== 'object') { state._thumbAsked = false; return; }
    let got = false;
    for (const [aid, uri] of Object.entries(r)) {
      if (uri && state.thumbs[aid] !== uri) { state.thumbs[aid] = uri; got = true; }
    }
    if (got) { imgKey = ''; renderTimeline(); renderMedia(); syncImageOverlay(); }
  }).catch(() => { state._thumbAsked = false; });
}

function wavePath(peaks, c, assetDur) {
  if (!peaks || !peaks.length || !assetDur) return '';
  const n = peaks.length;
  const a = Math.max(0, Math.floor((c.srcStart / assetDur) * n));
  const b = Math.min(n, Math.ceil((c.srcEnd / assetDur) * n));
  const seg = peaks.slice(a, b);
  if (!seg.length) return '';
  const step = Math.max(1, Math.floor(seg.length / 140));
  const pts = [];
  for (let i = 0; i < seg.length; i += step) {
    pts.push([i / Math.max(1, seg.length - 1), seg[i][1], seg[i][0]]);
  }
  if (!pts.length) return '';
  let d = pts.map((p, i) => `${i ? 'L' : 'M'}${(p[0] * 100).toFixed(2)},${(50 - p[1] * 46).toFixed(2)}`).join(' ');
  for (let i = pts.length - 1; i >= 0; i--) {
    d += ` L${(pts[i][0] * 100).toFixed(2)},${(50 - pts[i][2] * 46).toFixed(2)}`;
  }
  return d + ' Z';
}

function clipHTML(c, view) {
  const x = c.start * state.zoom;
  const w = Math.max(3, c.duration * state.zoom);
  // 多选：selected 是「主选」，multi 里放全部（含主选）。框选 / Ctrl 点选都进 multi。
  const on = state.selected === c.id || state.multi.includes(c.id);
  const sel = (on ? ' sel' : '') + (c.link ? ' linked' : '');
  const asset = state.doc.assets[c.assetId] || {};
  const kind = (state.doc.tracks.find((t) => t.id === c.track) || {}).kind || 'video';
  /* 缩到很窄时（长片切成上千段，一段只剩 3–5px）不再画胶片格子：
     格子的最小宽度是 48px，塞进 3px 里只能露出某一帧的一条竖线，
     上千段叠在一起就是满屏蓝白条纹——看起来像坏掉的二维码。
     窄段按剪映的做法画成纯色块，只留一条极细分隔，整条轨道读起来是连续的。 */
  const narrow = w < 30;
  const narrowCls = narrow ? ' narrow' : '';

  /* 素材被从媒体池删掉、片段还留在时间线上：剪映画成一块灰底 + 「素材已删除」。
     以前这里 asset={} 会照常去要缩略图，后端返回空，用户看到一块空白，
     不知道是没渲染还是没素材。 */
  if (!state.doc.assets[c.assetId] && !c.text) {
    return `<div class="clip missing${sel}" data-id="${escAttr(c.id)}" style="left:${x}px;width:${w}px">
      <div class="clip-handle l" data-edge="l"></div>
      <div class="clip-handle r" data-edge="r"></div>
      <div class="clip-missing">${w >= 90 ? '素材已删除' : ''}</div>
    </div>`;
  }

  if (kind === 'audio' || (asset.kind === 'audio')) {
    ensurePeaks(c.assetId);
    const peaks = state.peaks[c.assetId];
    const d = wavePath(peaks, c, asset.duration || c.srcEnd);
    return `<div class="clip${sel}${narrowCls}" data-id="${escAttr(c.id)}" style="left:${x}px;width:${w}px">
      <div class="clip-handle l" data-edge="l"></div>
      <div class="clip-handle r" data-edge="r"></div>
      <div class="clip-wave">${d ? `<svg viewBox="0 0 100 100" preserveAspectRatio="none"><path d="${d}"/></svg>` : ''}</div>
    </div>`;
  }

  /* 图片素材（贴纸 / 画中画）：没有时间轴，走不了取帧那条路——
     以前落进视频分支，去要一条根本不存在的胶片，于是整段是一块浅灰。
     这里直接铺素材缩略图，和剪映图片段的画法一致。 */
  if (asset.kind === 'image') {
    const iph = asset.thumb || state.thumbs[c.assetId] || '';
    return `<div class="clip${sel}${narrowCls}" data-id="${escAttr(c.id)}" style="left:${x}px;width:${w}px">
      <div class="clip-handle l" data-edge="l"></div>
      <div class="clip-handle r" data-edge="r"></div>
      ${iph ? `<div class="clip-fill clip-fill-repeat" style="background-image:url('${iph}')"></div>` : '<div class="clip-fill clip-loading"></div>'}
      <div class="clip-head">${c.duration.toFixed(1)}s</div>
      ${w >= 120 ? `<div class="clip-label"><div class="clip-src">${esc(asset.name || '图片')}</div></div>` : ''}
    </div>`;
  }

  if (kind === 'text') {
    return `<div class="clip${sel}${narrowCls}" data-id="${escAttr(c.id)}" style="left:${x}px;width:${w}px">
      <div class="clip-handle l" data-edge="l"></div>
      <div class="clip-handle r" data-edge="r"></div>
      <div class="clip-caption">${esc(c.text || '字幕')}</div>
    </div>`;
  }

  /* 窄段（长片切成上千段、一段只剩几像素）不自己画胶片：
     格子最小 48px，压进 3px 只剩一帧的一条竖线，810 段并排就是满屏
     蓝白条纹（看着像坏掉的二维码）。窄段交给轨道级的连续胶片层
     （laneFilm 画的），自己只留一层半透明底色分隔。 */
  const cells = narrow ? '' : filmCells(c, asset, kind, view);
  /* 图还没回来时别露出蓝色底：有缩略图就铺缩略图，没有就铺一层浅灰底纹 */
  const ph = asset.thumb || state.thumbs[c.assetId] || '';
  const filler = cells || (ph
    ? `<div class="clip-fill clip-fill-repeat" style="background-image:url('${ph}')"></div>`
    : '<div class="clip-fill clip-loading"></div>');
  return `<div class="clip${sel}${narrowCls}" data-id="${escAttr(c.id)}" style="left:${x}px;width:${w}px">
    <div class="clip-handle l" data-edge="l"></div>
    <div class="clip-handle r" data-edge="r"></div>
    ${filler}
    ${(c.transitionIn && c.transitionIn !== 'cut' && w >= 26)
      ? `<div class="clip-tr" title="${escAttr(c.transitionIn)}">${c.transitionDuration ? (+c.transitionDuration).toFixed(1) : ''}</div>` : ''}
    <div class="clip-head">${c.speed && c.speed !== 1 ? c.speed + '× · ' : ''}${c.duration.toFixed(1)}s</div>
    ${w >= 120 ? `<div class="clip-label"><div class="clip-src">${esc(asset.name || timecode(c.srcStart))}</div></div>` : ''}
  </div>`;
}

/* 轨道级连续胶片（剪映最小缩放下的样子）。

   一段只剩 3px 时，逐段贴图必然是「一段一帧」的竖条纹。剪映的做法是
   整条轨道共用一条胶片：格子宽度恒定，跨过片段边界继续排。这里照做——
   以 48px 为一格，在时间线上等距铺，每一格去问「这一时刻是哪个片段的
   第几秒」，再从那一段的素材里取那一帧。

   只在密集轨道上启用（可见片段平均宽度 < 30px）。放大到每段都够宽时
   自动回到逐段的 filmCells，保证放大后还是逐帧精确。 */
function laneFilm(t, view) {
  const cs = clipsOf(t.id);
  if (cs.length < 8) return '';
  const vis = cs.filter((c) => c.start + c.duration > view.from && c.start < view.to);
  if (vis.length < 6) return '';
  const avgW = vis.reduce((s, c) => s + c.duration * state.zoom, 0) / vis.length;
  if (avgW >= 30) return '';
  const kind = t.kind;
  if (kind !== 'video') return '';

  const zoom = state.zoom;
  const CELL = 48;                     // 一格的像素宽（固定，和缩放无关）
  const cellSec = CELL / zoom;
  const from = Math.max(view.from, vis[0].start);
  const to = Math.min(view.to, vis[vis.length - 1].start + vis[vis.length - 1].duration);
  if (!(to > from)) return '';

  const at = (time) => vis.find((c) => time >= c.start && time < c.start + c.duration) || null;
  let out = '';
  for (let i = Math.floor(from / cellSec); i * cellSec < to; i++) {
    const t0 = i * cellSec;
    const c = at(t0 + cellSec / 2);
    if (!c) continue;
    const asset = state.doc.assets[c.assetId];
    if (!asset || !asset.path) continue;
    const speed = Math.max(0.05, c.speed || 1);
    const src = Math.max(c.srcStart, Math.min(c.srcEnd - 0.01,
      c.srcStart + (t0 - c.start) * speed));
    const ad = asset.duration || c.srcEnd || 1;
    const cellH = Math.max(24, (TRACK_H[kind] || 64) - 8);
    const spriteW = Math.round(CELL * 2);
    const spriteH = Math.round(cellH * 2);
    const winSec = Math.min(ad, cellSec * STRIP_CELLS);
    const winStart = Math.min(Math.max(0, ad - winSec), Math.floor(src / winSec) * winSec);
    const key = `${c.assetId}:${winStart.toFixed(3)}:${winSec.toFixed(3)}:${STRIP_CELLS}:${spriteW}x${spriteH}`;
    const strip = state.strips[key];
    if (!strip) {
      ensureStrip(c.assetId, STRIP_CELLS, spriteW, spriteH, winStart, winSec);
      /* 图还没取回来：先用素材缩略图占位，别留一个蓝洞。
         取回来之后 pumpStrip 会重排，自然换成真帧。 */
      const ph = state.thumbs[c.assetId] || '';
      if (ph) {
        out += `<div class="film-cell" style="left:${t0 * zoom}px;width:${CELL + 0.5}px;`
          + `background-image:url('${ph}');background-size:cover;background-position:center;"></div>`;
      }
      continue;
    }
    const k = Math.min(STRIP_CELLS - 1, Math.max(0,
      Math.floor(((src - winStart) / winSec) * STRIP_CELLS)));
    out += `<div class="film-cell" style="left:${t0 * zoom}px;width:${CELL + 0.5}px;`
      + `background-image:url('${strip.uri}');`
      + `background-size:${STRIP_CELLS * CELL}px 100%;background-position:${-k * CELL}px 0;"></div>`;
  }
  return out ? `<div class="lane-film">${out}</div>` : '';
}

/* 胶片格子：按源时间网格排（第 i 格 = 素材里 [i·step, (i+1)·step)），
   每格从所属窗口的雪碧图里取最近的一帧 —— 和 openfilm thumb-pick 一样，
   格子宽度恒定，缩放再大也不会把一帧拉到一屏宽。
   只画可见范围（前后各留一屏），长片逐帧放大时不会生成上千个格子。 */
function filmCells(c, asset, kind, view) {
  const plan = filmPlan(c, asset, kind);
  const { ad, cellPx, cellH, step, winSec } = plan;
  /* view 是「时间线秒」，srcStart/srcEnd 是「素材内秒」，两者不能直接比。
     以前这里直接比：片段从素材中间开始时（剪映草稿常见 srcStart=266s，
     时间线却从 0 开始），from=266 而 to=41 → 一格都不画，用户看到的就是
     「导入视频后时间轴不渲染视频帧」。这里先把可视窗口换算到素材时间。 */
  const speed = Math.max(0.05, c.speed || 1);
  const srcOf = (tl) => c.srcStart + (tl - c.start) * speed;
  const from = Math.max(c.srcStart, Math.min(c.srcEnd, srcOf(view.from)));
  const to = Math.max(c.srcStart, Math.min(c.srcEnd, srcOf(view.to)));
  if (!(to > from)) return '';
  const zoom = state.zoom;
  const W = cellPx;
  const spriteW = Math.round(cellPx * 2);
  const spriteH = Math.round(cellH * 2);

  /* 每个窗口一张图：count 格铺满 winSec */
  const winCount = (wStart) => {
    const wDur = Math.min(winSec, Math.max(0.05, ad - wStart));
    return Math.max(2, Math.min(STRIP_CELLS, Math.ceil(wDur / step)));
  };
  const winKey = (wStart, n) => `${c.assetId}:${wStart.toFixed(3)}:${Math.min(winSec, ad - wStart).toFixed(3)}:${n}:${spriteW}x${spriteH}`;

  let out = '';
  for (let i = Math.floor(from / step); i * step < to; i++) {
    const t0 = i * step;
    const winStart = Math.floor(t0 / winSec) * winSec;
    const n = winCount(winStart);
    const key = winKey(winStart, n);
    const strip = state.strips[key];
    if (!strip) {
      ensureStrip(c.assetId, n, spriteW, spriteH, winStart, Math.min(winSec, ad - winStart));
      /* 占位：图还在生成时先铺素材缩略图，别留一个蓝洞。
         以前这里直接 continue，整段一片空白——用户看到的就是
         「时间轴不渲染视频帧」。 */
      const ph = state.thumbs[c.assetId] || asset.thumb || '';
      if (ph) {
        const phLeft = ((t0 - c.srcStart) / speed) * zoom;
        out += `<div class="film-cell" style="left:${phLeft}px;width:${(step / speed) * zoom + 0.5}px;`
          + `background-image:url('${ph}');background-size:cover;background-position:center;"></div>`;
      }
      continue;
    }
    const wDur = Math.min(winSec, ad - winStart);
    const k = Math.min(n - 1, Math.max(0, Math.floor(((t0 - winStart + step / 2) / wDur) * n)));
    /* 素材内的一格 → 时间线像素：要除以速度（2× 的片段，1 秒素材只占 0.5 秒时间线） */
    const left = ((t0 - c.srcStart) / speed) * zoom;
    out += `<div class="film-cell" style="left:${left}px;width:${(step / speed) * zoom + 0.5}px;`
      + `background-image:url('${strip.uri}');`
      + `background-size:${n * W}px 100%;background-position:${-k * W}px 0;"></div>`;
  }

  /* 一格都没取到（图还在生成）：先用导入时那张缩略图平铺，点开就有画面，不是灰块 */
  if (!out && asset.thumb) {
    return `<div class="clip-strip" style="background-image:url('${asset.thumb}');`
      + `width:${(ad / speed) * zoom}px;left:${(-c.srcStart / speed) * zoom}px;`
      + `background-size:auto 100%;background-repeat:repeat-x;"></div>`;
  }
  return out;
}

function renderTimeline() {
  const lanesEl = $('lanes');
  const labelsEl = $('tl-labels');
  const ruler = $('ruler');
  const inner = $('tl-inner');
  const scroll = $('tl-scroll');
  if (!lanesEl || !ruler) return;

  const dur = duration();
  const width = Math.max(scroll.clientWidth, dur * state.zoom + 80);
  inner.style.width = width + 'px';

  /* 只给可见范围（前后各一屏）生成胶片格子：逐帧放大时一条长片有上千格 */
  const view = viewWindow();
  state.cellView = view;

  renderRuler();

  /* 剪映只显示有内容的轨道：视频轨常驻（加一条空的 V2 也看得见，不然拖不上去），
     音频/字幕轨有片段才出现 */
  const allTracks = tracks();
  const ts = allTracks.filter((t) => t.kind === 'video' || clipsOf(t.id).length > 0);
  labelsEl.innerHTML = '<div class="tl-label pad"></div>' + ts.map((t) => {
    const cls = TRACK_CLS[t.kind] || 'v';
    const icon = t.kind === 'audio' ? 'i-mic' : t.kind === 'text' ? 'i-doc' : 'i-film';
    const icons = `
      <span class="lane-icons">
        <svg data-fx="${escAttr(t.id)}" title="特效"><use href="#i-fx"/></svg>
        <svg data-eye="${escAttr(t.id)}" class="${t.hidden || t.muted ? 'off' : ''}" title="显示 / 隐藏"><use href="#i-eye"/></svg>
        <svg data-del="${escAttr(t.id)}" title="删除轨道"><use href="#i-trash"/></svg>
      </span>`;
    return `<div class="tl-label ${cls}">
      <svg class="tkind"><use href="#${icon}"/></svg>
      <span class="tname">${esc(trackLabel(t))}</span>${icons}</div>`;
  }).join('');

  if (!ts.length) {
    labelsEl.innerHTML = `
      <div class="tl-label pad"></div>
      <div class="tl-empty-space"></div>
      <div class="tl-label v">
        <svg class="tkind"><use href="#i-film"/></svg>
        <span class="tname">视频</span>
        <span class="lane-icons">
          <svg><use href="#i-fx"/></svg>
          <svg><use href="#i-eye"/></svg>
          <svg><use href="#i-trash"/></svg>
        </span>
      </div>`;
    lanesEl.innerHTML = '<div class="lane-space"></div><div class="lane video"></div>';
  } else {
    lanesEl.innerHTML = ts.map((t) => {
      const cls = TRACK_CLS[t.kind] || 'v';
      const rows = clipsOf(t.id).map((c) => clipHTML(c, view)).join('');
      /* 密集轨道铺一层连续胶片（窄段自己不画帧），在片段下面 */
      const film = laneFilm(t, view);
      const empty = rows ? '' : `<div class="lane-empty">${t.kind === 'text' ? '字幕 / 花字' : ''}</div>`;
      return `<div class="lane ${t.kind}" data-track="${escAttr(t.id)}">${empty}${film}${rows}</div>`;
    }).join('');
  }

  hlKey = '';            // DOM 重建过，高亮要重挂
  centerLanes();
  updatePlayhead();
  updateTransport();
  renderScript();
  refreshButtons();
  syncZoomUI();
}

/* 轨道少于可视高度时整体垂直居中。
   标签列和轨道列必须是同一个偏移量 —— 只动一边，左右就对不上了。 */
function centerLanes() {
  const scroll = $('tl-scroll');
  const lanes = $('lanes');
  const labels = $('tl-labels');
  const ruler = $('ruler');
  if (!scroll || !lanes || !labels || !ruler) return;
  const free = scroll.clientHeight - ruler.offsetHeight - lanes.offsetHeight;
  const pad = free > 8 ? Math.round(free / 2) : 0;
  lanes.style.marginTop = pad + 'px';
  labels.style.setProperty('--tl-pad', pad + 'px');
}

if (window.ResizeObserver) {
  const _tlScroll = $('tl-scroll');
  if (_tlScroll) new ResizeObserver(() => centerLanes()).observe(_tlScroll);
}

/* 轨道一多，36% 的默认高度就装不下了：6 条轨道要 480 多像素，
   高度不改，音频轨就被挤到窗口外面，用户看着像「轨道没了」。
   只在装不下时往上长，不抢用户自己拖出来的高度。 */
function fitTimelineToTracks() {
  const tl = $('timeline');
  if (!tl || !state.doc) return;
  let need = 34 + 30;                     // 工具条 + 刻度
  for (const t of tracks()) need += (TRACK_H[t.kind] || 64) + 6;
  need += 42;                             // 底部缩放条
  const cap = Math.round((window.innerHeight || 900) * 0.62);
  const cur = tl.getBoundingClientRect().height;
  const target = Math.min(cap, Math.max(cur, need));
  if (target > cur + 1) {
    tl.style.height = Math.round(target) + 'px';
    try { localStorage.setItem('rc.tlH', String(Math.round(target))); } catch (e) {}
  }
}

/* 缩放照 openfilm 的「一屏看多少时间」算，不是裸倍率：
   最窄一屏 1 秒（一帧都看得清），最宽是片长的 4 倍、短片至少 30 秒，
   所以同一段素材从「整条铺满」到「逐帧」都能走到，且不会滑进没意义的区间。 */
const VIEW_SPAN_MIN_MS = 1000;
const VIEW_SPAN_MAX_FLOOR_MS = 30000;
const VIEW_SPAN_MAX_FACTOR = 4;
const ZOOM_STEP = 1.6;

function viewSpanMaxMs(totalMs) {
  return Math.max(Math.max(0, totalMs) * VIEW_SPAN_MAX_FACTOR, VIEW_SPAN_MAX_FLOOR_MS);
}

function zoomBounds() {
  const w = ($('tl-scroll') || {}).clientWidth || 1200;
  const totalMs = Math.max(0, duration()) * 1000;
  const min = (w * 1000) / viewSpanMaxMs(totalMs);   // 最宽：整条只占四分之一屏
  const max = (w * 1000) / VIEW_SPAN_MIN_MS;         // 最窄：一屏一秒
  return { min: Math.max(0.5, min), max: Math.max(min * 1.0001, max) };
}

function clampZoom(z) {
  const b = zoomBounds();
  return Math.max(b.min, Math.min(b.max, z));
}

/* 让右下角滑块跟当前缩放对齐（指数刻度，和 setZoom 同一套映射） */
function syncZoomUI() {
  const r = $('tl-zoom-range');
  if (!r) return;
  const b = zoomBounds();
  const v = Math.log(Math.max(b.min, state.zoom) / b.min) / Math.log(b.max / b.min);
  r.value = String(Math.round(Math.max(0, Math.min(1, v)) * 1000));
}

/* ── 标尺 ────────────────────────────────────────────────────────────────
   照 openfilm（studio/ui/src/lib/timeline-layout.ts）的 rulerSteps / rulerMarks：
   标签和刻度分开算 —— 标签要 96px 才读得下「00:12」，刻度是线，12px 就够瞄准。
   一套间距只能二选一：要么标签叠在一起，要么刻度稀得没法瞄。
   步长按「帧」计（一秒帧数的约数，再往后是整秒），因为要对齐的是帧；
   刻度步长必须整除标签步长，否则标签会落在两根刻度中间。
   ─────────────────────────────────────────────────────────────────────── */
const MIN_LABEL_PX = 96;
const MIN_FRAME_LABEL_PX = 150;
const MIN_TICK_PX = 12;
const SECOND_STEPS = [1, 2, 3, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];

function framesPerSecond(fps) { return Math.max(1, Math.round(fps || 30)); }

/* 一秒内帧数的约数（从 from 起），再往后是整秒 */
function frameStepLadder(fps, from) {
  const perSec = framesPerSecond(fps);
  const frames = [];
  for (let n = from; n < perSec; n++) if (perSec % n === 0) frames.push(n);
  return [...frames, ...SECOND_STEPS.map((s) => s * perSec)];
}

function coarsestStep(ladder, msPerFrame, pxPerMs, minPx) {
  const found = ladder.find((f) => f * msPerFrame * pxPerMs >= minPx);
  return found == null ? ladder[ladder.length - 1] : found;
}

function rulerSteps(pxPerMs, fps, empty) {
  const perSec = framesPerSecond(fps);
  if (!(pxPerMs > 0)) {
    return { labelMs: 1000, tickMs: 1000, labelFrames: perSec, tickFrames: perSec, fps: perSec };
  }
  const msPerFrame = 1000 / perSec;
  /* 从 2 起：每帧一个标签时，标签之间放不下一根刻度 */
  const labels = empty
    ? SECOND_STEPS.filter((s) => s >= 3).map((s) => s * perSec)
    : frameStepLadder(fps, 2).filter((n) => n >= perSec || n * msPerFrame * pxPerMs >= MIN_FRAME_LABEL_PX);
  const ticks = frameStepLadder(fps, empty ? Math.ceil(perSec / 2) : 1);
  const labelFrames = coarsestStep(labels, msPerFrame, pxPerMs, MIN_LABEL_PX);
  const wanted = coarsestStep(ticks, msPerFrame, pxPerMs, MIN_TICK_PX);
  const tickFrames = labelFrames % wanted === 0
    ? wanted
    : (ticks.find((f) => f >= wanted && labelFrames % f === 0) ?? labelFrames);
  return {
    labelMs: labelFrames * msPerFrame,
    tickMs: tickFrames * msPerFrame,
    labelFrames, tickFrames, fps: perSec,
  };
}

/* 区间里的刻度：整秒的落在时钟的整秒上，秒内的落在帧网格上（每一秒重新数） */
function rulerMarks(fromMs, toMs, steps) {
  if (toMs < fromMs || !(steps.tickFrames > 0)) return [];
  const perSec = steps.fps;
  const out = [];
  if (steps.tickFrames >= perSec) {
    const tickSecs = Math.round(steps.tickFrames / perSec);
    const labelSecs = Math.max(1, Math.round(steps.labelFrames / perSec));
    for (let s = Math.floor(Math.max(0, fromMs) / 1000 / tickSecs) * tickSecs;
      s * 1000 <= toMs; s += tickSecs) {
      out.push({ ms: s * 1000, label: s % labelSecs === 0 });
    }
    return out;
  }
  const labelSecs = steps.labelFrames >= perSec ? Math.max(1, Math.round(steps.labelFrames / perSec)) : 0;
  for (let s = Math.floor(Math.max(0, fromMs) / 1000); s * 1000 <= toMs; s++) {
    const first = Math.ceil(s * perSec - 1e-9);
    const count = Math.ceil((s + 1) * perSec - 1e-9) - first;
    for (let j = 0; j < count; j += steps.tickFrames) {
      /* 一秒的第一根刻度就是整秒：哪怕这一秒里没有帧从它开始，也按整秒标 */
      const ms = j === 0 ? s * 1000 : ((first + j) * 1000) / perSec;
      if (ms < fromMs) continue;
      if (ms > toMs) break;
      out.push({ ms, label: labelSecs ? j === 0 && s % labelSecs === 0 : j % steps.labelFrames === 0 });
    }
  }
  return out;
}

/* 一屏画多少刻度：短片一次画完，长片只画视口前后各三屏
   （openfilm RULER_TICK_DOM_MAX / RULER_VIEW_PAD） */
const RULER_TICK_DOM_MAX = 800;
const RULER_VIEW_PAD = 3;

let rulerRaf = null;
function renderRuler() {
  const ruler = $('ruler');
  const scroll = $('tl-scroll');
  if (!ruler || !scroll) return;
  const zoom = state.zoom;                    // 每秒多少像素
  const pxPerMs = zoom / 1000;
  const steps = rulerSteps(pxPerMs, state.fps || 30, !duration());
  const vw = scroll.clientWidth || 1200;
  const totalMs = Math.max(0, duration()) * 1000;

  let fromMs = 0;
  let toMs = Math.max(totalMs, vw / pxPerMs);
  if (totalMs / steps.tickMs > RULER_TICK_DOM_MAX) {
    fromMs = Math.max(0, (scroll.scrollLeft - vw * RULER_VIEW_PAD) / zoom * 1000);
    toMs = (scroll.scrollLeft + vw + vw * RULER_VIEW_PAD) / zoom * 1000;
  }

  let ticks = '';
  for (const m of rulerMarks(fromMs, toMs, steps)) {
    const x = (m.ms / 1000) * zoom;
    ticks += `<div style="position:absolute;left:${x}px;bottom:0;width:1px;height:${m.label ? 10 : 5}px;background:var(--tl-tick);opacity:${m.label ? 1 : .8}"></div>`;
    if (m.label) {
      ticks += `<div style="position:absolute;left:${x + 4}px;top:6px;font-size:10px;color:var(--tl-text);font-variant-numeric:tabular-nums;letter-spacing:.2px;white-space:nowrap">${rulerLabel(m.ms, state.fps || 30)}</div>`;
    }
  }
  /* 标记：剪映把标记画在时间标尺上（一面小旗 + 名字），
     以前后端存了 markers，界面一个都不画，用户点了「标记」什么也看不到。 */
  for (const mk of (state.doc && state.doc.markers) || []) {
    const x = (mk.t || 0) * zoom;
    if (x < fromMs / 1000 * zoom - 40 || x > toMs / 1000 * zoom + 40) continue;
    ticks += `<div class="tl-mark" data-marker="${escAttr(mk.id)}" style="left:${x}px">`
      + (mk.label ? `<span class="tl-mark-lbl">${esc(mk.label)}</span>` : '')
      + '</div>';
  }
  ruler.innerHTML = ticks;
}

function queueRuler() {
  if (rulerRaf) return;
  rulerRaf = requestAnimationFrame(() => { rulerRaf = null; renderRuler(); });
}

/* 当前可见的时间范围（秒），前后各留一屏给滚动预取 */
function viewWindow() {
  const scroll = $('tl-scroll');
  const w = (scroll && scroll.clientWidth) || 1200;
  const left = (scroll && scroll.scrollLeft) || 0;
  return {
    from: Math.max(0, (left - w) / state.zoom),
    to: (left + w * 2) / state.zoom,
  };
}

/* 滚动时：可见范围跑出已渲染的窗口才重排片段（胶片格子是按窗口生成的） */
let clipsRaf = null;
function queueClips() {
  if (clipsRaf) return;
  clipsRaf = requestAnimationFrame(() => {
    clipsRaf = null;
    const v = viewWindow();
    const cv = state.cellView;
    if (!cv || v.from < cv.from + 1 || v.to > cv.to - 1) renderTimeline();
  });
}

/* 刻度上的字：整秒写 mm:ss，秒内写「12f」（openfilm formatRulerLabel） */
function rulerLabel(ms, fps) {
  const perSec = framesPerSecond(fps);
  const p = (n, w = 2) => String(n).padStart(w, '0');
  const secs = Math.max(0, Math.floor(ms / 1000 + 1e-6));
  const frames = Math.round((ms / 1000) * perSec) - Math.ceil(secs * perSec - 1e-9);
  if (ms - secs * 1000 >= 0.5 && frames > 0) return `${frames}f`;
  const h = Math.floor(secs / 3600);
  const clock = `${p(Math.floor((secs % 3600) / 60))}:${p(secs % 60)}`;
  return h > 0 ? `${h}:${clock}` : clock;
}

function updatePlayhead() {
  const ph = $('playhead');
  if (!ph) return;
  ph.style.left = (state.playhead * state.zoom) + 'px';
  ph.style.display = state.doc ? 'block' : 'none';
  followPlayhead();
  syncClipHighlight();
}

/* 播放头跟随：剪映/ ChatCut 播到屏幕右半边就把时间轴往前推一屏。
   以前只有滚轮和缩放会动 scrollLeft，播到一屏外画面还在走、时间轴不动，
   用户以为时间轴坏了。 */
let followLock = 0;
function followPlayhead() {
  const scroll = $('tl-scroll');
  if (!scroll) return;
  const vw = scroll.clientWidth || 0;
  if (!vw) return;
  const px = state.playhead * state.zoom;
  const left = scroll.scrollLeft;
  const right = left + vw;
  const pad = Math.min(120, vw * 0.12);
  // 往回拖 / 播到左边界外：拉回来
  if (px < left + pad) {
    scroll.scrollLeft = Math.max(0, px - pad);
    state.offset = scroll.scrollLeft / state.zoom;
    return;
  }
  // 播到右边界：一屏一屏推，播放头留在左侧 30% 处，不会每帧都改
  if (px > right - pad) {
    const now = performance.now();
    if (now - followLock < 220) return;   // 别每帧都写 scrollLeft，会抖
    followLock = now;
    scroll.scrollLeft = Math.max(0, px - vw * 0.3);
    state.offset = scroll.scrollLeft / state.zoom;
  }
}

/* 字幕轨高亮：当前播放头盖住的那一段亮起来（剪映就是这样）。
   只切 class，不重建 DOM，播放时每帧调也不掉帧。 */
let hlKey = '';
function syncClipHighlight() {
  const c = textClipAt(state.playhead);
  const key = c ? c.id : '';
  if (key === hlKey) return;
  hlKey = key;
  for (const el of document.querySelectorAll('#lanes .clip.on')) el.classList.remove('on');
  if (!key) return;
  const el = document.querySelector(`#lanes .clip[data-id="${key}"]`);
  if (el) el.classList.add('on');
}

function updateTransport() {
  const useMs = state.zoom >= 400;
  $('tl-time').textContent =
    `${timecode(state.playhead, useMs)} / ${timecode(duration(), useMs)}`;
  const btn = $('tl-play');
  if (!btn) return;
  // 只在图标真的要变时才动 DOM。播放时这里每帧都会被调用，
  // 每帧重建 <svg> 会让用户点下去的那一下点空——播放键于是"只能播不能停"。
  const want = state.playing ? 'pause' : 'play';
  if (btn.dataset.icon !== want) {
    btn.dataset.icon = want;
    btn.innerHTML = `<svg><use href="#i-${want}"/></svg>`;
  }
  // 喇叭：只切图标，不重建节点
  const mb = $('tl-mute');
  if (mb) {
    const wantM = state.muted ? 'mute' : 'vol';
    if (mb.dataset.icon !== wantM) {
      mb.dataset.icon = wantM;
      mb.innerHTML = `<svg><use href="#i-${wantM}"/></svg>`;
    }
    mb.classList.toggle('mute-off', !!state.muted);
    mb.title = state.muted ? '预览已静音，点开声（M）' : '预览有声，点静音（M）';
  }
}

/* 吸附线的像素阈值：拖到 8px 以内就贴上（剪映的磁吸手感） */
const SNAP_PX = 8;

function showSnap(t) {
  let el = $('snap-line');
  if (!el) {
    el = document.createElement('div');
    el.id = 'snap-line';
    ($('tl-inner') || $('lanes')).appendChild(el);
  }
  el.style.display = 'block';
  el.style.left = (t * state.zoom) + 'px';
}

function hideSnap() {
  const el = $('snap-line');
  if (el) el.style.display = 'none';
}

/* ─────────────────────── 时间轴交互 ─────────────────────── */

let drag = null;

function initTimeline() {
  const scroll = $('tl-scroll');

  scroll.addEventListener('wheel', (e) => {
    e.preventDefault();
    if (e.shiftKey) {
      state.offset = Math.max(0, state.offset - e.deltaY / state.zoom);
      scroll.scrollLeft = state.offset * state.zoom;
      return;
    }
    const rect = scroll.getBoundingClientRect();
    const mouseX = e.clientX - rect.left + scroll.scrollLeft;
    const anchorT = mouseX / state.zoom;
    const factor = e.deltaY < 0 ? 1.16 : 1 / 1.16;
    state.zoom = clampZoom(state.zoom * factor);
    scroll.scrollLeft = Math.max(0, anchorT * state.zoom - (e.clientX - rect.left));
    state.offset = scroll.scrollLeft / state.zoom;
    renderTimeline();
  }, { passive: false });

  scroll.addEventListener('scroll', () => {
    state.offset = scroll.scrollLeft / state.zoom;
    queueRuler();
    queueClips();
  });

  $('ruler').addEventListener('mousedown', (e) => {
    // 右键点标尺上的标记：删掉它（剪映右键标记可以删）
    if (e.button === 2) return;
    const rect = $('lanes').getBoundingClientRect();
    seekTo((e.clientX - rect.left) / state.zoom);
    drag = { type: 'playhead' };
  });

  // 标记右键删除
  $('ruler').addEventListener('contextmenu', async (e) => {
    const mk = e.target.closest('[data-marker]');
    if (!mk) return;
    e.preventDefault();
    const r = await bridge.op({ op: 'remove_marker', id: mk.dataset.marker });
    if (r && r.ok) { applyDoc(r); toast('已删掉标记'); }
  });

  $('lanes').addEventListener('mousedown', (e) => {
    const clipEl = e.target.closest('.clip');
    const rect = $('lanes').getBoundingClientRect();
    const t = Math.max(0, (e.clientX - rect.left) / state.zoom);
    state.focusArea = 'timeline';

    if (!clipEl) {
      state.selected = null;
      state.multi = [];
      renderTimeline();
      seekTo(t);
      drag = { type: 'playhead' };
      return;
    }

    const id = clipEl.dataset.id;
    const clip = allClips().find((c) => c.id === id);
    if (!clip) return;
    // Ctrl / Cmd / Shift 点 = 加选（剪映多选），否则单选
    if (e.ctrlKey || e.metaKey || e.shiftKey) {
      const i = state.multi.indexOf(id);
      if (i >= 0) state.multi.splice(i, 1);
      else state.multi.push(id);
      state.selected = state.multi[state.multi.length - 1] || null;
      renderTimeline();
      drag = null;
      return;
    }
    if (!state.multi.includes(id)) state.multi = [id];
    state.selected = id;
    const edge = e.target.dataset.edge;
    drag = {
      type: edge ? (edge === 'l' ? 'left' : 'right') : 'move',
      id, el: clipEl, startX: e.clientX, playhead0: state.playhead,
      orig: { ...clip }, track: clip.track,
      laneH: TRACK_H[(state.doc.tracks.find((x) => x.id === clip.track) || {}).kind] || 64,
    };
    renderTimeline();
    seekTo(t);
  });

  /* 吸附：引擎层只认帧——任何落点都先量化到帧网格（剪映 AutoAlignDraftFrameTime） */
  function snapTime(t) {
    if (t < 0) return 0;
    const fps = state.fps || 30;
    return Math.round(t * fps) / fps;
  }

  /* 磁吸：拖到别的片段边缘、播放头、0 点附近 8px 就贴上去（剪映的吸附线） */
  /* 播放头用「按下那一刻」的位置：点片段本身会把播放头挪过去，
     用实时值的话永远吸附到自己身上，等于没有吸附 */
  function snapCandidates(excludeId, playhead) {
    const out = [0, playhead == null ? state.playhead : playhead];
    for (const c of allClips()) {
      if (c.id === excludeId) continue;
      out.push(c.start, c.start + c.duration);
    }
    return out;
  }
  function snapValue(t, excludeId, playhead) {
    const tol = SNAP_PX / state.zoom;
    let best = null;
    let bestD = tol;
    for (const e of snapCandidates(excludeId, playhead)) {
      const d = Math.abs(e - t);
      if (d < bestD) { bestD = d; best = e; }
    }
    return best;
  }

  window.addEventListener('mousemove', (e) => {
    if (!drag) return;
    if (drag.type === 'playhead') {
      const rect = $('lanes').getBoundingClientRect();
      seekTo(snapTime((e.clientX - rect.left) / state.zoom));
      return;
    }
    const dx = (e.clientX - drag.startX) / state.zoom;
    const c = drag.orig;
    if (drag.type === 'left') {
      let ns = snapTime(Math.max(0, Math.min(c.start + c.duration - 0.05, c.start + dx)));
      const hit = snapValue(ns, c.id, drag.playhead0);
      if (hit != null) { ns = snapTime(hit); showSnap(ns); } else hideSnap();
      drag.el.style.left = (ns * state.zoom) + 'px';
      drag.el.style.width = Math.max(3, (c.start + c.duration - ns) * state.zoom) + 'px';
      drag.pending = ns;
    } else if (drag.type === 'right') {
      let ne = snapTime(Math.max(c.start + 0.05, c.start + c.duration + dx));
      const hit = snapValue(ne, c.id, drag.playhead0);
      if (hit != null) { ne = snapTime(hit); showSnap(ne); } else hideSnap();
      drag.el.style.width = Math.max(3, (ne - c.start) * state.zoom) + 'px';
      drag.pending = ne;
    } else {
      let ns = snapTime(Math.max(0, c.start + dx));
      const hitStart = snapValue(ns, c.id, drag.playhead0);
      const hitEnd = snapValue(ns + c.duration, c.id, drag.playhead0);
      if (hitStart != null) { ns = snapTime(hitStart); showSnap(ns); }
      else if (hitEnd != null) { ns = snapTime(hitEnd - c.duration); showSnap(hitEnd); }
      else hideSnap();
      drag.el.style.left = (ns * state.zoom) + 'px';
      drag.pending = ns;
      const lane = document.elementFromPoint(e.clientX, e.clientY)?.closest('.lane');
      // 落点所在轨道：拖到别的 lane 就换轨；没落在 lane 上就退回原轨。
      // 同轨拖动由后端按「主轨换位置」处理（doc.move_clips 的 same_track）。
      // 但轨道类型必须对得上：视频段不能掉进字幕轨 / 音频轨（剪映也不许），
      // 以前不校验，把视频拖过字幕条它就整段消失了。
      const wantKind = (trackById(drag.track) || {}).kind || 'video';
      const laneTr = lane && lane.dataset.track ? trackById(lane.dataset.track) : null;
      drag.targetTrack = (laneTr && laneTr.kind === wantKind) ? laneTr.id : drag.track;
    }
  });

  window.addEventListener('mouseup', async () => {
    if (!drag) return;
    const d = drag;
    drag = null;
    hideSnap();
    if (d.type === 'playhead') return;
    if (d.pending == null) return;
    let r = null;
    if (d.type === 'move') {
      const ids = (state.multi.includes(d.id) && state.multi.length > 1)
        ? state.multi.slice() : [d.id];
      r = await bridge.op({ op: 'move', ids, to: d.pending,
                            track: d.targetTrack || d.track });
    } else {
      r = await bridge.op({ op: 'trim', id: d.id,
                            side: d.type === 'left' ? 'in' : 'out', t: d.pending });
    }
    if (r && r.ok) applyDoc(r);
    else {
      if (r && r.error) toast(r.error);
      renderTimeline();
    }
  });

  window.addEventListener('keydown', (e) => {
    if (e.target.tagName === 'TEXTAREA' || e.target.tagName === 'INPUT') return;
    if (state.screen !== 'editor') return;
    if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault();
      // 焦点在媒体池 → 删素材；焦点在时间线 → 删片段（剪映也是这么分的）
      if (state.focusArea === 'media' && selectedAssets().length) deleteAssets(selectedAssets());
      else deleteSelected();
    }
    if (e.key === 's' || e.key === 'S') { e.preventDefault(); splitAtPlayhead(); }
    if (e.key === ' ') { e.preventDefault(); togglePlay(); }
    if (e.key === 'm' || e.key === 'M') { e.preventDefault(); toggleMute(); }
    if (e.key === 'Escape') { state.multi = []; renderTimeline(); }
    // 剪映的常用键位：Ctrl+A 全选、Ctrl+D 复制、Ctrl+L 链接 / 取消链接
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') {
      e.preventDefault();
      state.multi = allClips().map((c) => c.id);
      state.selected = state.multi[0] || null;
      renderTimeline();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'd') {
      e.preventDefault(); duplicateSelected();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'l') {
      e.preventDefault(); linkSelected();
    }
    // 剪映的 Ctrl+F：在文字稿里搜台词，回车跳到那一句
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
      const sw = $('tw-search');
      if (sw && !sw.hidden) {
        e.preventDefault();
        const inp = $('tw-search-input');
        if (inp) { inp.focus(); inp.select(); }
      }
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      e.shiftKey ? doRedo() : doUndo();
    }
  });

  /* 缩放条（剪映在右下角）：滑块走指数刻度，低倍率才不会一格跳太远；
     一次点击 1.6 倍（openfilm ZOOM_STEP），四下大约十倍 */
  const setZoom = (z) => {
    state.zoom = clampZoom(z);
    renderTimeline();
    syncZoomUI();
  };
  $('tl-zoom-in').onclick = () => setZoom(state.zoom * ZOOM_STEP);
  $('tl-zoom-out').onclick = () => setZoom(state.zoom / ZOOM_STEP);
  const zoomRange = $('tl-zoom-range');
  if (zoomRange) {
    zoomRange.oninput = (e) => {
      const v = (+e.target.value || 0) / 1000;
      const b = zoomBounds();
      setZoom(b.min * Math.pow(b.max / b.min, v));
    };
  }
  $('tl-fit').onclick = () => {
    const dur = duration();
    if (!dur) return;
    const w = $('tl-scroll').clientWidth - 40;
    setZoom(w / dur);
    $('tl-scroll').scrollLeft = 0;
  };
  $('tl-split').onclick = splitAtPlayhead;
  $('tl-del').onclick = deleteSelected;
  $('tl-add').onclick = importMedia;
  $('tl-play').onclick = togglePlay;
  const mbtn = $('tl-mute');
  if (mbtn) mbtn.onclick = toggleMute;

  // 点预览画面 = 播放/暂停（剪映就是这样）
  const viewport = $('viewport');
  if (viewport) {
    viewport.addEventListener('click', (e) => {
      // 点在按钮上就不管
      if (e.target.closest('button')) return;
      if (state.screen !== 'editor') return;
      togglePlay();
    });
    viewport.style.cursor = 'pointer';
  }
  $('tl-marker').onclick = async () => {
    const r = await bridge.op({ op: 'marker', t: state.playhead, label: '标记' });
    if (r && r.ok) { applyDoc(r); toast('打了标记'); }
  };

  // 链接（剪映 Ctrl+L）：以前这个按钮根本没绑事件，点了什么都不会发生
  const tlLink = $('tl-link');
  if (tlLink) tlLink.onclick = linkSelected;

  $('tl-labels').addEventListener('click', async (e) => {
    const fx = e.target.closest('[data-fx]');
    const eye = e.target.closest('[data-eye]');
    const del = e.target.closest('[data-del]');
    if (fx) {
      const t = state.doc.tracks.find((x) => x.id === fx.dataset.fx);
      const input = $('input');
      if (t && input) {
        input.value = `给 ${trackLabel(t)} 轨道加一个效果：`;
        input.focus();
      }
      return;
    }
    if (eye) {
      const t = state.doc.tracks.find((x) => x.id === eye.dataset.eye);
      const r = await bridge.op({ op: 'track', track: t.id, hidden: !t.hidden, muted: !t.muted });
      if (r && r.ok) applyDoc(r);
    }
    if (del) {
      const r = await bridge.op({ op: 'remove_track', track: del.dataset.del });
      if (r && r.ok) applyDoc(r);
      else toast((r && r.error) || '这条轨道删不掉');
    }
  });
}

function seekTo(t) {
  if (state.playing) { stopPlay(); }
  const fps = state.fps || 30;
  const snapped = Math.round(t * fps) / fps;
  state.playhead = Math.max(0, Math.min(snapped, Math.max(0.01, duration())));
  updatePlayhead();
  updateTransport();
  syncVideo(state.playhead, false);
  syncVideoLayers(state.playhead, false).catch(() => {});
  syncAudio(state.playhead, false);
  syncSubtitle();
  syncPreviewFx();
  syncImageOverlay();
  updateClipInfo();
  if (state.tw) { state.tw.active = -1; syncTranscript(state.playhead); }
}

function updateClipInfo() {
  const el = $('clip-info');
  const c = clipAt(state.playhead);
  if (!c) { el.textContent = ''; return; }
  el.textContent = `${c.track} · ${c.duration.toFixed(2)}s · 原片 ${timecode(c.srcStart)}`
    + (c.reason ? ` · ${c.reason}` : '');
}

/* ── 预览字幕层 ──
   剪映的做法：字幕就是轨道上的一条文字段，播放头进去就在画面上出字。
   以前这里只有导出时烧 .ass，预览区一个字都看不到，用户只能去翻文字稿。
   现在按 T1 上盖住播放头的那一段直接画到画面上，样式跟着 clip.style 走。 */
function textClipAt(t) {
  const rows = allClips().filter((c) => {
    const tr = trackById(c.track);
    return c.text && tr && tr.kind === 'text' && !tr.hidden &&
      c.start <= t + 1e-6 && t < c.start + (c.duration || 0);
  });
  rows.sort((a, b) => (a.start - b.start));
  return rows[rows.length - 1] || null;
}

/* 视频在面板里是 object-fit:contain，实际画面比面板小一圈。
   叠加层必须跟着那块真实矩形走，否则字幕会掉到黑边上。 */
function stageRect() {
  const vp = $('viewport');
  if (!vp) return null;
  const box = vp.getBoundingClientRect();
  /* 渲染好的成片 / iframe 是另一套画面，按元素自身量。 */
  const rendered = ['previewvid', 'player'].map((id) => $(id))
    .find((e) => e && e.style.display !== 'none' &&
      e.getBoundingClientRect().width > 4);
  if (rendered) {
    const r = rendered.getBoundingClientRect();
    return { left: r.left - box.left, top: r.top - box.top, width: r.width, height: r.height };
  }
  /* 时间线预览：画面矩形只由工程画幅决定，和里面放了什么无关。
     以前是量 <video>，没视频的时段（只有贴纸）就只能靠猜；
     现在同一个函数算，贴纸、字幕、视频永远落在同一块地方。 */
  const W = (state.doc && state.doc.width) || 16;
  const H = (state.doc && state.doc.height) || 9;
  const maxW = Math.max(0, box.width - 28);
  const maxH = Math.max(0, box.height - 20);
  if (maxW <= 4 || maxH <= 4) return null;
  let w = maxW;
  let h = (w * H) / W;
  if (h > maxH) { h = maxH; w = (h * W) / H; }
  return { left: (box.width - w) / 2, top: (box.height - h) / 2, width: w, height: h };
}

let stageCache = null;
let stageDirty = true;
function invalidateStage() { stageDirty = true; }

function layoutStage() {
  if (!stageDirty && stageCache) return;
  const r = stageRect();
  stageCache = r;
  stageDirty = false;
  /* 画面底：导出按画幅 pad 黑边，预览也得铺同一块纯黑，
     否则视频没铺到的地方露出面板白底，看起来就是"画面全白"。 */
  const back = $('stage-back');
  if (back) {
    if (!r || !state.doc) {
      back.style.display = 'none';
    } else {
      back.style.display = 'block';
      back.style.left = r.left + 'px';
      back.style.top = r.top + 'px';
      back.style.width = r.width + 'px';
      back.style.height = r.height + 'px';
    }
  }
  for (const id of ['sub-overlay', 'fx-overlay']) {
    const e = $(id);
    if (!e) continue;
    if (!r) { e.style.display = 'none'; continue; }
    e.style.left = r.left + 'px';
    e.style.top = r.top + 'px';
    e.style.width = r.width + 'px';
    e.style.height = r.height + 'px';
    e.style.right = 'auto';
    e.style.bottom = 'auto';
    e.style.transform = 'none';
    e.style.maxWidth = 'none';
    if (id === 'sub-overlay') {
      // 字幕框是贴在画面里的一整块；具体锚点和底边距由 syncSubtitle()
      // 按片段 align / MarginV 写。这里只负责尺寸和显隐——
      // 以前这里顺手写死 padding/对齐，会把 syncSubtitle 算好的值盖回默认，
      // 预览字幕就比导出低一截（80 → 7.5% 画高）。
      e.style.display = (e.dataset.on === '1') ? 'flex' : 'none';
      e.style.boxSizing = 'border-box';
    }
  }
}

let subKey = '';
let subShownId = '';
const FONT_FAMILY = {
  msyh: 'Microsoft YaHei', 'msyh.ttc': 'Microsoft YaHei',
  simhei: 'SimHei', 'simhei.ttf': 'SimHei',
  simsun: 'SimSun', 'simsun.ttc': 'SimSun',
  deng: 'DengXian', 'deng.ttf': 'DengXian',
  simkai: 'KaiTi', 'simkai.ttf': 'KaiTi',
  simfang: 'FangSong', 'simfang.ttf': 'FangSong',
  impact: 'Impact', 'impact.ttf': 'Impact', arial: 'Arial', 'arial.ttf': 'Arial',
};
function fontFamilyOf(v) {
  const raw = String(v || '').trim();
  if (!raw) return '';
  const key = raw.toLowerCase();
  const fam = FONT_FAMILY[key] || (/\.(ttf|ttc|otf)$/i.test(key) ? raw.replace(/\.[^.]+$/, '') : raw);
  return '"' + fam + '", "Microsoft YaHei", sans-serif';
}
function syncSubtitle() {
  const box = $('sub-overlay');
  const span = $('sub-text');
  if (!box || !span) return;
  const c = textClipAt(state.playhead);
  const key = c ? [
    c.id, c.text || '', c.style || '', c.fill || '', c.stroke || '',
    c.strokeColor || '', c.shadow || '', c.spacing || '', c.font || '',
    c.fontSize || '', c.align || '', c.anim || '', c.bold ? 1 : 0,
  ].join('|') : '';
  if (key === subKey) return;        // 同一句、参数也没变，别动 DOM
  subKey = key;
  if (!c) {
    box.style.display = 'none';
    box.dataset.on = '0';
    subShownId = '';
    return;
  }
  const style = (c.style || 'subtitle').toLowerCase();
  box.className = 'style-' + style;
  span.textContent = c.text || '';

  /* 花字：片段自己设过就盖掉预设；没设过就交回 CSS 预设 */
  const stage = stageRect();
  const scale = stage && state.doc && state.doc.height
    ? stage.height / state.doc.height : 1;
  const px = v => Math.max(0, Number(v) || 0) * scale;
  /* 字号必须按工程画幅算，不能交给 CSS 的 vw：预览框多宽就多大，
     会和导出的 .ass 对不上（小窗口里字幕占半个屏）。 */
  const tbNow = planClip(c.id)?.box || null;
  if (c.fontSize) {
    span.style.fontSize = px(c.fontSize).toFixed(1) + 'px';
  } else if (tbNow && tbNow.fontSize) {
    span.style.fontSize = (tbNow.fontSize * scale).toFixed(1) + 'px';
  } else {
    span.style.fontSize = '';
  }
  span.style.color = c.fill || '';
  span.style.fontFamily = c.font ? fontFamilyOf(c.font) : '';
  span.style.letterSpacing = c.spacing ? px(c.spacing).toFixed(2) + 'px' : '';
  span.style.fontWeight = c.bold ? '800' : '';
  /* .ass 的 Outline 只往字外扩；CSS 的 -webkit-text-stroke 是沿字形描边
     （一半在里一半在外），直接填 c.stroke 会把笔画吃掉，字幕变黑块。
     这里宽度翻倍 + paint-order: stroke fill，让填充盖住内侧，只留外扩那一圈，
     和导出对齐（实测 Chrome 158 支持 HTML 文字的 paint-order）。 */
  if (c.stroke) {
    span.style.webkitTextStroke = (Math.max(0.4, px(c.stroke)) * 2).toFixed(2)
      + 'px ' + (c.strokeColor || '#000');
    span.style.paintOrder = 'stroke fill';
  } else {
    span.style.webkitTextStroke = '';
    span.style.paintOrder = '';
  }
  span.style.textShadow = '';
  if (c.shadow) {
    const col = c.strokeColor || '#000';
    const r = px(c.shadow).toFixed(1);
    span.style.textShadow = `0 0 ${r}px ${col}, 0 0 ${(r * 0.45).toFixed(1)}px ${col}`;
  }
  /* 花字不要字幕那条半透明底；纯字幕保留 */
  span.style.background = (c.fill || c.font || c.fontSize || c.stroke)
    ? 'transparent' : '';

  /* 锚点：小键盘 1-9，和导出那份 .ass 的 \an 对齐 */
  const align = Number(c.align) || 2;
  const col = (align - 1) % 3;
  /* 1–3 贴底、4–6 居中、7–9 贴顶。行号 2 才是底，
     直接拿 (align-1)/3 会把字幕甩到画面上方。 */
  const row = 2 - Math.floor((align - 1) / 3);
  box.style.display = 'flex';
  layoutStage();                    /* 先让外层把位置量好，再盖锚点和边距 */
  box.style.alignItems = ['flex-start', 'center', 'flex-end'][row];
  box.style.justifyContent = ['flex-start', 'center', 'flex-end'][col];
  const tb = planClip(c.id)?.box || null;
  box.style.paddingTop = row === 0
    ? ((tb ? tb.padTop : 60) * scale).toFixed(1) + 'px' : '';
  box.style.paddingBottom = row === 2
    ? ((tb ? tb.padBottom : 80) * scale).toFixed(1) + 'px' : '';

  /* 入场动效：同一句只放一次，切到下一句重新放 */
  span.classList.remove('anim-pop', 'anim-slide', 'anim-boom', 'anim-fade');
  if (subShownId !== c.id) {
    subShownId = c.id;
    const anim = String(c.anim || 'none');
    if (anim !== 'none') {
      void span.offsetWidth;
      span.classList.add('anim-' + anim);
    }
  }
  box.dataset.on = '1';
}

/* ── 预览图片层（贴纸 / 画中画） ──
   导出时 render.py 把图片按 scale 缩进一块、再用 x/y 摆到画面里
   （_scale_box + pad 那两行）。预览要照同一套几何走，
   否则用户在属性里把贴纸拖到右上角，画面里根本看不出来。 */
function imageClipsAt(t) {
  const out = [];
  let zi = 0;
  for (const tr of (state.doc?.tracks || [])) {
    if (tr.kind !== 'video' || tr.hidden) continue;
    const z = zi;
    zi += 1;
    for (const c of allClips()) {
      if (c.track !== tr.id) continue;
      const a = state.doc.assets[c.assetId];
      if (!a || a.kind !== 'image') continue;
      if (c.start <= t + 1e-6 && t < c.start + (c.duration || 0)) out.push({ c, z });
    }
  }
  return out;
}

let imgKey = '';
function syncImageOverlay() {
  const box = $('img-overlay');
  if (!box) return;
  const list = imageClipsAt(state.playhead);
  if (!list.length) {
    if (box.style.display !== 'none') {
      box.style.display = 'none';
      box.innerHTML = '';
    }
    imgKey = '';
    return;
  }
  const r = stageRect();
  if (!r) { box.style.display = 'none'; return; }
  box.style.display = 'block';
  /* 容器铺满预览框，贴纸自己按「画布坐标 + 舞台偏移」摆，
     层号跟视频叠加层同一套（10 + 轨道序号），轨道上下关系才对。 */
  box.style.left = '0px';
  box.style.top = '0px';
  box.style.width = '100%';
  box.style.height = '100%';
  const k = r.width / ((state.plan?.width) || state.doc?.width || 1920);
  const items = list.map(({ c, z }) => ({
    c, z, lb: layerBox(planClip(c.id) || c, state.playhead - c.start),
  }));
  /* 关键帧在动的时候每一帧的矩形都不一样，key 要带上插值结果，
     否则画面会停在第一次摆好的位置。 */
  const key = items.map((it) => `${it.c.id}:${it.lb.x.toFixed(1)}:${it.lb.y.toFixed(1)}:`
    + `${it.lb.w}:${it.lb.h}:${it.lb.opacity.toFixed(2)}:${it.lb.rotate.toFixed(1)}:${it.z}`)
    .join('|') + `@${Math.round(r.width)}x${Math.round(r.height)}`;
  if (key === imgKey) return;   // 同一批片段、参数没变，别每帧重建 DOM
  imgKey = key;
  box.innerHTML = items.map(({ c, z, lb }) => {
    const a = state.doc.assets[c.assetId] || {};
    const ph = a.thumb || state.thumbs[c.assetId] || '';
    /* 老工程 / 别处生成的工程没有 thumb 字段：直接问本机服务要原图地址。
       只问一次，拿到后塞回同一个缓存槽，后面的帧直接用。 */
    if (!ph && a.path && !(state._imgUrlAsked || {})[c.assetId]) {
      state._imgUrlAsked = state._imgUrlAsked || {};
      state._imgUrlAsked[c.assetId] = true;
      bridge.imageUrl(a.path).then((u) => {
        if (!u) return;
        state.thumbs[c.assetId] = u;
        imgKey = '';
        syncImageOverlay();
      }).catch(() => { delete state._imgUrlAsked[c.assetId]; });
    }
    const rot = Math.abs(lb.rotate) > 0.01 ? `transform:rotate(${lb.rotate}deg);` : '';
    return `<img class="ov" src="${escAttr(ph)}" alt="" style="left:${(r.left + lb.x * k).toFixed(1)}px;`
      + `top:${(r.top + lb.y * k).toFixed(1)}px;width:${(lb.w * k).toFixed(1)}px;`
      + `height:${(lb.h * k).toFixed(1)}px;opacity:${lb.opacity};${rot}z-index:${10 + z}">`;
  }).join('');
}

/* ── 预览滤镜/特效（近似） ──
   导出走 ffmpeg 真滤镜，这里用 CSS filter 做同方向近似，
   让用户在拖滑条时立刻看到变化，不用等渲染。 */
const FX_CSS = {
  bright: 'brightness(1.12) contrast(1.02)',
  highcontrast: 'contrast(1.30) saturate(1.12)',
  lowsat: 'saturate(0.55)',
  warm:  'sepia(0.18) saturate(1.12) brightness(1.03)',
  cool:  'hue-rotate(-12deg) saturate(0.95) brightness(1.02)',
  tealorange: 'contrast(1.12) saturate(1.18) hue-rotate(-8deg)',
  jp: 'brightness(1.10) contrast(0.92) saturate(0.82)',
  film:  'contrast(1.08) saturate(0.78) sepia(0.12)',
  cinema: 'contrast(1.16) saturate(0.92) sepia(0.08)',
  aces: 'contrast(1.10) saturate(0.88) brightness(1.02)',
  canon: 'contrast(1.06) saturate(1.04)',
  slog: 'contrast(1.12) saturate(0.96)',
  vivid: 'saturate(1.45) contrast(1.08)',
  hk: 'sepia(0.22) hue-rotate(-18deg) contrast(1.12) saturate(0.9)',
  dusk: 'sepia(0.28) saturate(1.2) brightness(0.96)',
  night: 'brightness(0.82) contrast(1.16) hue-rotate(8deg)',
  mono:  'grayscale(1)',
};
const EFX_CSS = {
  soft:  'blur(1.2px)',
  sharp: 'contrast(1.10)',
  grain: 'contrast(1.04)',
  bloom: 'brightness(1.10) saturate(1.15)',
  glitch: 'hue-rotate(6deg) saturate(1.2)',
  edge: 'grayscale(1) contrast(2.2)',
  mosaic: 'contrast(1.05)',
  lens: 'saturate(1.04)',
};

let fxKey = '';
function syncPreviewFx() {
  const fx = $('fx-overlay');
  const v = videoEl();
  if (!fx) return;
  const c = clipAt(state.playhead);
  const a = c ? state.doc?.assets?.[c.assetId] : null;
  const showVideo = v && v.style.display !== 'none';
  if (!c || !a || a.kind === 'audio' || !showVideo) {
    if (fx.style.display !== 'none') fx.style.display = 'none';
    if (v && v.style.filter) v.style.filter = '';
    fxKey = '';
    return;
  }
  const fId = c.filter || 'none';
  const fAmt = Math.min(1, Math.max(0, c.filterAmount ?? 1));
  const eId = c.effect || 'none';
  const eAmt = Math.min(1, Math.max(0, c.effectAmount ?? 1));
  const key = c.id + '|' + fId + '|' + fAmt + '|' + eId + '|' + eAmt;
  if (key === fxKey) return;          // 参数没变，别重设 filter
  fxKey = key;
  // 强度 0 就等于关掉，别给一点点假效果
  let css = '';
  if (fId !== 'none' && fAmt > 0.01 && FX_CSS[fId]) {
    css += (fAmt >= 0.99 ? FX_CSS[fId] : blendFilter(FX_CSS[fId], fAmt));
  }
  if (eId !== 'none' && eAmt > 0.01) {
    if (EFX_CSS[eId]) css += (css ? ' ' : '') + EFX_CSS[eId];
    if (eId === 'vignette') {
      fx.style.display = 'block';
      fx.style.background =
        `radial-gradient(ellipse at center, rgba(0,0,0,0) 42%, rgba(0,0,0,${(0.72 * eAmt).toFixed(2)}) 100%)`;
    } else {
      fx.style.display = 'none';
    }
  } else {
    fx.style.display = 'none';
  }
  v.style.filter = css;
}

/* 强度插值：把满强度 CSS 串按比例缩到中间值，避免 0.3 看着和 1.0 一样 */
function blendFilter(full, amt) {
  if (amt >= 0.99) return full;
  return full.replace(/([a-z-]+)\(([0-9.]+)/g, (m, fn, val) => {
    const v = parseFloat(val);
    let base = 1;
    if (fn === 'grayscale' || fn === 'sepia') base = 0;
    if (fn === 'hue-rotate') return `${fn}(${(v * amt).toFixed(1)}deg`;
    return `${fn}(${(base + (v - base) * amt).toFixed(3)}`;
  });
}

/* ─────────────────────── 预览播放 ─────────────────────── */

let playRaf = null;
let playFrom = 0;
let playStartedAt = 0;
let videoBroken = false;
let videoFails = 0;
let lastVideoRetry = 0;          // 连续失败次数：偶发一次不判死，避免永久掉进抽帧兜底
let lastFallbackAt = 0;

/* 双路视频：一路在播，另一路提前把下一段对好帧。
   剪得越碎，单路播放就越要不停 seek，每 seek 一次解码器就停一下——这就是「剪完更卡」的根。
   两路轮换后，seek 发生在后台那一路，前台这一路一直连着播。 */
let vidActive = 'srcvid';
function videoEl() { return $(vidActive); }
function videoOther() { return $(vidActive === 'srcvid' ? 'srcvid2' : 'srcvid'); }
function videoById(id) { return $(id); }

/* ---------------------------------------------------------------- 音频轨预览
   V1 的声音由 <video> 出；A1/A2 每条音频轨一个 <audio>，跟着播放头走。
   之前预览只播视频元素，音频轨上的音乐/人声完全没有声音。 */
const audioEls = new Map();

function audioElFor(trackId) {
  let el = audioEls.get(trackId);
  if (!el) {
    el = document.createElement('audio');
    el.preload = 'auto';
    el.dataset.track = trackId;
    // 新建的元素先按当前预览静音态落地，避免 play() 抢在 syncAudio 之前出一声
    el.muted = !!state.muted;
    document.body.appendChild(el);
    audioEls.set(trackId, el);
  }
  return el;
}

function trackById(id) {
  return (state.doc?.tracks || []).find((t) => t.id === id);
}

function clipOnTrackAt(trackId, t) {
  return allClips().find((c) => c.track === trackId &&
    c.start <= t + 1e-6 && t < c.start + (c.duration || 0));
}

function pauseAllAudio() {
  for (const el of audioEls.values()) { try { el.pause(); } catch (e) {} }
}

async function syncAudio(t, playing) {
  if (!state.doc) return;
  const plan = state.plan;
  const alive = new Set();
  const base = clipAt(t);
  const tracksById = {};
  for (const x of (state.doc.tracks || [])) tracksById[x.id] = x;
  /* 声音清单以合成计划为准：独立音频轨和「叠在上层的视频自带的声音」
     都进同一张表。底层视频的声音还在 <video> 里出，不重复叠一遍。 */
  const list = plan ? plan.clips : allClips().map((c) => ({
    id: c.id, track: c.track, start: c.start, duration: c.duration || 0,
    assetId: c.assetId, speed: c.speed || 1, volume: c.volume ?? 1,
    hasAudio: true, muted: !!c.muted, fadeIn: 0, fadeOut: 0, kf: {},
  }));
  for (const pc of list) {
    const tr = tracksById[pc.track];
    if (!tr || tr.kind === 'text') continue;
    if (!pc.hasAudio || pc.muted) continue;
    if (pc.start > t + 1e-6 || t >= pc.start + (pc.duration || 0)) continue;
    if (base && pc.id === base.id) continue;      // 底层视频自己出
    const key = 'c:' + pc.id;
    alive.add(key);
    const el = audioElFor(key);
    el.muted = !!state.muted;
    const asset = state.doc.assets[pc.assetId];
    if (!asset || !asset.path) { if (!el.paused) el.pause(); continue; }
    if (el.dataset.asset !== pc.assetId) {
      let url = state.urls[pc.assetId];
      if (!url) {
        url = await bridge.mediaUrl(pc.assetId);
        if (url) state.urls[pc.assetId] = url;
      }
      if (!url) { if (!el.paused) el.pause(); continue; }
      el.dataset.asset = pc.assetId;
      el.src = url;
    }
    const start = Number(pc.start) || 0;
    const local = t - start;
    const clip = allClips().find((x) => x.id === pc.id) || {};
    const srcT = (clip.srcStart || 0) + local * (pc.speed || 1);
    if (Math.abs((el.currentTime || 0) - srcT) > (playing ? 0.35 : 0.08)) {
      try { el.currentTime = srcT; } catch (e) {}
    }
    el.playbackRate = Math.min(4, Math.max(0.25, pc.speed || 1));
    setElementGain(el, state.muted ? 0 : clipGain(pc, tr, local, pc.duration || 0));
    if (playing) { if (el.paused) el.play().catch(() => {}); }
    else if (!el.paused) el.pause();
  }
  for (const [id, el] of Array.from(audioEls)) {
    if (alive.has(id)) continue;
    try { el.pause(); } catch (e) {}
    el.remove();
    audioEls.delete(id);
  }
}

function clipGain(pc, tr, local, dur) {
  let g = kfAt(pc, 'volume', local, 1) * (tr?.volume ?? 1);
  const fi = pc.fadeIn || 0;
  const fo = pc.fadeOut || 0;
  if (fi > 0 && local < fi) g *= Math.max(0, local / Math.min(fi, (dur || fi) / 3 || fi));
  if (fo > 0 && local > (dur - fo)) {
    g *= Math.max(0, (dur - local) / Math.min(fo, (dur || fo) / 3 || fo));
  }
  /* 预览与导出同一条增益曲线：导出端允许到 GAIN_MAX=4.0，
     预览不能再在 1.0 处截断，否则音量关键帧后半段听感与成片不一致。 */
  return Math.max(0, Math.min(4, g));
}

/* 预览音频总线：所有 <video>/<audio> 只接一次 MediaElementSource，
   串联 GainNode → DynamicsCompressor（限幅到 0.97）→ destination。
   没有 AudioContext 的环境退回 element.volume（只能 0..1）。 */
const _previewBus = { ctx: null, nodes: new WeakMap(), broken: false };
function previewAudioCtx() {
  if (_previewBus.ctx || _previewBus.broken) return _previewBus.ctx;
  try {
    const C = window.AudioContext || window.webkitAudioContext;
    _previewBus.ctx = C ? new C() : null;
    if (!_previewBus.ctx) _previewBus.broken = true;
  } catch (e) {
    _previewBus.broken = true;
    _previewBus.ctx = null;
  }
  return _previewBus.ctx;
}

function setElementGain(el, value) {
  if (!el) return;
  const g = Math.max(0, Math.min(4, Number(value) || 0));
  /* ≤1.0 走原生 element.volume：这条路径不碰 WebAudio，
     不会因为跨源媒体被 MediaElementSource 静音。 */
  if (g <= 1.0001) {
    try { el.volume = g; } catch (e) {}
    const old = _previewBus.nodes.get(el);
    if (old) old.gain.gain.value = 1;
    return;
  }
  const ctx = previewAudioCtx();
  if (!ctx) { try { el.volume = 1; } catch (e) {} return; }
  let rec = _previewBus.nodes.get(el);
  if (!rec) {
    try {
      const src = ctx.createMediaElementSource(el);
      const gain = ctx.createGain();
      const limiter = ctx.createDynamicsCompressor();
      limiter.threshold.value = -0.3;
      limiter.knee.value = 0;
      limiter.ratio.value = 20;
      limiter.attack.value = 0.003;
      limiter.release.value = 0.05;
      src.connect(gain);
      gain.connect(limiter);
      limiter.connect(ctx.destination);
      rec = { gain };
      _previewBus.nodes.set(el, rec);
    } catch (e) {
      try { el.volume = 1; } catch (e2) {}
      return;
    }
  }
  /* g>1 时 element.volume 固定 1，增益只走 GainNode，
     否则会在两处各乘一遍。 */
  try { el.volume = 1; } catch (e) {}
  rec.gain.gain.value = g;
  if (ctx.state === 'suspended') ctx.resume().catch(() => {});
}

/* 有些机器上 WebView2 不让网页直接播本地文件，那就退回逐帧抽图 */
async function fallbackFrame(assetId, srcT, playing) {
  const now = performance.now();
  if (playing && now - lastFallbackAt < 200) return;
  lastFallbackAt = now;
  const url = await bridge.call('frame_at', assetId, srcT);
  if (!url) return;
  const f = $('frame');
  f.src = url;
  f.style.display = 'block';
  $('srcvid').style.display = 'none';
  $('srcvid2').style.display = 'none';
  $('dropzone').style.display = 'none';
}

async function ensureVideoAsset(assetId) {
  const a = videoById('srcvid'), b = videoById('srcvid2');
  if (a && b && a.dataset.asset === assetId && b.dataset.asset === assetId) return true;
  const purl = state.proxy[assetId] || '';
  let url = purl || state.urls[assetId];
  if (!url) {
    url = await bridge.mediaUrl(assetId);
    if (url) state.urls[assetId] = url;
  }
  if (!url) return false;
  for (const v of [a, b]) {
    if (!v) continue;
    v.dataset.asset = assetId;
    v.dataset.proxy = purl;
    v.dataset.clip = '';
    v.src = url;
  }
  return true;
}

/* 代理转好了：把两路视频换成 720p 代理。导出不受影响，仍用原片。 */
function useProxyIfAny(assetId) {
  const url = state.proxy[assetId];
  if (!url) return false;
  const a = videoById('srcvid'), b = videoById('srcvid2');
  if (a && a.dataset.proxy === url) return false;
  for (const v of [a, b]) {
    if (!v) continue;
    v.dataset.proxy = url;
    v.dataset.asset = assetId;
    v.dataset.clip = '';
    v.src = url;
  }
  vidActive = 'srcvid';
  return true;
}

/* 每次播放/暂停都递增。异步的 syncVideo 回来时如果代次变了，
   说明用户已经暂停或跳转了，这次结果要丢弃——否则会把视频重新播起来。
   这就是"按了暂停又自己播起来"的原因。 */
let playGen = 0;

/* 把一层画面按合成计划摆到预览里。
   box 是画布像素，stage 是画布在预览框里的显示矩形，k 是缩放比。
   导出那边是 scale→pad→overlay，这里换算之后位置逐个数字对得上。 */
function applyLayerStyle(el, box, stage, z, rotOk, extraTransform) {
  if (!el || !stage) return;
  const k = stage.width / box.W;
  el.style.left = (stage.left + box.x * k).toFixed(1) + 'px';
  el.style.top = (stage.top + box.y * k).toFixed(1) + 'px';
  el.style.width = (box.w * k).toFixed(1) + 'px';
  el.style.height = (box.h * k).toFixed(1) + 'px';
  el.style.right = 'auto';
  el.style.bottom = 'auto';
  el.style.margin = '0';
  el.style.maxWidth = 'none';
  el.style.maxHeight = 'none';
  el.style.objectFit = 'contain';
  el.style.opacity = String(box.opacity);
  /* 旋转中心 = 片段框中心。导出端逐帧烘片时用同一中心
     （PIL rotate 后按 cx/cy 贴回画布），两边一致。 */
  const rot = (rotOk !== false && Math.abs(box.rotate) > 0.01)
    ? `rotate(${box.rotate.toFixed(3)}deg)` : '';
  el.style.transformOrigin = '50% 50%';
  el.style.transform = [extraTransform || '', rot].filter(Boolean).join(' ');
  el.style.zIndex = String(z);
}

/* ── 转场预览 ──────────────────────────────────────────────────────────
   导出走 ffmpeg xfade，预览用 CSS 做同一方向的合成：
   两层视频同时在场，按进度改透明度 / 位移 / 裁切 / 颜色罩。
   没有等价实现的转场（马赛克、条带切片）不静默降级，界面直接提示
   「仅导出生效」。 */
const TRANS_APPROX = new Set([
  'hblur', 'smoothleft', 'smoothright', 'smoothup', 'smoothdown',
  'radial', 'zoomin', 'distance', 'squeezeh', 'squeezev', 'fadegrays',
  'rectcrop', 'fadefast', 'fadeslow', 'fadeblack', 'fadewhite',
]);

function transitionOfClip(c) {
  return (planClip(c.id) || c || {}).transition || null;
}

function transitionVisual(meta, u, W, H) {
  const out = {
    a: { opacity: 1, transform: '', clip: '' },
    b: { opacity: 1, transform: '', clip: '' },
    shade: { color: '', opacity: 0 },
    note: '',
    /* true = B 的 z 要压到 A 下面。
       收缩类转场（squeeze / 关闭 / reveal）是 A 缩走露出 B，
       B 如果在上面，A 怎么缩都会被 B 整块盖住。 */
    bBelow: false,
  };
  if (!meta || !meta.active) return out;
  const fam = meta.family || 'cut';
  const x = String(meta.xfade || '');
  const px = (n) => `${n.toFixed(1)}px`;
  if (TRANS_APPROX.has(x)) out.note = '预览为近似效果，导出以 xfade 为准';
  if (!meta.preview || fam === 'unsupported') {
    out.note = '这个转场预览暂不支持，仅导出生效';
    return out;
  }
  if (fam === 'dissolve' || fam === 'blur') {
    out.a.opacity = 1 - u;
    out.b.opacity = u;
    return out;
  }
  if (fam === 'fade' || fam === 'flash') {
    out.a.opacity = Math.max(0, 1 - u * 2);
    out.b.opacity = Math.max(0, u * 2 - 1);
    const peak = 1 - Math.abs(u * 2 - 1);
    out.shade.opacity = peak;
    out.shade.color = (x === 'fadewhite') ? '#fff'
      : (x === 'fadegrays') ? '#808080' : '#000';
    return out;
  }
  if (fam === 'slide') {
    const dx = x === 'slideleft' ? -1 : x === 'slideright' ? 1 : 0;
    const dy = x === 'slideup' ? -1 : x === 'slidedown' ? 1 : 0;
    out.a.transform = `translate(${px(dx * u * W)}, ${px(dy * u * H)})`;
    out.b.transform = `translate(${px(-dx * (1 - u) * W)}, ${px(-dy * (1 - u) * H)})`;
    return out;
  }
  if (fam === 'cover' || fam === 'reveal') {
    const dx = x.endsWith('left') ? -1 : x.endsWith('right') ? 1 : 0;
    const dy = x.endsWith('up') ? -1 : x.endsWith('down') ? 1 : 0;
    if (fam === 'cover') {
      out.b.transform = `translate(${px(-dx * (1 - u) * W)}, ${px(-dy * (1 - u) * H)})`;
    } else {
      out.bBelow = true;
      out.a.transform = `translate(${px(dx * u * W)}, ${px(dy * u * H)})`;
    }
    return out;
  }
  if (fam === 'squeeze') {
    /* 实测 xfade：squeezeh 是把 A 竖向压扁（上下露 B），
       squeezev 是把 A 横向压扁（左右露 B）。B 垫在 A 下面。 */
    out.bBelow = true;
    if (x === 'squeezeh') out.a.transform = `scale(1, ${(1 - u).toFixed(3)})`;
    else out.a.transform = `scale(${(1 - u).toFixed(3)}, 1)`;
    return out;
  }
  if (fam === 'wipe' || fam === 'smooth') {
    const p = (u * 100).toFixed(2);
    const q = ((1 - u) * 100).toFixed(2);
    /* 方向按实测 xfade 帧定：wipeleft 的 B 从右边缘进场（左半边还是 A），
       所以裁掉 B 的左边 q%。其余三个方向同理。 */
    if (x === 'wipeleft' || x === 'smoothleft') out.b.clip = `inset(0 0 0 ${q}%)`;
    else if (x === 'wiperight' || x === 'smoothright') out.b.clip = `inset(0 ${q}% 0 0)`;
    else if (x === 'wipeup' || x === 'smoothup') out.b.clip = `inset(${q}% 0 0 0)`;
    else if (x === 'wipedown' || x === 'smoothdown') out.b.clip = `inset(0 0 ${q}% 0)`;
    else if (x === 'wipetl') out.b.clip = `polygon(0 0, ${p}% 0, ${p}% ${p}%, 0 ${p}%)`;
    else if (x === 'wipetr') out.b.clip = `polygon(100% 0, 100% ${p}%, ${q}% ${p}%, ${q}% 0)`;
    else if (x === 'wipebl') out.b.clip = `polygon(0 100%, ${p}% 100%, ${p}% ${q}%, 0 ${q}%)`;
    else if (x === 'wipebr') out.b.clip = `polygon(100% 100%, ${q}% 100%, ${q}% ${q}%, 100% ${q}%)`;
    if (fam === 'smooth') out.a.opacity = 1 - u * 0.85;
    return out;
  }
  if (fam === 'circle') {
    const R = Math.sqrt(W * W + H * H) * 0.52;
    if (x === 'circleclose') {
      out.bBelow = true;
      out.a.clip = `circle(${(R * (1 - u)).toFixed(1)}px at 50% 50%)`;
    } else {
      out.b.clip = `circle(${(R * u).toFixed(1)}px at 50% 50%)`;
    }
    return out;
  }
  if (fam === 'rect') {
    const q = ((1 - u) * 50).toFixed(2);
    out.b.clip = `inset(${q}% ${q}% ${q}% ${q}%)`;
    return out;
  }
  if (fam === 'split') {
    const q = ((1 - u) * 49).toFixed(2);
    if (x === 'vertopen') {
      out.b.clip = `inset(0 ${q}% 0 ${q}%)`;
    } else if (x === 'horzopen') {
      out.b.clip = `inset(${q}% 0 ${q}% 0)`;
    } else {
      /* close：A 收到中间，B 整块垫在下面 */
      out.bBelow = true;
      const qq = (u * 49).toFixed(2);
      out.a.clip = (x === 'vertclose')
        ? `inset(0 ${qq}% 0 ${qq}%)` : `inset(${qq}% 0 ${qq}% 0)`;
    }
    return out;
  }
  if (fam === 'diag') {
    const p = (u * 100).toFixed(2);
    /* 实测：diagtl 的 B 从右下角长出来，diagtr 左下，diagbl 右上，diagbr 左上。 */
    const q = ((1 - u) * 100).toFixed(2);
    if (x === 'diagtl') out.b.clip = `polygon(100% 100%, ${q}% 100%, 100% ${q}%)`;
    else if (x === 'diagtr') out.b.clip = `polygon(0 100%, ${p}% 100%, 0 ${q}%)`;
    else if (x === 'diagbl') out.b.clip = `polygon(100% 0, ${q}% 0, 100% ${p}%)`;
    else out.b.clip = `polygon(0 0, ${p}% 0, 0 ${p}%)`;
    return out;
  }
  if (fam === 'zoom') {
    /* 实测 zoomin 到中段还全是 A，末段才被 B 顶掉；
       distance 反过来，中段已经是 B。 */
    if (x === 'zoomin') {
      out.b.opacity = Math.max(0, Math.min(1, (u - 0.55) / 0.45));
      out.b.transform = `scale(${(0.55 + 0.45 * u).toFixed(3)})`;
    } else {
      out.b.opacity = Math.min(1, u * 2);
    }
    return out;
  }
  out.note = '这个转场预览暂不支持，仅导出生效';
  return out;
}

const vshadeEls = new Map();
function transShadeFor(trackId) {
  let el = vshadeEls.get(trackId);
  if (!el) {
    el = document.createElement('div');
    el.className = 'vshade';
    el.style.position = 'absolute';
    el.style.pointerEvents = 'none';
    el.style.display = 'none';
    $('viewport').appendChild(el);
    vshadeEls.set(trackId, el);
  }
  return el;
}

function placeShade(el, stage, color, opacity, z) {
  if (!el) return;
  if (!color || opacity <= 0.001) { el.style.display = 'none'; return; }
  el.style.display = 'block';
  el.style.left = stage.left + 'px';
  el.style.top = stage.top + 'px';
  el.style.width = stage.width + 'px';
  el.style.height = stage.height + 'px';
  el.style.background = color;
  el.style.opacity = String(Math.min(1, Math.max(0, opacity)));
  el.style.zIndex = String(z);
}

function transNote(text) {
  let el = $('trans-note');
  if (!el) {
    el = document.createElement('div');
    el.id = 'trans-note';
    el.style.cssText = 'position:absolute;left:50%;top:10px;transform:translateX(-50%);'
      + 'z-index:99;background:rgba(20,20,20,.82);color:#fff;font-size:11.5px;'
      + 'padding:4px 9px;border-radius:999px;pointer-events:none;display:none';
    $('viewport').appendChild(el);
  }
  if (!text) { el.style.display = 'none'; return; }
  el.textContent = text;
  el.style.display = 'block';
}

/* ---------------------------------------------------------------- 叠加视频轨
   V2 起的视频段各自一个 <video>，按轨道顺序盖在底层画面上。
   以前预览只播一条视频，两条视频轨叠在一起时上面那条根本看不见。 */
const vlayPools = new Map();

function newVlay() {
  const el = document.createElement('video');
  el.className = 'vlay';
  el.playsInline = true;
  el.preload = 'auto';
  el.muted = true;
  el.style.display = 'none';
  el.style.position = 'absolute';
  el.style.pointerEvents = 'none';
  $('viewport').appendChild(el);
  return el;
}

function vpoolFor(trackId) {
  let pool = vlayPools.get(trackId);
  if (!pool) {
    pool = { a: newVlay(), b: newVlay() };
    vlayPools.set(trackId, pool);
  }
  return pool;
}

async function ensureLayerSrc(el, c) {
  const purl = state.proxy[c.assetId] || '';
  let url = purl || state.urls[c.assetId];
  if (!url) {
    url = await bridge.mediaUrl(c.assetId);
    if (url) state.urls[c.assetId] = url;
  }
  if (!url) return false;
  if (el.dataset.asset !== c.assetId || el.dataset.proxy !== purl) {
    el.dataset.asset = c.assetId;
    el.dataset.proxy = purl;
    el.src = url;
  }
  return true;
}

async function syncOneLayer(el, item, t, playing, stage, z, vis) {
  const c = item.clip;
  const local = t - c.start;
  const box = layerBox(planClip(c.id) || c, local);
  el.style.display = 'block';
  applyLayerStyle(el, box, stage, z, true, vis && vis.transform);
  el.style.opacity = String(
    Math.max(0, Math.min(1, box.opacity * ((vis && vis.opacity != null) ? vis.opacity : 1))));
  el.style.clipPath = (vis && vis.clip) || '';
  el.style.webkitClipPath = el.style.clipPath;
  const ok = await ensureLayerSrc(el, c);
  if (!ok) { el.style.display = 'none'; return; }
  /* 转场提前量里 local 是负的：导出会回卷到入点之前的素材，
     回卷不够就冻首帧（tpad clone）。这里负源时间一律夹到 0。 */
  const want = Math.max(0, c.srcStart + local * (c.speed || 1));
  if (!el.seeking && Math.abs((el.currentTime || 0) - want) > (playing ? 0.4 : 0.08)) {
    try { el.currentTime = want; } catch (e) { /* 还没加载好 */ }
  }
  el.playbackRate = Math.min(4, Math.max(0.25, c.speed || 1));
  el.muted = true;                 // 叠加层的声音由音频计划统一出
  if (playing) { if (el.paused) el.play().catch(() => {}); }
  else if (!el.paused) el.pause();
}

async function syncVideoLayers(t, playing) {
  const stage = stageRect();
  if (!stage) return;
  const list = videoLayersAt(t);
  const tracks = (state.doc?.tracks || []).filter((x) => x.kind === 'video' && !x.hidden);
  const bottomId = tracks.length ? tracks[0].id : '';
  const groups = new Map();
  for (const it of list) {
    if (it.track.id === bottomId) continue;   // 底层由 syncVideo 管
    if (!groups.has(it.track.id)) groups.set(it.track.id, []);
    groups.get(it.track.id).push(it);
  }
  for (const [tid, pool] of vlayPools) {
    if (!groups.has(tid)) {
      try { pool.a.pause(); pool.b.pause(); } catch (e) {}
      pool.a.style.display = 'none';
      pool.b.style.display = 'none';
      const sh = vshadeEls.get(tid);
      if (sh) sh.style.display = 'none';
    }
  }
  for (const tr of tracks.slice(1)) {
    const group = groups.get(tr.id) || [];
    const pool = vpoolFor(tr.id);
    const bItem = group.find((x) => x.pre);
    const zBase = 10 + tracks.indexOf(tr) * 4;
    if (bItem) {
      const aItem = group.find((x) => x.clip.id === bItem.meta.prevId)
        || group.find((x) => !x.pre);
      const meta = bItem.meta;
      const u = Math.max(0, Math.min(1, (t - meta.start) / Math.max(1e-6, meta.duration)));
      const vis = transitionVisual(meta, u, stage.width, stage.height);
      /* 收缩类转场 B 垫底：z 换位，否则 B 会把缩小的 A 整块盖掉。 */
      const zA = zBase + (vis.bBelow ? 1 : 0);
      const zB = zBase + (vis.bBelow ? 0 : 1);
      if (aItem) await syncOneLayer(pool.a, aItem, t, playing, stage, zA, vis.a);
      else pool.a.style.display = 'none';
      await syncOneLayer(pool.b, bItem, t, playing, stage, zB, vis.b);
      const sh = transShadeFor(tr.id);
      placeShade(sh, stage, vis.shade.color, vis.shade.opacity, zBase + 2);
      if (vis.note) transNote(vis.note);
    } else {
      const only = group[0];
      if (only) {
        await syncOneLayer(pool.a, only, t, playing, stage, zBase, null);
        pool.b.style.display = 'none';
        try { pool.b.pause(); } catch (e) {}
        const sh = vshadeEls.get(tr.id);
        if (sh) sh.style.display = 'none';
      } else {
        pool.a.style.display = 'none';
        pool.b.style.display = 'none';
        const sh = vshadeEls.get(tr.id);
        if (sh) sh.style.display = 'none';
      }
    }
  }
  if (![...groups.values()].some((g) => g.some((x) => x.pre))) transNote('');
}

/* 底层轨道（第一条视频轨）此刻是否正处在「下一段提前进来」的转场窗口。 */
function bottomTransitionAt(t) {
  const a = clipAt(t);
  if (!a) return null;
  const list = clipsOf(a.track);
  const i = list.findIndex((x) => x.id === a.id);
  const b = i >= 0 ? list[i + 1] : null;
  if (!b) return null;
  const meta = transitionOfClip(b);
  if (!meta || !meta.active) return null;
  if (t < meta.start || t >= b.start) return null;
  return {
    a, b, meta,
    u: Math.max(0, Math.min(1, (t - meta.start) / Math.max(1e-6, meta.duration))),
  };
}

/* 硬保险：任何时候视频被意外播放，只要用户处于暂停态就立刻压回去。
   这条挡住所有异步竞态——不管是谁调了 play()。 */
const _pauseGuardBound = new WeakSet();
function bindPauseGuard() {
  for (const v of [videoById('srcvid'), videoById('srcvid2')]) {
    if (!v || _pauseGuardBound.has(v)) continue;
    _pauseGuardBound.add(v);
    const force = () => {
      if (!state.playing && !v.paused) {
        v.pause();
      }
    };
    v.addEventListener('play', force);
    v.addEventListener('playing', force);
    v.addEventListener('timeupdate', force);
  }
}

async function syncVideo(t, playing) {
  const v = videoEl();
  if (!v) return;
  // 回到时间线预览：渲染预览用的 <video> 必须让位，否则会压在画面上
  const _pv = $('previewvid');
  if (_pv && _pv.style.display !== 'none') {
    try { _pv.pause(); _pv.removeAttribute('src'); } catch (e) {}
    _pv.style.display = 'none';
    invalidateStage();
  }
  bindPauseGuard();
  const gen = playGen;
  const c = clipAt(t);
  const asset = c ? state.doc?.assets?.[c.assetId] : null;
  const pair = c ? bottomTransitionAt(t) : null;
  /* 不是视频（图片 / 音频 / 空档）就让位：图片由 img-overlay 画。
     以前只挡 audio，图片段会把 <video> 留在屏幕上，显示上一段的旧帧。 */
  if (!c || !asset || asset.kind !== 'video') {
    v.pause();
    v.style.display = 'none';
    const o0 = videoOther();
    if (o0) { try { o0.pause(); } catch (e) {} o0.style.display = 'none'; }
    const sh0 = vshadeEls.get('__bottom');
    if (sh0) sh0.style.display = 'none';
    $('frame').style.display = 'none';
    /* 只压着贴纸/画中画的时段也没有视频，但画面不是空的，别把「拖媒体到这里」盖上去 */
    const hasImg = imageClipsAt(t).length > 0;
    $('dropzone').style.display = (asset || hasImg) ? 'none' : 'flex';
    return;
  }
  const want = c.srcStart + (t - c.start) * (c.speed || 1);
  if (videoBroken) {
    // 每 5 秒给 <video> 一次翻身机会：地址/端口恢复后自动回到真播放（带声音）
    const now = performance.now();
    if (now - lastVideoRetry > 5000) {
      lastVideoRetry = now; videoBroken = false; videoFails = 0;
    } else {
      fallbackFrame(c.assetId, want, playing); return;
    }
  }
  const ok = await ensureVideoAsset(c.assetId);
  if (gen !== playGen) return;          // 期间暂停/跳转了，作废
  if (!ok) { fallbackFrame(c.assetId, want, playing); return; }

  // 走到剪接点了：另一路已经把下一段对好帧，就直接换过去，别在这一路上 seek。
  if (playing && v.dataset.clip && v.dataset.clip !== c.id) {
    const o = videoOther();
    if (o && o.dataset.clip === c.id && o.dataset.asset === c.assetId
        && o.readyState >= 2 && Math.abs((o.currentTime || 0) - want) < 0.35) {
      swapVideo(o, v, want);
      return;
    }
  }
  v.dataset.clip = c.id;
  if (v.style.display !== 'block') { v.style.display = 'block'; invalidateStage(); }
  v.style.pointerEvents = 'none';
  /* 位置 / 缩放 / 透明度：和导出那张 pad 表同一套数 */
  const _st = stageRect();
  const visAll = pair ? transitionVisual(pair.meta, pair.u, _st ? _st.width : 1,
    _st ? _st.height : 1) : null;
  const visA = visAll ? visAll.a : null;
  if (_st) {
    const zA = visAll && visAll.bBelow ? 4 : 3;
    applyLayerStyle(v, layerBox(planClip(c.id) || c, t - c.start), _st, zA, true,
      visA && visA.transform);
    if (visA) v.style.opacity = String(Math.max(0,
      Math.min(1, layerBox(planClip(c.id) || c, t - c.start).opacity * visA.opacity)));
    v.style.clipPath = (visA && visA.clip) || '';
    v.style.webkitClipPath = v.style.clipPath;
  }
  /* 转场窗口：另一路把 B 提前拉进来，同时显示、同时播。 */
  const ob = videoOther();
  if (pair && ob && _st) {
    const okB = await ensureLayerSrc(ob, pair.b);
    if (okB) {
      ob.dataset.clip = pair.b.id;
      const boxB = layerBox(planClip(pair.b.id) || pair.b, t - pair.b.start);
      ob.style.display = 'block';
      applyLayerStyle(ob, boxB, _st, visAll.bBelow ? 3 : 4, true, visAll.b.transform);
      ob.style.opacity = String(Math.max(0,
        Math.min(1, boxB.opacity * visAll.b.opacity)));
      ob.style.clipPath = visAll.b.clip || '';
      ob.style.webkitClipPath = ob.style.clipPath;
      const wantB = Math.max(0, pair.b.srcStart + (t - pair.b.start) * (pair.b.speed || 1));
      if (!ob.seeking && Math.abs((ob.currentTime || 0) - wantB) > (playing ? 0.4 : 0.08)) {
        try { ob.currentTime = wantB; } catch (e) {}
      }
      ob.playbackRate = Math.min(4, Math.max(0.25, pair.b.speed || 1));
      ob.muted = true;
      ob.volume = 0;
      if (playing) { if (ob.paused) ob.play().catch(() => {}); }
      else if (!ob.paused) ob.pause();
      const sh = transShadeFor('__bottom');
      placeShade(sh, _st, visAll.shade.color, visAll.shade.opacity, 5);
      if (visAll.note) transNote(visAll.note);
    } else {
      ob.style.display = 'none';
    }
  } else if (ob && ob.dataset.clip !== c.id) {
    ob.style.display = 'none';
    const sh = vshadeEls.get('__bottom');
    if (sh) sh.style.display = 'none';
  }
  const _tr = trackById(c.track);
  // 预览静音闸：state.muted 一开，任何 <video> 都不许出声
  v.muted = !!state.muted || !!(_tr && _tr.muted) || !!c.muted;
  /* 底层这条声音也走同一套增益：音量关键帧 + 淡入淡出 + 轨道音量。
     以前只乘了常量 volume，导出按曲线走、预览是平的。 */
  setElementGain(v, state.muted ? 0 :
    clipGain(planClip(c.id) || c, _tr, t - c.start, c.duration || 0));
  $('frame').style.display = 'none';
  $('dropzone').style.display = 'none';
  if (!v.seeking) {
    const drift = Math.abs((v.currentTime || 0) - want);
    if (drift > (playing ? 0.4 : 0.08)) v.currentTime = want;
  }
  v.playbackRate = Math.min(4, Math.max(0.25, c.speed || 1));
  if (v.readyState >= 2) { videoFails = 0; videoBroken = false; }
  if (playing) {
    if (v.paused) v.play().catch(() => {});
  } else if (!v.paused) {
    v.pause();
  }
  if (!pair) {
    const sh = vshadeEls.get('__bottom');
    if (sh) sh.style.display = 'none';
  }
}

function swapVideo(next, cur, want) {
  invalidateStage();
  setTimeout(layoutStage, 0);
  if (!next.seeking && Math.abs((next.currentTime || 0) - want) > 0.08) {
    try { next.currentTime = want; } catch (e) {}
  }
  next.muted = cur.muted;
  next.volume = cur.volume;
  next.playbackRate = cur.playbackRate || 1;
  next.style.display = 'block';
  next.style.pointerEvents = 'none';
  cur.pause();
  cur.style.display = 'none';
  vidActive = next.id;
  if (state.playing) next.play().catch(() => {});
}

/* 剪接点前 0.7 秒，让空闲那一路悄悄对好下一段的帧。 */
function preloadNext(t) {
  const c = clipAt(t);
  if (!c) return;
  const end = c.start + (c.duration || 0);
  if (end - t > 0.7 || end - t < -0.05) return;
  const n = clipAt(end + 0.002);
  if (!n || n.id === c.id || n.assetId !== c.assetId) return;
  const o = videoOther();
  if (!o || !o.src) return;
  if (o.dataset.clip === n.id) return;
  o.dataset.clip = n.id;
  o.dataset.asset = n.assetId;
  if (!o.seeking) { try { o.currentTime = n.srcStart; } catch (e) {} }
  o.pause();
}

/* 预览静音闸的落地动作：把当前所有媒体元素立刻压到静音 / 放开。
   不等下一次 syncVideo/syncAudio —— 用户按 M 或点喇叭的当下就要见效。 */
function applyMuteNow() {
  const m = !!state.muted;
  for (const el of audioEls.values()) {
    try { el.muted = m; if (m) el.volume = 0; } catch (e) {}
  }
  for (const id of ['srcvid', 'srcvid2']) {
    const v = $(id);
    if (!v) continue;
    try { v.muted = m; if (m) v.volume = 0; } catch (e) {}
  }
  for (const pool of vlayPools.values()) {
    for (const el of [pool.a, pool.b]) {
      try { el.muted = true; el.volume = 0; } catch (e) {}
    }
  }
  // 渲染预览用的 <video> 也归这条闸管，不然点一次预览就漏一次声
  const pv = $('previewvid');
  if (pv) { try { pv.muted = m; pv.volume = m ? 0 : 1; } catch (e) {} }
}

function toggleMute() {
  state.muted = !state.muted;
  try { localStorage.setItem('refcut.preview-muted', state.muted ? '1' : '0'); } catch (e) {}
  applyMuteNow();
  // 放开静音时音量被写成 0 了，重算一次，否则开声也是哑的
  if (!state.muted) {
    try { syncVideo(state.playhead, state.playing); } catch (e) {}
    try { syncAudio(state.playhead, state.playing); } catch (e) {}
  }
  updateTransport();
  toast(state.muted ? '预览已静音' : '预览已开声');
}

function togglePlay() {
  if (!state.doc) return;
  // 判"在不在播"看真实媒体状态，不只信 state.playing：
  // 万一状态和画面对不上，第一次点也能立刻停下来，而不是又从头播一遍。
  const v = videoEl();
  const running = !!state.playing || !!(v && !v.paused);
  if (running) { stopPlay(); return; }
  // 以前这里是静默 return：时间线空的时候点播放像坏了一样，现在至少给个回声
  if (!allClips().length) { toast('时间线上还没有片段'); return; }
  startPlay();
}

function startPlay() {
  if (state.playhead >= duration() - 0.05) state.playhead = 0;
  const c0 = clipAt(state.playhead);
  if (c0) useProxyIfAny(c0.assetId);
  playGen++;
  state.playing = true;
  playFrom = state.playhead;
  playStartedAt = performance.now();
  updateTransport();

  const tick = (now) => {
    if (!state.playing) return;
    const t = playFrom + (now - playStartedAt) / 1000;
    // 解码没跟上（正在 seek / 缓冲不够）时把时钟钉住。
    // 不钉住的话播放头会跑到画面前面，下一帧又触发一次 seek，越 seek 越卡。
    const vv = videoEl();
    if (vv && (vv.seeking || vv.readyState < 2)) {
      playFrom = t;
      playStartedAt = now;
    }
    const dur = duration();
    if (t >= dur) {
      state.playhead = dur;
      updatePlayhead(); updateTransport();
      syncVideo(Math.max(0, dur - 0.05), false);
      syncVideoLayers(Math.max(0, dur - 0.05), false).catch(() => {});
      stopPlay();
      return;
    }
    state.playhead = t;
    updatePlayhead();
    updateTransport();
    syncVideo(t, true);
    syncVideoLayers(t, true).catch(() => {});
    preloadNext(t);
    syncAudio(t, true);
    syncSubtitle();
    syncPreviewFx();
    syncImageOverlay();
    syncTranscript(t);
    playRaf = requestAnimationFrame(tick);
  };
  playRaf = requestAnimationFrame(tick);
}

function stopPlay() {
  playGen++;                 // 让所有在飞的 syncVideo 作废
  state.playing = false;
  const fps = state.fps || 30;
  state.playhead = Math.round(state.playhead * fps) / fps;   // 停在帧上，不留半帧
  if (playRaf) cancelAnimationFrame(playRaf);
  playRaf = null;
  pauseAllAudio();
  const v = videoEl();
  if (v) {
    v.pause();
    // 再压三次，挡住 pending 的 play() promise
    setTimeout(() => { if (!state.playing) v.pause(); }, 30);
    setTimeout(() => { if (!state.playing) v.pause(); }, 120);
    setTimeout(() => { if (!state.playing) v.pause(); }, 400);
    // 暂停后把画面钉在当前帧，避免继续走
    const c = clipAt(state.playhead);
    if (c) {
      const want = c.srcStart + (state.playhead - c.start) * (c.speed || 1);
      if (Math.abs((v.currentTime || 0) - want) > 0.05) {
        try { v.currentTime = want; } catch (e) {}
      }
    }
  }
  const o = videoOther();
  if (o) { try { o.pause(); } catch (e) {} o.style.display = 'none'; }
  updateTransport();
  syncVideoLayers(state.playhead, false).catch(() => {});
  syncSubtitle();
  syncPreviewFx();
  syncImageOverlay();
  updateClipInfo();
}

async function splitAtPlayhead() {
  if (!state.doc) return;
  const r = await bridge.op({ op: 'split', at: state.playhead });
  if (r && r.ok) { applyDoc(r); toast('已切开'); }
  else if (r && r.error) toast(r.error);
}

async function deleteSelected() {
  if (!state.doc) return;
  const ids = selectedClips().map((c) => c.id);
  if (!ids.length) return;
  /* 剪映行为：删画面时压在同一时间窗的字幕/音效一起走，一次撤销全回来 */
  const r = await bridge.op({ op: 'remove', ids, linked: true });
  if (r && r.ok) {
    state.selected = null; state.multi = [];
    applyDoc(r);
    const n = (r.removed && r.removed.length) || ids.length;
    toast(n > 1 ? `已删除 ${n} 段` : '已删除');
  }
}

/* 剪映的「复制」（Ctrl+D）：选中几段就复制几段，贴在后面一屏 */
async function duplicateSelected() {
  const ids = selectedClips().map((c) => c.id);
  if (!ids.length) return;
  const r = await bridge.op({ op: 'duplicate', ids });
  if (r && r.ok) { applyDoc(r); toast(`复制了 ${ids.length} 段`); }
  else if (r && r.error) toast(r.error);
}

/* 剪映的「链接」（Ctrl+L）：选中的几段绑成一组一起动；只选一段就是解绑 */
async function linkSelected() {
  const ids = selectedClips().map((c) => c.id);
  if (!ids.length) { toast('先选片段'); return; }
  const r = await bridge.op({ op: 'link', ids });
  if (!r || !r.ok) { toast((r && r.error) || '链接失败'); return; }
  applyDoc(r);
  toast(ids.length > 1 ? `已链接 ${ids.length} 段` : '已取消链接');
}

async function doUndo() {
  const r = await bridge.undo();
  if (r && r.ok) { resetTwCuts(); applyDoc(r); }
  else toast('没有可撤销的');
}

async function doRedo() {
  const r = await bridge.redo();
  if (r && r.ok) { resetTwCuts(); applyDoc(r); }
  else toast('没有可重做的');
}

/* ─────────────────────── 对话 ─────────────────────── */

/* 用户往上翻的时候别把他拽回底部——他要看上面就让他看。
   只有他自己贴在底部（60px 内），新内容才自动跟。 */
function autoScroll(box) {
  if (!box) return;
  const d = box.scrollHeight - box.scrollTop - box.clientHeight;
  if (state._stick === false && d > 60) return;
  box.scrollTop = box.scrollHeight;
}

function bindStickScroll() {
  const box = $('messages');
  if (!box || box.dataset.stickBound) return;
  box.dataset.stickBound = '1';
  state._stick = true;
  box.addEventListener('scroll', () => {
    const d = box.scrollHeight - box.scrollTop - box.clientHeight;
    state._stick = d < 60;
  });
}

function addMessage(role, text, isErr) {
  const box = $('messages');
  const hero = $('ai-hero');
  if (hero) hero.style.display = 'none';
  const div = document.createElement('div');
  div.className = `msg ${role}`;
  div.innerHTML = `
    <div class="msg-role">${role === 'me' ? '你' : 'Agent'}</div>
    <div class="msg-body${isErr ? ' err' : ''}"></div>`;
  const body = div.querySelector('.msg-body');
  // 用户自己打的字原样显示（不然 * 和 # 会被当语法）；AI 的回复走 Markdown
  if (role === 'me') body.textContent = text;
  else renderBody(body, text, isErr);
  box.appendChild(div);
  autoScroll(box);
}

/* ── 极简 Markdown → HTML（离线，不引外部库） ──
   只覆盖对话里真会出现的语法：标题 / 粗体 / 斜体 / 行内代码 / 代码块 /
   有序无序列表 / 引用 / 链接 / 分隔线。先转义再加标签，杜绝注入。 */
function escHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function mdInline(s) {
  let t = escHtml(s);
  t = t.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  t = t.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  t = t.replace(/(^|[^\w*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');
  t = t.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  return t;
}

function mdToHtml(src) {
  const lines = String(src || '').replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let list = null;
  let inCode = false;
  let codeBuf = [];
  const closeList = () => { if (list) { out.push('</' + list + '>'); list = null; } };
  const openList = (tag) => { if (list !== tag) { closeList(); out.push('<' + tag + '>'); list = tag; } };
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, '');
    const fence = line.match(/^\s*```\s*([A-Za-z0-9_+-]*)\s*$/);
    if (fence) {
      if (inCode) {
        out.push('<pre><code>' + escHtml(codeBuf.join('\n')) + '</code></pre>');
        codeBuf = []; inCode = false;
      } else { closeList(); inCode = true; }
      continue;
    }
    if (inCode) { codeBuf.push(raw); continue; }
    if (!line.trim()) { closeList(); continue; }
    let m;
    if ((m = line.match(/^\s{0,3}(#{1,4})\s+(.*)$/))) {
      closeList();
      const lv = Math.min(4, m[1].length + 1);  // 消息里 # 当 h2，h1 太重
      out.push('<h' + lv + '>' + mdInline(m[2]) + '</h' + lv + '>');
      continue;
    }
    if (/^\s{0,3}([-*_]\s*){3,}$/.test(line)) { closeList(); out.push('<hr>'); continue; }
    if ((m = line.match(/^\s*[-*+•]\s+(.*)$/))) { openList('ul'); out.push('<li>' + mdInline(m[1]) + '</li>'); continue; }
    if ((m = line.match(/^\s*\d+[.)]\s+(.*)$/))) { openList('ol'); out.push('<li>' + mdInline(m[1]) + '</li>'); continue; }
    if ((m = line.match(/^\s*>\s?(.*)$/))) { closeList(); out.push('<blockquote>' + mdInline(m[1]) + '</blockquote>'); continue; }
    closeList();
    out.push('<p>' + mdInline(line) + '</p>');
  }
  if (inCode) out.push('<pre><code>' + escHtml(codeBuf.join('\n')) + '</code></pre>');
  closeList();
  return out.join('');
}

function renderBody(el, text, isErr) {
  if (!el) return;
  const html = mdToHtml(text || '');
  // 真有结构才换 innerHTML；纯文字仍用 textContent，复制出来更干净
  if (/<(ul|ol|h[2-4]|pre|blockquote|hr|p)\b/.test(html)) {
    el.classList.add('md');
    el.innerHTML = html;
  } else {
    el.classList.remove('md');
    el.textContent = text || '';
  }
  if (isErr !== undefined) el.classList.toggle('err', !!isErr);
}

/* ── 一次运行：把 Agent 每一步画成一行（ChatCut 的「已思考」块） ── */

function beginRun() {
  const box = $('messages');
  if (!box) return null;
  const el = document.createElement('div');
  el.className = 'run';
  el.innerHTML = `
    <div class="run-head">
      <span class="run-spin"></span>
      <span class="run-title">正在思考</span>
      <span class="run-sec"></span>
      <span class="run-count"></span>
    </div>
    <div class="run-steps"></div>`;
  box.appendChild(el);
  el.querySelector('.run-head').onclick = () => el.classList.toggle('open');
  state._runEl = el;
  state._runSteps = 0;
  state._runT0 = Date.now();
  state._runAction = '正在思考';
  if (state._runTick) clearInterval(state._runTick);
  /* 秒数只改自己那个小格子：以前每 0.5 秒把整行标题重写一遍，
     配合省略号动画就是不停闪。标题只在状态真的变了才动。 */
  state._runTick = setInterval(() => {
    const box = state._runEl;
    if (!box) return;
    const sec = Math.max(1, Math.round((Date.now() - state._runT0) / 1000));
    const t = box.querySelector('.run-sec');
    if (t) t.textContent = sec + 's';
  }, 1000);
  autoScroll($('messages'));
  return el;
}

// 一步跑完：把上一行的耗时刻上去，并把转圈点换成对勾
function _settleStep(row, ts) {
  if (!row) return;
  const t0 = +row.dataset.t0 || ts;
  const em = row.querySelector('.step-t');
  if (em) em.textContent = Math.max(1, Math.round((ts - t0) / 1000)) + 's';
  row.classList.add('settled');
}

function runStep(text, kind) {
  const el = state._runEl || beginRun();
  if (!el) return;
  const label = stepLabel(text, kind);
  const steps = el.querySelector('.run-steps');
  const prev = steps.lastElementChild;
  // 只留「当前这一句」：换掉上一行，不往下堆。用户要看的是走到哪了，不是走过多少步。
  if (prev && prev.dataset.label === label) {
    state._runAction = label;
    return;
  }
  const now = Date.now();
  _settleStep(prev, now);
  steps.innerHTML = '';
  const row = document.createElement('div');
  row.className = 'run-step' + (kind ? ' ' + kind : '');
  row.dataset.label = label;
  row.dataset.t0 = String(now);
  row.innerHTML = '<i></i><span class="step-txt"></span><em class="step-t"></em>';
  row.querySelector('.step-txt').textContent = label;
  steps.appendChild(row);
  state._runAction = label;
  state._runSteps = (state._runSteps || 0) + 1;
  el.querySelector('.run-count').textContent = state._runSteps > 1 ? ('第 ' + state._runSteps + ' 步') : '';
  el.classList.add('open');
  autoScroll($('messages'));
}

function runStatus(text) {
  const el = state._runEl;
  if (!el || !text) return;
  const t = el.querySelector('.run-title');
  if (t && t.textContent !== text) t.textContent = text;
  state._runAction = text;
}

function endRun() {
  const el = state._runEl;
  if (!el) return;
  if (state._runTick) { clearInterval(state._runTick); state._runTick = null; }
  const lastSteps = el.querySelector('.run-steps');
  _settleStep(lastSteps ? lastSteps.lastElementChild : null, Date.now());
  const secs = Math.max(1, Math.round((Date.now() - (state._runT0 || Date.now())) / 1000));
  const n = state._runSteps || 0;
  const spin = el.querySelector('.run-spin');
  if (spin) spin.remove();
  const secEl = el.querySelector('.run-sec');
  if (secEl) secEl.textContent = '';
  const title = el.querySelector('.run-title');
  if (title) title.textContent = '完成 · 用时 ' + secs + ' 秒';
  const cnt = el.querySelector('.run-count');
  if (cnt) cnt.textContent = '';
  el.classList.remove('open');
  el.classList.add('done');
  state._runEl = null;
}

/* ── 虚拟鼠标：Agent 动到哪，光标就指到哪 ── */

const TOOL_TARGET = {
  read_timeline: '#timeline', find_clips: '#timeline', edit_item: '#timeline',
  split_item: '#timeline', move_clips: '#timeline', add_clips: '#timeline',
  add_text: '#timeline', set_track: '#timeline', add_marker: '#timeline',
  close_gaps: '#timeline', undo: '#timeline',
  preview_timeline: '#viewport', frame: '#viewport', export: '#btn-export',
};

function laneElFor(trackId) {
  /* 和 renderTimeline 用同一套可见轨道顺序，才能把时间点落到正确的轨道行 */
  const ts = tracks().filter((t) => t.kind === 'video' || clipsOf(t.id).length > 0);
  const idx = ts.findIndex((t) => t.id === trackId);
  const lanes = Array.from(document.querySelectorAll('#lanes > .lane'));
  return lanes[idx] || null;
}

function cursorTarget(e) {
  /* 只在真实元素上落点：片段 → 轨道时间点 → 面板。找不到就不猜。 */
  const args = e.args || {};
  let ids = e.ids || args.ids || [];
  if (!ids.length && args.id) ids = [args.id];
  for (const id of ids) {
    const q = '[data-id="' + String(id).replace(/"/g, '') + '"]';
    const el = document.querySelector('.clip' + q) || document.querySelector(q);
    if (el) return { el };
  }
  const track = e.track || args.track;
  const at = (e.at != null) ? e.at : args.at;
  if (at != null) {
    /* 没给轨道（cut_ranges 这类整条剪）就落到第一条视频轨上 */
    const lane = track ? laneElFor(track) : document.querySelector('#lanes > .lane');
    const inner = $('tl-inner');
    if (lane && inner) {
      const lr = lane.getBoundingClientRect();
      const ir = inner.getBoundingClientRect();
      const x = ir.left + Number(at) * state.zoom;
      return { x: Math.max(ir.left + 6, Math.min(x, ir.left + ir.width - 6)),
               y: lr.top + lr.height / 2 };
    }
  }
  const name = String(e.name || '').toLowerCase();
  let sel = TOOL_TARGET[name];
  if (!sel) {
    if (/transcri|script|caption|subtitle|text|字幕|台词/.test(name)) sel = '#timeline';
    else if (/export|render|导出|渲染/.test(name)) sel = '#btn-export';
    else if (/preview|frame|预览/.test(name)) sel = '#viewport';
    else if (/asset|media|import|素材|导入/.test(name)) sel = '#media-panel';
    else sel = '#timeline';
  }
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  /* 目标滚出视野时，落回该面板本身，别让光标飞出窗口 */
  if (r.width && r.height && (r.right < 40 || r.left > window.innerWidth - 40 ||
      r.bottom < 40 || r.top > window.innerHeight - 40)) {
    return { el: document.querySelector(sel.indexOf("lanes") >= 0 ? "#timeline" : sel) || el };
  }
  return { el };
}

function pointOfSelector(sel) {
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  if (!r.width && !r.height) return null;
  return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
}

/* 「从哪儿抓起来」：加素材/加文字从素材面板抓，切割从片段上抓。
   只有真有这个面板才给起点，不给就只飞落点。 */
function cursorFrom(e) {
  const nm = String((e && e.name) || '').toLowerCase();
  if (/add_|import|music|asset|text|clip/.test(nm)) {
    return pointOfSelector('#media-panel') || pointOfSelector('#asset-panel');
  }
  const t = cursorTarget(e || {}) || {};
  return t.el ? (() => {
    const r = t.el.getBoundingClientRect();
    return r.width || r.height
      ? { x: r.left + r.width / 2, y: r.top + r.height / 2 } : null;
  })() : null;
}

function agentCursor(kind, e) {
  if (!window.CursorFX) return;
  const t = cursorTarget(e) || {};
  if (kind === 'tool') {
    const nm = String(e.name || '');
    /* 外部 Agent 报上来的是 shell 标题，不是我们的工具名：不派光标，以免空转 */
    if (!/^[a-z][a-z0-9_]*$/.test(nm)) return;
    window.CursorFX.begin();
    window.CursorFX.tool(Object.assign({ name: e.name, kind: e.kind, from: cursorFrom(e) }, t));
    return;
  }
  window.CursorFX.result(Object.assign({
    name: e.name,
    ok: e.ok !== false,
    brief: e.brief || '',
    ids: e.ids || [],
    cut: /split|cut|切/.test(String(e.name || '')),
    from: cursorFrom(e),
  }, t));
}

function ensureCursor() { return null; }

function pointAt(sel) {
  if (!window.CursorFX) return;
  const el = typeof sel === 'string'
    ? (sel.charAt(0) === '#' ? document.getElementById(sel.slice(1)) : $(sel)) : sel;
  if (el) window.CursorFX.flyTo(el);
}

function hideCursor() {
  /* 收尾统一交给 CursorFX.done()，这里不再单独藏一个光标 */
}

function beginStream() {
  const box = $('messages');
  if (!box) return;
  const hero = $('ai-hero');
  if (hero) hero.style.display = 'none';
  const div = document.createElement('div');
  div.className = 'msg ai is-pending';
  div.innerHTML = `
    <div class="msg-role">Agent</div>
    <div class="msg-body"><span class="msg-wait">正在思考</span></div>`;
  box.appendChild(div);
  state._streamEl = div;
  state._streamBuf = '';
  state._mdAt = 0;
  state._mdPending = '';
  autoScroll(box);
}

const TOOL_HEAD_RE = /^\s*(?:TOOL|工具)\s*[:：]/;
const BARE_FENCE_RE = /^\s*```[A-Za-z]*\s*$/;

// 这行是不是机器噪音（工具指令 / 壳层 echo / JSON 字段 / 代码围栏）
function isMachineLine(line) {
  const s = String(line || '').trim();
  if (!s) return false;
  if (TOOL_HEAD_RE.test(s) || BARE_FENCE_RE.test(s)) return true;
  if (/^(?:echo|printf)\b[^\n]*\bTOOL\s*[:：]/i.test(s)) return true;
  // 裸 JSON：整行大括号 / 以 "deletes": [ 这类字段开头 / 收尾括号
  if (/^[{[]/.test(s) && /[}\]]$/.test(s) && /["']/.test(s)) return true;
  if (/^["'`]?(?:tool|name|args|deletes|ids|ops|at|track|assetId|revision)["'`]?\s*:/i.test(s)) return true;
  if (/^[}\]],?$/.test(s)) return true;
  // 多行 JSON 的尾巴：单独一行的 "c11", 或 ["c10",
  if (/^["'][^"']{0,90}["']\s*,\s*$/.test(s)) return true;
  if (/^[\[{]\s*["']/.test(s)) return true;
  if (/^(?:工具|TOOL)$/i.test(s)) return true;
  // 前端不该把 shell 命令当聊天内容播出来
  if (/^(?:执行|运行)\s+(?:cd|echo|printf|Get-|Set-|python|node|npx|curl|ffmpeg|git)\b/i.test(s)) return true;
  if (/^[A-Za-z]:\\/.test(s)) return true;
  return false;
}

// 对话里只留人话：TOOL 行、整段代码围栏、裸 JSON 一律不显示
function cleanAgentText(t) {
  if (!t) return '';
  const src = String(t).replace(/\r\n?/g, '\n').split('\n');
  const kept = [];
  let fence = false;
  let jsonDepth = 0;   // 已进入一段多行 JSON（工具参数），整段吞掉直到括号闭合
  for (const line of src) {
    if (/^\s*```/.test(line)) { fence = !fence; continue; }
    if (fence) continue;
    const s0 = line.trim();
    if (jsonDepth > 0) {
      jsonDepth += (s0.match(/[{[]/g) || []).length;
      jsonDepth -= (s0.match(/[}\]]/g) || []).length;
      continue;
    }
    if (/^[{[]\s*["'{[]/.test(s0) && /["']/.test(s0)) {
      jsonDepth = (s0.match(/[{[]/g) || []).length - (s0.match(/[}\]]/g) || []).length;
      continue;
    }
    if (isMachineLine(line)) continue;
    const s = s0;
    if (!s) {
      if (kept.length && kept[kept.length - 1] !== '') kept.push('');
      continue;
    }
    kept.push(line.replace(/\s+$/, ''));
  }
  return kept.join('\n').replace(/\n{3,}/g, '\n\n').trim();
}

function streamDelta(piece) {
  if (!piece) return;
  const box = $('messages');
  if (!box) return;
  if (!state._streamEl) beginStream();
  state._streamBuf = (state._streamBuf || '') + piece;
  const raw = state._streamBuf;
  const cut = raw.lastIndexOf('\n');
  const done = cut >= 0 ? raw.slice(0, cut) : '';
  const tail = cut >= 0 ? raw.slice(cut + 1) : raw;
  let shown = done ? cleanAgentText(done) : '';
  // 半行还没收尾：只要不像机器指令（含 TOOL / 半截 JSON）就先照着显示，避免看起来像卡住
  if (tail && !isMachineLine(tail) && !/^\s*(?:TOOL|工具)\b/i.test(tail)
      && !/^\s*```/.test(tail) && !/^\s*[{[]/.test(tail)) {
    shown = shown ? shown + '\n' + tail : tail;
  }
  shown = shown.replace(/\n{3,}/g, '\n\n');
  const body = state._streamEl.querySelector('.msg-body');
  if (state._streamEl.classList.contains('is-pending')) {
    if (!shown.trim()) { autoScroll(box); return; }
    state._streamEl.classList.remove('is-pending');
  }
  paintStream(body, shown);
  autoScroll(box);
}

// 流式阶段边出边排版：90ms 合并一次，避免每个字符都重排导致闪
function paintStream(body, text) {
  if (!body) return;
  state._mdPending = text;
  const fire = () => {
    state._mdAt = Date.now();
    renderBody(body, state._mdPending || '');
  };
  if (Date.now() - (state._mdAt || 0) >= 90) { fire(); return; }
  if (state._mdTimer) return;
  state._mdTimer = setTimeout(() => { state._mdTimer = null; fire(); }, 90);
}

function setAgentState(kind, text) {
  const dot = document.querySelector('.agent-dot');
  if (dot) dot.className = 'agent-dot ' + kind;
  const model = $('home-model');
  if (model) {
    model.classList.remove('ok', 'busy', 'err');
    if (kind === 'ok' || kind === 'busy' || kind === 'err') model.classList.add(kind);
    const label = $('home-model-text');
    if (label) label.textContent = text || 'Agent';
  }
}

async function initAgents() {
  state.modelOpenFor = '';
  let list = [];
  try { list = (await bridge.listAgents()) || []; } catch (e) { list = []; }
  // 后端返回 [{id,label,desc,available,path}]；旧版返回字符串数组也认
  state.agents = (Array.isArray(list) ? list : []).map((a) =>
    (typeof a === 'string')
      ? { id: a, label: a, desc: '', available: true, path: '' }
      : a);
  const sel = $('agent-select');
  if (sel) {
    sel.innerHTML = state.agents
      .map((a) => `<option value="${escAttr(a.id)}">${esc(a.label)}</option>`).join('');
  }
  const first = state.agents.find((a) => a.available) || state.agents[0];
  if (first) selectAgent(first.id);
  else setAgentState('', '没有 Agent');
  renderAgentMenu();
  bindAgentMenu();
}

function agentById(id) {
  const base = String(id || '').split(':')[0];
  return (state.agents || []).find((x) => x.id === base) || null;
}

function shortModel(m) {
  const t = String(m || '');
  return t.split('/').pop() || t;
}

// 这个 Agent 当前挂的是哪条路由（Codex 是 -m 参数，Magpie 是 HTTP 的 model 字段）
function modelOf(id) {
  const a = agentById(id || state.agentId);
  if (!a || !(a.models && a.models.length)) return '';
  const raw = String(id || state.agentId || '');
  if (raw.indexOf(':') >= 0) return raw.slice(raw.indexOf(':') + 1);
  return a.defaultModel || (a.models[0] && a.models[0].id) || '';
}

function agentLabel(a, model) {
  if (!model) return a.label;
  return a.label + ' · ' + shortModel(model);
}

function selectAgent(id) {
  const a = agentById(id);
  if (!a) return;
  const raw = String(id || '');
  const asked = raw.indexOf(':') >= 0 ? raw.slice(raw.indexOf(':') + 1) : '';
  if (a.models && a.models.length) {
    const model = asked || a.defaultModel || (a.models[0] && a.models[0].id) || '';
    state.agentId = model ? (a.id + ':' + model) : a.id;
  } else {
    state.agentId = a.id;
  }
  const sel = $('agent-select');
  if (sel) sel.value = a.id;
  const model = modelOf(state.agentId);
  const ico = $('agent-pill-ico');
  if (ico && window.AgentIcons) ico.innerHTML = AgentIcons.html(a.id, '');
  const name = $('agent-pill-name');
  if (name) name.textContent = agentLabel(a, model);
  setAgentState(a.available ? 'ok' : '', agentLabel(a, model));
  renderAgentMenu();
}

function renderAgentMenu() {
  const box = $('agent-menu-list');
  if (!box) return;
  const agents = state.agents || [];
  box.innerHTML = agents.map((a) => {
    const base = String(state.agentId || '').split(':')[0];
    const on = a.id === base;
    const off = !a.available;
    const stateText = off ? '未安装' : (on ? '使用中' : '已就绪');
    const icon = window.AgentIcons ? AgentIcons.html(a.id, '') : '';
    const model = modelOf(a.id);
    const sub = a.desc || a.path || '';
    const row = `<button type="button" class="agent-row${on ? ' is-on' : ''}${off ? ' is-off' : ''}"`
      + ` data-id="${escAttr(a.id)}"${off ? ' disabled' : ''} title="${escAttr(a.path || '')}">`
      + `<span class="agent-row-ico">${icon}</span>`
      + `<span class="agent-row-text">`
      + `<span class="agent-row-name">${esc(a.label)}`
      + (model ? `<span class="agent-row-model">${esc(shortModel(model))}</span>` : '')
      + `</span>`
      + `<span class="agent-row-desc">${esc(sub)}</span>`
      + `</span>`
      + `<span class="agent-row-state">${stateText}</span>`
      + `</button>`;
    // 有模型清单的（Codex 走 magpie、Magpie 网关本身）点开挂一层路由
    if (a.models && a.models.length && state.modelOpenFor === a.id) {
      const cur = modelOf(a.id);
      const models = a.models.map((m) => {
        const picked = m.id === cur;
        return `<button type="button" class="agent-model${picked ? ' is-on' : ''}"`
          + ` data-model="${escAttr(m.id)}" title="${escAttr(m.id)}">`
          + `<span class="agent-model-name">${esc(m.label || m.id)}</span>`
          + `<span class="agent-model-id">${esc(m.id)}</span>`
          + `</button>`;
      }).join('');
      return row + `<div class="agent-models">${models}</div>`;
    }
    return row;
  }).join('');

  box.querySelectorAll('.agent-row').forEach((el) => {
    if (el.disabled) return;
    el.onclick = () => {
      const a = agentById(el.dataset.id);
      if (a && a.models && a.models.length) {
        const isOn = String(state.agentId || '').split(':')[0] === a.id;
        if (!isOn) selectAgent(a.id);
        state.modelOpenFor = (state.modelOpenFor === a.id) ? '' : a.id;
        renderAgentMenu();
        return;
      }
      selectAgent(el.dataset.id);
      closeAgentMenu();
    };
  });
  box.querySelectorAll('.agent-model').forEach((el) => {
    el.onclick = (ev) => {
      ev.stopPropagation();
      const a = agentById(state.modelOpenFor || state.agentId);
      if (a) selectAgent(a.id + ':' + el.dataset.model);
      closeAgentMenu();
    };
  });

  // 内容高度变了（展开路由清单），重新贴一次边，否则按钮会落到屏幕外
  const menuEl = $('agent-menu');
  if (menuEl && !menuEl.hidden) openAgentMenu();
  const foot = $('agent-menu-foot');
  if (foot) {
    const ready = agents.filter((a) => a.available).length;
    foot.textContent = ready
      ? `${ready} 个可用 · 点一下切换，带 ▸ 的还能换模型`
      : '没找到本机 Agent，先装 Codex CLI 或 Claude Code';
  }
}

// 首页输入框上的那颗、编辑器里那颗，哪个看得见就贴哪个
function agentAnchor() {
  const ed = $('agent-select-wrap');
  const home = $('home-model');
  if (ed && ed.offsetParent !== null) return ed;
  if (home && home.offsetParent !== null) return home;
  return ed || home;
}

function openAgentMenu() {
  const menu = $('agent-menu');
  const pill = agentAnchor();
  if (!menu || !pill) return;
  const r = pill.getBoundingClientRect();
  menu.hidden = false;
  const w = menu.offsetWidth || 320;
  const room = Math.max(220, window.innerHeight - 24);
  menu.style.maxHeight = room + 'px';
  const h = Math.min(menu.offsetHeight || 360, room);
  let left = r.left;
  if (left + w > window.innerWidth - 8) left = window.innerWidth - w - 8;
  let top = r.bottom + 6;
  if (r.top > window.innerHeight * 0.55 || top + h > window.innerHeight - 8) {
    top = Math.max(8, r.top - h - 6);
  }
  top = Math.max(8, Math.min(top, window.innerHeight - h - 8));
  menu.style.left = Math.max(8, left) + 'px';
  menu.style.top = top + 'px';
  [$('agent-select-wrap'), $('home-model')].forEach((el) => {
    if (el) el.setAttribute('aria-expanded', 'true');
  });
}

function closeAgentMenu() {
  const menu = $('agent-menu');
  if (menu) menu.hidden = true;
  [$('agent-select-wrap'), $('home-model')].forEach((el) => {
    if (el) el.setAttribute('aria-expanded', 'false');
  });
}

let _agentMenuBound = false;
function bindAgentMenu() {
  if (_agentMenuBound) return;
  _agentMenuBound = true;
  [$('agent-select-wrap'), $('home-model')].forEach((pill) => {
    if (!pill) return;
    pill.onclick = (e) => {
      e.stopPropagation();
      const menu = $('agent-menu');
      if (menu && !menu.hidden) closeAgentMenu();
      else { renderAgentMenu(); openAgentMenu(); }
    };
  });
  document.addEventListener('click', (e) => {
    const menu = $('agent-menu');
    if (!menu || menu.hidden) return;
    // 点菜单里的行会重绘 innerHTML，冒泡到这里时 e.target 已经脱离文档，
    // 光靠 contains 会误判成「点了外面」而关掉菜单。composedPath 是派发时算好的，不会失效。
    const path = (e.composedPath && e.composedPath()) || [];
    if (path.indexOf(menu) >= 0 || menu.contains(e.target)) return;
    closeAgentMenu();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeAgentMenu();
  });
  window.addEventListener('resize', closeAgentMenu);
  const refresh = $('agent-refresh');
  if (refresh) {
    refresh.onclick = async (e) => {
      e.stopPropagation();
      refresh.textContent = '扫描中…';
      const r = await bridge.agentsScan(true);
      refresh.textContent = '重新扫描';
      if (r && r.ok && Array.isArray(r.agents)) {
        state.agents = r.agents;
        const cur = agentById(state.agentId) || state.agents[0];
        if (cur) selectAgent(state.agentId || cur.id);
        renderAgentMenu();
      }
    };
  }
}

/* Agent 的兜底：后端线程如果死在半路，agentDone 永远不会来，
   界面就会一直「思考中」且发送键按不动。
   注意判的是「静默」不是「总时长」—— 一直在出步骤就说明它还活着，
   不能因为它跑了 3 分钟就判死（读大文件、转码本来就要几分钟）。 */
let agentWatch = null;
function startAgentWatch() {
  const t0 = Date.now();
  state._lastAgentAt = Date.now();
  if (agentWatch) clearInterval(agentWatch);
  agentWatch = setInterval(() => {
    if (!state.busy) { clearInterval(agentWatch); agentWatch = null; return; }
    const sec = Math.round((Date.now() - t0) / 1000);
    const quiet = Math.round((Date.now() - (state._lastAgentAt || t0)) / 1000);
    if (quiet >= 180) {
      clearInterval(agentWatch); agentWatch = null;
      state.busy = false;
      setSendStop(false);
      setAgentState('err', '连接断了');
      addMessage('ai', '这个 Agent 已经 3 分钟没有任何输出（不是慢，是断了）。再发一次，或者换个 Agent。', true);
      return;
    }
    /* 灯只写「思考中」：秒数在下面步骤条里跳，这里跟着跳会闪。
       真正卡死由上面的 180 秒静默判定处理。 */
    setAgentState('busy', '思考中');
  }, 1000);
}

async function sendMessage() {
  const input = $('input');
  const text = input.value.trim();
  if (!text || state.busy) return;
  if (!state.doc) { showEditor(); }
  input.value = '';
  addMessage('me', text);
  state.busy = true;
  // 忙的时候这个键变成「停」：用户点它必须真能停下，不能只亮着不动。
  setSendStop(true);
  setAgentState('busy', '思考中');
  beginRun();             // 步骤块在上，回答在下
  beginStream();          // 立刻给一个「正在思考」，别让人对着空白等
  startAgentWatch();
  const who = state.agentId || ($('agent-select') && $('agent-select').value) || '';
  const r = await bridge.agentSend(who, text);
  if (!r) {
    state.busy = false;
    setSendStop(false);
    setAgentState('err', '内核没连上');
    addMessage('ai', '没有连上剪辑内核。请用「启动RefCut.bat」打开软件，别直接开网页文件。');
  }
}

function setSendStop(on) {
  const btn = $('send');
  if (!btn) return;
  if (!btn.dataset.idleHtml) btn.dataset.idleHtml = btn.innerHTML;
  btn.classList.toggle('is-stop', !!on);
  btn.disabled = false;
  btn.title = on ? '停止这一轮' : '发送';
  btn.innerHTML = on
    ? '<span style="display:block;width:11px;height:11px;border-radius:2px;background:currentColor"></span>'
    : btn.dataset.idleHtml;
}

async function stopAgent() {
  if (!state.busy) return;
  runStatus('正在停下');
  setAgentState('busy', '正在停下');
  try { await bridge.agentCancel(); } catch (e) {}
  toast('已让它停手，这一轮的改动都还在，可以撤销');
}

const TOOL_LABEL = {
  read_project: '读取工程', read_timeline: '看时间线', read_script: '看台词稿',
  read_history: '看刚才改了什么', lint_check: '检查工程', read_view: '看当前画面',
  set_playhead: '定位到某一秒', read_captions: '看字幕',
  find_clips: '找片段', find_transcript: '找台词',
  transcribe: '转写台词', add_captions: '加字幕', clean_script: '清理台词',
  apply_script: '套用改稿', edit_item: '改片段', split_item: '切片段',
  move_clips: '移动片段', add_clips: '加片段', add_text: '加文字',
  add_music: '加配乐', analyze_mood: '判断情绪', detect_beats: '找节拍',
  detect_scene_cuts: '找镜头切换', inspect_asset: '看素材', inspect_item: '看片段',
  library: '查素材库', preview_frames: '生成预览帧', preview_timeline: '渲染预览',
  export: '导出', set_track: '改轨道', edit_track: '改轨道', add_marker: '打标记',
  close_gaps: '去空白', remove_assets: '清素材', undo: '撤销',
};

/* 外部 Agent（Codex / Claude / Kimi…）的工具标题是整条 shell 命令，
   直接画出来就是「Get-ChildItem C:\... -F」这种，人看不懂。
   这里只留「在干什么 + 对象」，像人报进度一样。 */
function _tail(p) {
  return String(p || '').replace(/^["']|["']$/g, '').replace(/[\\/]+$/, '')
    .split(/[\\/]/).pop() || '';
}

  // 判断这行到底是不是机器指令；是才翻译，人话原样保留
  const SHELLISH = /(?:^|\s)(?:cd|echo|printf|Get-|Set-|python|pythonw|node|npx|pip|ffmpeg|git|curl|Select-String|Get-Content|Get-ChildItem|dir|ls|cat|type)\b|[A-Za-z]:\\|TOOL\s*[:：]/i;

  function stepLabel(text, kind) {
    const s = String(text || '').trim();
    if (!s) return '执行工具';
    if (TOOL_LABEL[s]) return TOOL_LABEL[s];
    if (/^(?:工具|TOOL)$/i.test(s)) return '执行工具';
    if (SHELLISH.test(s)) return humanStep(s, kind);
    return s.replace(/\s+/g, ' ').slice(0, 60);
  }

function humanStep(raw, kind) {
  const s = String(raw || '').trim();
  if (!s) return '工具';
    // echo "TOOL: read_project {}" 这种壳层包装：只认里面的工具名
    const inner = s.match(/TOOL\s*[:：]\s*([A-Za-z_][\w-]*)/i);
    if (inner) return TOOL_LABEL[inner[1]] || ('执行 ' + inner[1]);
    if (/^(?:工具|TOOL)$/i.test(s)) return '执行工具';
    // 纯 echo / 打印类命令对用户没有信息量，直接归成一句人话
    if (/^(?:echo|printf)\b/i.test(s)) return '检查状态';
  if (TOOL_LABEL[s]) return TOOL_LABEL[s];
  // 「cd X; 真命令」只留最后一段
  const segs = s.split(';').map((x) => x.trim()).filter(Boolean);
  const cmd = segs.length ? segs[segs.length - 1] : s;
  let m;
  if ((m = cmd.match(/(?:^|\s)(?:Get-Content|cat|type|head|tail)\s+(?:-\w+\s+)*("[^"]+"|'[^']+'|\S+)/i)))
    return '读取 ' + _tail(m[1]);
  if (/^(?:Select-String|grep|rg|findstr)\b/i.test(cmd)) {
    m = cmd.match(/-Pattern\s+("[^"]+"|'[^']+'|\S+)/i) ||
        cmd.match(/(?:Select-String|grep|rg|findstr)\s+("[^"]+"|'[^']+'|\S+)/i);
    if (m) return '搜索 ' + String(m[1]).replace(/^["']|["']$/g, '').slice(0, 36);
    return '搜索代码';
  }
  if ((m = cmd.match(/(?:Get-ChildItem|dir|ls)\s+(?:-\w+\s+)*("[^"]+"|'[^']+'|\S+)/i)))
    return '查看目录 ' + _tail(m[1]);
  if ((m = cmd.match(/^(python|pythonw|py|node|npm|npx|pip|ffmpeg|git)\b/i))) {
    const rest = cmd.slice(m[0].length).trim().split(/\s+/).filter(Boolean);
    const arg = rest.find((x) => !x.startsWith('-') && /\.(py|pyw|js|mjs|cjs|bat|ps1|sh|mp4|mov|mkv)$/i.test(x));
    return '运行 ' + [m[1].toLowerCase(), arg ? _tail(arg) : ''].filter(Boolean).join(' ').slice(0, 36);
  }
  if (kind === 'read') return '读取 ' + _tail(s);
  if (kind === 'edit') return '修改 ' + _tail(s);
  if (kind === 'search') return '搜索 ' + s.slice(0, 36);
  if (kind === 'execute') return '执行 ' + cmd.replace(/\s+/g, ' ').slice(0, 40);
  return '执行 ' + cmd.replace(/\s+/g, ' ').slice(0, 40);
}

/* ─────────────────────── 标签 ─────────────────────── */

function bindTabs(barId, pages) {
  const bar = $(barId);
  bar.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-tab]');
    if (!b || !bar.contains(b)) return;
    const name = b.dataset.tab;
    for (const btn of bar.querySelectorAll('button[data-tab]')) {
      btn.classList.toggle('on', btn === b);
    }
    for (const [key, id] of Object.entries(pages)) {
      const page = $(id);
      if (key === name) page.removeAttribute('hidden');
      else page.setAttribute('hidden', '');
    }
    state.mediaTab = name;
    if (name === 'lib') renderLibrary();
  });
}

/* ─────────────────────── 顶栏 / 动作 ─────────────────────── */

/* ── 时间线设置：剪映同款（画幅 / 分辨率 / 帧率 / 工程名） ── */
function openTimelineSettings() {
  const d = state.doc;
  if (!d) return;
  $('ts-name').value = d.name || '';
  $('ts-w').value = d.width || 1920;
  $('ts-h').value = d.height || 1080;
  const fps = Math.round(d.fps || 30);
  let hit = false;
  document.querySelectorAll('#ts-fps .ts-fps-b').forEach((b) => {
    const on = +b.dataset.fps === fps;
    b.classList.toggle('on', on);
    if (on) hit = true;
  });
  syncRatioButtons();
  const hint = $('ts-hint');
  if (hint) hint.textContent = `当前时间线 ${d.width}×${d.height} · ${fps} FPS · 总长 ${fmtDur(duration())}`;
  openModal('tl-settings-modal');
}

function syncRatioButtons() {
  const w = +($('ts-w').value || 0);
  const h = +($('ts-h').value || 0);
  document.querySelectorAll('#ts-ratios .ts-ratio').forEach((b) => {
    b.classList.toggle('on', +b.dataset.w === w && +b.dataset.h === h);
  });
}

function bindTimelineSettings() {
  const modal = $('tl-settings-modal');
  if (!modal) return;
  document.querySelectorAll('#ts-ratios .ts-ratio').forEach((b) => {
    b.onclick = () => {
      $('ts-w').value = b.dataset.w;
      $('ts-h').value = b.dataset.h;
      syncRatioButtons();
    };
  });
  document.querySelectorAll('#ts-fps .ts-fps-b').forEach((b) => {
    b.onclick = () => {
      document.querySelectorAll('#ts-fps .ts-fps-b').forEach((x) => x.classList.toggle('on', x === b));
    };
  });
  ['ts-w', 'ts-h'].forEach((id) => {
    const el = $(id);
    if (el) el.oninput = syncRatioButtons;
  });
  const cancel = $('ts-cancel');
  if (cancel) cancel.onclick = () => closeModal('tl-settings-modal');
  const ok = $('ts-ok');
  if (ok) ok.onclick = async () => {
    const fpsBtn = document.querySelector('#ts-fps .ts-fps-b.on');
    const body = {
      op: 'project',
      name: $('ts-name').value.trim(),
      width: +($('ts-w').value || 0),
      height: +($('ts-h').value || 0),
      fps: fpsBtn ? +fpsBtn.dataset.fps : (state.doc.fps || 30),
    };
    const r = await bridge.op(body);
    if (r && r.ok) {
      applyDoc(r);
      closeModal('tl-settings-modal');
      toast(`时间线：${r.doc.width}×${r.doc.height} · ${Math.round(r.doc.fps)} FPS`);
    } else {
      toast((r && r.error) || '没应用上');
    }
  };
  // 点遮罩关掉
  modal.addEventListener('mousedown', (e) => {
    if (e.target === modal) closeModal('tl-settings-modal');
  });
}

/* ── 片段右键菜单：剪映同款（复制 / 删除 / 链接 / 分离音频 / 属性） ── */
function bindClipMenu() {
  const menu = $('clip-menu');
  const lanes = $('lanes');
  if (!menu || !lanes) return;

  const close = () => { menu.hidden = true; };
  const openAt = (x, y) => {
    menu.hidden = false;
    // 先显示再量尺寸，贴边时往里挪
    const r = menu.getBoundingClientRect();
    const left = Math.min(x, window.innerWidth - r.width - 8);
    const top = Math.min(y, window.innerHeight - r.height - 8);
    menu.style.left = Math.max(8, left) + 'px';
    menu.style.top = Math.max(8, top) + 'px';
  };

  lanes.addEventListener('contextmenu', (e) => {
    const el = e.target.closest('.clip');
    if (!el) {
      // 空白处右键：剪映式「清理画面之外的片段」——删了画面还剩的音效 / 字幕
      e.preventDefault();
      const n = orphanClips().length;
      menu.innerHTML = `
        <button data-cm="prune-outside"${n ? '' : ' disabled'}>清理画面之外的片段${n ? ` <span class="cm-key">${n}</span>` : ''}</button>
        <button data-cm="close-gaps">消除空隙</button>`;
      openAt(e.clientX, e.clientY);
      return;
    }
    e.preventDefault();
    const id = el.dataset.id;
    const c = allClips().find((x) => x.id === id);
    if (!c) return;
    if (!state.multi.includes(id)) state.multi = [id];
    state.selected = id;
    renderTimeline();
    const n = selectedClips().length;
    const isText = !!(state.doc.tracks.find((t) => t.id === c.track) || {}).kind === 'text';
    const hasAudio = c.track === 'V1' && (state.doc.assets[c.assetId] || {}).hasAudio;
    menu.innerHTML = `
      <button data-cm="duplicate">复制<span class="cm-key">Ctrl+D</span></button>
      <button data-cm="split">在播放头切开<span class="cm-key">S</span></button>
      <button data-cm="link">${c.link ? '取消链接' : `链接${n > 1 ? ` ${n} 段` : ''}`}<span class="cm-key">Ctrl+L</span></button>
      ${hasAudio ? '<button data-cm="detach">分离音频</button>' : ''}
      ${isText ? '<button data-cm="edit-text">改文字…</button>' : ''}
      <div class="cm-sep"></div>
      <button data-cm="props">属性…</button>
      <button data-cm="delete">删除<span class="cm-key">Del</span></button>`;
    openAt(e.clientX, e.clientY);
  });

  document.addEventListener('mousedown', (e) => {
    if (!menu.hidden && !menu.contains(e.target)) close();
  }, true);
  window.addEventListener('blur', close);
  lanes.addEventListener('scroll', close, true);

  menu.addEventListener('click', async (e) => {
    const b = e.target.closest('button[data-cm]');
    if (!b) return;
    const act = b.dataset.cm;
    close();
    if (act === 'prune-outside') return pruneOutsideMain();
    if (act === 'close-gaps') return closeGapsOn(state.selected ? (allClips().find((x) => x.id === state.selected) || {}).track : null);
    const ids = selectedClips().map((c) => c.id);
    if (!ids.length) return;
    if (act === 'duplicate') return duplicateSelected();
    if (act === 'delete') return deleteSelected();
    if (act === 'split') return splitAtPlayhead();
    if (act === 'link') return linkSelected();
    if (act === 'detach') return detachAudio(ids);
    if (act === 'edit-text') return editClipText(ids[0]);
    if (act === 'props') return showClipProps(ids[0]);
  });
}

/* 画面之外的孤儿段：起点 >= 主轨末端。删了画面还听得到声音，就是它们 */
function orphanClips() {
  const doc = state.doc;
  if (!doc || !doc.clips) return [];
  const main = (doc.tracks || []).find((t) => t.kind === 'video' && t.main)
    || (doc.tracks || []).find((t) => t.kind === 'video');
  if (!main) return [];
  let end = 0;
  for (const c of doc.clips) {
    if (c.track === main.id) end = Math.max(end, c.start + (c.duration || 0));
  }
  return doc.clips.filter((c) => c.track !== main.id && c.start >= end - 1e-6);
}

async function pruneOutsideMain() {
  const n = orphanClips().length;
  if (!n) { toast('没有画面之外的片段'); return; }
  const r = await bridge.op({ op: 'prune_outside' });
  if (r && r.ok) {
    state.selected = null; state.multi = [];
    applyDoc(r);
    const k = (r.removed && r.removed.length) || n;
    toast(`已清掉 ${k} 段画面之外的片段`);
  } else toast((r && r.error) || '清理失败');
}

async function closeGapsOn(track) {
  const r = await bridge.op({ op: 'close_gaps', track: track || undefined });
  if (r && r.ok) { applyDoc(r); toast('已消除空隙'); }
  else toast((r && r.error) || '操作失败');
}

/* 分离音频：主轨视频拆成「视频（静音）+ A1 上的一条独立音轨」，剪映的「分离音频」 */
async function detachAudio(ids) {
  const c = allClips().find((x) => x.id === ids[0]);
  if (!c) return;
  const r = await bridge.op({
    op: 'add_clip', track: 'A1', start: c.start,
    clip: { assetId: c.assetId, srcStart: c.srcStart, srcEnd: c.srcEnd, speed: c.speed || 1 },
  });
  if (!r || !r.ok) { toast((r && r.error) || '分离失败'); return; }
  const r2 = await bridge.op({ op: 'props', ids: [c.id], muted: true });
  if (r2 && r2.ok) { applyDoc(r2); toast('已把声音分到 A1'); }
  else toast('声音分离了，但静音没设上');
}

/* 改文字：剪映双击字幕直接改 */
async function editClipText(id) {
  const c = allClips().find((x) => x.id === id);
  if (!c) return;
  const next = window.prompt('改这句字幕（原话照写，不改写）', c.text || '');
  if (next == null) return;
  const r = await bridge.op({ op: 'props', ids: [id], text: next });
  if (r && r.ok) applyDoc(r);
}

/* 属性面板：位置 / 缩放 / 旋转 / 透明度 / 音量，外加关键帧。
   拖滑条先只改本地值和预览（不等后端），松手才落工程；
   工程数据始终是唯一事实来源，松手后 applyDoc 会把两边对齐。 */
const PM_DEFS = [
  { k: 'x', el: 'pm-x', out: 'pm-xv', label: '位置 X', fmt: (v) => Number(v).toFixed(2) },
  { k: 'y', el: 'pm-y', out: 'pm-yv', label: '位置 Y', fmt: (v) => Number(v).toFixed(2) },
  { k: 'scale', el: 'pm-scale', out: 'pm-scalev', label: '缩放', fmt: (v) => Number(v).toFixed(2) },
  { k: 'rotate', el: 'pm-rotate', out: 'pm-rotatev', label: '旋转', fmt: (v) => `${Math.round(v)}°` },
  { k: 'opacity', el: 'pm-opacity', out: 'pm-opacityv', label: '透明度', fmt: (v) => `${Math.round(v * 100)}%` },
  { k: 'volume', el: 'pm-volume', out: 'pm-volumev', label: '音量', fmt: (v) => `${Math.round(v * 100)}%` },
];
let pmId = null;

function pmClip() {
  return pmId ? allClips().find((c) => c.id === pmId) || null : null;
}

function pmPaintPreview() {
  try { syncVideo(state.playhead, state.playing); } catch (e) {}
  try { syncVideoLayers(state.playhead, state.playing).catch(() => {}); } catch (e) {}
  syncSubtitle();
  syncImageOverlay();
}

function pmSetLocal(k, v) {
  const c = pmClip();
  if (!c) return;
  c[k] = v;
  const pc = planClip(c.id);
  if (pc) pc[k] = v;
}

function pmFill() {
  const c = pmClip();
  if (!c) return;
  const pc = planClip(c.id) || c;
  for (const d of PM_DEFS) {
    const v = Number(pc[d.k] ?? c[d.k] ?? (d.k === 'x' || d.k === 'y' ? 0.5 : 1));
    const inp = $(d.el);
    const out = $(d.out);
    if (inp) inp.value = String(v);
    if (out) out.textContent = d.fmt(v);
  }
  const a = state.doc?.assets?.[c.assetId] || {};
  const kind = c.text ? '文字' : (a.kind === 'image' ? '图片 / 贴纸' : (a.kind === 'audio' ? '音频' : '视频'));
  $('pm-sub').textContent = `${c.track} · ${kind} · ${(c.duration || 0).toFixed(2)}s`;
}

function pmKfRows() {
  const c = pmClip();
  const box = $('pm-kf-rows');
  if (!c || !box) return;
  const kf = c.kf || {};
  box.innerHTML = PM_DEFS.map((d) => {
    const keys = (kf[d.k] || []).slice().sort((a, b) => a.t - b.t);
    const chips = keys.map((k, i) => `<button class="kf-chip" data-kf="${d.k}" data-i="${i}">`
      + `${Number(k.t).toFixed(2)}s · ${d.fmt(k.v)}<i>×</i></button>`).join('');
    return `<div class="kf-row"><span class="kf-name">${d.label}</span>`
      + `<button class="kf-add" data-add="${d.k}">＋ 记录</button>`
      + `<div class="kf-chips">${chips || '<span class="kf-none">无</span>'}</div></div>`;
  }).join('');
}

async function pmCommit(patch, quiet) {
  const c = pmClip();
  if (!c) return;
  const r = await bridge.op({ op: 'props', ids: [c.id], ...patch });
  if (r && r.ok) {
    applyDoc(r);
    pmFill();
    pmKfRows();
    if (!quiet) toast('已更新');
  } else if (r && r.error) toast(r.error);
}

function pmBind() {
  if (pmBind.done) return;
  pmBind.done = true;
  for (const d of PM_DEFS) {
    const inp = $(d.el);
    if (!inp) continue;
    inp.addEventListener('input', () => {
      const v = Number(inp.value);
      $(d.out).textContent = d.fmt(v);
      pmSetLocal(d.k, v);
      pmPaintPreview();
    });
    inp.addEventListener('change', () => {
      pmCommit({ [d.k]: Number(inp.value) }, true);
    });
  }
  $('pm-kf-rows').addEventListener('click', (e) => {
    const add = e.target.closest('[data-add]');
    if (add) {
      const c = pmClip();
      if (!c) return;
      const prop = add.dataset.add;
      const local = Math.max(0, state.playhead - c.start);
      const val = Number(c[prop] ?? 1);
      const kf = JSON.parse(JSON.stringify(c.kf || {}));
      const arr = kf[prop] || [];
      const i = arr.findIndex((k) => Math.abs(k.t - local) < 0.02);
      const item = { t: Math.round(local * 1000) / 1000, v: val, e: 'linear' };
      if (i >= 0) arr[i] = item; else arr.push(item);
      arr.sort((a, b) => a.t - b.t);
      kf[prop] = arr;
      pmCommit({ kf }, true);
      return;
    }
    const chip = e.target.closest('.kf-chip');
    if (!chip) return;
    const c = pmClip();
    if (!c) return;
    const prop = chip.dataset.kf;
    const idx = Number(chip.dataset.i);
    if (e.target.tagName === 'I') {
      const kf = JSON.parse(JSON.stringify(c.kf || {}));
      const arr = kf[prop] || [];
      arr.splice(idx, 1);
      if (arr.length) kf[prop] = arr; else delete kf[prop];
      pmCommit({ kf }, true);
      return;
    }
    const keys = ((c.kf || {})[prop] || []).slice().sort((a, b) => a.t - b.t);
    const k = keys[idx];
    if (k) seekTo(c.start + k.t);
  });
  $('pm-close').addEventListener('click', () => { $('props-modal').hidden = true; });
  $('pm-done').addEventListener('click', () => { $('props-modal').hidden = true; });
}

async function showClipProps(id) {
  const c = allClips().find((x) => x.id === id);
  if (!c) return;
  pmId = id;
  pmBind();
  if (!state.plan) await refreshComposePlan();
  pmFill();
  pmKfRows();
  $('pm-kf-at').textContent = `（当前 ${(Math.max(0, state.playhead - c.start)).toFixed(2)}s）`;
  $('props-modal').hidden = false;
}

function bindTop() {
  bindSplitters();
  bindTabs('media-tabs', { pool: 'tab-pool', lib: 'tab-lib', script: 'tab-script' });
  // 切到文字稿就把高亮对齐到当前播放头
  const scriptTab = document.querySelector('#media-tabs [data-tab="script"]');
  if (scriptTab) scriptTab.addEventListener('click', () => {
    if (state.tw) { state.tw.active = -1; syncTranscript(state.playhead); }
  });

  $('script-list').addEventListener('click', (e) => {
    const row = e.target.closest('.script-row');
    if (!row) return;
    const c = allClips().find((x) => x.id === row.dataset.id);
    if (!c) return;
    state.selected = c.id;
    renderTimeline();
    seekTo(c.start);
  });

  $('media-search').addEventListener('input', (e) => {
    state.search = e.target.value.trim().toLowerCase();
    renderMedia();
  });

  $('media-list').addEventListener('click', (e) => {
    const del = e.target.closest('[data-del]');
    if (del) {
      e.preventDefault();
      e.stopPropagation();
      deleteAssets([del.dataset.del]);
      return;
    }
    const row = e.target.closest('[data-asset]');
    if (!row) return;
    const id = row.dataset.asset;
    // Ctrl / Cmd 点 = 加选或减选；Shift 点 = 连选（和资源管理器一样）
    if (e.ctrlKey || e.metaKey) {
      const cur = state.assetMulti.slice();
      const i = cur.indexOf(id);
      if (i >= 0) cur.splice(i, 1); else cur.push(id);
      state.assetMulti = cur;
      state.assetId = cur.length ? cur[cur.length - 1] : null;
    } else if (e.shiftKey && state.assetId) {
      const order = assets().filter((a) => a.role !== 'reference').map((a) => a.id);
      const a = order.indexOf(state.assetId), b = order.indexOf(id);
      if (a >= 0 && b >= 0) {
        const [lo, hi] = a < b ? [a, b] : [b, a];
        state.assetMulti = order.slice(lo, hi + 1);
        state.assetId = id;
      } else {
        state.assetMulti = [id]; state.assetId = id;
      }
    } else {
      state.assetMulti = [id];
      state.assetId = id;
    }
    state.focusArea = 'media';
    renderMedia();
  });

  /* 媒体池右键：剪映同款——删除 / 在时间线选中引用它的片段 */
  const mediaMenu = $('media-menu');
  if (mediaMenu) {
    const mclose = () => { mediaMenu.hidden = true; };
    $('media-list').addEventListener('contextmenu', (e) => {
      const row = e.target.closest('[data-asset]');
      if (!row) return;
      e.preventDefault();
      const id = row.dataset.asset;
      if (!(state.assetMulti || []).includes(id)) {
        state.assetMulti = [id];
        state.assetId = id;
        renderMedia();
      }
      const n = selectedAssets().length;
      const a = state.doc.assets[id] || {};
      mediaMenu.innerHTML = `
        <button data-mm="add">加到时间线<span class="cm-key">双击</span></button>
        <button data-mm="locate">在时间线上定位</button>
        <button data-mm="copy">复制文件名</button>
        <div class="cm-sep"></div>
        <button data-mm="remove">从媒体池删除${n > 1 ? ` ${n} 条` : ''}<span class="cm-key">Del</span></button>`;
      mediaMenu.hidden = false;
      const r = mediaMenu.getBoundingClientRect();
      mediaMenu.style.left = Math.max(8, Math.min(e.clientX, window.innerWidth - r.width - 8)) + 'px';
      mediaMenu.style.top = Math.max(8, Math.min(e.clientY, window.innerHeight - r.height - 8)) + 'px';
      mediaMenu.dataset.for = id;
    });
    document.addEventListener('mousedown', (ev) => {
      if (!mediaMenu.hidden && !mediaMenu.contains(ev.target)) mclose();
    }, true);
    window.addEventListener('blur', mclose);
    mediaMenu.addEventListener('click', async (ev) => {
      const b = ev.target.closest('button[data-mm]');
      if (!b) return;
      const act = b.dataset.mm;
      const id = mediaMenu.dataset.for;
      mclose();
      const ids = selectedAssets();
      if (act === 'remove') return deleteAssets(ids);
      const a = state.doc.assets[id] || {};
      if (act === 'add') {
        const len = a.duration || 5;
        const track = a.kind === 'audio' ? 'A1' : 'V1';
        const r = await bridge.op({
          op: 'add_clip', track, start: state.playhead,
          clip: { assetId: id, srcStart: 0, srcEnd: len },
        });
        if (r && r.ok) { applyDoc(r); showEditor(); toast('已加到时间线'); }
        else if (r && r.error) toast(r.error);
      } else if (act === 'locate') {
        const c = allClips().find((x) => x.assetId === id);
        if (!c) { toast('这条素材还没放到时间线上'); return; }
        state.selected = c.id;
        state.multi = [c.id];
        renderTimeline();
        seekTo(c.start);
      } else if (act === 'copy') {
        try { await navigator.clipboard.writeText(a.name || ''); toast('文件名已复制'); }
        catch (err) { toast('复制不了'); }
      }
    });
  }

  $('media-list').addEventListener('dblclick', async (e) => {
    const row = e.target.closest('[data-asset]');
    if (!row) return;
    const a = state.doc.assets[row.dataset.asset];
    if (!a) return;
    const len = a.duration || 5;
    const track = a.kind === 'audio' ? 'A1' : 'V1';
    const r = await bridge.op({
      op: 'add_clip', track, start: state.playhead,
      clip: { assetId: a.id, srcStart: 0, srcEnd: len },
    });
    if (r && r.ok) { applyDoc(r); showEditor(); toast('已加到时间线'); }
    else if (r && r.error) toast(r.error);
  });

  // 文件菜单
  $('menubar').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-menu]');
    if (!b) return;
    const m = b.dataset.menu;
    if (m === 'file') $('menu-pop').hidden = !$('menu-pop').hidden;
    else if (m === 'edit') doUndo();
    else if (m === 'view') document.body.classList.toggle('rail-collapsed');
    else if (m === 'window') {
      const p = $('ai-panel');
      p.style.display = p.style.display === 'none' ? 'flex' : 'none';
      renderTimeline();
    } else if (m === 'help') showAbout();
  });

  $('menu-pop').addEventListener('click', async (e) => {
    const b = e.target.closest('button[data-act]');
    if (!b) return;
    $('menu-pop').hidden = true;
    const act = b.dataset.act;
    if (act === 'open') openProject();
    if (act === 'save') saveProject();
    if (act === 'export') exportVideo('high');
  if (act === 'export-original') exportVideo('original');
    if (act === 'project') exportProject();
  if (act === 'film-import') importFilm();
    if (act === 'jianying') exportJianying();
  if (act === 'jianying-import') importJianying();
  if (act === 'jianying-sync') syncJianying();
  if (act === 'fcpxml') exportNle('fcpxml');
  if (act === 'otio') exportNle('otio');
  if (act === 'xmeml') exportNle('xmeml');
  if (act === 'title') showTitleModal();
  });

  document.addEventListener('mousedown', (e) => {
    if (!$('menu-pop').hidden && !e.target.closest('#menu-pop') && !e.target.closest('#menubar')) {
      $('menu-pop').hidden = true;
    }
  });

  $('tm-cancel').onclick = () => closeModal('title-modal');
  $('tm-ok').onclick = () => doTitleRender();
  $('tm-text').addEventListener('keydown', (e) => { if (e.key === 'Enter') doTitleRender(); });

  $('nav-new').onclick = async () => {
    const r = await startNewProject();
    if (r) applyDoc(r, true);
    showEditor();
  };
  $('nav-projects').onclick = () => showScreen('projects');
  $('nav-assets').onclick = () => showScreen('assets');
  const navTasks = $('nav-tasks');
  if (navTasks) navTasks.onclick = () => showScreen('tasks');
  const navAgents = $('nav-agents');
  if (navAgents) navAgents.onclick = () => showScreen('connectors');
  const navSkills = $('nav-skills');
  if (navSkills) navSkills.onclick = () => showScreen('skills');
  const stab = $('skill-tabs');
  if (stab) stab.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-stab]');
    if (!b) return;
    for (const x of stab.querySelectorAll('button[data-stab]')) x.classList.toggle('on', x === b);
    state.skillTab = b.dataset.stab;
    renderSkillsPage();
  });
  const ssearch = $('skill-search');
  if (ssearch) ssearch.addEventListener('input', () => renderSkillsPage());
  const skClose = $('sk-close');
  if (skClose) skClose.onclick = closeSkill;
  const skRun = $('sk-run');
  if (skRun) skRun.onclick = runSkill;
  const skAgent = $('sk-agent');
  if (skAgent) skAgent.onclick = skillToAgent;
  const skModal = $('skill-modal');
  if (skModal) skModal.addEventListener('mousedown', (e) => {
    if (e.target === skModal) closeSkill();
  });
  const flClose = $('fl-close');
  if (flClose) flClose.onclick = () => closeModal('filler-modal');
  const flCancel = $('fl-cancel');
  if (flCancel) flCancel.onclick = () => closeModal('filler-modal');
  const flAll = $('fl-all');
  if (flAll) flAll.onclick = toggleFillerAll;
  const flApply = $('fl-apply');
  if (flApply) flApply.onclick = applyFillerCut;
  const flModal = $('filler-modal');
  if (flModal) flModal.addEventListener('mousedown', (e) => {
    if (e.target === flModal) closeModal('filler-modal');
  });
  const railAgents = $('rail-agents');
  if (railAgents) railAgents.onclick = openAgentModal;
  const railToggle = $('rail-toggle');
  if (railToggle) railToggle.onclick = () => document.body.classList.toggle('rail-collapsed');

  $('btn-newchat').onclick = () => {
    $('messages').innerHTML = '';
    const convName = $('ai-conv-name');
    if (convName) convName.textContent = '新对话';
    /* 工程开着的时候「新建对话」只是开一段新对话，不该退回首页那排
       「今天想创作什么」的模板卡——那是没工程时才有的东西。
       以前这里无条件显示 hero，点了新建就变成一块和工程无关的模板墙。 */
    const hero = $('ai-hero');
    if (state.doc) {
      if (hero) hero.style.display = 'none';
      addMessage('ai', '新对话。这个工程还在，直接说你要怎么改。');
    } else if (hero) {
      hero.style.display = 'flex';
    }
  };
  $('ai-conv').onclick = () => $('btn-newchat').click();

  $('btn-import').onclick = importMedia;
  $('btn-attach').onclick = importMedia;
  $('btn-ref').onclick = importRef;
  /* AI 剪辑：生成方案 → 应用。只动右侧这一条，不弹新窗口。 */
  const aiPlanBtn = $('btn-ai-plan');
  const firstVideoAsset = () => {
    const assets = (state.doc && state.doc.assets) || {};
    const id = Object.keys(assets).find((k) => /video|image/.test(assets[k].kind || ''));
    if (id) return id;
    return Object.keys(assets)[0] || '';
  };
  if (aiPlanBtn) aiPlanBtn.onclick = async () => {
    if (!bridge.ready) { toast('还在启动，稍等一下'); return; }
    const aid = firstVideoAsset();
    if (!aid) { toast('先导入视频'); return; }
    /* 时长留空 = 0 = 不预设，由 decide.build 按素材内容自动定。
       以前这里写死 90，是第 100 轮凭空加的默认值，用户从没要求过。 */
    const rawTarget = (($('ai-edit-target') || {}).value || '').trim();
    const target = rawTarget === '' ? 0 : Number(rawTarget);
    if (!Number.isFinite(target) || target < 0) { toast('时长要填正数，或留空自动'); return; }
    const style = ($('ai-edit-style') || {}).value || 'variety';
    aiPlanBtn.disabled = true;
    $('ai-edit-hint').textContent = target > 0
      ? `读理解结果…（目标 ${target} 秒）`
      : '读理解结果…（时长自动：按素材里真正有分量的内容定）';
    const r = await bridge.api.plan_edit(aid, target, style, '', true);
    if (!r || !r.ok) {
      aiPlanBtn.disabled = false;
      if (r && r.error) toast(r.error);
    }
    // 真正的结果从 RefCutUI.aiEditPlanDone 回来（那里会把按钮解禁）
  };
  const aiApplyBtn = $('btn-ai-apply');
  if (aiApplyBtn) aiApplyBtn.onclick = async () => {
    if (!bridge.ready) return;
    const planId = aiApplyBtn.dataset.planId || '';
    if (!planId) { toast('先生成方案'); return; }
    const replace = aiApplyBtn.dataset.confirmReplace === '1';
    aiApplyBtn.disabled = true;
    $('ai-edit-hint').textContent = '落时间线…';
    const r = await bridge.api.apply_ai_plan(planId, replace, replace);
    if (!r || !r.ok) {
      aiApplyBtn.disabled = false;
      const err = (r && r.error) || '';
      if (err) toast(err);
    }
  };
  // 「智能剪口播」只有一个入口：有文字稿就直接开勾选弹窗，没有就先转写
  $('btn-plan').onclick = () => {
    if (state.transcript && state.transcript.length) { openFillerModal(); return; }
    const bar = $('media-tabs');
    const tab = bar && bar.querySelector('[data-tab="script"]');
    if (tab) tab.click();
    const hint = $('asr-hint');
    if (hint) hint.textContent = '先转写，转完点「智能剪口播」';
    asrCardStart(state.assetName || '素材');
    bridge.transcribe(state.assetId || '');
  };
  $('dropzone').onclick = importMedia;
  $('btn-mic').onclick = () => toast('语音输入还没接');
  const btnTest = $('btn-test-agent');
  if (btnTest) btnTest.onclick = () => {
    const who = $('agent-select') ? $('agent-select').value : '';
    if (!who) { toast('没检测到 Agent'); return; }
    bridge.testAgent(who);
  };
  const btnAnalyze = $('btn-analyze');
  if (btnAnalyze) btnAnalyze.onclick = () => {
    const hint = $('asr-hint');
    if (hint) hint.textContent = '准备中……';
    const a = Object.values((state.doc && state.doc.assets) || {})
      .find((x) => x.id === state.assetId) ||
      Object.values((state.doc && state.doc.assets) || {}).find((x) => x.hasAudio);
    asrCardStart(a ? a.name : '素材');
    bridge.transcribe(state.assetId || '');
  };
  const asrCancel = $('asr-cancel');
  if (asrCancel) asrCancel.onclick = async () => {
    await bridge.cancelTranscribe();
    asrCardEnd();
    const hint = $('asr-hint');
    if (hint) hint.textContent = '已取消';
    toast('转录已取消');
  };

  $('btn-export').onclick = exportVideo;
  $('btn-undo').onclick = doUndo;
  $('btn-redo').onclick = doRedo;
  const back = $('btn-back');
  if (back) back.onclick = () => showScreen('projects');

  $('btn-panel').onclick = () => {
    const p = $('ai-panel');
    p.style.display = p.style.display === 'none' ? 'flex' : 'none';
    renderTimeline();
  };
  $('tl-close').onclick = () => {
    const tl = $('timeline');
    tl.style.display = tl.style.display === 'none' ? 'flex' : 'none';
    renderTimeline();
  };
  const tlTransition = $('tl-transition');
  if (tlTransition) tlTransition.onclick = () => {
    const tab = document.querySelector('#media-tabs [data-tab="lib"]');
    if (tab) tab.click();
    libTab = 'transition';
    document.querySelectorAll('.lib-tab').forEach((b) => {
      b.classList.toggle('on', b.dataset.lib === 'transition');
    });
    renderLibrary();
  };
  document.querySelectorAll('.lib-tab').forEach((b) => {
    b.onclick = () => {
      libTab = b.dataset.lib;
      document.querySelectorAll('.lib-tab').forEach((x) => {
        x.classList.toggle('on', x === b);
      });
      renderLibrary();
    };
  });
  const libDurEl = $('lib-dur');
  if (libDurEl) {
    let durTimer = 0;
    libDurEl.oninput = () => {
      const val = $('lib-dur-val');
      const d = +libDurEl.value / 100;
      if (val) val.textContent = d.toFixed(2) + 's';
      clearTimeout(durTimer);
      durTimer = setTimeout(async () => {
        const sel = selectedClips();
        if (!sel.length) return;
        const r = await bridge.op({
          op: 'props', ids: sel.map((c) => c.id), transitionDuration: d,
        });
        if (r && r.ok) applyDoc(r);
      }, 80);
    };
  }
  const libAmt = $('lib-amount');
  if (libAmt) {
    let amtTimer = 0;
    libAmt.oninput = () => {
      const v = $('lib-amount-val');
      if (v) v.textContent = libAmt.value + '%';
      // 拖动时按 80ms 节流：之前每动一格就打一次 IPC，而且回来没有 applyDoc，
      // 结果滑条看着在动、画面和数值其实没跟上。
      clearTimeout(amtTimer);
      amtTimer = setTimeout(async () => {
        const sel = selectedClips();
        if (!sel.length) return;
        const key = libTab === 'filter' ? 'filterAmount' : 'effectAmount';
        const r = await bridge.op({
          op: 'props', ids: sel.map((c) => c.id), [key]: +libAmt.value / 100,
        });
        if (r && r.ok) applyDoc(r);
      }, 80);
    };
  }
  const tlFull = $('tl-full');
  if (tlFull) tlFull.onclick = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else document.documentElement.requestFullscreen();
  };
  const tlSettings = $('tl-settings');
  if (tlSettings) tlSettings.onclick = openTimelineSettings;
  const tlExport = $('tl-export');
  if (tlExport) tlExport.onclick = exportVideo;

  /* 时间线设置（剪映的「时间线设置」）：画幅 / 分辨率 / 帧率 / 工程名 */
  bindTimelineSettings();

  /* 片段右键菜单（剪映同款）：复制 / 删除 / 链接 / 分离音频 / 属性 */
  bindClipMenu();

  $('send').onclick = () => (state.busy ? stopAgent() : sendMessage());
  $('input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); }
  });

  // AI 面板里的快捷入口
  renderAiHero();
  const aiMore = $('ai-more');
  if (aiMore) aiMore.onclick = () => { state.aiMore = !state.aiMore; renderAiHero(); };
}

function renderAiHero() {
  const box = $('ai-chips');
  if (!box) return;
  const items = state.aiMore ? AI_HERO_CARDS : AI_HERO_CARDS.slice(0, 8);
  box.innerHTML = items.map((c) => `
    <button class="ai-chip" data-prompt="${escAttr(c.prompt)}">
      <span class="ai-chip-thumb ${c.tone}"></span>
      <span class="ai-chip-name">${esc(c.name)}</span>
      ${c.badge ? `<span class="ai-chip-badge">${esc(c.badge)}</span>` : ''}
    </button>`).join('');
  box.querySelectorAll('.ai-chip').forEach((el) => {
    el.onclick = () => {
      const input = $('input');
      input.value = el.dataset.prompt || '';
      input.focus();
    };
  });
  const more = $('ai-more');
  if (more) more.textContent = state.aiMore ? '收起 ‹' : '更多 ›';
}


/* 刚导入、时间线还空着，就把第一个素材整段放上去，
   这样用户点完导入能立刻在预览和时间线上看到东西。 */
async function ensureOnTimeline() {
  if (!state.doc || (state.doc.clips || []).length) return;
  const a = Object.values(state.doc.assets || {}).find(
    (x) => x.role !== 'reference' && ['video', 'audio', 'image'].includes(x.kind));
  if (!a) return;
  const track = a.kind === 'audio' ? 'A1' : 'V1';
  const r = await bridge.op({
    op: 'add_clip', track, start: 0,
    clip: { assetId: a.id, srcStart: 0, srcEnd: a.duration || 5 },
  });
  if (r && r.ok) applyDoc(r);
}

async function importMedia() {
  if (!bridge.ready) { toast('内核没连上，请用启动RefCut.bat打开'); return; }
  const r = await bridge.pickMedia();
  if (!r) return;
  if (r.ok === false) { toast(r.error || '导入失败'); return; }
  applyDoc(r);
  showEditor();
  await ensureOnTimeline();
  toast('素材已导入');
  autoTranscribe();
}

async function importRef() {
  const r = await bridge.pickRef();
  if (!r) return;
  state.ref = r;
  const d = await bridge.docState();
  if (d) applyDoc(d);
  showEditor();
  toast('参考视频已分析');
}

async function generate() {
  if (!state.ref && !(state.doc?.assets && Object.keys(state.doc.assets).length)) {
    toast('先导入参考视频和素材');
    return;
  }
  state.busy = true;
  showEditor();
  progress(20);
  toast('正在剪……');
  const r = await bridge.generate('cut');
  if (!r || r.ok === false) {
    idle();
    toast((r && r.error) || '生成失败');
  }
}

function idle() {
  state.busy = false;
  progress(0);
  $('send').disabled = false;
}

function refreshButtons() {
  const has = !!(state.doc && state.doc.clips && state.doc.clips.length);
  const hasMedia = !!(state.doc && Object.keys(state.doc.assets || {}).length);
  $('btn-export').disabled = !has;
  $('btn-undo').disabled = !(state.doc && state.doc.revision > 0);
  // 有素材就能生成，不需要参考视频
  const plan = $('btn-plan');
  if (plan) {
    plan.disabled = !hasMedia;
    updateFillerBtn();
  }
}

/* ─────────────────────── 文档进出 ─────────────────────── */

/* 文档落地的唯一出口。
   以前 boot() 里裸写 state.doc + renderMedia()，不重建时间轴：
   空工程从这条路进来就是「媒体池空、时间轴上还挂着上一个工程的片段」。
   现在所有换 doc 的路径（新建 / 打开 / 导入 / Agent 回写 / 启动）都走这里。 */
function syncDocView(payload, opts) {
  if (!payload || !payload.doc) return;
  const o = opts || {};
  state.doc = payload.doc;
  state.fps = payload.doc.fps || state.fps || 30;
  /* 换工程时缩略图缓存要重问一次：ensureThumbs 是全量一次性的，
     上一个工程问过就把 _thumbAsked 留在 true，新工程的素材就永远没有
     缩略图 —— 媒体池是灰块、贴纸预览是破图。 */
  const lacksThumb = Object.keys(payload.doc.assets || {}).some(
    (id) => !state.thumbs[id] && !((payload.doc.assets || {})[id] || {}).thumb);
  if (lacksThumb) {
    state._thumbAsked = false;
    imgKey = '';
  }
  const title = payload.name || state.doc.name || "未命名项目";
  $("project-title").textContent = title;
  const convName = $("ai-conv-name");
  if (convName) convName.textContent = title;
  $("tl-fps").textContent = `${Math.round(state.fps)} FPS`;

  if (o.enter !== false) showEditor();
  renderMedia();
  fitTimelineToTracks();
  /* 打开工程就整条铺满（剪映的「适配」）：不复用上一个工程的缩放，
     否则 20 秒的片子会缩在时间轴最左边一截。 */
  setTimeout(() => { try { $('tl-fit').click(); } catch (e) {} }, 60);
  renderTimeline();
  updatePlayhead();
  updateTransport();
  syncSubtitle();
  syncPreviewFx();
  syncImageOverlay();
  updateClipInfo();
  refreshButtons();
  refreshComposePlan();
  // 第一帧必须画出来，否则导入后是一片空白
  soon(() => {
    syncVideo(state.playhead, false).catch(() => {});
    syncVideoLayers(state.playhead, false).catch(() => {});
  });
  if (o.reset) seekTo(0);
}

function applyDoc(payload, reset) {
  if (!payload || !payload.doc) return;
  const first = !state.doc;
  // 进工作台后，AI 面板不该再显示首页的「今天想创作什么」
  const hero = $('ai-hero');
  if (hero) hero.style.display = 'none';
  /* 以前只有「第一次进工程」才打招呼。重开工程 / 切项目时 messages 被清空过，
     面板就整块空白——用户看到的就是「AI 那一栏什么都没有」。
     现在只要面板是空的就补一句，永远不留白板。 */
  if (!$('messages').children.length) {
    addMessage('ai', '工程已经打开。\n你可以直接说：\n  · 把精彩的部分挑出来放前面\n  · 删掉中间拖沓的十秒\n  · 这段再紧凑一点');
  }
  if (reset || first) {
    state.playhead = 0;
    state.selected = null;
    state.assetMulti = [];
    state.focusArea = '';
    state.strips = {};
    state.peaks = {};
    state.urls = {};
    state.stripAsked = {};
    state.peakAsked = {};
    for (const id of ['srcvid', 'srcvid2']) {
      const v = videoById(id);
      if (v) { v.removeAttribute('src'); v.dataset.asset = ''; v.dataset.clip = ''; v.style.display = 'none'; }
    }
    /* 换工程时把上一份的叠加视频层 / 混音元素全部拆掉：
       旧 <video> 留着会继续缓冲、继续解码，几份工程来回切就攒一堆。 */
    for (const [, pool] of vlayPools) {
      for (const el of [pool.a, pool.b]) {
        try { el.pause(); } catch (e) {}
        el.remove();
      }
    }
    vlayPools.clear();
    for (const [id, el] of Array.from(audioEls)) {
      try { el.pause(); } catch (e) {}
      el.remove();
      audioEls.delete(id);
    }
    subKey = ''; imgKey = '';
    vidActive = 'srcvid';
    videoBroken = false; videoFails = 0;
    /* 换工程必须把上一份台词清掉。
       以前这段重置了什么都有，唯独没有 transcript —— 新建/打开另一个项目，
       文字稿页还挂着上一个项目的台词，看着就像「删了内容字幕还在」。
       这里连 _twTry 一起归零，后面那次补拉才真的会去拉新工程的台词。 */
    state.transcript = [];
    state.tw = null;
    state.filler = null;
    state._twTry = 0;
    renderTranscript([]);
  }
  if (payload.canUndo === false && (payload.doc.revision || 0) === 0) state.selected = null;
  syncDocView(payload, { reset: reset || first, enter: true });
  idle();
  // 文档可能比界面晚一步到：没台词就补拉一次，别让文字稿页空着
  if (!state.transcript || !state.transcript.length) {
    state._twTry = (state._twTry || 0) + 1;
    if (state._twTry <= 3) setTimeout(loadTranscript, 150 * state._twTry);
  }
  warmProxies();
}

/* 打开工程/导入素材后，后台把视频都转一份 720p 代理；转好会推 onProxy 回来。 */
async function warmProxies() {
  const assets = (state.doc && state.doc.assets) || {};
  for (const [id, a] of Object.entries(assets)) {
    if (!a || a.kind === 'audio' || !a.path) continue;
    if (state.proxy[id]) continue;
    let r = null;
    try { r = await bridge.proxyUrl(id); } catch (e) { r = null; }
    if (r && r.ok && r.ready && r.url) state.proxy[id] = r.url;
  }
}

/* 新建项目：内核落盘 + 首页立刻出现卡片。

   以前新建完返回首页，项目就没了 —— 前端只认 localStorage 里的「最近」，
   而后端新建时既不写文件也不登记，两边都没有痕迹。
   现在内核会立刻写出 projects/新项目 时:分.refcut，这里拿到 path 就登记卡片。 */
async function startNewProject() {
  const r = await bridge.newProject();
  if (r && r.path) addRecent(r.name || '新项目', r.path);
  return r;
}

async function saveProject() {
  const r = await bridge.saveProject();
  if (!r) { toast('还没时间线'); return; }
  if (r.doc) {
    applyDoc(r);
    addRecent(r.name, r.path);
    toast('工程已保存');
  }
}

async function openProject() {
  const r = await bridge.openProject();
  if (!r) return;
  applyDoc(r, true);
  if (r.path) addRecent(r.name, r.path);
  toast('工程已打开');
}

async function openPath(path) {
  const r = await bridge.openPath(path);
  if (!r) return;
  applyDoc(r, true);
  if (r.path) addRecent(r.name || (path.split(/[\\/]/).pop() || '').replace(/\.refcut$/, ''), path);
  toast('工程已打开');
}

async function exportVideo(quality) {
  const q = quality || 'high';
  toast(q === 'original' ? '正在按原画质导出（会慢一些）……' : '正在导出……');
  progress(5);
  const r = await bridge.exportVideo(q);
  if (!r) { progress(0); toast('已取消'); return; }
  if (r.ok === false) { progress(0); toast(r.error || '导出失败'); }
}

async function exportProject() {
  const r = await bridge.exportProject();
  if (!r) { toast('已取消'); return; }
  if (r.ok) toast(`工程已导出：${r.clips} 段画面` +
    (r.audio ? ` · ${r.audio} 段声音` : '') +
    (r.text_skipped ? ` · ${r.text_skipped} 句字幕没进网页` : '') +
    ` → film.html（改完可以用「导入网页工程」读回来）`, 6000);
  else toast('导出失败：' + (r.error || ''));
}

async function exportJianying() {
  if (!state.doc || !(state.doc.clips || []).length) { toast('时间线是空的'); return; }
  toast('正在写剪映草稿……');
  const r = await bridge.exportJianying(true);
  if (!r) { toast('已取消'); return; }
  if (!r.ok) { toast('导出失败：' + (r.error || '')); return; }
  toast(r.registered
    ? `剪映草稿已生成并登记：${r.clips} 段 · 打开剪映就能看到「${state.doc.name || 'RefCut草稿'}」`
    : `剪映草稿已生成：${r.path}（未登记：${r.register_error || '未装剪映'}）`);
}

async function importFilm(path) {
  toast('读网页工程……');
  const r = await bridge.importFilm(path || '');
  if (!r) { toast('已取消'); return; }
  if (!r.ok) { toast('导入失败：' + (r.error || '')); return; }
  applyDoc(r, true);
  toast('网页工程已读回：' + r.imported + ' 段画面' +
        (r.audio ? ' · ' + r.audio + ' 段声音' : '') +
        (r.pages ? ' · ' + r.pages + ' 个动效页没导入' : ''));
}

async function exportNle(kind) {
  if (!state.doc || !(state.doc.clips || []).length) { toast('时间线是空的'); return; }
  const map = {
    fcpxml: { label: 'FCPXML', hint: '达芬奇 / Final Cut / Premiere' },
    otio:   { label: 'OTIO',   hint: '达芬奇 / 支持 OTIO 的工具' },
    xmeml:  { label: 'Premiere XML', hint: 'Premiere / 达芬奇旧版' },
  };
  const m = map[kind] || { label: kind, hint: '' };
  toast('正在写 ' + m.label + '……');
  const r = kind === 'fcpxml' ? await bridge.exportFcpxml()
          : kind === 'otio' ? await bridge.exportOtio()
          : await bridge.exportXmeml();
  if (!r) { toast('已取消'); return; }
  if (!r.ok) { toast('导出失败：' + (r.error || '')); return; }
  toast(`${m.label} 已生成（${m.hint}）：${r.clips} 段 · ${(r.duration || 0).toFixed(1)} 秒`);
}

async function syncJianying(path) {
  if (!state.doc || !(state.doc.clips || []).length) {
    toast('先打开一个已经有片段的项目，再同步');
    return;
  }
  toast('读剪映草稿……');
  const r = await bridge.syncJianying(path || '');
  if (!r) { toast('已取消'); return; }
  if (!r.ok) {
    if (r.encrypted) toast('这份草稿被剪映加密了：在剪映里另存一份新草稿再同步');
    else toast('同步失败：' + (r.error || ''));
    return;
  }
  applyDoc(r, true);
  const s = `已同步：新增 ${r.added || 0} 段 · 删掉 ${r.removed || 0} 段 · 现在共 ${r.clips || 0} 段`;
  toast(r.transitions_skipped
    ? s + `（${r.transitions_skipped} 个转场/特效暂不支持，跳过了）`
    : s);
}

async function importJianying(path) {
  if (!path) toast('选一个剪映草稿文件夹');
  const r = await bridge.importJianying(path);
  if (!r) { toast('已取消'); return; }
  if (!r.ok) { toast('导入失败：' + (r.error || '')); return; }
  applyDoc(r, true);
  toast(`剪映草稿已导入：${r.imported} 段` + (r.skipped ? ` · 跳过 ${r.skipped}` : ''));
}

/* ─────────────────────── 标题动画（HyperFrames） ─────────────────────── */

async function showTitleModal() {
  if (!state.doc) { toast('先打开一个项目'); return; }
  let st = null;
  try { st = await bridge.hfStatus(); } catch (e) { st = null; }
  const hint = $('tm-hint');
  if (st && st.ok) {
    hint.textContent = '本机渲染，第一次大约 10 秒；生成后直接放到「标题」轨。';
  } else {
    hint.textContent = '动效引擎还没就绪：' + ((st && st.why) || '找不到 HyperFrames') + '。装好后重开软件就行。';
  }
  if (!$('tm-text').value) {
    $('tm-text').value = (state.doc.name && state.doc.name !== '未命名项目') ? state.doc.name : '';
  }
  openModal('title-modal');
  setTimeout(() => $('tm-text').focus(), 60);
}

async function doTitleRender() {
  const text = ($('tm-text').value || '').trim();
  if (!text) { toast('先写一句标题'); $('tm-text').focus(); return; }
  const sub = ($('tm-sub').value || '').trim();
  let sec = parseFloat($('tm-sec').value) || 3;
  sec = Math.max(1, Math.min(20, sec));
  closeModal('title-modal');
  toast('正在渲染标题动画，大概十几秒……', 60000);
  const r = await bridge.renderTitle(text, sub, sec, '', state.playhead || 0);
  if (!r) { toast('已取消'); return; }
  if (!r.ok) { toast('没渲染出来：' + (r.error || '')); return; }
  applyDoc(r, true);
  toast('标题动画已经放到时间线 · ' + sec.toFixed(1) + ' 秒');
}

/* ─────────────────────── 素材库 ─────────────────────── */

let libData = null;
let libTab = 'transition';

async function renderLibrary(force) {
  const grid = $('lib-grid');
  if (!grid) return;
  if (!libData || force) {
    try { libData = await bridge.library(); } catch (e) { libData = null; }
  }
  if (!libData || !libData.ok) {
    grid.innerHTML = '<div class="empty"><div class="empty-sub">素材库没加载上</div></div>';
    return;
  }
  const items = libData[libTab + 's'] || [];
  const sel = selectedClips();
  const first = sel[0] || null;
  const hint = $('lib-hint');
  if (hint) {
    hint.textContent = sel.length
      ? (libTab === 'transition'
        ? '点一个转场就挂在选中片段的切口上（和上一段交叉）'
        : `选中了 ${sel.length} 段，点一项就应用`)
      : '先在时间线上选中片段，再点这里的素材。';
  }
  const curVal = libTab === 'transition'
    ? (first ? (first.transitionIn || 'cut') : '')
    : libTab === 'filter'
      ? (first ? (first.filter || 'none') : '')
      : (first ? (first.effect || 'none') : '');

  // 剪映的素材库是按组排的：组名做小标题，组内横排卡片
  const groups = new Map();
  items.forEach((it) => {
    const g = it.group || '其它';
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(it);
  });
  let html = '';
  groups.forEach((arr, g) => {
    html += `<div class="lib-sec"><div class="lib-sec-h">${esc(g)}</div><div class="lib-row">`;
    html += arr.map((it) => {
      const on = curVal === it.id;
      const badge = it.dur ? `<span class="lib-dur">${(+it.dur).toFixed(2)}s</span>` : '';
      return `<button class="lib-card${on ? ' on' : ''}" data-lib-id="${escAttr(it.id)}" data-g="${escAttr(it.group || '')}" title="${escAttr(it.desc || '')}">
        <span class="lib-thumb lib-${escAttr(it.id)}">${badge}</span>
        <span class="lib-name">${esc(it.name)}</span>
      </button>`;
    }).join('');
    html += '</div></div>';
  });
  grid.innerHTML = html;
  const foot = $('lib-foot');
  if (foot) foot.hidden = false;
  const durRow = $('lib-dur-row');
  const amtRow = $('lib-amt-row');
  if (durRow) durRow.hidden = libTab !== 'transition';
  if (amtRow) amtRow.hidden = libTab === 'transition';
  if (libTab === 'transition') {
    const d = (first && first.transitionDuration) || 0.5;
    const inp = $('lib-dur');
    const val = $('lib-dur-val');
    if (inp) inp.value = Math.round(d * 100);
    if (val) val.textContent = (+d).toFixed(2) + 's';
  }
  grid.querySelectorAll('.lib-card').forEach((el) => {
    el.onclick = () => applyLibrary(el.dataset.libId);
  });
}

async function applyLibrary(id) {
  const sel = selectedClips();
  if (!sel.length) { toast('先在时间线上选中片段'); return; }
  const ids = sel.map((c) => c.id);
  let props = {};
  if (libTab === 'transition') {
    const it = (libData.transitions || []).find((x) => x.id === id) || {};
    props = { transitionIn: id, transitionDuration: it.dur || 0 };
  } else if (libTab === 'filter') {
    const amt = +($('lib-amount')?.value || 100) / 100;
    props = { filter: id, filterAmount: amt };
  } else {
    const amt = +($('lib-amount')?.value || 100) / 100;
    props = { effect: id, effectAmount: amt };
  }
  const r = await bridge.op({ op: 'props', ids, ...props });
  if (r && r.ok) {
    applyDoc(r);
    renderLibrary();
    toast('已应用');
  } else {
    toast('没应用上：' + ((r && r.error) || ''));
  }
}

function selectedClips() {
  const want = new Set(state.multi);
  if (state.selected) want.add(state.selected);
  if (!want.size) return [];
  return allClips().filter((c) => want.has(c.id));
}

/* ─────────────────────── 启动 ─────────────────────── */

async function boot() {
  // 读回上次的预览静音偏好；没有记录就保持默认静音（AI 操作不出声优先）
  try {
    const saved = localStorage.getItem('refcut.preview-muted');
    state.muted = saved === null ? true : saved === '1';
  } catch (e) {}
  // 页面一起来就把所有媒体元素压静音，不等第一段素材加载
  try { applyMuteNow(); } catch (e) {}
  const v = videoEl();
  if (v) v.addEventListener('error', () => {
    // 地址失效 / 端口变了 / token 过期都会走到这里。以前一次就永久 videoBroken，
    // 之后全靠 Python 抽帧，画面还在动但声音永远没了。改成计数 + 清缓存重取。
    videoFails++;
    const aid = v.dataset.asset;
    if (aid) { delete state.urls[aid]; v.dataset.asset = ''; }
    if (videoFails >= 3) videoBroken = true;
  });
  // 面板拖动 / 窗口缩放后叠加层要重新贴合视频矩形
  window.addEventListener('resize', () => {
    invalidateStage();
    imgKey = '';
    subKey = '';
    soon(layoutStage);
    soon(syncImageOverlay);
    soon(syncSubtitle);
    soon(() => syncVideoLayers(state.playhead, state.playing).catch(() => {}));
  });
  if (window.ResizeObserver) {
    const vp = $('viewport');
    if (vp) new ResizeObserver(() => {
      invalidateStage();
      imgKey = '';
      subKey = '';
      soon(layoutStage);
      soon(syncImageOverlay);
      soon(syncSubtitle);
      soon(() => syncVideoLayers(state.playhead, state.playing).catch(() => {}));
    }).observe(vp);
  }
  const v0 = $('srcvid');
  if (v0) v0.addEventListener('loadedmetadata', () => { invalidateStage(); soon(layoutStage); });
  initAsrEngine();
  loadRecent();
  syncDiskProjects();
  loadAssets();
  renderRecent();
  renderHomeChips();
  renderHomeSections();
  updateHomeSend();
  bindTop();
  bindPages();
  bindHome();
  installNavGuard();
  bindDrop();
  initTimeline();
  renderTimeline();
  updateTransport();

  // 等 pywebview 把 Python 方法挂上来，再去问 Agent 和工程
  const linked = await bridge.wait(4000);
  if (!linked) {
    setAgentState('err', '内核没连上');
    showHome();
    return;
  }
  /* 桥刚连上：启动时那几屏是拿不到后端的（缩略图、磁盘工程列表都空）。
     把启动期间的失败缓存清掉再画一遍，用户才不会看到一屏永远填不满的空卡。 */
  refreshAfterBridge();
  await initAgents();
  bindModals();
  await checkRecovery();

  // 启动永远落在首页。空工程只在后台备好，等用户点「新建」或打开项目再进工作台。
  const r = await bridge.docState();
  if (r && r.doc) {
    // 只登记文档，不画任何面板：启动永远落首页。
    // 这里若顺手 renderMedia() 而不 renderTimeline()，就是「空池 + 旧时间轴」混叠的来源。
    state.doc = r.doc;
    state.fps = r.doc.fps || state.fps || 30;
    refreshButtons();
  }
  // 上次的台词，直接恢复
  loadTranscript();
  showHome();
}

/* 桥就绪后的补画：只重画「依赖后端」的部分，不动用户已经打开的时间线。 */
function refreshAfterBridge() {
  for (const k of Object.keys(_thumbCache)) {
    if (!_thumbCache[k]) delete _thumbCache[k];
  }
  try { syncDiskProjects(); } catch (e) {}
  try { renderRecent(); } catch (e) {}
  try { renderHomeSections(); } catch (e) {}
  try { renderProjectsPage(); } catch (e) {}
}

/* Agent 通过 MCP 提交的操作，靠这个轮询落到界面上 */
let _mcpTimer = null;
let _mcpSeen = new Set();
function startMcpPoll() {
  if (_mcpTimer) return;
  _mcpTimer = setInterval(async () => {
    const r = await bridge.pollMcp();
    if (r && r.applied > 0) {
      toast(`AI 改了 ${r.applied} 处`);
      const st = await bridge.docState();
      if (st && st.doc) applyDoc(st);
    }
    if (r && Array.isArray(r.results)) {
      for (const it of r.results) {
        const key = it && (it.id || JSON.stringify(it).slice(0, 90));
        if (!key || _mcpSeen.has(key)) continue;
        _mcpSeen.add(key);
        if (window.CursorFX && it.name) {
          const t = it.targets || {};
          window.CursorFX.begin();
          /* 外部 Agent 也走「先飞过去、再贴真实结果」，不是凭空蹦一个标签 */
          window.CursorFX.tool(Object.assign({ name: it.name, from: cursorFrom({ name: it.name }) }, t));
          window.CursorFX.result(Object.assign({
            name: it.name, ok: it.ok !== false,
            brief: (it.result && (it.result.text || it.result.error)) || it.error || '',
            ids: t.ids || [], at: t.at, track: t.track,
            from: cursorFrom({ name: it.name }),
          }, t));
          /* 外部 Agent 没有收尾事件：安静 2.4 秒后自己退场 */
          clearTimeout(window._mcpFxTimer);
          window._mcpFxTimer = setTimeout(() => window.CursorFX.done(), 2400);
        }
        if (it.ok === false) toast('AI 操作失败：' + (it.error || '未知错误'));
      }
      if (_mcpSeen.size > 200) _mcpSeen = new Set(Array.from(_mcpSeen).slice(-100));
    }
  }, 1500);
}

window.addEventListener('DOMContentLoaded', () => {
  boot();
  bindStickScroll();
  setTimeout(startMcpPoll, 3000);
  // 让 Agent 知道用户正看着哪一帧：一秒报一次，只报标量。
  setInterval(() => {
    if (!state.doc) return;
    try {
      const pr = bridge.reportUi({
        playhead: state.playhead || 0,
        muted: !!state.muted,
        previewReady: !!state.doc,
      });
      if (pr && pr.catch) pr.catch(() => {});
    } catch (e) {}
  }, 1200);
});

/* 转写引擎：剪映那种「一个下拉换模型」，选中没装的模型自动下 */
async function initAsrEngine() {
  const sel = $('asr-engine');
  if (!sel) return;
  let inst = {};
  try {
    const r = await bridge.asrEngine();
    if (r && r.ok) {
      sel.value = (r.engine === 'small' || r.engine === 'large-v3') ? 'auto' : r.engine;
      (r.models || []).forEach((m) => { inst[m.id] = !!m.installed; });
    }
  } catch (e) {}
  sel.dataset.installed = JSON.stringify(inst);
  sel.onchange = async () => {
    const v = sel.value;
    const res = await bridge.setAsrEngine(v);
    if (!res || !res.ok) { toast('没切换成功：' + ((res && res.error) || '')); return; }
    toast('转写引擎：' + sel.options[sel.selectedIndex].text);
    if (v === 'whisper-gpu') {
      // small 随包；medium 首次按需下载（断点续传 + SHA256 校验）
      if (!inst['whisper-gpu-small']) {
        const r0 = await bridge.asrEnsure('whisper-gpu-small');
        if (r0 && r0.ok) inst['whisper-gpu-small'] = true;
      }
      if (!inst['whisper-gpu-medium']) {
        toast('首次使用 Whisper medium（约 1.4 GB，支持断点续传），下载完成前可先用 small');
        const r1 = await bridge.asrEnsure('whisper-gpu-medium');
        if (!r1 || !r1.ok) {
          toast('medium 没装上：' + ((r1 && r1.error) || '') + '（可先切回 auto）');
        } else {
          inst['whisper-gpu-medium'] = true;
          toast('Whisper medium 装好并校验通过');
        }
      }
      sel.dataset.installed = JSON.stringify(inst);
      return;
    }
    if (v !== 'paraformer' && v !== 'whisper-turbo') return;
    if (inst[v]) return;
    toast('先下模型（' + (v === 'paraformer' ? '约 227 MB' : '约 1.6 GB') + '），下完自动用');
    const r2 = await bridge.asrEnsure(v);
    if (!r2 || !r2.ok) { toast('模型没装上：' + ((r2 && r2.error) || '')); return; }
    inst[v] = true;
    sel.dataset.installed = JSON.stringify(inst);
    toast('模型装好了');
    if (v === 'paraformer') {
      // 标点是单独的小模型，装上文字稿才有逗号句号
      const r3 = await bridge.asrEnsure('ct-punc');
      if (r3 && r3.ok) inst['ct-punc'] = true;
      sel.dataset.installed = JSON.stringify(inst);
    }
  };
}

/* 给 Python 调用的接口 */
window.transcribeProgress = (msg) => {
  const hint = $('asr-hint');
  if (hint) hint.textContent = msg;
  const t = $('asr-state-text');
  if (t) t.textContent = msg || '处理中…';
};

window.transcribeDone = (r) => {
  state._asrBusy = false;
  setTabBusy('script', false);
  asrCardEnd();
  const hint = $('asr-hint');
  if (r && r.cancelled) {
    if (hint) hint.textContent = '已取消';
    toast('转录已取消');
    return;
  }
  if (!r || !r.ok) {
    if (hint) hint.textContent = '失败：' + ((r && r.error) || '');
    return;
  }
  // cached=true 表示这次是直接读本机缓存（同一文件已转写过）。
  // 以前后端标了、前端丢了，秒出看着像造假；现在明说是缓存。
  const tag = r.cached ? `已缓存 · ${r.count} 句` : `${r.count} 句`;
  if (hint) hint.textContent = tag;
  // 转写完自动落到 T1 字幕轨：用户要的是「上传完就不用再点一次」
  loadTranscript().then(() => {
    if (!(state.transcript || []).length) {
      toast(`文字稿好了，共 ${r.count} 句`);
      return;
    }
    return addCaptionTrack({ silent: true }).then((ok) => {
      const head = r.cached ? `文字稿（本机缓存）· ${r.count} 句` : `文字稿好了 · ${r.count} 句`;
      toast(ok
        ? `${head}已铺到 T1 字幕轨`
        : `${head}（字幕轨没铺上，点「智能剪口播」重试）`);
    });
  });
};

window.testResult = (r) => {
  if (!r) return;
  const ok = r.ok;
  setAgentState(ok ? 'ok' : 'err', ok ? '可用' : '不可用');
  addMessage('ai', ok
    ? `${r.name} 连接正常。\n你可以直接说：帮我剪这条片子。`
    : `${r.name} 现在用不了。\n${r.message}\n\n解决办法：\n` +
      '  · 打开命令行，运行 `claude`（或 `codex`）\n' +
      '  · 输入 /login 重新登录\n' +
      '  · 如果是余额不足，去对应控制台充值', !ok);
};

window.RefCutUI = {
  // Python 侧用 RefCutUI.xxx 回调，这里补上名字映射
  // AI 侧强制静音开关：Python 调 RefCutUI.setPreviewMuted(true) 就能静音
  setPreviewMuted: (m) => {
    const want = !!m;
    if (state.muted === want) return want;
    toggleMute();
    return state.muted;
  },
  getPreviewMuted: () => !!state.muted,
  transcribeProgress: (msg) => window.transcribeProgress(msg),
  transcribeDone: (r) => window.transcribeDone(r),
  setProgress: progress,
  toast,
  idle,
  setDoc: (payload) => applyDoc(payload),
  loadProject: (payload) => applyDoc(payload, true),
  seek: (t) => {
    const sec = Number(t);
    if (!Number.isFinite(sec)) return;
    seekTo(sec);
  },
  addMessage,
  setAgentState,
  // Python 侧 test_agent 跑完回调这里。以前 RefCutUI 里没有这个键，
  // 回调过去直接静默丢掉 —— 用户看到的就是「点了测试连接，一点反应都没有」。
  testResult: (r) => window.testResult(r),
  /* mcp_connect 改成后台线程后，结果从这条回调回来。
     以前是同步 await，CLI 子进程 2–3 秒（慢机器十几秒）里整个面板死住，
     用户看到的就是「点连接转圈、超时、没反馈」。 */
  mcpResult(r) {
    if (!r) return;
    const chip = document.querySelector(`.agent-chip[data-id="${r.id}"]`);
    if (chip) {
      chip.classList.remove('busy');
      chip.style.pointerEvents = '';
    }
    if (r.ok) {
      toast(r.message || (r.off ? '已断开' : '已接入'));
      if (!$('agent-modal').hidden) openAgentModal();
      return;
    }
    // CLI 注册失败 → 退回直接写配置文件（桌面版没有 CLI 时用）
    const id = r.id;
    bridge.mcpWriteConfig(id).then((w) => {
      if (w && w.ok) {
        toast(w.message || '已写入配置');
        if (!$('agent-modal').hidden) openAgentModal();
      } else {
        toast('失败：' + ((r && r.error) || (w && w.error) || ''));
      }
    });
  },
  reloadTimeline() { renderTimeline(); updateClipInfo(); },
  reloadTranscript() { loadTranscript(); },
  /* ── AI 剪辑：方案生成 / 应用 ── */
  aiEditProgress(msg) {
    const hint = $('ai-edit-hint');
    if (hint) hint.textContent = msg || '';
  },
  aiEditPlanDone(r) {
    const hint = $('ai-edit-hint');
    const box = $('ai-edit-plan');
    const apply = $('btn-ai-apply');
    const planBtn = $('btn-ai-plan');
    if (planBtn) planBtn.disabled = false;
    if (!r || !r.ok) {
      if (hint) hint.textContent = '没生成：' + ((r && r.error) || '');
      if (box) { box.hidden = true; box.innerHTML = ''; }
      if (apply) { apply.disabled = true; apply.dataset.planId = ''; }
      if (r && r.error) toast('AI 剪辑：' + r.error);
      return;
    }
    const sm = r.summary || {};
    if (hint) {
      /* 时长来源要看得见：自动定的就把「按素材定 N 秒」写出来，
         用户才知道这个数字是怎么来的，而不是又一个凭空默认值。 */
      const auto = sm.targetSource === 'content';
      let line = `${sm.segments || 0} 段 · ${Math.round(sm.duration || 0)} 秒`;
      if (auto) line += ` · 目标 ${Math.round(sm.target || 0)} 秒（按素材定）`;
      // 「低于目标」的完整句子和上面重复，只留一个短标记；
      // 其它警告（超出目标、覆盖不足等）原样显示。
      const warn = (r.warnings || [])[0] || '';
      const short = warn.startsWith('低于目标') ? '低于目标' : warn;
      hint.textContent = line + (short ? ' · ' + short : '');
    }
    if (box) {
      const rows = (r.segments || []).map((s) => {
        const t = (x) => {
          const m = Math.floor(x / 60), sec = Math.floor(x % 60);
          return `${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`;
        };
        return `<div class="ep-row"><span class="ep-id">${s.eventId || ''}</span>`
          + `<span class="ep-id">${t(s.sourceStart || 0)}-${t(s.sourceEnd || 0)}</span>`
          + `<span class="ep-role">${s.role || ''}</span>`
          + `<span class="ep-why">${(s.reason || '').replace(/[<>&]/g, '')}</span></div>`;
      });
      box.innerHTML = rows.join('') || '<div class="ep-row">没有可剪片段</div>';
      box.hidden = false;
    }
    if (apply) {
      apply.disabled = !(r.segments && r.segments.length);
      apply.dataset.planId = r.planId || '';
      delete apply.dataset.confirmReplace;
    }
    toast(`方案好了：${sm.segments || 0} 段 / ${Math.round(sm.duration || 0)} 秒`
      + (sm.targetSource === 'content'
        ? `（按素材定 ${Math.round(sm.target || 0)} 秒）` : ''));
  },
  aiEditApplyDone(r) {
    const hint = $('ai-edit-hint');
    const apply = $('btn-ai-apply');
    if (apply) apply.disabled = false;
    if (!r || !r.ok) {
      const err = (r && r.error) || '';
      // 导入的素材默认就躺在 V1 上，第一次落方案会撞「V1 已有内容」。
      // 这时不报死：把按钮切到「再点一次=替换」，第二次点走 replace_manual，
      // 替换和应用合成一步撤销，Ctrl+Z 能回到应用前。
      if (apply && apply.dataset.confirmReplace !== '1' && /V1 已有内容/.test(err)) {
        apply.dataset.confirmReplace = '1';
        if (hint) hint.textContent = '时间线已有内容：再点一次「应用」= 替换（可 Ctrl+Z 撤销）';
        toast('时间线已有内容，再点一次「应用」将替换（可撤销）');
        return;
      }
      if (hint) hint.textContent = '没落上：' + err;
      if (err) toast('应用失败：' + err);
      return;
    }
    if (apply) delete apply.dataset.confirmReplace;
    if (r.alreadyApplied) {
      if (hint) hint.textContent = '这个方案已经应用过';
      toast('这个方案已经应用过');
      return;
    }
    if (hint) {
      hint.textContent = `已落时间线：${r.applied || 0} 段 · 推拉 ${r.punchIns || 0}`
        + ` · 花字 ${r.captions || 0} · ${Math.round(r.duration || 0)} 秒`;
    }
    toast(`已应用：${r.applied || 0} 段`);
    renderTimeline();
    updateClipInfo();
  },
  planProgress(msg) {
    const hint = $('asr-hint');
    if (hint) hint.textContent = msg || '';
  },
  planDone(r) {
    const hint = $('asr-hint');
    if (!r || !r.ok) {
      if (hint) hint.textContent = '失败：' + ((r && r.error) || '');
      if (r && r.error) toast('分析失败：' + r.error);
      return;
    }
    if (hint) hint.textContent = `已剪：${r.applied || r.keep} 段 · 删 ${r.cut} 段`;
    loadTranscript();
    toast(`剪好了：${r.applied || r.keep} 段上轨，删了 ${r.cut} 段。不满意 Ctrl+Z`);
  },
  understandProgress(msg) {
    const hint = $('asr-hint');
    if (hint) hint.textContent = msg || '';
  },
  understandDone(r) {
    const hint = $('asr-hint');
    if (!r || !r.ok) {
      if (hint) hint.textContent = '失败：' + ((r && r.error) || '');
      if (r && r.error) toast('看画面失败：' + r.error);
      return;
    }
    if (hint) hint.textContent = `${r.rows} 秒 · ${r.paras} 段`;
    loadTranscript();
    toast(`看完了：${r.rows} 秒画面，${r.paras} 段台词`);
  },
  showHome,
  showEditor,
  onPreview(uri) {
    // 预览产物一律走 <video muted>：iframe 里塞 mp4 会由 WebView2 原生播放器直接出声，
    // 页面内的静音闸管不到它。这里写死 muted，出声只能走喇叭按钮 / M 键。
    const pv = $('previewvid');
    const ifr = $('player');
    if (ifr) { try { ifr.removeAttribute('src'); ifr.src = 'about:blank'; } catch (e) {} ifr.style.display = 'none'; }
    if (!pv) return;
    try { pv.pause(); } catch (e) {}
    // 默认跟 state.muted 走：静音态就是死静音，用户按喇叭开声才给它音量
    pv.muted = !!state.muted;
    pv.volume = state.muted ? 0 : 1;
    pv.loop = true;
    pv.src = uri;
    pv.style.display = 'block';
    for (const id of ['srcvid', 'srcvid2', 'frame', 'dropzone']) {
      const el = $(id);
      if (el) el.style.display = 'none';
    }
    try { pv.currentTime = 0; } catch (e) {}
    const pr = pv.play();
    if (pr && pr.catch) pr.catch(() => {});
  },
  onProxy(assetId, url) {
    if (!assetId || !url) return;
    state.proxy[assetId] = url;
    const c = clipAt(state.playhead);
    if (c && c.assetId === assetId && !state.playing) {
      if (useProxyIfAny(assetId)) syncVideo(state.playhead, false).catch(() => {});
    }
  },
  agentEvent(e) {
    if (!e) return;
    state._lastAgentAt = Date.now();
    if (e.type === 'delta') { endRun(); streamDelta(e.text); return; }
    if (e.type === 'thinking') {
      setAgentState('busy', '思考中');
      runStatus('正在想怎么剪');
      if (window.CursorFX) window.CursorFX.begin();
      return;
    }
    if (e.type === 'status') {
      setAgentState('busy', e.text || '处理中');
      runStatus(e.text || '处理中');
      return;
    }
    if (e.type === 'tool') {
      const label = humanStep(e.name, e.kind);
      setAgentState('busy', label);
      runStep(label, 'tool');
      agentCursor('tool', e);
      return;
    }
    if (e.type === 'tool_progress') {
      /* 工具跑起来之后的中途回报：不新增一行，只把当前这步改成人话 */
      const label = humanStep(e.name, e.kind) || '正在处理';
      setAgentState('busy', label);
      runStatus(label);
      return;
    }
    if (e.type === 'tool_done') {
      /* 工具真跑完了：同一个光标贴它自己返回的结果 */
      agentCursor('result', e);
      if (e.ok === false) {
        runStep((humanStep(e.name, e.kind) || '这一步') + ' 没成', 'err');
      }
      return;
    }
    if (e.type === 'plan') {
      const items = (e.entries || []).map((x) => (x && (x.title || x.content)) || '')
        .filter(Boolean);
      if (items.length) runStatus(`计划：${items[0]}${items.length > 1 ? ` 等 ${items.length} 步` : ''}`);
      return;
    }
    if (e.type === 'reply') {
      endRun();
      const t = cleanAgentText(e.text || '') || '改好了。';
      // 流式已经画出来的话，用最终稿覆盖那一块，别再叠一条
      if (state._streamEl) {
        const body = state._streamEl.querySelector('.msg-body');
        if (body) renderBody(body, t, !!e.error);
        state._streamEl.classList.remove('is-pending');
        state._streamEl = null;
        state._streamBuf = '';
        const box = $('messages');
        if (box) autoScroll(box);
        if (e.hint) addMessage('ai', e.hint);
        return;
      }
      const bad = e.error || /insufficient|余额|402|401|unauthor|rate limit/i.test(t);
      addMessage('ai', t, bad);
      if (bad) setAgentState('err', '不可用');
      if (e.hint) addMessage('ai', e.hint);
    }
    if (e.type === 'changed') { /* 文档在收尾时统一推 */ }
  },
  agentDone() {
    endRun();
    if (window.CursorFX) window.CursorFX.done();
    // 没等到 reply 事件（例如被中断）也要把流式原文换成排版稿
    if (state._streamEl) {
      const body = state._streamEl.querySelector('.msg-body');
      const t = cleanAgentText(state._streamBuf || (body ? body.textContent : ''));
      if (body && t) renderBody(body, t);
      state._streamEl.classList.remove('is-pending');
    }
    state._streamEl = null;
    state._streamBuf = '';
    if (agentWatch) { clearInterval(agentWatch); agentWatch = null; }
    state.busy = false;
    setSendStop(false);
    setAgentState('ok', '已就绪');
    refreshButtons();
  },
};
