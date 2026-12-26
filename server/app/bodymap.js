// 腿部部位圖：正面（大腿前側、膝蓋）＋背面（大腿後側），依狀態上色
(function () {
  const COLOR = { good: 'var(--good)', watch: 'var(--watch)', attention: 'var(--attn)', unknown: 'var(--unk)', building: 'var(--unk)' };
  const TEXT = { good: '與基準相近', watch: '留意', attention: '需加強', unknown: '未判讀', building: '基準建立中' };
  const PILL = { good: 'green', watch: 'yellow', attention: 'red' };

  // 單腳輪廓（中心 x=cx）
  const thigh = (cx) => `M${cx - 22},18 C${cx - 26},60 ${cx - 22},110 ${cx - 15},140 L${cx + 15},140 C${cx + 22},110 ${cx + 26},60 ${cx + 22},18 Z`;
  const shin = (cx) => `M${cx - 14},162 C${cx - 18},200 ${cx - 12},250 ${cx - 9},272 L${cx + 9},272 C${cx + 12},250 ${cx + 18},200 ${cx + 14},162 Z`;
  const foot = (cx, dir) => `M${cx - 10},272 L${cx + 10},272 L${cx + 10 + 14 * dir},290 L${cx - 10},290 Z`;

  function view(title, regionKey, regions, withKnee) {
    const st = regions[regionKey]?.status || 'unknown';
    const kst = regions.knee_control?.status || 'unknown';
    const legs = [45, 105].map((cx, i) => `
      <path class="skin" d="${shin(cx)}"/>
      <path class="skin" d="${foot(cx, i ? 1 : -1)}"/>
      <path class="rg" data-r="${regionKey}" d="${thigh(cx)}" fill="${COLOR[st]}"><title>${regions[regionKey]?.label || ''}：${TEXT[st]}</title></path>
      <circle class="${withKnee ? 'rg' : 'skin'}" data-r="knee_control" cx="${cx}" cy="151" r="13"
        fill="${withKnee ? COLOR[kst] : 'var(--unk-bg)'}"><title>${withKnee ? (regions.knee_control?.label || '') + '：' + TEXT[kst] : ''}</title></circle>`).join('');
    return `<figure><svg viewBox="0 0 150 300" role="img" aria-label="${title}">
      <rect x="20" y="4" width="110" height="14" rx="7" class="skin"/>${legs}</svg>
      <figcaption class="small muted">${title}</figcaption></figure>`;
  }

  function render(el, regions, onPick) {
    regions = regions || {};
    const list = ['front_thigh', 'back_thigh', 'knee_control', 'speed', 'endurance'].map((k) => {
      const s = regions[k]?.status || 'unknown';
      return `<div class="rg" data-r="${k}" style="cursor:pointer"><span>${regions[k]?.label || k}</span>
        <span class="pill ${PILL[s] || 'gray'}">${TEXT[s]}</span></div>`;
    }).join('');
    el.innerHTML = `<div class="bodymap">${view('正面', 'front_thigh', regions, true)}${view('背面', 'back_thigh', regions, false)}</div>
      <div class="legend"><span><i style="background:var(--good)"></i>良好</span><span><i style="background:var(--watch)"></i>留意</span>
      <span><i style="background:var(--attn)"></i>需加強</span><span><i style="background:var(--unk)"></i>未判讀</span></div>
      <div class="regionlist">${list}</div>`;
    el.querySelectorAll('[data-r]').forEach((n) => n.addEventListener('click', () => onPick && onPick(n.dataset.r)));
  }

  window.LGBody = { render, TEXT };
})();
