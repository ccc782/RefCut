/* RefCut · 可视化剪辑光标层（cursorfx.js）
   规则：光标只去「真实目标」——真实片段元素、真实轨道时间点、真实面板元素；
   到位后才贴「真实结果」——工具自己返回的 ok 与一句话。
   没有目标就不去轨道上乱飞，没有结果就不贴标签。 */
(function () {
  'use strict';

  var POOL = 10;         /* 同时最多 10 个游标（对齐 Editroom 的并发 Agent 鼠标） */
  var GHOSTS = 3;        /* 每个游标身后 3 层淡影 */
  var layer = null;
  var raf = 0;
  var active = false;
  var cursors = [];
  var waiters = {};      /* 工具名 → 等着贴结果的游标 */

  function nowT() {
    return (window.performance && performance.now) ? performance.now() : Date.now();
  }
  function rnd(a, b) { return a + Math.random() * (b - a); }
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }

  function arrow(size) {
    return '<svg width="' + size + '" height="' + size + '" viewBox="0 0 24 24">' +
      '<path d="M4 2l14 9-6.2 1.3L15 20l-2.6 1-3.1-7.6L4 18z" fill="#fff" ' +
      'stroke="#1c1b19" stroke-width="1.4" stroke-linejoin="round"/></svg>';
  }

  function ensureLayer() {
    if (layer && layer.isConnected) return layer;
    layer = document.createElement('div');
    layer.id = 'cursorfx-layer';
    document.body.appendChild(layer);
    cursors.length = 0;
    return layer;
  }

  function makeCursor(i) {
    var el = document.createElement('div');
    el.className = 'fx-cursor';
    el.innerHTML = arrow(22) + '<b class="fx-badge"></b>';
    var ghosts = [];
    for (var g = 0; g < GHOSTS; g++) {
      var gh = document.createElement('div');
      gh.className = 'fx-ghost g' + (g + 1);
      gh.innerHTML = arrow(20);
      layer.appendChild(gh);
      ghosts.push(gh);
    }
    layer.appendChild(el);
    return {
      i: i, el: el, ghosts: ghosts,
      badge: el.querySelector('.fx-badge'),
      x: -80, y: -80, moving: false, mv: null, t0: 0, dur: 0,
      trail: [], onArrive: null, busy: false, since: 0,
      badgeTimer: 0, hideTimer: 0, lastUsed: 0
    };
  }

  function ensureCursors() {
    ensureLayer();
    while (cursors.length < POOL) cursors.push(makeCursor(cursors.length));
    return cursors;
  }

  function pointOf(ev) {
    if (!ev) return null;
    if (ev.el && ev.el.getBoundingClientRect) {
      var r = ev.el.getBoundingClientRect();
      if (!r.width && !r.height) return null;
      var bx = (typeof ev.biasX === 'number') ? ev.biasX : 0.5;
      var by = (typeof ev.biasY === 'number') ? ev.biasY : 0.5;
      return { x: r.left + r.width * bx, y: r.top + r.height * by };
    }
    if (typeof ev.x === 'number' && typeof ev.y === 'number') return { x: ev.x, y: ev.y };
    return null;
  }

  function moveTo(c, pt, dur, bow) {
    if (!pt) return;
    c.mv = { fx: c.x, fy: c.y, tx: pt.x, ty: pt.y, cx: 0, cy: 0 };
    var dx = pt.x - c.x, dy = pt.y - c.y;
    var dist = Math.sqrt(dx * dx + dy * dy) || 1;
    var nx = -dy / dist, ny = dx / dist;
    var amt = (typeof bow === 'number' ? bow : 0.12) * dist * (Math.random() < 0.5 ? -1 : 1);
    c.mv.cx = (c.x + pt.x) / 2 + nx * amt;
    c.mv.cy = (c.y + pt.y) / 2 + ny * amt;
    c.t0 = nowT();
    c.dur = dur;
    c.moving = true;
    c.el.classList.add('show');
  }

  function settle(c) {
    c.moving = false;
    c.x = c.mv ? c.mv.tx : c.x;
    c.y = c.mv ? c.mv.ty : c.y;
    var fn = c.onArrive;
    c.onArrive = null;
    if (fn) fn();
  }

  function frame(t) {
    raf = window.requestAnimationFrame(frame);
    var busy = false;
    for (var i = 0; i < cursors.length; i++) {
      var c = cursors[i];
      if (c.moving) {
        var p = clamp((t - c.t0) / (c.dur || 1), 0, 1);
        var e = p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
        var u = 1 - e, m = c.mv;
        c.x = u * u * m.fx + 2 * u * e * m.cx + e * e * m.tx;
        c.y = u * u * m.fy + 2 * u * e * m.cy + e * e * m.ty;
        busy = true;
        if (p >= 1) settle(c);
      }
      /* 结果事件没来（比如外部 Agent 的 shell 工具）：8 秒后自己退场，不占住池子 */
      if (c.busy && c.since && t - c.since > 8000) {
        c.el.classList.remove('show', 'work');
        c.busy = false;
        c.since = 0;
      }
      c.trail.push({ x: c.x, y: c.y });
      if (c.trail.length > 48) c.trail.shift();
      c.el.style.transform = 'translate3d(' + c.x.toFixed(2) + 'px,' + c.y.toFixed(2) + 'px,0)';
      var shown = c.el.classList.contains('show');
      for (var g = 0; g < c.ghosts.length; g++) {
        var idx = c.trail.length - 1 - (g + 2) * 2;
        var pt = c.trail[Math.max(0, idx)];
        if (!pt) continue;
        c.ghosts[g].style.transform = 'translate3d(' + pt.x.toFixed(2) + 'px,' + pt.y.toFixed(2) + 'px,0)';
        /* 主光标藏起来时淡影必须一起消失，否则会留在屏幕上 */
        c.ghosts[g].style.opacity = shown ? String(0.3 / (g + 1)) : '0';
      }
    }
  }

  function start() {
    if (!raf) raf = window.requestAnimationFrame(frame);
  }
  function stop() {
    if (raf) window.cancelAnimationFrame(raf);
    raf = 0;
  }

  function pick(needFree) {
    ensureCursors();
    var best = null;
    for (var i = 0; i < cursors.length; i++) {
      var c = cursors[i];
      if (c.moving || c.busy) continue;
      if (!best || c.lastUsed < best.lastUsed) best = c;
    }
    if (best) return best;
    if (needFree === false) return null;
    /* 全忙：抢最久没用的那个，保证每个新动作都有游标可用 */
    var old = cursors[0];
    for (var j = 1; j < cursors.length; j++) {
      if (cursors[j].lastUsed < old.lastUsed) old = cursors[j];
    }
    return old;
  }

  function ripple(pt) {
    var d = document.createElement('div');
    d.className = 'fx-ripple';
    d.style.left = pt.x + 'px';
    d.style.top = pt.y + 'px';
    layer.appendChild(d);
    window.setTimeout(function () {
      if (d.parentNode) d.parentNode.removeChild(d);
    }, 620);
  }

  function cutFlash(pt) {
    var lanes = document.querySelector('#tl-scroll');
    if (!lanes) return;
    var r = lanes.getBoundingClientRect();
    var d = document.createElement('div');
    d.className = 'fx-cut';
    d.style.left = pt.x + 'px';
    d.style.top = r.top + 'px';
    d.style.height = r.height + 'px';
    layer.appendChild(d);
    window.setTimeout(function () {
      if (d.parentNode) d.parentNode.removeChild(d);
    }, 420);
  }

  function flashIds(ids) {
    (ids || []).forEach(function (id) {
      var nodes = document.querySelectorAll('[data-id="' + String(id).replace(/"/g, '') + '"]');
      for (var i = 0; i < nodes.length; i++) {
        var n = nodes[i];
        n.classList.remove('fx-land');
        void n.offsetWidth;
        n.classList.add('fx-land');
        (function (node) {
          window.setTimeout(function () { node.classList.remove('fx-land'); }, 560);
        })(n);
      }
    });
  }

  function showBadge(c, ok, text) {
    var t = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    if (t.length > 30) t = t.slice(0, 29) + '…';
    c.badge.textContent = (ok ? '✓ ' : '✗ ') + (t || (ok ? '完成' : '失败'));
    c.badge.className = 'fx-badge ' + (ok ? 'ok' : 'bad');
    c.since = 0;
    c.el.classList.add('show', 'settled');
    window.clearTimeout(c.hideTimer);
    c.hideTimer = window.setTimeout(function () {
      c.el.classList.remove('show', 'settled');
      c.badge.textContent = '';
      c.busy = false;
    }, 1250);
  }

  var api = {
    begin: function () {
      ensureLayer();
      active = true;
      start();
    },
    /* 工具开跑：先飞向真实目标，结果到了才贴标签 */
    tool: function (ev) {
      ev = ev || {};
      ensureLayer();
      active = true;
      start();
      /* 有起点（素材面板 / 片段）就先飞到起点，等结果再拖到落点；
         没起点才直接飞落点。 */
      var src = ev.from ? pointOf({ x: ev.from.x, y: ev.from.y }) : null;
      var pt = pointOf(ev) || src;
      if (!pt) return -1;          /* 没有真实落点就不动鼠标 */
      var c = pick();
      c.lastUsed = nowT();
      c.busy = true;
      c.since = nowT();
      c.badge.textContent = '';
      c.el.classList.remove('settled');
      c.el.classList.add('show', 'work');
      moveTo(c, src || pt, rnd(300, 520));
      var key = String(ev.name || 'tool');
      (waiters[key] = waiters[key] || []).push(c);
      return c.i;
    },
    /* 工具跑完：贴真实结果 + 涟漪 + 落子反馈 */
    result: function (ev) {
      ev = ev || {};
      ensureLayer();
      active = true;
      start();
      var key = String(ev.name || 'tool');
      var q = waiters[key] || (waiters[key] = []);
      var c = q.shift();
      var pt = pointOf(ev);
      if (!c) {
        if (!pt) return;           /* 既没派过光标、也没落点：什么都不画 */
        c = pick();
      }
      c.lastUsed = nowT();
      c.busy = true;
      var apply = function () {
        var at = pt || { x: c.x, y: c.y };
        c.el.classList.remove('grab', 'drag');
        ripple(at);
        if (ev.cut) cutFlash(at);
        if (ev.ids && ev.ids.length) flashIds(ev.ids);
        showBadge(c, ev.ok !== false, ev.brief || ev.text || '');
      };
      if (!pt) { apply(); return; }   /* 光标已经在真实目标上，就地贴结果 */
      var far = Math.hypot(pt.x - c.x, pt.y - c.y) > 24;
      /* 从素材库/面板「抓起来再拖到轨道」：先到起点按一下，再拖到落点。
         只有真的给了起点才演这个动作，不给就还是直接飞落点。 */
      var from = ev.from || null;
      var farFrom = from && Math.hypot(from.x - c.x, from.y - c.y) > 40;
      /* 已经停在起点上（tool 阶段飞过去的）：直接带卡片拖到落点 */
      if (from && far && !c.moving &&
          Math.hypot(from.x - c.x, from.y - c.y) <= 48) {
        c.el.classList.add('drag');
        c.onArrive = function () {
          c.el.classList.remove('drag');
          apply();
        };
        moveTo(c, pt, 320);
        return;
      }
      if (from && farFrom && !c.moving) {
        c.el.classList.add('grab');
        c.onArrive = function () {
          c.el.classList.remove('grab');
          c.el.classList.add('drag');
          c.onArrive = function () {
            c.el.classList.remove('drag');
            apply();
          };
          moveTo(c, pt, 320);
        };
        moveTo(c, from, 240);
        return;
      }
      if (c.moving) {
        c.onArrive = apply;
      } else if (far) {
        c.onArrive = apply;
        moveTo(c, pt, 180);
      } else {
        apply();
      }
    },
    /* 兼容老接口：只飞一下，不贴结果 */
    flyTo: function (el) {
      ensureLayer();
      active = true;
      start();
      var c = pick();
      c.lastUsed = nowT();
      moveTo(c, pointOf({ el: el }), 380);
      c.onArrive = function () { ripple({ x: c.x, y: c.y }); };
    },
    done: function () {
      active = false;
      waiters = {};
      window.setTimeout(function () {
        cursors.forEach(function (c) {
          c.badge.textContent = '';
          c.el.classList.remove('show', 'settled', 'work', 'grab', 'drag');
          c.busy = false;
          c.moving = false;
          c.onArrive = null;
        });
        window.setTimeout(stop, 400);
      }, 700);
    },
    hide: function () {
      active = false;
      cursors.forEach(function (c) {
        c.el.classList.remove('show', 'settled', 'work', 'grab', 'drag');
        c.badge.textContent = '';
        c.busy = false;
      });
      stop();
    }
  };

  window.CursorFX = api;
})();
