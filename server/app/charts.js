// 輕量 canvas 圖表（不需外部函式庫，離線可用）
// LGChart.line(canvas, { series:[{name,color,points:[{x,y,color,label}],line,dots,r,width}],
//                        band, hlines, vlines, shade, xTime, xFmt, yLabel, empty, onClick })
// 顏色可以寫 CSS 變數名稱（例如 '--brand'），每次重畫時才讀取，切換深淺色只要重畫、不必重抓資料
(function () {
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const col = (c) => (typeof c === 'string' && c.startsWith('--') ? css(c) : c);

  function niceTicks(min, max, n = 5) {
    if (!isFinite(min) || !isFinite(max)) return [];
    if (min === max) { min -= 1; max += 1; }
    const span = max - min, raw = span / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || mag * 10;
    const out = [];
    for (let v = Math.ceil(min / step) * step; v <= max + 1e-9; v += step) out.push(+v.toFixed(10));
    return out;
  }

  function timeTicks(min, max) {
    const day = 86400, span = (max - min) / day;
    const step = span > 900 ? 180 : span > 400 ? 60 : span > 150 ? 30 : span > 60 ? 14 : span > 20 ? 7 : span > 6 ? 2 : 1;
    const out = [], d = new Date(min * 1000); d.setHours(0, 0, 0, 0);
    if (step >= 30) d.setDate(1);
    for (let t = d.getTime() / 1000; t <= max; ) {
      if (t >= min) out.push(t);
      const n = new Date(t * 1000);
      if (step >= 30) n.setMonth(n.getMonth() + Math.round(step / 30)); else n.setDate(n.getDate() + step);
      t = n.getTime() / 1000;
    }
    return { ticks: out, fmt: (t) => { const x = new Date(t * 1000); return step >= 30 ? `${x.getFullYear() % 100}/${x.getMonth() + 1}` : `${x.getMonth() + 1}/${x.getDate()}`; } };
  }

  let tip;
  function showTip(text, x, y) {
    if (!tip) { tip = document.createElement('div'); tip.className = 'charttip'; document.body.appendChild(tip); }
    tip.textContent = text; tip.style.left = (x + 12) + 'px'; tip.style.top = (y - 30) + 'px'; tip.style.display = 'block';
  }
  const hideTip = () => tip && (tip.style.display = 'none');
  window.addEventListener('scroll', hideTip, { passive: true });   // 提示框是固定位置，捲動時收起來

  function line(canvas, opt) {
    const draw = () => {
      const dpr = window.devicePixelRatio || 1, W = canvas.clientWidth, H = canvas.clientHeight;
      if (!W || !H) return;
      canvas.width = W * dpr; canvas.height = H * dpr;
      const g = canvas.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
      const ink2 = css('--ink2'), line = css('--line');
      const pts = opt.series.flatMap((s) => s.points.filter((p) => p.y != null && isFinite(p.y)));
      if (!pts.length) {
        g.fillStyle = ink2; g.font = '15px sans-serif'; g.textAlign = 'center';
        g.fillText(opt.empty || '尚無資料', W / 2, H / 2); canvas._pts = []; return;
      }
      let xmin = Math.min(...pts.map((p) => p.x)), xmax = Math.max(...pts.map((p) => p.x));
      if (xmin === xmax) { xmin -= opt.xTime ? 86400 : 1; xmax += opt.xTime ? 86400 : 1; }
      const ys = pts.map((p) => p.y);
      (opt.hlines || []).forEach((h) => ys.push(h.y));
      if (opt.band) ys.push(opt.band.y0, opt.band.y1);
      const lo = Math.min(...ys), hi = Math.max(...ys), pad = (hi - lo) * 0.08 || 1, ymin = lo - pad, ymax = hi + pad;
      const L = 48, R = 12, T = 14, B = 28, pw = W - L - R, ph = H - T - B;
      const X = (x) => L + (x - xmin) / (xmax - xmin) * pw, Y = (y) => T + (1 - (y - ymin) / (ymax - ymin)) * ph;

      g.font = '12px sans-serif'; g.fillStyle = ink2; g.strokeStyle = line; g.lineWidth = 1;
      niceTicks(ymin, ymax, 4).forEach((v) => {
        g.beginPath(); g.moveTo(L, Y(v)); g.lineTo(W - R, Y(v)); g.stroke();
        g.textAlign = 'right'; g.fillText(+v.toFixed(2), L - 6, Y(v) + 4);
      });
      g.textAlign = 'center';
      if (opt.xTime) {
        const tt = timeTicks(xmin, xmax);
        tt.ticks.forEach((t) => g.fillText(tt.fmt(t), X(t), H - 8));
      } else {
        niceTicks(xmin, xmax, 6).forEach((v) => g.fillText((opt.xFmt || String)(v), X(v), H - 8));
      }
      if (opt.yLabel) { g.save(); g.translate(12, T + ph / 2); g.rotate(-Math.PI / 2); g.textAlign = 'center'; g.fillText(opt.yLabel, 0, 0); g.restore(); }

      (opt.shade || []).forEach((s) => { g.fillStyle = col(s.color); g.fillRect(X(s.x0), T, X(s.x1) - X(s.x0), ph); });
      if (opt.band) { g.fillStyle = 'rgba(31,213,255,.10)'; g.fillRect(L, Y(opt.band.y1), pw, Y(opt.band.y0) - Y(opt.band.y1)); }
      (opt.hlines || []).forEach((h) => {
        g.strokeStyle = col(h.color) || ink2; g.setLineDash([6, 4]); g.lineWidth = 1.5;
        g.beginPath(); g.moveTo(L, Y(h.y)); g.lineTo(W - R, Y(h.y)); g.stroke(); g.setLineDash([]);
        if (h.label) { g.fillStyle = col(h.color) || ink2; g.textAlign = 'left'; g.fillText(h.label, L + 4, Y(h.y) - 4); }
      });
      // 垂直標記線（例如治療師調參日）
      (opt.vlines || []).forEach((v) => {
        if (v.x < xmin || v.x > xmax) return;
        g.strokeStyle = col(v.color) || ink2; g.setLineDash([3, 3]); g.lineWidth = 1.5;
        g.beginPath(); g.moveTo(X(v.x), T); g.lineTo(X(v.x), T + ph); g.stroke(); g.setLineDash([]);
        if (v.label) { g.fillStyle = col(v.color) || ink2; g.textAlign = 'left'; g.fillText(v.label, X(v.x) + 3, T + 12); }
      });
      const hit = [];
      opt.series.forEach((s) => {
        const P = s.points.filter((p) => p.y != null && isFinite(p.y));
        g.strokeStyle = col(s.color); g.lineWidth = s.width || 2.5;
        if (s.line !== false && P.length > 1) {
          g.beginPath(); P.forEach((p, i) => (i ? g.lineTo(X(p.x), Y(p.y)) : g.moveTo(X(p.x), Y(p.y)))); g.stroke();
        }
        if (s.dots) P.forEach((p) => {
          g.fillStyle = col(p.color || s.color); g.beginPath(); g.arc(X(p.x), Y(p.y), s.r || 3.5, 0, 7); g.fill();
        });
        P.forEach((p) => hit.push({ px: X(p.x), py: Y(p.y), p, s }));
      });
      canvas._pts = hit;
    };
    canvas._draw = draw; draw();
    if (!canvas._ro) {
      canvas._ro = new ResizeObserver(() => canvas._draw()); canvas._ro.observe(canvas);
      const near = (e) => {
        const r = canvas.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
        let best = null, bd = e.pointerType === 'touch' ? 900 : 400;   // 手指比滑鼠粗，感應範圍放大
        (canvas._pts || []).forEach((h) => { const d = (h.px - mx) ** 2 + (h.py - my) ** 2; if (d < bd) { bd = d; best = h; } });
        return best;
      };
      // pointer 事件同時支援滑鼠、手指與觸控筆；手指點一下顯示數值，3 秒後自動隱藏
      let hideTimer;
      const onPoint = (e) => {
        const h = near(e);
        if (!h) return hideTip();
        const xs = canvas._opt.xTime ? new Date(h.p.x * 1000).toLocaleDateString('zh-TW') : h.p.x;
        showTip(h.p.label || `${h.s.name || ''} ${xs}：${(+h.p.y).toFixed(2)}`, e.clientX, e.clientY);
        clearTimeout(hideTimer);
        if (e.pointerType !== 'mouse') hideTimer = setTimeout(hideTip, 3000);
      };
      canvas.addEventListener('pointermove', onPoint);
      canvas.addEventListener('pointerdown', onPoint);
      canvas.addEventListener('pointerleave', (e) => e.pointerType === 'mouse' && hideTip());
      canvas.addEventListener('click', (e) => { const h = near(e); if (h && canvas._opt.onClick) canvas._opt.onClick(h.p); });
    }
    canvas._opt = opt;
  }

  // 重畫畫面上所有圖表（切換深淺色時用）
  const redrawAll = () => document.querySelectorAll('canvas').forEach((c) => c._draw && c._draw());

  window.LGChart = { line, redrawAll };
})();
