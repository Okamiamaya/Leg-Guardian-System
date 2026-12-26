// 腿力守護者 App（長者／家屬、治療師）— 單頁應用，無外部相依
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const pref = {
  get(k, d) { try { return localStorage.getItem('lg.' + k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem('lg.' + k, v); } catch { /* 私密模式 */ } },
};
const APP_VERSION = '1.7.1';   // 必須和 server/lg/__init__.py 的 __version__ 相同
const S = { me: null, catalog: {}, live: {}, waiters: [], es: null };
// 步驟 20 C1：綠燈＝「與基準相近」（不寫「正常」）；灰燈「基準建立中」
const LEVEL = { green: '與基準相近', yellow: '需要留意', red: '建議諮詢治療師', gray: '資料不完整', building: '基準建立中' };
const LEVEL_ICON = { green: '✓', yellow: '!', red: '!!', gray: '?', building: '…' };
const LABEL_NAME = { normal: '初評：無明顯發力錯誤', E1: 'E1 前側出力不足', E2: 'E2 前後同時用力／後側多出力', E3: 'E3 前側太晚用力' };
const STATUS_PILL = { maintain: 'green', persist: 'yellow', better: 'green', worse: 'red', building: 'building' };
const statusPill = (st) => (st ? `<span class="pill ${STATUS_PILL[st.key] || 'gray'}">${esc(st.text)}</span>` : '');
const PARAM_NAME = { baseline_label: '初評標籤', anchor_reset: '錨點重設', z_threshold: '提醒靈敏度 z', vl_onset_late_ms: '前側太晚切點 (ms)', bf_minus_vl_onset_low_ms: '後側先切點 (ms)' };
const METRICS = {
  sts5_time: ['5 次起立時間', '秒', '越低越好'], rise_time_med: ['起身時間（中位數）', '秒', '越低越好'],
  ag_rms: ['大腿前側肌電 RMS', 'µV', ''], an_rms: ['大腿後側肌電 RMS', 'µV', ''],
  cci_rise: ['共同收縮指數 CCI', '', '越低越放鬆'], ag_onset_ms: ['前側啟動時間（相對動作起點）', 'ms', '負值＝提前用力'],
  ldlj_med: ['動作平順度 LDLJ', '', '越接近 0 越平順'], ag_mdf_med: ['前側中位頻率 MDF', 'Hz', ''],
  ag_mdf_slope_pct: ['MDF 疲勞斜率', '%/次', '負值＝疲勞'], quality_frac: ['訊號品質通過率', '', ''],
  risk: ['綜合風險分數', '', '0~1'],
};
const fmtDate = (t, time = true) => new Date(t * 1000).toLocaleString('zh-TW', { month: 'numeric', day: 'numeric', ...(time ? { hour: '2-digit', minute: '2-digit' } : {}) });
const pill = (lv) => `<span class="pill ${lv || 'gray'}">${LEVEL_ICON[lv] || '?'} ${LEVEL[lv] || '—'}</span>`;
const num = (x, d = 1) => (x == null || !isFinite(x) ? '—' : (+x).toFixed(d));

function toast(msg, ms = 3200) {
  const t = document.createElement('div'); t.className = 'toast'; t.textContent = msg;
  t.setAttribute('role', 'status'); t.setAttribute('aria-live', 'polite');   // 螢幕閱讀器會唸出
  document.body.appendChild(t); setTimeout(() => t.remove(), ms);
}

// 語音提示（量測時長者看著前方，不會一直盯著螢幕）；用瀏覽器內建語音，離線也能用
const voice = {
  on: () => pref.get('voice', '1') === '1',
  set(v) { pref.set('voice', v ? '1' : '0'); if (!v) speechSynthesis?.cancel(); },
  say(text) {
    if (!this.on() || !('speechSynthesis' in window)) return;
    const u = new SpeechSynthesisUtterance(text); u.lang = 'zh-TW'; u.rate = 0.9;
    speechSynthesis.speak(u);
  },
  buzz: (ms = 80) => navigator.vibrate?.(ms),
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 帳號：去掉前後空白；全形英數字轉半形（中文輸入法常見）
const normUser = (s) => String(s || '').normalize('NFKC').trim();

async function api(path, opt = {}) {
  const r = await fetch(path, {
    method: opt.body ? 'POST' : 'GET', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' }, body: opt.body ? JSON.stringify(opt.body) : undefined,
  });
  checkServerVersion(r.headers.get('X-LG-Version'));
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') ? await r.json() : await r.text();
  if (r.status === 401 && !opt.noRedirect) { sessionExpired(); throw new Error('請重新登入'); }
  if (r.status === 403 && data && data.error === '請先修改密碼') { openPassword(true); throw new Error(data.error); }
  if (!r.ok) throw new Error((data && data.error) || r.statusText);
  return data;
}

// 開一個視窗（蓋住整頁），回傳外層元素
function openModal(html) {
  const m = document.createElement('div'); m.className = 'modal'; m.innerHTML = html;
  document.body.appendChild(m);
  return m;
}
// 收合式表單：展開並把游標放到第一格／清空後收起
const showForm = (f, first) => { f.classList.remove('hidden'); first.focus(); };
const hideForm = (f) => { f.reset(); f.classList.add('hidden'); };
// 分段按鈕：點選其中一顆，回傳它的 dataset
const segButtons = (sel, onPick) => $$(sel + ' button').forEach((b, _, all) => {
  b.onclick = () => { all.forEach((x) => x.classList.toggle('on', x === b)); onPick(b.dataset); };
});

// 返回按鈕（每個子頁面左上角）
const backBtn = (href, text) => `<a class="btn ghost back" href="${href}">← ${esc(text)}</a>`;

// 伺服器更新後，還開著的舊分頁會繼續跑舊程式（單頁應用登入時不會重新載入），
// 所以每次呼叫 API 都比對版本：不同就自動重新載入一次；重新載入後仍不同才顯示提醒
function checkServerVersion(sv) {
  if (!sv || sv === APP_VERSION) return;
  let done = null;
  try { done = sessionStorage.getItem('lg.reloadedFor'); } catch { }
  if (done !== sv) {
    try { sessionStorage.setItem('lg.reloadedFor', sv); } catch { }
    location.reload();
    return;
  }
  if (!$('.verbar')) {
    const bar = document.createElement('div'); bar.className = 'verbar';
    bar.innerHTML = `⚠ 網頁版本（${APP_VERSION}）與伺服器版本（${esc(sv)}）不同。請<b>關掉所有伺服器視窗</b>，重新雙擊「啟動伺服器.bat」，再按 Ctrl+F5。`;
    document.body.prepend(bar);
  }
}

function sessionExpired() {
  if (!S.me) return;
  S.me = null; closeSSE(); renderTopbar();
  toast('登入已逾時或已登出，請重新登入');
  location.hash = '#/';
}

// ------------------------------------------------------------------ 即時推播（登入後才連線）
function connectSSE() {
  closeSSE();
  const es = S.es = new EventSource('/api/events');
  es.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.type === 'live') m.devices.forEach((d) => (S.live[d.id] = d));
    S.waiters = S.waiters.filter((w) => !w(m));   // 回傳 true 代表處理完，移除
    if (m.type === 'live') document.dispatchEvent(new CustomEvent('lg-live'));
    if (m.type === 'session_done') document.dispatchEvent(new CustomEvent('lg-session', { detail: m }));
  };
  es.onerror = () => { $('#conn').textContent = '● 重新連線中…'; $('#conn').style.color = 'var(--attn)'; };   // 瀏覽器會自動重連
  es.onopen = () => { $('#conn').textContent = '● 已連線'; $('#conn').style.color = 'var(--good)'; };
}
function closeSSE() { if (S.es) { S.es.close(); S.es = null; } $('#conn').textContent = ''; }
const waitFor = (pred, ms = 120000) => new Promise((res, rej) => {
  const t = setTimeout(() => rej(new Error('逾時')), ms);
  S.waiters.push((m) => { const v = pred(m); if (v) { clearTimeout(t); res(m); } return !!v; });
});

// ------------------------------------------------------------------ 頂列：身分、改密碼、登出
function renderTopbar() {
  const box = $('#who');
  if (!S.me) { box.innerHTML = ''; return; }
  box.innerHTML = `<span class="small muted whoami">${ROLE_NAME(S.me)}・${esc(S.me.name)}</span>
    <button class="iconbtn" id="chpw" title="修改密碼">🔑<span class="hide-sm"> 改密碼</span></button>
    <button class="iconbtn" id="logout" title="登出">⎋ 登出</button>`;
  $('#chpw').onclick = () => openPassword(false);
  $('#logout').onclick = () => confirmBox('確定要登出嗎？', '登出', logout);
}

async function logout() {
  try { await api('/api/auth/logout', { body: {}, noRedirect: true }); } catch { }
  S.me = null; closeSSE(); renderTopbar();
  $$('.modal').forEach((m) => m.remove());
  toast('已登出');
  location.hash = '#/';
  router();
}

// 通用確認視窗（有「取消」）
function confirmBox(msg, okText, onOk) {
  const m = openModal(`<div class="sheet" role="dialog" aria-modal="true"><p style="font-size:1.1em">${esc(msg)}</p>
    <div class="row"><button class="btn danger" id="ok">${esc(okText)}</button><button class="btn ghost" id="no">取消</button></div></div>`);
  $('#no', m).onclick = () => m.remove();
  $('#ok', m).onclick = () => { m.remove(); onOk(); };
  $('#no', m).focus();
}

// 修改密碼（第一次登入強制修改時，「取消」＝登出）
function openPassword(forced) {
  if ($('#pwmodal')) return;
  const rule = S.me?.role === 'therapist' ? '至少 8 碼，且要同時有英文字母和數字' : '至少 6 碼';
  const m = openModal(`<div class="sheet" role="dialog" aria-modal="true"><h2>${forced ? '第一次登入，請先設定新密碼' : '修改密碼'}</h2>
    <label class="fld">目前的密碼<input type="password" id="pw-old" autocomplete="current-password"></label>
    <label class="fld">新密碼（${rule}）<input type="password" id="pw-new" autocomplete="new-password"></label>
    <label class="fld">再輸入一次新密碼<input type="password" id="pw-new2" autocomplete="new-password"></label>
    <label class="chk" style="min-height:0"><input type="checkbox" id="pw-show"> 顯示密碼</label>
    <div id="pw-msg" class="small" style="color:var(--attn)"></div>
    <div class="row"><button class="btn" id="pw-ok">儲存新密碼</button><button class="btn ghost" id="pw-cancel">${forced ? '取消並登出' : '取消'}</button></div></div>`);
  m.id = 'pwmodal';
  $('#pw-show', m).onchange = (e) => $$('input[type=password],input.pwshow', m).forEach((i) => { i.type = e.target.checked ? 'text' : 'password'; i.classList.add('pwshow'); });
  $('#pw-cancel', m).onclick = () => { m.remove(); if (forced) logout(); };
  $('#pw-ok', m).onclick = async () => {
    const o = $('#pw-old', m).value, n = $('#pw-new', m).value, n2 = $('#pw-new2', m).value;
    if (n !== n2) { $('#pw-msg', m).textContent = '兩次輸入的新密碼不一樣'; return; }
    try {
      const r = await api('/api/auth/password', { body: { old: o, new: n }, noRedirect: true });
      S.me = r.me; m.remove(); renderTopbar(); toast('密碼已更新');
      if (forced) { connectSSE(); router(); }
    } catch (e) { $('#pw-msg', m).textContent = e.message; }
  };
  $('#pw-old', m).focus();
}

// ------------------------------------------------------------------ 路由（需要登入的頁面都在這裡把關）
const routes = [
  [/^#?\/?$/, viewHome, null],
  [/^#\/login\/(patient|therapist)$/, viewLogin, null],
  [/^#\/elder\/(\d+)$/, viewElder, 'any'],
  [/^#\/therapist$/, viewTherapist, 'therapist'],
  [/^#\/warroom$/, viewWarroom, 'therapist'],
  [/^#\/patient\/(\d+)$/, viewPatient, 'therapist'],
  [/^#\/session\/(\d+)$/, viewSession, 'therapist'],
];
const homeOf = (me) => (me.role === 'therapist' ? '#/therapist' : `#/elder/${me.user_id}`);
async function router() {
  const h = location.hash || '#/';
  const main = $('main');
  document.body.classList.toggle('wr-on', h === '#/warroom');
  for (const [rx, fn, need] of routes) {
    const m = h.match(rx);
    if (!m) continue;
    if (need && !S.me) { location.hash = '#/'; return; }
    if (need === 'therapist' && S.me.role !== 'therapist') { location.hash = homeOf(S.me); return; }
    if (fn === viewElder && S.me.role === 'patient' && +m[1] !== S.me.user_id) { location.hash = homeOf(S.me); return; }
    if (!need && S.me) { location.hash = homeOf(S.me); return; }   // 已登入就不顯示登入頁
    if (S.me?.must_change) { main.innerHTML = '<div class="card">🔑 第一次登入，請先設定新密碼。</div>'; openPassword(true); return; }
    main.innerHTML = '<div class="spinner"></div>';
    try { await fn(main, ...m.slice(1)); } catch (e) {
      if (S.me) main.innerHTML = `<div class="card"><p>⚠ ${esc(e.message)}</p>${backBtn(homeOf(S.me), '回到首頁')}</div>`;
    }
    window.scrollTo(0, 0);
    return;
  }
  location.hash = '#/';
}

// ------------------------------------------------------------------ 首頁：兩個登入口（不顯示任何長者資料）
async function viewHome(main) {
  main.innerHTML = `
  <div class="hero"><h1>腿力守護者</h1><p class="muted">每天 5 次起立坐下，守護長者的腿力與發力方式</p></div>
  <div class="roles">
    <a class="role" href="#/login/patient" style="text-decoration:none;color:inherit"><div class="ic">👵</div><h2>長者／家屬登入</h2>
      <p class="muted">看自己的狀況、身體部位圖、近期變化與改善建議，並開始今日檢測</p><span class="btn" style="margin-top:8px">前往登入</span></a>
    <a class="role" href="#/login/therapist" style="text-decoration:none;color:inherit"><div class="ic">🩺</div><h2>治療師登入</h2>
      <p class="muted">管理個案、查看歷年資料與每次量測細節、標記資料讓 AI 學習</p><span class="btn" style="margin-top:8px">前往登入</span></a>
  </div>
  <p class="small muted" style="text-align:center;margin-top:18px">🔒 需要帳號密碼才能看到健康資料。長者／家屬帳號請向治療師索取。</p>`;
}

async function viewLogin(main, portal) {
  const isT = portal === 'therapist';
  main.innerHTML = `
  <div class="card" style="max-width:480px;margin:24px auto">
    <h1>${isT ? '🩺 治療師登入' : '👵 長者／家屬登入'}</h1>
    <form id="lf" autocomplete="on">
      <label class="fld">帳號<input type="text" id="lu" autocomplete="username" autocapitalize="off" spellcheck="false" required></label>
      <label class="fld">密碼<div class="row" style="flex-wrap:nowrap"><input type="password" id="lp" autocomplete="current-password" required>
        <button class="iconbtn" id="showpw" type="button" aria-label="顯示密碼">👁</button></div></label>
      <div id="lmsg" class="small" style="min-height:1.5em"></div>
      <div class="row"><button class="btn" type="submit" id="lgo" style="flex:1">登入</button>
        <button class="btn ghost" type="button" id="lcancel">取消</button></div>
    </form>
    <p class="small muted">${isT ? '第一次使用：帳號 admin，密碼顯示在伺服器視窗（也存在 server/data/FIRST_LOGIN.txt）。' : '忘記密碼請聯絡您的治療師重設。'}
      連續輸錯 5 次會暫停 5 分鐘。</p>
    <p class="small"><a href="#/login/${isT ? 'patient' : 'therapist'}">改用${isT ? '長者／家屬' : '治療師'}登入 →</a></p>
  </div>`;
  $('#showpw').onclick = () => { const i = $('#lp'); i.type = i.type === 'password' ? 'text' : 'password'; };
  $('#lcancel').onclick = () => { location.hash = '#/'; };
  $('#lf').addEventListener('submit', async (e) => {
    e.preventDefault();
    const msg = $('#lmsg');
    const username = normUser($('#lu').value), password = $('#lp').value;
    if (!username || !password) { msg.textContent = '請輸入帳號和密碼'; msg.style.color = 'var(--attn)'; return; }
    $('#lgo').disabled = true; msg.textContent = '登入中…'; msg.style.color = '';
    try {
      const r = await api('/api/auth/login', { body: { username, password, portal }, noRedirect: true });
      S.me = r.me; renderTopbar();
      if (!S.me.must_change) connectSSE();
      location.hash = homeOf(S.me);
    } catch (err) {
      msg.textContent = err.message; msg.style.color = 'var(--attn)'; $('#lp').value = ''; $('#lp').focus();
    } finally { $('#lgo').disabled = false; }
  });
  $('#lu').focus();
}

// ------------------------------------------------------------------ 長者／家屬
async function viewElder(main, uid) {
  const s = await api(`/api/users/${uid}/summary`);
  const L = s.latest;
  const lv = s.level;
  // 問題用建議資料庫裡的白話標題（例如「起身時太晚用力」），不顯示專業術語
  const plain = (L?.advice?.items || []).filter((a) => a.code !== 'GOOD' && a.code !== 'SIGNAL_QUALITY').map((a) => a.title);
  const bs = s.baseline_status || {};
  const statusText = lv === 'gray' && !L ? '還沒有檢測紀錄，今天來做第一次吧！'
    : s.weekly_flag === 'red' ? '最近兩週起立速度持續變慢，建議預約物理治療師。'
    : lv === 'building' ? `系統正在認識您平常的出力方式（有效 ${bs.valid_days ?? 0}／${bs.min_valid_days ?? 10} 天）；這段期間只看動作，不和別人比。`
    : L?.status?.key === 'better' ? '和剛開始相比進步了，繼續練習！'
    : L?.findings?.length ? plain.slice(0, 2).join('、') || '訊號不清楚，請重新穿戴' : '這次沒有發現明顯問題';
  const wd = Math.min(7, s.week_days ?? 0);
  main.innerHTML = `${S.me?.role === 'therapist' ? `<div class="row no-print" style="margin-bottom:10px">${backBtn(`#/patient/${uid}`, '回到個案頁')}<span class="small muted">（目前是長者看到的畫面）</span></div>` : ''}
  <div class="print-only"><h1>腿力守護者 檢測報告</h1><p>${esc(s.user.name)}・列印日期 ${new Date().toLocaleDateString('zh-TW')}</p></div>
  <div class="grid side">
    <div class="grid">
      <div class="status lv-${lv}"><div class="dot">${LEVEL_ICON[lv]}</div>
        <div class="txt"><span class="muted">${esc(s.user.name)}</span><b>${LEVEL[lv]}</b><span>${esc(statusText)}</span>
        <div class="small muted">${L ? `上次檢測：${fmtDate(L.started_at)}　5 次起立 ${num(L.sts5_time)} 秒` : ''}</div></div></div>
      <div class="card week no-print"><div class="row" style="justify-content:space-between"><b>近 7 天檢測了 ${wd} 天</b>
        <span class="small muted">${wd >= 7 ? '🎉 天天都有做，太棒了！' : wd >= 5 ? '👍 很規律，繼續保持' : '每天做一次，最能看出變化'}</span></div>
        <div class="weekdots" aria-hidden="true">${Array.from({ length: 7 }, (_, i) => `<i class="${i < wd ? 'on' : ''}"></i>`).join('')}</div></div>
      <button class="btn big no-print ${s.today_done ? 'soft' : ''}" id="measure">${s.today_done ? '✓ 今天已完成檢測<span class="small">（再做一次）</span>' : '▶ 開始今日檢測'}</button>
      <div class="row no-print"><button class="btn soft" id="sigcheck" style="flex:1">📡 訊號偵測${S.me.role === 'patient' ? '（存入我的紀錄）' : '（不存紀錄）'}</button>
        <button class="btn ghost" id="print">🖨 列印報告</button></div>
      ${L?.status && S.me?.role === 'therapist' ? `<div class="card small">判讀狀態：${statusPill(L.status)}</div>` : ''}
      <div class="card"><h2>🦵 身體部位狀況</h2><div id="body"></div><div id="regioninfo" class="small"></div></div>
    </div>
    <div class="grid">
      <div class="card"><h2>💡 怎麼改善</h2><div id="advice"></div></div>
    </div>
  </div>
  <div class="grid two" style="margin-top:16px">
    <div class="card"><h2>📈 5 次起立時間（每週）</h2><p class="small muted">越低越好；虛線是您自己的平常值</p><canvas class="chart" id="c-sts" role="img" aria-label="${esc(stsSummary(s))}"></canvas>
      <p class="chartsum">${esc(stsSummary(s))}</p></div>
    <div class="card"><h2>💪 大腿前側力量指數（每週）</h2><p class="small muted">100＝您自己的基準；低於 75＝比自己的基準少很多</p><canvas class="chart" id="c-quad" role="img" aria-label="${esc(quadSummary(s))}"></canvas>
      <p class="chartsum">${esc(quadSummary(s))}</p></div>
  </div>
  <div class="card" style="margin-top:16px"><h2>🗓 最近紀錄</h2><div class="tablewrap"><table class="wrap"><tbody>
    ${s.recent.map((r) => `<tr><td>${fmtDate(r.started_at)}</td><td>${pill(r.level)}</td><td>${num(r.sts5_time)} 秒</td></tr>`).join('') || '<tr><td class="muted">尚無紀錄</td></tr>'}
  </tbody></table></div></div>`;

  LGBody.render($('#body'), L?.regions, (r) => {
    const fs = (L?.findings || []).filter((f) => (S.catalog[f.code] || {}).region === r);
    const st = L?.regions?.[r];
    $('#regioninfo').innerHTML = `<div class="advice"><b>${esc(st?.label || r)}</b>：${LGBody.TEXT[st?.status || 'unknown']}
      ${fs.length ? '<ul>' + fs.map((f) => `<li>${esc(f.name)}</li>`).join('') + '</ul>' : '<div>這個部位這次沒有發現問題。</div>'}</div>`;
  });
  renderAdvice($('#advice'), L?.advice);
  const base = s.trend.baseline_sts5;
  LGChart.line($('#c-sts'), {
    xTime: true, yLabel: '秒', empty: '量測滿一週後會出現圖表',
    series: [{ name: '5 次起立', color: '--brand', dots: true, r: 5,
      points: s.trend.sts5.map((w, i) => ({ x: w.start, y: w.value, color: s.trend.sts5_z[i] > 2 ? '--attn' : null, label: `${fmtDate(w.start, false)} 那週：${w.value} 秒` })) }],
    hlines: base ? [{ y: base, label: `平常值 ${base} 秒` }] : [],
  });
  LGChart.line($('#c-quad'), {
    xTime: true, empty: '量測滿一週後會出現圖表',
    series: [{ name: '力量指數', color: '--good', dots: true, r: 5,
      points: s.trend.quad_index.map((w) => ({ x: w.start, y: w.value, label: `${fmtDate(w.start, false)} 那週：${w.value}` })) }],
    hlines: [{ y: 100, label: '平常' }, { y: 75, label: '留意線', color: '--watch' }],
  });
  $('#measure').onclick = () => openMeasure(+uid, () => viewElder(main, uid));
  $('#print').onclick = () => window.print();
  // 長者／家屬帳號：訊號偵測的資料直接存進自己的紀錄；治療師預覽時維持不存
  $('#sigcheck').onclick = () => (S.me.role === 'patient' ? openSignalCheck(+uid, () => viewElder(main, uid)) : openSignalCheck());
}

// 圖表的一句話摘要（看不懂圖、或用螢幕閱讀器的人也知道重點）
function stsSummary(s) {
  const w = s.trend.sts5, base = s.trend.baseline_sts5;
  if (!w.length) return '量測滿一週後，這裡會說明您的起立速度變化。';
  const last = w[w.length - 1].value;
  if (!base) return `最近一週 5 次起立約 ${last} 秒；再多量幾次就能和您的平常值比較。`;
  const pct = Math.round((last - base) / base * 100);
  return `最近一週 ${last} 秒，${Math.abs(pct) < 5 ? '和平常差不多' : pct > 0 ? `比平常慢 ${pct}%` : `比平常快 ${-pct}%，進步了`}。`;
}
function quadSummary(s) {
  const q = s.trend.quad_index;
  if (!q.length) return '量測滿一週後，這裡會說明您大腿前側的出力。';
  const v = q[q.length - 1].value;
  return `最近一週力量指數 ${v}，${v < 75 ? '比自己的基準少很多，要留意' : v < 90 ? '比自己的基準稍少' : v > 110 ? '比自己的基準更有力' : '和自己的基準相近'}。`;
}

function renderAdvice(el, adv) {
  if (!adv) { el.innerHTML = '<p class="muted">完成第一次檢測後，這裡會出現建議。</p>'; return; }
  el.innerHTML = adv.items.map((a) => `
    <div class="advice"><h3>${esc(a.title)}</h3>${a.why ? `<p>${esc(a.why)}</p>` : ''}${a.text ? `<p>${esc(a.text)}</p>` : ''}
    ${a.tips?.length ? `<b>小技巧</b><ul>${a.tips.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>` : ''}
    ${(a.exercises || []).map((x) => `<div class="ex"><b>🏋 ${esc(x.name)}</b><span>${esc(x.how)}</span><span class="small muted">${esc(x.dose)}</span></div>`).join('')}
    </div>`).join('') +
    `<details><summary><b>⚠ 安全提醒</b></summary><ul>${adv.safety.map((t) => `<li>${esc(t)}</li>`).join('')}</ul></details>
     <p class="small muted">${esc(adv.disclaimer)}</p>`;
}

// ------------------------------------------------------------------ 量測流程
const SAFETY = ['椅子穩固、椅背靠牆、沒有輪子', '穿防滑鞋（或赤腳），地面不濕滑', '今天沒有頭暈、胸痛或膝蓋劇痛',
  '旁邊有家人或照顧者陪同', '腿套已穿好，電極已用清水沾濕並對準標記'];

// ------------------------------------------------------------------ 訊號偵測（治療師：不存紀錄；長者／家屬：存入自己的紀錄）
// 原始訊號中線：MyoWare RAW 輸出約為供電的一半（UNO R4 接 5V ≈ 2500 mV）；偏離太多代表接錯腳或沒供電
const midlineOk = (mv) => mv > 1000 && mv < 4000;
const CH_NAMES = ['CH1 大腿前側（A0）', 'CH2 大腿後側（A1）'];

const onlineDevices = async () => (await api('/api/devices')).filter((d) => d.online);
// 找不到裝置時的說明；有裝置被身分驗證擋下時改說明原因
const noDeviceHint = async (def) => {
  const b = await api('/api/devices/blocked').catch(() => []);
  if (!b.length) return def;
  return b.some((x) => x.reason === 'unsigned')
    ? '偵測到裝置，但它的韌體沒有身分驗證，所以沒有接受資料。請用這台電腦上的程式重新上傳一次韌體。'
    : '偵測到裝置，但身分驗證沒有通過。若剛開機請稍等幾秒再試；持續發生時，請用這台電腦上的程式重新上傳韌體。';
};
const deviceSelect = (devs, id) => `<select id="${id}">${devs.map((d) => `<option value="${d.id}">${d.id}（${d.ip}）</option>`).join('')}</select>`;
const waitSessionEnd = (dev, ms) => waitFor((m) => (m.type === 'session_done' || m.type === 'session_error') && m.device === dev, ms);
const waitRecorded = (dev) => waitFor((m) => m.type === 'session_recorded' && m.device === dev, 180000);

// saveUid 有值：偵測期間的訊號會錄下來，按停止（或關閉）後分析並存到該長者的紀錄
function openSignalCheck(saveUid = null, onDone = null) {
  const save = saveUid != null;
  const m = openModal(`<div class="sheet"><h2>📡 訊號偵測</h2>
    <p class="small muted">即時查看肌電感測器的訊號，${save ? '<b>停止後會自動存到您的量測紀錄</b>（每次最長 90 秒）' : '<b>不會存成量測紀錄</b>'}。放鬆時數值應該很低，大腿用力時應明顯升高。</p>
    <div id="sbody"><div class="spinner"></div></div>
    <div class="row" style="margin-top:14px"><button class="btn ghost" id="sclose">關閉</button></div></div>`);
  const body = $('#sbody', m);
  let dev = null, on = false, timer = null;
  const HIST_N = 150;              // 最近 15 秒的強度（每 0.1 秒一點）
  const hist = [[], []];

  const setBtn = () => {
    const b = $('#s-toggle', body); if (!b) return;
    b.textContent = on ? '■ 停止偵測' : '▶ 開始偵測'; b.classList.toggle('danger', on);
  };
  const stop = async () => {
    clearInterval(timer); timer = null;
    if (!on || !dev) return;
    on = false; setBtn();
    if (!save) { try { await api(`/api/devices/${dev}/monitor`, { body: { on: false } }); } catch { } return; }
    const done = waitSessionEnd(dev, 60000);
    try { await api('/api/sessions/stop', { body: { device_id: dev } }); } catch { }
    await saved(done);
  };
  // 伺服器分析完成後回報（手動停止，或錄滿 90 秒自動停止都會走這裡）
  const saved = async (done) => {
    try {
      const msg = await done;
      toast(msg.type === 'session_done' ? '訊號資料已存到量測紀錄' : `存檔失敗：${msg.error}`);
    } catch { toast('沒有收到存檔結果，請稍後到紀錄查看'); }
  };
  const close = async () => { document.removeEventListener('lg-live', onLive); m.remove(); await stop(); onDone && onDone(); };
  $('#sclose', m).onclick = close;

  function draw() {
    const cv = $('#s-chart', body); if (!cv) return;
    const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
    cv.width = w * dpr; cv.height = h * dpr;
    const g = cv.getContext('2d'); g.scale(dpr, dpr);
    const css = getComputedStyle(document.documentElement);
    const max = Math.max(50, ...hist[0], ...hist[1]) * 1.1;
    g.strokeStyle = css.getPropertyValue('--line'); g.lineWidth = 1;
    g.font = '12px sans-serif'; g.fillStyle = css.getPropertyValue('--ink2');
    for (const y of [0, 0.5, 1]) {
      const py = h - y * (h - 16) - 8;
      g.beginPath(); g.moveTo(0, py); g.lineTo(w, py); g.stroke(); g.fillText(`${Math.round(max * y)} µV`, 4, py - 2);
    }
    [css.getPropertyValue('--brand'), css.getPropertyValue('--watch')].forEach((col, c) => {
      g.strokeStyle = col; g.lineWidth = 2; g.beginPath();
      hist[c].forEach((v, i) => {
        const x = w - (hist[c].length - 1 - i) * (w / (HIST_N - 1)), y = h - (v / max) * (h - 16) - 8;
        i ? g.lineTo(x, y) : g.moveTo(x, y);
      });
      g.stroke();
    });
  }

  function onLive() {
    const d = S.live[dev]; if (!d || !on) return;
    [0, 1].forEach((c) => {
      const v = d.env[c] || 0;
      hist[c].push(v); if (hist[c].length > HIST_N) hist[c].shift();
      const el = $(`#s-v${c}`, body); if (!el) return;
      el.textContent = num(v, 1);
      $(`#s-g${c}`, body).style.width = Math.min(100, v / 3) + '%';
      $(`#s-sat${c}`, body).classList.toggle('hidden', !(d.sat & (1 << c)));
    });
    draw();
  }
  document.addEventListener('lg-live', onLive);

  async function refreshStatus() {
    const d = (await api('/api/devices').catch(() => [])).find((x) => x.id === dev);
    const st = $('#s-stat', body); if (!st) return;
    if (!d || !d.online) { st.innerHTML = '<span class="pill red">裝置離線</span>'; return; }
    const s = d.status || {};
    st.innerHTML = `Wi-Fi 訊號 ${s.rssi ?? '—'} dBm・送不出去的封包 ${s.dropped ?? 0}・漏掉的取樣點 ${s.overruns ?? 0}${d.recording ? '・<b>正在正式量測</b>' : ''}`;
  }

  async function start() {
    const renew = () => api(`/api/devices/${dev}/monitor`, { body: { on: true } });
    try { await (save ? api('/api/sessions/start', { body: { device_id: dev, user_id: saveUid, mode: 'monitor' } }) : renew()); } catch (e) { toast(e.message); return; }
    on = true; hist[0].length = 0; hist[1].length = 0; setBtn();
    if (save) {
      const done = waitSessionEnd(dev, 180000);
      waitRecorded(dev).then(() => { if (on) { on = false; clearInterval(timer); timer = null; setBtn(); saved(done); } }).catch(() => { });
    }
    // 每 10 秒更新狀態；不存紀錄時順便續約：網頁關掉沒續約，伺服器 30 秒後會自動請裝置停止
    timer = setInterval(() => { if (!save) renew().catch(() => { }); refreshStatus(); }, 10000);
    refreshStatus();
  }

  async function calibrate() {
    const box = $('#s-cal', body);
    const was = on; if (on) await stop();
    $('#s-calbtn', body).disabled = true;
    box.innerHTML = '<div class="spinner"></div><p style="text-align:center">請放鬆、不要動，約 3 秒…</p>';
    const p = waitFor((msg) => msg.type === 'cal' && msg.device === dev, 10000);
    try {
      await api(`/api/devices/${dev}/calibrate`, { body: {} });
      const { cal } = await p;
      box.innerHTML = cal.rest_rms_uv.map((r, i) => {
        const mid = cal.mid_mv[i], okMid = midlineOk(mid);
        const cls = !okMid ? 'red' : r < 15 ? 'green' : r < 30 ? 'yellow' : 'red';
        const txt = !okMid ? '接線異常' : r < 15 ? '良好' : r < 30 ? '尚可' : '雜訊大';
        return `<div class="contact"><span>${CH_NAMES[i]}<br><span class="small muted">中線 ${num(mid, 0)} mV・靜息雜訊 ${num(r)} µV・60Hz ${num(cal.mains_ratio[i] * 100, 0)}%</span></span>
          <span class="pill ${cls}">${txt}</span></div>`;
      }).join('') + (cal.mid_mv.some((v) => !midlineOk(v))
        ? '<p class="small">中線應約 2500 mV（5V 的一半）。偏離太多通常是：訊號線接到 <b>ENV</b> 而不是 <b>RAW</b>、MyoWare 的＋／－沒接好，或訊號線沒插緊。</p>' : '');
    } catch { box.innerHTML = '<p>沒有收到結果，請確認裝置在線後再試一次。</p>'; }
    $('#s-calbtn', body).disabled = false;
    if (was && !save) start();   // 存紀錄模式不自動重錄，避免多出一筆
  }

  (async () => {
    const devs = await onlineDevices();
    if (!devs.length) {
      body.innerHTML = `<p>${await noDeviceHint('找不到裝置。請確認裝置已開機（點陣顯示「✓」或「？」）、和電腦連同一個網路、伺服器正在執行。')}</p>`;
      return;
    }
    dev = devs[0].id;
    body.innerHTML = `${devs.length > 1 ? deviceSelect(devs, 's-dev') : `<p class="muted small">裝置 ${dev}</p>`}
      <div class="row"><button class="btn big" id="s-toggle">▶ 開始偵測</button><button class="btn soft" id="s-calbtn">電極檢查（3 秒）</button></div>
      <div id="s-cal"></div>
      ${[0, 1].map((c) => `<p class="small" style="margin-bottom:4px">${CH_NAMES[c]}：<b id="s-v${c}">—</b> µV <span id="s-sat${c}" class="pill red hidden">飽和</span></p>
        <div class="gauge"><div id="s-g${c}" style="width:0${c ? ';background:var(--watch)' : ''}"></div></div>`).join('')}
      <canvas id="s-chart" style="width:100%;height:160px;margin-top:12px;display:block"></canvas>
      <p class="small muted">青綠線＝CH1、橘線＝CH2，最近 15 秒。放鬆時通常低於 15 µV；用力時升高到數十～數百 µV。</p>
      <p class="small muted" id="s-stat"></p>`;
    if ($('#s-dev', body)) $('#s-dev', body).onchange = async (e) => { await stop(); dev = e.target.value; };
    $('#s-toggle', body).onclick = () => (on ? stop() : start());
    $('#s-calbtn', body).onclick = calibrate;
    refreshStatus();
  })().catch((e) => { body.innerHTML = `<p>${esc(e.message)}</p>`; });
}

function openMeasure(uid, onDone) {
  const m = openModal('<div class="sheet"><div class="steps">' + '<i></i>'.repeat(5) + '</div><div id="mbody"></div><div class="row" style="margin-top:14px"><button class="btn ghost" id="mclose">取消</button></div></div>');
  const body = $('#mbody', m);
  let cleanup = () => { };
  const ctx = { uid, device: null, arm: 0, recording: false };
  const close = () => { cleanup(); m.remove(); onDone && onDone(); };
  // 「取消」：量測進行中會先請裝置停止
  $('#mclose', m).onclick = () => {
    if (!ctx.recording) return close();
    confirmBox('量測還在進行，確定要停止並離開嗎？', '停止並離開', async () => {
      try { await api('/api/sessions/stop', { body: { device_id: ctx.device } }); } catch { }
      ctx.recording = false; close();
    });
  };
  const step = (i) => $$('.steps i', m).forEach((x, j) => x.classList.toggle('on', j <= i));

  // 1. 安全確認
  step(0);
  body.innerHTML = `<h2>開始前的安全確認</h2>${SAFETY.map((t, i) => `<label class="chk"><input type="checkbox" data-i="${i}"> ${t}</label>`).join('')}
    <button class="btn big" id="next" disabled>都確認了，下一步</button>`;
  const boxes = $$('input', body);
  boxes.forEach((b) => b.onchange = () => ($('#next', body).disabled = !boxes.every((x) => x.checked)));
  $('#next', body).onclick = pickDevice;

  async function pickDevice() {
    step(1);
    const devs = await onlineDevices();
    if (!devs.length) {
      body.innerHTML = `<h2>找不到裝置</h2><p>${await noDeviceHint('請確認：裝置已開機（板上點陣顯示「✓」或「？」；顯示「✕」代表連不上 Wi-Fi）、和電腦連同一個 Wi-Fi、電腦上的伺服器正在執行。')}</p>
        <button class="btn soft" id="retry">重新尋找</button>
        ${S.me.role === 'patient' ? '' : '<hr><p class="small muted">沒有硬體時，可以用模擬資料體驗完整流程：</p><button class="btn ghost" id="sim">用模擬資料示範一次</button>'}`;
      $('#retry', body).onclick = pickDevice;
      if ($('#sim', body)) $('#sim', body).onclick = async () => { step(3); analyzing(); const r = await api('/api/demo/simulate', { body: { user_id: uid } }); showResult(r.session_id); };
      return;
    }
    ctx.device = devs[0].id;
    body.innerHTML = `<h2>電極檢查</h2>
      ${devs.length > 1 ? deviceSelect(devs, 'dev') : `<p class="muted small">裝置 ${devs[0].id}${devs[0].status.battery_mv ? `・電量 ${(devs[0].status.battery_mv / 1000).toFixed(2)} V` : ''}</p>`}
      <p>請<b>坐好、腿放鬆、不要動</b>，按下按鈕後靜坐 3 秒。</p>
      <button class="btn big" id="cal">開始電極檢查</button><div id="calres"></div>`;
    if ($('#dev', body)) $('#dev', body).onchange = (e) => (ctx.device = e.target.value);
    $('#cal', body).onclick = async () => {
      $('#cal', body).disabled = true; $('#calres', body).innerHTML = '<div class="spinner"></div><p style="text-align:center">靜坐中…</p>';
      const p = waitFor((msg) => msg.type === 'cal' && msg.device === ctx.device, 10000);
      await api(`/api/devices/${ctx.device}/calibrate`, { body: {} });
      try { const msg = await p; showCal(msg.cal); } catch { $('#calres', body).innerHTML = '<p>沒有收到結果，請再試一次。</p>'; $('#cal', body).disabled = false; }
    };
  }

  function showCal(cal) {
    const grade = (rms, mains) => rms < 15 && mains < 0.1 ? ['good', '良好'] : rms < 30 ? ['yellow', '尚可'] : ['red', '不良'];
    const names = ['大腿前側電極', '大腿後側電極'];
    const g = cal.rest_rms_uv.map((r, i) => (cal.mid_mv && !midlineOk(cal.mid_mv[i]) ? ['red', '接線異常'] : grade(r, cal.mains_ratio[i])));
    const bad = g.some((x) => x[0] === 'red');
    $('#calres', body).innerHTML = g.map((x, i) => `<div class="contact"><span>${names[i]}<br><span class="small muted">雜訊 ${num(cal.rest_rms_uv[i])} µV・60Hz ${num(cal.mains_ratio[i] * 100, 0)}%</span></span>
      <span class="pill ${x[0] === 'good' ? 'green' : x[0]}">${x[1]}</span></div>`).join('') +
      (cal.still ? '' : '<p class="pill yellow">剛剛有動到，姿勢基準可能不準</p>') +
      (bad ? '<p>建議：電極再沾濕一點、魔鬼氈綁緊、確認位置。</p><button class="btn soft" id="recal">重新檢查</button> ' : '') +
      `<button class="btn big" id="toarm" style="margin-top:10px">${bad ? '仍要繼續' : '下一步'}</button>`;
    if ($('#recal', body)) $('#recal', body).onclick = () => { $('#cal', body).disabled = false; $('#cal', body).click(); };
    $('#toarm', body).onclick = askArm;
  }

  function askArm() {
    step(2);
    body.innerHTML = `<h2>今天需要扶手嗎？</h2><p class="muted">有扶手和沒扶手的結果會分開比較。</p>
      <div class="grid two"><button class="btn big" data-a="0">不用扶手<br><span class="small">雙手交叉胸前</span></button>
      <button class="btn big soft" data-a="1">需要扶手</button></div>`;
    $$('[data-a]', body).forEach((b) => b.onclick = () => { ctx.arm = +b.dataset.a; record(); });
  }

  async function record() {
    step(3);
    const vbtn = () => `<button class="iconbtn" id="vtog" aria-pressed="${voice.on()}">${voice.on() ? '🔊 語音提示：開' : '🔇 語音提示：關'}</button>`;
    body.innerHTML = `<div class="row" style="justify-content:space-between"><h2 style="margin:0">準備好了嗎？</h2>${vbtn()}</div>
      <p>雙腳踩穩、${ctx.arm ? '手扶好扶手' : '雙手交叉放胸前'}。按下按鈕後會倒數 3 秒。</p>
      <div class="counter" id="cd">3</div>
      <button class="btn big" id="go">▶ 開始倒數</button>`;
    const bindVoice = () => { $('#vtog', body).onclick = (e) => { voice.set(!voice.on()); e.target.outerHTML = vbtn(); bindVoice(); }; };
    bindVoice();
    await new Promise((res) => { $('#go', body).onclick = res; });
    $('#go', body).disabled = true;
    for (const n of [3, 2, 1]) {
      if (!m.isConnected) return;               // 倒數中按了取消
      $('#cd', body).textContent = n; voice.say(String(n)); voice.buzz(60);
      await sleep(1000);
    }
    if (!m.isConnected) return;
    voice.say('開始'); voice.buzz(200);
    body.innerHTML = `<div class="row" style="justify-content:space-between"><h2 style="margin:0">請連續站起、坐下 5 次</h2>${vbtn()}</div>
      <p><b>盡量快但安全地</b>站直再坐下；站到第 5 次就完成。</p>
      <div class="counter" id="cnt" aria-live="polite">0</div><p style="text-align:center" class="muted">已站起次數</p>
      <p class="small">大腿角度</p><div class="gauge"><div id="g-ang" style="width:0"></div></div>
      <p class="small">大腿前側／後側出力</p><div class="gauge"><div id="g-e0" style="width:0"></div></div>
      <div class="gauge" style="margin-top:6px"><div id="g-e1" style="width:0;background:var(--watch)"></div></div>
      <button class="btn danger big" id="stop" style="margin-top:14px">停止</button>`;
    bindVoice();
    let said = 0;
    const onLive = () => {
      const d = S.live[ctx.device]; if (!d || !$('#cnt', body)) return;
      $('#g-ang', body).style.width = Math.min(100, Math.max(0, d.angle / 90 * 100)) + '%';
      $('#g-e0', body).style.width = Math.min(100, d.env[0] / 3) + '%';
      $('#g-e1', body).style.width = Math.min(100, (d.env[1] || 0) / 3) + '%';
      $('#cnt', body).textContent = d.reps;
      if (!ctx.recording || d.reps < said) said = d.reps;   // 開始前的舊計數不唸；裝置歸零時跟著歸零
      else if (d.reps > said && d.reps <= 5) {               // 每站起一次唸次數
        said = d.reps; voice.buzz();
        voice.say(d.reps === 5 ? '第五次，很好，慢慢坐下' : `${d.reps}`);
      }
    };
    document.addEventListener('lg-live', onLive);
    cleanup = () => document.removeEventListener('lg-live', onLive);
    const done = waitSessionEnd(ctx.device, 180000), recorded = waitRecorded(ctx.device);
    $('#stop', body).onclick = () => api('/api/sessions/stop', { body: { device_id: ctx.device } });
    try {
      await api('/api/sessions/start', { body: { device_id: ctx.device, user_id: uid, arm_support: ctx.arm } });
      ctx.recording = true;
    } catch (e) { toast(e.message); return; }
    recorded.then(() => { ctx.recording = false; cleanup(); voice.say('完成了，請坐下休息'); analyzing(); }).catch(() => { });
    try {
      const msg = await done;
      if (msg.type === 'session_error') { body.innerHTML = `<h2>分析失敗</h2><p>${esc(msg.error)}</p>`; return; }
      showResult(msg.session_id);
    } catch { body.innerHTML = '<h2>等待逾時</h2><p>請檢查裝置連線後再試一次。</p>'; }
  }

  function analyzing() { body.innerHTML = '<h2>分析中…</h2><div class="spinner"></div><p style="text-align:center" class="muted">AI 正在看您的肌肉怎麼出力</p>'; }

  async function showResult(sid) {
    step(4);
    const s = await api(`/api/sessions/${sid}`);
    const r = s.result;
    body.innerHTML = `<div class="status lv-${r.level}"><div class="dot">${LEVEL_ICON[r.level]}</div><div class="txt"><b>${LEVEL[r.level]}</b>
      5 次起立 ${num(s.sts5_time)} 秒・完成 ${s.n_reps} 次${r.level === 'building' ? `<div class="small">基準建立中（有效 ${r.baseline_status?.valid_days ?? 0}／${r.baseline_status?.min_valid_days ?? 10} 天）</div>` : ''}</div></div>
      <div id="radv"></div><button class="btn big" id="fin">完成</button>`;
    renderAdvice($('#radv', body), { ...r.advice_elder, items: r.advice_elder.items.slice(0, 1) });
    $('#fin', body).onclick = close;
    $('#mclose', m).textContent = '關閉';
  }
}

// ------------------------------------------------------------------ 治療師／管理者首頁
const daysAgo = (t) => Math.floor((Date.now() / 1000 - t) / 86400);
// 需要關注：最近一次紅／黃燈、超過 7 天沒量測，或已建立但從沒量測過
const attnReason = (u) => (u.last_level === 'red' ? '最近一次建議諮詢' : u.last_level === 'yellow' ? '最近一次需要留意'
  : !u.last_session ? '還沒有量測紀錄' : daysAgo(u.last_session) >= 7 ? `${daysAgo(u.last_session)} 天沒有量測`
  : u.review_due ? '複評到期' : !u.baseline_label && u.baseline_phase !== 'familiarization' ? '尚未初評' : '');
const needsAttention = (u) => !!attnReason(u);
// [排序鍵, 表頭, 可排序]
const USER_COLS = [['name', '姓名', 1], ['age', '年齡', 1], ['level', '最近狀況', 1], ['last', '最近量測', 1], ['n', '次數', 1],
  ['team', '診治治療師', 0], ['org', '機構', 0], ['acct', '登入帳號', 0]];

async function viewTherapist(main) {
  const admin = S.me.is_admin;
  // 各區塊分開載入：其中一個失敗不會讓整頁都看不到
  const safe = (p) => p.catch((e) => { toast(e.message); return null; });
  const [users, accounts, orgs, model, audit, stats] = await Promise.all([api('/api/users'), safe(api('/api/accounts')).then((x) => x || []),
    safe(api('/api/orgs')).then((x) => x || []), safe(api('/api/model')), admin ? safe(api('/api/audit?limit=80')).then((x) => x || []) : null,
    admin ? safe(api('/api/storage/stats')) : null]);
  const age = (by) => (by ? new Date().getFullYear() - by : '—');
  const myOrg = orgs.find((o) => o.id === S.me.org_id);
  main.innerHTML = `
  <div class="card"><div class="row"><div style="flex:1"><h2>🩺 ${admin ? '全部個案（所有機構）' : '我診治的個案'}</h2>
      <span class="small muted">${admin ? '系統管理者可看到所有機構的長者' : `${esc(myOrg?.name || '')}・只顯示由您診治的長者`}</span></div>
      <a class="btn soft" href="#/warroom">🖥 戰情室</a><button class="btn soft" id="add">＋ 新增長者</button></div>
    <form id="addform" class="hidden" style="margin:12px 0" autocomplete="off">
      <div class="grid two">
        <label class="fld">姓名<input type="text" id="f-name" required></label>
        <label class="fld">出生年（西元）<input type="number" id="f-by" min="1900" max="2030"></label>
        <label class="fld">性別<select id="f-sex"><option value="F">女</option><option value="M">男</option></select></label>
        <label class="fld">電極配置<select id="f-pl"><option value="single_leg">單腿：股外側肌＋股二頭肌</option><option value="bilateral">雙腿：左右股外側肌</option></select></label>
        ${admin ? `<label class="fld">所屬機構<select id="f-org" required><option value="">請選擇</option>${orgs.map((o) => `<option value="${o.id}">${esc(o.name)}</option>`).join('')}</select></label>
          <label class="fld">診治治療師<select id="f-ther"><option value="">（稍後在個案頁指定）</option></select></label>` : ''}
        <label class="fld">長者／家屬登入帳號（英數字）<input type="text" id="f-user" autocapitalize="off" spellcheck="false"></label>
        <label class="fld">初始密碼（至少 6 碼）<input type="text" id="f-pw"></label>
      </div>
      <p class="small muted">${admin ? '' : `長者會加入「${esc(myOrg?.name || '')}」，並由您診治。`}帳號密碼可先留空，之後在個案頁再建立。</p>
      <div class="row"><button class="btn" type="submit">儲存</button><button class="btn ghost" type="button" id="f-cancel">取消</button></div>
    </form>
    ${users.length ? `<div class="row" style="margin:10px 0"><input type="search" id="u-q" placeholder="🔍 搜尋姓名或帳號" style="flex:1;min-width:180px" aria-label="搜尋個案">
      <div class="seg" id="u-filter"><button data-f="all" class="on">全部 ${users.length}</button><button data-f="attn">⚠ 需要關注 ${users.filter(needsAttention).length}</button></div></div>` : ''}
    <div class="tablewrap"><table><thead><tr>${USER_COLS.filter((c) => admin || c[0] !== 'org').map((c) => `<th${c[2] ? ` class="sort" data-k="${c[0]}" tabindex="0"` : ''}>${c[1]}</th>`).join('')}</tr></thead><tbody id="u-rows"></tbody></table></div></div>
  <div class="grid two" style="margin-top:16px">
    <div class="card" ${admin ? 'style="grid-column:1/-1"' : ''}><h2>👥 ${admin ? '帳號管理（所有機構）' : '同機構治療師'}</h2><div id="accts"></div></div>
    ${admin ? '<div class="card"><h2>🏥 機構</h2><div id="orgs"></div></div>' : ''}
    ${admin ? `<div class="card"><h2>🔍 存取紀錄</h2><p class="small muted">誰在什麼時候登入、看了哪位長者的資料（最近 80 筆，僅系統管理者可見）</p>
      <div class="tablewrap" style="max-height:340px;overflow:auto"><table><thead><tr><th>時間</th><th>帳號</th><th>動作</th><th>對象</th><th>來源</th></tr></thead><tbody>
      ${audit.map((x) => `<tr><td>${fmtDate(x.t)}</td><td>${esc(x.account)}</td><td>${esc(AUDIT[x.action] || x.action)}</td><td class="small">${esc(x.target)}</td><td class="small muted">${esc(x.ip)}</td></tr>`).join('')}
      </tbody></table></div></div>` : ''}
    <div class="card"><h2>🤖 AI 模型</h2><div id="model"></div></div>
    ${admin ? '<div class="card"><h2>🗄 資料庫</h2><div id="storage"></div></div>' : ''}
  </div>`;
  // 個案列表：搜尋、篩選「需要關注」、點表頭排序（篩選條件記在這台裝置）
  const st = { q: '', f: pref.get('ufilter', 'all'), k: pref.get('usort', 'attn'), dir: 1 };
  const LVR = { red: 3, yellow: 2, green: 1, building: 0, gray: 0 };
  const key = {
    attn: (u) => -(needsAttention(u) ? 10 + (LVR[u.last_level] || 0) : LVR[u.last_level] || 0),
    name: (u) => u.name, age: (u) => -(u.birth_year || 0), level: (u) => -(LVR[u.last_level] || 0),
    last: (u) => -(u.last_session || 0), n: (u) => -u.n_sessions,
  };
  const renderRows = () => {
    const q = st.q.trim().toLowerCase();
    const rows = users.filter((u) => (st.f !== 'attn' || needsAttention(u)) &&
      (!q || u.name.toLowerCase().includes(q) || (u.account || '').toLowerCase().includes(q)))
      .sort((a, b) => { const x = key[st.k](a), y = key[st.k](b); return (x < y ? -1 : x > y ? 1 : 0) * st.dir; });
    $('#u-rows').innerHTML = rows.map((u) => `<tr class="click" data-u="${u.id}" tabindex="0"><td>${esc(u.name)}${needsAttention(u) ? ` <span class="pill red" title="${esc(attnReason(u))}">⚠</span>` : ''}</td><td>${age(u.birth_year)}</td><td>${pill(u.last_level)}${u.review_due ? ' <span class="pill yellow">複評到期</span>' : ''}${u.baseline_label ? ` <span class="pill blue" title="${esc(LABEL_NAME[u.baseline_label])}">${u.baseline_label === 'normal' ? '初評正常' : u.baseline_label}</span>` : ''}</td>
      <td>${u.last_session ? fmtDate(u.last_session) : '—'}${u.last_session && daysAgo(u.last_session) >= 7 ? ` <span class="small" style="color:var(--attn)">${daysAgo(u.last_session)} 天前</span>` : ''}</td><td>${u.n_sessions}</td><td class="small">${esc((u.therapists || []).join('、')) || '<span class="muted">未指定</span>'}</td>
      ${admin ? `<td class="small">${esc(u.org_name || '')}</td>` : ''}<td>${u.account ? esc(u.account) : '<span class="muted">未建立</span>'}</td></tr>`).join('')
      || `<tr><td class="muted" colspan="8">${!users.length ? (admin ? '尚無個案。' : '目前沒有由您診治的長者；可按「新增長者」，或請同機構治療師把您加入診治名單。') : '沒有符合條件的個案'}</td></tr>`;
    $$('#u-rows [data-u]').forEach((r) => {
      r.onclick = () => (location.hash = `#/patient/${r.dataset.u}`);
      r.onkeydown = (e) => e.key === 'Enter' && r.click();
    });
    $$('th.sort').forEach((th) => th.dataset.dir = th.dataset.k === st.k ? (st.dir > 0 ? '▼' : '▲') : '');
  };
  if ($('#u-q')) {
    $('#u-q').oninput = (e) => { st.q = e.target.value; renderRows(); };
    $$('#u-filter button').forEach((b) => b.classList.toggle('on', b.dataset.f === st.f));
    segButtons('#u-filter', (d) => { st.f = d.f; pref.set('ufilter', st.f); renderRows(); });
  }
  $$('th.sort').forEach((th) => {
    th.onclick = () => { st.dir = st.k === th.dataset.k ? -st.dir : 1; st.k = th.dataset.k; pref.set('usort', st.k); renderRows(); };
    th.onkeydown = (e) => e.key === 'Enter' && th.click();
  });
  renderRows();
  const form = $('#addform');
  $('#add').onclick = () => showForm(form, $('#f-name'));
  $('#f-cancel').onclick = () => hideForm(form);
  if (admin) $('#f-org').onchange = () => {
    const oid = +$('#f-org').value;
    $('#f-ther').innerHTML = '<option value="">（稍後在個案頁指定）</option>' + accounts.filter((a) => a.role === 'therapist' && !a.is_admin && a.org_id === oid && a.active)
      .map((a) => `<option value="${a.id}">${esc(a.display_name)}（${esc(a.username)}）</option>`).join('');
  };
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = { name: $('#f-name').value, birth_year: +$('#f-by').value || null, sex: $('#f-sex').value, placement: $('#f-pl').value };
    if (admin) { body.org_id = +$('#f-org').value; if ($('#f-ther').value) body.therapist_ids = [+$('#f-ther').value]; }
    const un = normUser($('#f-user').value), pw = $('#f-pw').value;
    if (un || pw) body.account = { username: un, password: pw };
    try {
      const r = await api('/api/users', { body });
      if (r.account_error) toast('長者已建立，但帳號沒建立成功：' + r.account_error, 6000);
      viewTherapist(main);
    } catch (err) { toast(err.message); }
  });
  renderAccounts($('#accts'), accounts, orgs, () => viewTherapist(main));
  if (admin) renderOrgs($('#orgs'), orgs, () => viewTherapist(main));
  if (model) renderModel($('#model'), model); else $('#model').innerHTML = '<p class="muted">無法載入</p>';
  if (admin && stats) renderStorage($('#storage'), stats);
}

const AUDIT = { login: '登入', logout: '登出', login_fail: '登入失敗', view_user: '查看個案', view_session: '查看量測',
  export_csv: '匯出資料', create_user: '新增長者', create_account: '建立帳號', reset_password: '重設密碼',
  change_password: '修改密碼', set_active: '停用／啟用帳號', reset_baseline: '重設錨點基準', create_org: '新增機構',
  param_change: '調整個人參數', assessment_initial: '治療師初評', assessment_review: '定期複評',
  team_add: '加入診治治療師', team_remove: '移除診治治療師', reset_password_local: '在伺服器電腦上重設密碼' };
const ROLE_NAME = (a) => (a.is_admin ? '系統管理者' : a.role === 'therapist' ? '治療師' : '長者／家屬');

function renderAccounts(el, list, orgs, refresh) {
  const admin = S.me.is_admin;
  const rows = admin ? list : list.filter((a) => a.role === 'therapist');
  el.innerHTML = `<div class="tablewrap" style="max-height:340px;overflow:auto"><table><thead><tr><th>帳號</th><th>名稱</th>${admin ? '<th>身分</th><th>機構</th>' : ''}<th>上次登入</th>${admin ? '<th></th>' : ''}</tr></thead><tbody>
    ${rows.map((a) => `<tr><td>${esc(a.username)}${a.active ? '' : ' <span class="pill gray">停用</span>'}</td><td>${esc(a.display_name)}</td>
      ${admin ? `<td class="small">${ROLE_NAME(a)}</td><td class="small">${esc(a.org_name || (a.is_admin ? '（全部）' : ''))}</td>` : ''}
      <td class="small">${a.last_login ? fmtDate(a.last_login) : '—'}</td>
      ${admin ? `<td>${a.id === S.me.id ? '<span class="muted small">（自己）</span>' : `<button class="iconbtn" data-act="${a.id}" data-on="${a.active ? 0 : 1}">${a.active ? '停用' : '啟用'}</button>
        <button class="iconbtn" data-pw="${a.id}" data-un="${esc(a.username)}" data-role="${a.role}">重設密碼</button>`}</td>` : ''}</tr>`).join('')}
    </tbody></table></div>
    ${admin ? `<button class="btn soft" id="addt" style="margin-top:10px">＋ 新增治療師</button>
    <form id="tform" class="hidden" autocomplete="off" style="margin-top:10px">
      <label class="fld">帳號（英數字）<input type="text" id="t-user" autocapitalize="off" spellcheck="false" required></label>
      <label class="fld">顯示名稱<input type="text" id="t-name"></label>
      <label class="fld">所屬機構<select id="t-org"><option value="">請選擇</option>${orgs.map((o) => `<option value="${o.id}">${esc(o.name)}</option>`).join('')}</select></label>
      <label class="chk" style="min-height:0"><input type="checkbox" id="t-admin"> 設為系統管理者（可看所有機構與存取紀錄）</label>
      <label class="fld">初始密碼（至少 8 碼，含英文與數字；對方第一次登入要改）<input type="text" id="t-pw" required></label>
      <div class="row"><button class="btn" type="submit">建立</button><button class="btn ghost" type="button" id="t-cancel">取消</button></div>
    </form>
    <form id="pwform" class="hidden advice" autocomplete="off" style="margin-top:10px">
      <b id="pw-who"></b><label class="fld">新密碼<input type="text" id="r-pw" required></label>
      <div class="row"><button class="btn" type="submit">重設</button><button class="btn ghost" type="button" id="r-cancel">取消</button></div>
    </form>` : '<p class="small muted">治療師帳號由系統管理者建立與管理。</p>'}`;
  if (!admin) return;
  const f = $('#tform', el), pf = $('#pwform', el);
  $('#addt', el).onclick = () => showForm(f, $('#t-user', el));
  $('#t-cancel', el).onclick = () => hideForm(f);
  $('#t-admin', el).onchange = (e) => { $('#t-org', el).disabled = e.target.checked; };
  f.addEventListener('submit', async (e) => {
    e.preventDefault();
    const isAdmin = $('#t-admin', el).checked;
    if (!isAdmin && !$('#t-org', el).value) return toast('請選擇所屬機構');
    try {
      await api('/api/accounts', { body: { role: 'therapist', username: normUser($('#t-user', el).value), display_name: $('#t-name', el).value,
        org_id: +$('#t-org', el).value || null, is_admin: isAdmin, password: $('#t-pw', el).value } });
      toast('已建立帳號，對方第一次登入需改密碼'); refresh();
    } catch (err) { toast(err.message); }
  });
  let pwTarget = null;
  $$('[data-pw]', el).forEach((b) => b.onclick = () => { pwTarget = b.dataset.pw; $('#pw-who', el).textContent = `重設 ${b.dataset.un} 的密碼`; showForm(pf, $('#r-pw', el)); });
  $('#r-cancel', el).onclick = () => hideForm(pf);
  pf.addEventListener('submit', async (e) => {
    e.preventDefault();
    try { await api(`/api/accounts/${pwTarget}/password`, { body: { password: $('#r-pw', el).value } }); toast('已重設密碼'); hideForm(pf); }
    catch (err) { toast(err.message); }
  });
  $$('[data-act]', el).forEach((b) => b.onclick = () => confirmBox(`確定要${b.textContent}這個帳號？`, b.textContent, async () => {
    try { await api(`/api/accounts/${b.dataset.act}/active`, { body: { active: b.dataset.on === '1' } }); refresh(); } catch (err) { toast(err.message); }
  }));
}

function renderOrgs(el, orgs, refresh) {
  el.innerHTML = `<div class="tablewrap"><table><thead><tr><th>機構</th><th>長者人數</th></tr></thead><tbody>
    ${orgs.map((o) => `<tr><td>${esc(o.name)}</td><td>${o.n_users}</td></tr>`).join('') || '<tr><td class="muted" colspan="2">尚無機構</td></tr>'}</tbody></table></div>
    <button class="btn soft" id="addo" style="margin-top:10px">＋ 新增機構</button>
    <form id="oform" class="hidden" style="margin-top:10px"><label class="fld">機構名稱<input type="text" id="o-name" required></label>
      <div class="row"><button class="btn" type="submit">建立</button><button class="btn ghost" type="button" id="o-cancel">取消</button></div></form>`;
  const f = $('#oform', el);
  $('#addo', el).onclick = () => showForm(f, $('#o-name', el));
  $('#o-cancel', el).onclick = () => hideForm(f);
  f.addEventListener('submit', async (e) => {
    e.preventDefault();
    try { await api('/api/orgs', { body: { name: $('#o-name', el).value } }); toast('已新增機構'); refresh(); } catch (err) { toast(err.message); }
  });
}

function renderModel(el, m) {
  const meta = m.meta;
  const rows = meta ? Object.keys(meta.holdout.ml).map((k) => `<tr><td>${esc(S.catalog[k]?.name || k)}</td>
    <td>${num(meta.holdout.rule[k].auc, 2)}</td><td>${num(meta.holdout.ml[k].auc, 2)}</td><td>${num(meta.holdout.fused[k].f1, 2)}</td></tr>`).join('') : '';
  el.innerHTML = meta ? `<div class="kpis"><div class="kpi"><span class="small muted">訓練時間</span><b class="small">${esc(meta.trained_at)}</b></div>
      <div class="kpi"><span class="small muted">合成資料</span><b>${meta.n_synthetic}</b></div>
      <div class="kpi"><span class="small muted">治療師標記</span><b>${meta.n_real}</b></div>
      <div class="kpi"><span class="small muted">AI 權重</span><b>${num(m.ml_weight, 2)}</b></div></div>
      <p class="small muted">驗證成績（保留 20%）——<b>合成資料上的成績不代表真實表現</b>；標記越多真實資料，AI 權重會自動提高。</p>
      <div class="tablewrap"><table><thead><tr><th>問題</th><th>規則 AUC</th><th>AI AUC</th><th>融合 F1</th></tr></thead><tbody>${rows}</tbody></table></div>`
    : '<p>尚未有模型（伺服器啟動時會自動訓練）。</p>';
  if (!S.me.is_admin) { el.insertAdjacentHTML('beforeend', '<p class="small muted">重新訓練由系統管理者執行。</p>'); return; }
  el.insertAdjacentHTML('beforeend', `<div class="row" style="margin-top:10px"><button class="btn soft" id="retrain">${m.train?.running ? '訓練中…' : '用最新標記重新訓練'}</button></div>`);
  $('#retrain', el).onclick = async () => { await api('/api/model/retrain', { body: {} }); toast('已開始重新訓練，約需 1–3 分鐘'); };
}

function renderStorage(el, st) {
  const kb = (b) => (b / 1024).toFixed(0) + ' KB';
  const t = st.tiers || {};
  el.innerHTML = `<div class="kpis"><div class="kpi"><span class="small muted">資料庫大小</span><b>${(st.db_bytes / 1048576).toFixed(1)} MB</b></div>
    <div class="kpi"><span class="small muted">完整原始訊號</span><b>${t[0]?.sessions || 0} 筆</b><span class="small">${kb(t[0]?.raw_bytes || 0)}</span></div>
    <div class="kpi"><span class="small muted">降解析度</span><b>${t[1]?.sessions || 0} 筆</b><span class="small">${kb(t[1]?.raw_bytes || 0)}</span></div>
    <div class="kpi"><span class="small muted">只留特徵</span><b>${t[2]?.sessions || 0} 筆</b></div></div>
    <p class="small muted">越舊、越不重要的資料存得越精簡；異常或已標記的量測保留較久。系統每天自動整理一次。</p>
    <button class="btn soft" id="compact">立即整理</button>`;
  $('#compact', el).onclick = async () => { const r = await api('/api/storage/compact', { body: {} }); toast(`整理完成：${r.to_envelope} 筆降解析度、${r.to_features} 筆只留特徵`); renderStorage(el, await api('/api/storage/stats')); };
}

// ------------------------------------------------------------------ 治療師：個案頁
const noteHtml = (n) => `<div class="advice"><div class="small muted">${fmtDate(n.created_at)}・${esc(n.author)}</div>${esc(n.text)}</div>`;

async function viewPatient(main, uid) {
  const [sum, sessions, notes] = await Promise.all([api(`/api/users/${uid}/summary`), api(`/api/users/${uid}/sessions?limit=3000`), api(`/api/users/${uid}/notes`)]);
  const u = sum.user;
  const recent30 = sessions.filter((s) => Date.now() / 1000 - s.started_at < 30 * 86400);
  const qAvg = recent30.length ? recent30.reduce((a, s) => a + (s.quality_frac || 0), 0) / recent30.length : null;
  main.innerHTML = `
  <div class="row" style="margin-bottom:10px">${backBtn('#/therapist', S.me.is_admin ? '回到個案列表' : '回到我的個案')}</div>
  <div class="card"><div class="row"><div style="flex:1"><h1>${esc(u.name)}</h1>
    <span class="muted small">${u.birth_year ? new Date().getFullYear() - u.birth_year + ' 歲・' : ''}${u.sex === 'M' ? '男' : u.sex === 'F' ? '女' : ''}・電極：${u.placement === 'bilateral' ? '雙腿股外側肌' : '單腿 VL＋BF'}${u.org_name ? '・' + esc(u.org_name) : ''}</span></div>
    ${pill(sum.level)}</div>
    <div class="row" style="margin-top:10px"><a class="btn soft" href="/api/users/${uid}/export.csv" id="csv">⬇ 匯出 CSV</a>
    <a class="btn soft" href="#/elder/${uid}">👀 長者看到的畫面</a>
    <button class="btn soft" id="sigcheck">📡 訊號偵測</button>
    <button class="btn soft" id="sim">模擬量測一次</button><button class="btn ghost" id="rb">重設個人基準</button></div>
    <div class="advice" style="margin-top:12px"><b>🧑‍⚕️ 診治治療師：</b>
      <span id="team-list">${(sum.team || []).map((t) => `<span class="pill green" style="margin:2px">${esc(t.name)}
        <button class="iconbtn" data-rm="${t.id}" title="移出診治名單" style="min-height:0;padding:0 6px;border:0;background:none">✕</button></span>`).join('') || '<span class="muted">尚未指定</span>'}</span>
      <div class="row" style="margin-top:6px"><button class="btn soft" id="team-add">＋ 加入同機構治療師</button></div>
      <form id="teamform" class="hidden row" style="margin-top:8px"><select id="team-sel" style="max-width:320px"></select>
        <button class="btn" type="submit">加入</button><button class="btn ghost" type="button" id="team-cancel">取消</button></form>
    </div>
    <div class="advice" style="margin-top:12px"><b>🔑 長者／家屬登入帳號：</b>
      ${sum.account ? `${esc(sum.account.username)}${sum.account.active ? '' : '（已停用）'}　<span class="small muted">上次登入：${sum.account.last_login ? fmtDate(sum.account.last_login) : '尚未登入'}</span>
        <div class="row" style="margin-top:6px"><button class="btn soft" id="acc-reset">重設密碼</button>
        <button class="btn ghost" id="acc-toggle">${sum.account.active ? '停用帳號' : '啟用帳號'}</button></div>`
      : `<span class="muted">尚未建立</span><div class="row" style="margin-top:6px"><button class="btn soft" id="acc-new">建立帳號</button></div>`}
      <form id="accform" class="hidden" autocomplete="off" style="margin-top:8px">
        <label class="fld ${sum.account ? 'hidden' : ''}">帳號（英數字）<input type="text" id="acc-user" autocapitalize="off" spellcheck="false"></label>
        <label class="fld">${sum.account ? '新密碼' : '密碼'}（至少 6 碼）<input type="text" id="acc-pw" required></label>
        <div class="row"><button class="btn" type="submit">儲存</button><button class="btn ghost" type="button" id="acc-cancel">取消</button></div>
      </form></div></div>
  <div class="kpis" style="margin:16px 0">
    <div class="kpi"><span class="small muted">最近 5 次起立</span><b>${num(sum.latest?.sts5_time)} 秒</b></div>
    <div class="kpi"><span class="small muted">個人基準</span><b>${num(sum.trend.baseline_sts5)} 秒</b></div>
    <div class="kpi"><span class="small muted">近 30 天量測</span><b>${recent30.length} 次</b></div>
    <div class="kpi"><span class="small muted">近 30 天訊號品質</span><b>${qAvg == null ? '—' : Math.round(qAvg * 100) + '%'}</b></div>
    <div class="kpi"><span class="small muted">總量測</span><b>${sessions.length} 次</b></div></div>
  <div class="card"><h2>🗓 一年量測日曆</h2><div class="heat" id="heat"></div><div class="legend" style="justify-content:flex-start">
    <span><i style="background:var(--good)"></i>穩定</span><span><i style="background:var(--watch)"></i>留意</span><span><i style="background:var(--attn)"></i>諮詢</span><span><i style="background:var(--unk-bg)"></i>未量測</span></div></div>
  <div class="card" style="margin-top:16px" id="pt-params"><h2>🩺 初評／複評與個人參數</h2><p class="muted">載入中…</p></div>
  <div class="card" style="margin-top:16px"><h2>📊 歷年趨勢</h2>
    <div class="row"><select id="metric" style="max-width:320px">${Object.entries(METRICS).map(([k, v]) => `<option value="${k}">${v[0]}${v[1] ? `（${v[1]}）` : ''}</option>`).join('')}</select>
    <div class="seg" id="range"><button data-d="90">3 個月</button><button data-d="180">6 個月</button><button data-d="365" class="on">1 年</button><button data-d="3650">全部</button></div>
    <div class="seg" id="period"><button data-p="week" class="on">週</button><button data-p="month">月</button></div></div>
    <p class="small muted" id="mnote"></p><canvas class="chart tall" id="trend"></canvas>
    <p class="small muted">點＝每次量測（顏色＝燈號）；線＝每週／月中位數（在調參日切開，前後不混算）；色帶＝遞減基準 ±2 SD；虛線＝錨點基準；直虛線＝治療師調參日。點一下可看該次量測。</p></div>
  <div class="grid side" style="margin-top:16px">
    <div class="card"><h2>📋 量測紀錄</h2><div class="tablewrap" style="max-height:480px;overflow:auto"><table><thead><tr><th>時間</th><th>燈號</th><th>5次(秒)</th><th>次數</th><th>品質</th><th>扶手</th><th>標記</th><th>資料層</th></tr></thead><tbody>
      ${sessions.slice(0, 300).map((s) => `<tr class="click" data-s="${s.id}"><td>${fmtDate(s.started_at)}</td><td>${pill(s.level)}</td><td>${num(s.sts5_time)}</td><td>${s.n_reps ?? '—'}</td>
      <td>${s.quality_frac == null ? '—' : Math.round(s.quality_frac * 100) + '%'}</td><td>${s.arm_support ? '有' : '—'}</td><td>${(s.labels || []).length ? '✔' : ''}</td><td>${['完整', '包絡線', '特徵'][s.raw_tier]}</td></tr>`).join('')}
    </tbody></table></div>${sessions.length > 300 ? `<p class="small muted">只列出最近 300 筆（共 ${sessions.length} 筆）；較早的量測可在上方趨勢圖點選，或匯出 CSV。</p>` : ''}</div>
    <div class="card"><h2>📝 治療紀錄</h2><textarea id="note" rows="3" placeholder="例如：已教導起身前傾技巧，兩週後複評"></textarea>
      <div class="row" style="margin-top:8px"><button class="btn" id="addnote">新增紀錄</button><button class="btn ghost" id="cancelnote">取消</button></div>
      <div id="notes">${notes.map(noteHtml).join('')}</div></div>
  </div>`;

  // 熱度日曆
  const byDay = {};
  const rank = { gray: 0, building: 0, green: 1, yellow: 2, red: 3 };
  sessions.forEach((s) => { const d = new Date(s.started_at * 1000).toDateString(); if (!byDay[d] || rank[s.level] > rank[byDay[d]]) byDay[d] = s.level; });
  const start = new Date(); start.setDate(start.getDate() - 364 - start.getDay());
  let cells = '';
  for (let d = new Date(start); d <= new Date(); d.setDate(d.getDate() + 1)) {
    const lv = byDay[d.toDateString()];
    cells += `<span class="${lv || ''}" title="${d.toLocaleDateString('zh-TW')} ${lv ? LEVEL[lv] : '未量測'}"></span>`;
  }
  $('#heat').innerHTML = cells;
  $('#heat').onclick = (e) => e.target.title && toast(e.target.title);   // 手機沒有滑鼠停留，點一下顯示日期

  let days = 365, period = 'week';
  const LVC = { green: '--good', yellow: '--watch', red: '--attn', gray: '--unk', building: '--unk' };
  const draw = async () => {
    const metric = $('#metric').value;
    const t = await api(`/api/users/${uid}/trend?metric=${metric}&period=${period}&days=${days}`);
    $('#mnote').textContent = METRICS[metric][2];
    const b = t.baseline;
    LGChart.line($('#trend'), {
      xTime: true, yLabel: METRICS[metric][1],
      series: [
        { name: '每次', color: '--unk', line: false, dots: true, r: 3, points: t.points.map((p) => ({ x: p.t, y: p.v, color: LVC[p.level], id: p.id, label: `${fmtDate(p.t)}：${num(p.v, 2)}` })) },
        ...[...new Set(t.rollups.map((r) => r.segment))].map((seg) => ({ name: period === 'week' ? '週中位數' : '月平均', color: '--brand', width: 3,
          points: t.rollups.filter((r) => r.segment === seg).map((r) => ({ x: r.start, y: period === 'week' ? r.median : r.mean })) })),
      ],
      band: b && b.n >= 3 ? { y0: b.mean - 2 * b.sd, y1: b.mean + 2 * b.sd } : null,
      hlines: t.anchor ? [{ y: t.anchor.median, label: '錨點基準', color: '--ink2' }] : [],
      vlines: (t.marks || []).map((m) => ({ x: m.t, label: '調參', color: '--attn' })),
      onClick: (p) => p.id && (location.hash = `#/session/${p.id}`),
    });
  };
  $('#metric').onchange = draw;
  segButtons('#range', (d) => { days = +d.d; draw(); });
  segButtons('#period', (d) => { period = d.p; draw(); });
  draw();
  $$('[data-s]').forEach((r) => r.onclick = () => (location.hash = `#/session/${r.dataset.s}`));
  $('#csv').onclick = async (e) => {
    e.preventDefault();
    const r = await fetch(`/api/users/${uid}/export.csv`, { credentials: 'same-origin' });
    if (r.status === 401) return sessionExpired();
    const a = document.createElement('a'); a.href = URL.createObjectURL(await r.blob()); a.download = `${u.name}_量測紀錄.csv`; a.click();
  };
  $('#sim').onclick = async () => { const r = await api('/api/demo/simulate', { body: { user_id: +uid } }); location.hash = `#/session/${r.session_id}`; };
  $('#sigcheck').onclick = () => openSignalCheck();
  $('#rb').onclick = () => {
    const reason = prompt('重設錨點基準的原因（必填，例如：換電極位置、術後、狀態明顯改變）\n重設後重新走 28 天基準期，期間振幅類顯示「建立中」。');
    if (!reason || !reason.trim()) return toast('未填原因，沒有重設');
    api(`/api/users/${uid}/reset_baseline`, { body: { reason } }).then(() => { toast('已重設'); viewPatient(main, uid); }).catch((e) => toast(e.message));
  };
  renderParams($('#pt-params'), uid, () => viewPatient(main, uid));
  // 新增紀錄後直接插到最上面，不重新載入整頁（畫面不會跳回頂端）
  $('#addnote').onclick = async () => {
    const input = $('#note'), list = $('#notes');   // 先記住這一頁的元素：等待存檔時可能已換到別的頁面
    const text = input.value.trim(); if (!text) return toast('請先輸入內容');
    try { await api(`/api/users/${uid}/notes`, { body: { text } }); } catch (e) { return toast(e.message); }
    list.insertAdjacentHTML('afterbegin', noteHtml({ created_at: Date.now() / 1000, author: S.me.name, text }));
    input.value = ''; toast('已新增紀錄');
  };
  $('#cancelnote').onclick = () => { $('#note').value = ''; };
  // 診治治療師
  const tf = $('#teamform');
  $('#team-add').onclick = async () => {
    const t = await api(`/api/users/${uid}/team`);
    if (!t.candidates.length) return toast('同機構沒有其他可加入的治療師');
    $('#team-sel').innerHTML = t.candidates.map((c) => `<option value="${c.id}">${esc(c.name)}（${esc(c.username)}）</option>`).join('');
    tf.classList.remove('hidden');
  };
  $('#team-cancel').onclick = () => tf.classList.add('hidden');
  tf.addEventListener('submit', async (e) => {
    e.preventDefault();
    try { await api(`/api/users/${uid}/team`, { body: { account_id: +$('#team-sel').value, action: 'add' } }); toast('已加入'); viewPatient(main, uid); }
    catch (err) { toast(err.message); }
  });
  $$('[data-rm]').forEach((b) => b.onclick = (ev) => {
    ev.stopPropagation();
    const self = +b.dataset.rm === S.me.id;
    confirmBox(self ? '確定要把自己移出這位長者的診治名單嗎？移出後您將看不到他的資料。' : '確定要移出這位治療師嗎？', '移出', async () => {
      try { await api(`/api/users/${uid}/team`, { body: { account_id: +b.dataset.rm, action: 'remove' } }); toast('已移出'); if (self && !S.me.is_admin) location.hash = '#/therapist'; else viewPatient(main, uid); }
      catch (err) { toast(err.message); }
    });
  });
  // 長者帳號
  const af = $('#accform');
  const openAcc = () => showForm(af, sum.account ? $('#acc-pw') : $('#acc-user'));
  if ($('#acc-new')) $('#acc-new').onclick = openAcc;
  if ($('#acc-reset')) $('#acc-reset').onclick = openAcc;
  if ($('#acc-toggle')) $('#acc-toggle').onclick = () => confirmBox(`確定要${$('#acc-toggle').textContent}？`, $('#acc-toggle').textContent, async () => {
    await api(`/api/accounts/${sum.account.id}/active`, { body: { active: !sum.account.active } }); viewPatient(main, uid);
  });
  $('#acc-cancel').onclick = () => hideForm(af);
  af.addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      if (sum.account) await api(`/api/accounts/${sum.account.id}/password`, { body: { password: $('#acc-pw').value } });
      else await api('/api/accounts', { body: { role: 'patient', user_id: +uid, username: normUser($('#acc-user').value), password: $('#acc-pw').value, display_name: u.name } });
      toast(sum.account ? '密碼已重設，請告知長者／家屬新密碼' : '帳號已建立'); viewPatient(main, uid);
    } catch (err) { toast(err.message); }
  });
}

// ------------------------------------------------------------------ 治療師戰情室（大螢幕總覽，30 秒自動更新＋量測完成即時更新）
const WR_CODE = { QUAD_UNDERUSE: 'E1 前側少', COCONTRACTION: 'E2 共收縮', HAMSTRING_FIRST: 'E2 後側先', LATE_QUAD_ONSET: 'E3 前側晚',
  SLOW_STS: '起立慢', JERKY: '停頓', FATIGUE: '疲勞', ASYMMETRY: '左右差', SIGNAL_QUALITY: '訊號不良' };
function wrRing(value, total, color, label) {
  const r = 46, c = 2 * Math.PI * r, frac = total ? Math.min(1, value / total) : 0;
  return `<div class="wr-ring" role="img" aria-label="${esc(label)} ${value}"><svg viewBox="0 0 104 104">
    <circle cx="52" cy="52" r="${r}" fill="none" stroke="#0f2a5a" stroke-width="7"/>
    <circle cx="52" cy="52" r="${r}" fill="none" stroke="${color}" stroke-width="7" stroke-linecap="round" stroke-dasharray="${c * frac} ${c}"/></svg>
    <div><b>${value}</b><span>${esc(label)}</span></div></div>`;
}
function wrSpark(vals) {
  const v = vals.filter((x) => x != null && isFinite(x));
  if (v.length < 2) return '<svg></svg>';
  const lo = Math.min(...v), hi = Math.max(...v), W = 120, H = 26, span = hi - lo || 1;
  const pts = v.map((y, i) => `${(i / (v.length - 1) * W).toFixed(1)},${(H - 3 - (y - lo) / span * (H - 6)).toFixed(1)}`).join(' ');
  const up = v[v.length - 1] > v[0] * 1.05;    // 起立時間變長＝變慢
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><polyline points="${pts}" fill="none" stroke="${up ? '#ff4d5e' : '#35d0e6'}" stroke-width="1.8"/></svg>`;
}
async function viewWarroom(main) {
  let data, filter = pref.get('wrfilter', 'all');
  const tile = (x, i) => {
    const age = x.birth_year ? new Date().getFullYear() - x.birth_year : '—';
    const cls = (v, bad, warn) => (v == null ? '' : bad(v) ? 'bad' : warn(v) ? 'warn' : 'ok');
    const nrms = x.ag_rel == null ? null : Math.round(x.ag_rel * 100);
    const chips = [];
    if (x.label) chips.push(`<span class="wr-chip acc" title="${esc(LABEL_NAME[x.label])}">${x.label === 'normal' ? '初評 正常' : '初評 ' + x.label}</span>`);
    else if (x.n_sessions) chips.push('<span class="wr-chip dim">未初評</span>');
    if (x.review_due) chips.push('<span class="wr-chip watch">複評到期</span>');
    if (x.baseline?.phase === 'building' || x.baseline?.phase === 'familiarization') chips.push(`<span class="wr-chip dim">基準 ${x.baseline.valid_days}/${x.baseline.min_valid_days}天</span>`);
    x.findings.forEach((f) => chips.push(`<span class="wr-chip ${f.code === 'SIGNAL_QUALITY' ? 'dim' : f.p >= 0.8 ? 'attn' : ''}" title="${esc(f.name)}${f.preliminary ? '（初步）' : ''}">${esc(WR_CODE[f.code] || f.code)}${f.preliminary ? '?' : ''}</span>`));
    const st = x.status;
    return `<div class="wr-tile ${x.level || 'gray'}" data-u="${x.id}" tabindex="0" role="button" aria-label="${esc(x.name)}：${esc(LEVEL[x.level] || '')}">
      <div class="wr-top"><span class="wr-no">${String(i + 1).padStart(2, '0')}</span><span class="wr-name">${esc(x.name.replace('（示範）', ''))}</span>
        <span class="wr-meta">${x.sex === 'M' ? 'M' : 'F'}/${age}/${x.days_followed} 天</span><span class="wr-dot ${x.level}" title="${esc(LEVEL[x.level] || '')}"></span></div>
      <div class="wr-body"><div class="wr-vit">
        <div style="grid-column:1/-1"><span class="k">5次起立</span><span class="v big">${num(x.sts5_time)}</span><span class="u">秒</span></div>
        <div><span class="k">前側力量</span><span class="v ${cls(nrms, (v) => v < 75, (v) => v < 90)}">${nrms ?? '—'}</span><span class="u">${nrms == null ? '建立中' : '%'}</span></div>
        <div><span class="k">前側啟動</span><span class="v ${cls(x.ag_onset_ms, (v) => v > -60, (v) => v > -120)}">${num(x.ag_onset_ms, 0)}</span><span class="u">ms</span></div>
        <div><span class="k">共收縮</span><span class="v">${num(x.cci, 2)}</span></div>
        <div><span class="k">訊號</span><span class="v ${cls(x.quality, (v) => v < 0.6, (v) => v < 0.8)}">${x.quality == null ? '—' : Math.round(x.quality * 100)}</span><span class="u">%</span></div>
      </div><div class="wr-chips">${chips.slice(0, 5).join('') || '<span class="wr-chip dim">—</span>'}</div></div>
      <div class="wr-foot"><span class="wr-stat ${st?.key || ''}">${esc(st ? st.text.replace(/（請依練習方針）/, '') : LEVEL[x.level] || '')}</span>${wrSpark(x.spark)}
        <span>${x.last_session ? (daysAgo(x.last_session) ? daysAgo(x.last_session) + ' 天前' : fmtDate(x.last_session).split(' ').pop()) : '未量測'}・週 ${x.week_days}/7</span></div></div>`;
  };
  const FILTERS = { all: ['全部', () => true], attn: ['紅／黃燈', (x) => x.level === 'red' || x.level === 'yellow'],
    review: ['複評到期', (x) => x.review_due], building: ['基準建立中', (x) => x.level === 'building'] };
  const draw = () => {
    const k = data.kpi, T = k.total || 1;
    const tiles = data.tiles.filter(FILTERS[filter][1]);
    main.innerHTML = `<div class="wr">
      <div class="wr-head">
        <div class="wr-hl"><span class="wr-sub">${S.me.is_admin ? '全部機構' : '我診治的個案'}・每天跟自己比，治療師定期確認基準</span>
          <div class="wr-filters">${Object.entries(FILTERS).map(([f, [t]]) => `<button class="wr-btn ${f === filter ? 'on' : ''}" data-f="${f}">${t}</button>`).join('')}</div></div>
        <h1 class="wr-title">腿力守護者 戰情室</h1>
        <div class="wr-hr"><span class="clock" id="wr-clock"></span>
          <div class="wr-filters"><button class="wr-btn" id="wr-full">⛶ 全螢幕</button><a class="wr-btn" href="#/therapist" style="text-decoration:none">← 個案列表</a></div></div></div>
      <div class="wr-panel"><div class="wr-ptitle">今日總覽</div><div class="wr-kpis">
        ${wrRing(k.total, k.total, '#2fd38a', '追蹤個案')}${wrRing(k.red, T, '#ff4d5e', '建議諮詢')}${wrRing(k.yellow, T, '#ffc23d', '需要留意')}
        ${wrRing(k.review_due, T, '#8b6cff', '複評到期')}${wrRing(k.building, T, '#6b7699', '基準建立中')}
        ${wrRing(k.today, T, '#35d0e6', '今日已量測')}${wrRing(k.improving, T, '#2fd38a', '改善中')}${wrRing(k.stale, T, '#ff8a3d', '7天未量測')}
        <div class="wr-legend"><div><i style="background:#ff4d5e"></i>紅：建議諮詢　<i style="background:#ffc23d"></i>黃：需要留意　<i style="background:#2fd38a"></i>綠：與基準相近</div>
          <div>前側力量＝相對自己的錨點基準（100%）；「?」＝初步結果（切點【估計】）</div>
          <div>更新：${fmtDate(data.time)}・每 30 秒自動更新</div></div></div></div>
      <div class="wr-panel"><div class="wr-ptitle">個案即時狀態<small>${tiles.length} 位・依嚴重度排序</small></div>
      <div class="wr-grid">${tiles.map(tile).join('') || '<div class="wr-empty">沒有符合條件的個案</div>'}</div></div>
      <p class="wr-note">趨勢提醒，不是診斷；所有判讀由治療師確認。點一格可開啟個案頁。</p></div>`;
    $$('.wr-tile', main).forEach((el) => {
      el.onclick = () => (location.hash = `#/patient/${el.dataset.u}`);
      el.onkeydown = (e) => e.key === 'Enter' && el.click();
    });
    $$('[data-f]', main).forEach((b) => b.onclick = () => { filter = b.dataset.f; pref.set('wrfilter', filter); draw(); });
    $('#wr-full').onclick = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen?.());
    tick();
  };
  const tick = () => { const c = $('#wr-clock'); if (c) c.textContent = new Date().toLocaleTimeString('zh-TW', { hour: '2-digit', minute: '2-digit', second: '2-digit' }); };
  const load = async (auto) => { data = await api('/api/warroom' + (auto ? '?auto=1' : '')); draw(); };
  await load(false);
  const alive = () => location.hash === '#/warroom';
  const clock = setInterval(() => (alive() ? tick() : clearInterval(clock)), 1000);
  const poll = setInterval(() => (alive() ? load(true).catch(() => { }) : clearInterval(poll)), 30000);
  const onSession = () => { if (!alive()) return document.removeEventListener('lg-session', onSession); load(true).catch(() => { }); };
  document.addEventListener('lg-session', onSession);
}

// ------------------------------------------------------------------ 治療師：初評／複評、個人參數（步驟 20 B1、E1–E5）
async function renderParams(el, uid, refresh) {
  let d;
  try { d = await api(`/api/users/${uid}/assessments`); } catch (e) { el.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  const bs = d.baseline_status, rv = d.review, cur = d.assessments[0];
  const PH = { none: '尚無量測', familiarization: '熟悉期（第 1–7 天，不納入基準）', building: '基準建立中', ready: '已建立' };
  el.innerHTML = `<h2>🩺 初評／複評與個人參數</h2>
  <p class="small muted">每天由系統跟「自己的基準」比；治療師定期確認基準對不對。只能調下列個人參數（有範圍、有紀錄）；濾波、品質閘門、Onset 的 h、基準建法屬系統層，不開放個別修改。</p>
  <div class="kpis" style="margin:10px 0">
    <div class="kpi"><span class="small muted">基準期</span><b>${PH[bs.phase] || '—'}</b></div>
    <div class="kpi"><span class="small muted">有效天數</span><b>${bs.valid_days}／${bs.min_valid_days}</b></div>
    <div class="kpi"><span class="small muted">基準期閘門剔除率</span><b>${bs.reject_rate == null ? '—' : Math.round(bs.reject_rate * 100) + '%'}</b></div>
    <div class="kpi"><span class="small muted">目前初評標籤</span><b>${cur ? esc(LABEL_NAME[cur.label] || cur.label) : '尚未初評'}</b></div>
    <div class="kpi"><span class="small muted">複評</span><b>${rv.due ? '<span style="color:var(--attn)">到期</span>' : rv.next_due_at ? '下次 ' + fmtDate(rv.next_due_at, false) : '—'}</b></div></div>
  <div class="grid two">
    <form id="as-form" class="advice" autocomplete="off"><b>${cur ? '📋 定期複評' : '📋 治療師初評（熟悉期結束時）'}</b>
      <p class="small muted">看起立疊圖、兩條基準線與最近燈號後標記；之後的量測依此標籤判斷「維持／持續／改善／惡化」。</p>
      ${Object.entries(LABEL_NAME).map(([k, v]) => `<label class="chk"><input type="radio" name="as-label" value="${k}" ${cur?.label === k ? 'checked' : ''}> ${esc(v.replace('初評：', ''))}</label>`).join('')}
      <div class="grid two"><label class="fld">碼錶 5 次起立（秒）<input type="number" step="0.1" id="as-sw"></label>
        <label class="fld">握力（kg）<input type="number" step="0.1" id="as-grip"></label></div>
      <label class="fld">備註／標籤變更原因<input type="text" id="as-note" maxlength="500"></label>
      <button class="btn" type="submit">儲存${cur ? '複評' : '初評'}</button></form>
    <form id="pp-form" class="advice" autocomplete="off"><b>⚙ 個人參數</b>
      ${Object.entries(d.param_spec).map(([k, sp]) => `<label class="fld">${esc(sp.label)}（${sp.min}–${sp.max}）
        <input type="number" step="any" min="${sp.min}" max="${sp.max}" data-pp="${k}" value="${d.params[k]}"></label>`).join('')}
      <label class="fld">調整原因（必填）<input type="text" id="pp-reason" maxlength="300" required></label>
      <p class="small muted">新參數只影響之後的量測；趨勢圖會在調參日畫直線，前後不混算。</p>
      <button class="btn" type="submit">儲存參數</button></form>
  </div>
  <details style="margin-top:10px"><summary><b>🗓 複評排程</b>（每 4 週，第 5、9、13… 週）</summary>
    <div class="tablewrap"><table><thead><tr><th>週次</th><th>到期日</th><th>完成</th></tr></thead><tbody>
    ${rv.schedule.map((x) => `<tr><td>第 ${x.week} 週</td><td>${fmtDate(x.due_at, false)}</td><td>${x.done_at ? '✔ ' + fmtDate(x.done_at, false) : '<span class="pill yellow">複評到期</span>'}</td></tr>`).join('') || '<tr><td class="muted" colspan="3">第一次量測滿 4 週後出現</td></tr>'}
    </tbody></table></div></details>
  <details><summary><b>📝 調參紀錄</b>（${d.changes.length} 筆）</summary>
    <div class="tablewrap"><table><thead><tr><th>時間</th><th>治療師</th><th>項目</th><th>原值 → 新值</th><th>原因</th></tr></thead><tbody>
    ${d.changes.map((c) => `<tr><td>${fmtDate(c.t)}</td><td>${esc(c.author)}</td><td>${esc(PARAM_NAME[c.param] || c.param)}</td><td>${esc(c.old_value ?? '—')} → ${esc(c.new_value ?? '—')}</td><td class="small">${esc(c.reason)}</td></tr>`).join('') || '<tr><td class="muted" colspan="5">尚無紀錄</td></tr>'}
    </tbody></table></div></details>`;
  $('#as-form', el).addEventListener('submit', async (e) => {
    e.preventDefault();
    const label = $('input[name=as-label]:checked', el)?.value;
    if (!label) return toast('請選擇評估結果');
    try {
      await api(`/api/users/${uid}/assessments`, { body: { label, sts5_stopwatch_s: $('#as-sw', el).value, grip_kg: $('#as-grip', el).value, note: $('#as-note', el).value } });
      toast('已儲存'); refresh();
    } catch (err) { toast(err.message); }
  });
  $('#pp-form', el).addEventListener('submit', async (e) => {
    e.preventDefault();
    const params = {};
    $$('[data-pp]', el).forEach((i) => { if (+i.value !== d.params[i.dataset.pp]) params[i.dataset.pp] = i.value; });
    if (!Object.keys(params).length) return toast('參數沒有變動');
    try { await api(`/api/users/${uid}/params`, { body: { params, reason: $('#pp-reason', el).value } }); toast('已儲存，之後的量測使用新參數'); refresh(); }
    catch (err) { toast(err.message); }
  });
}

// ------------------------------------------------------------------ 治療師：單次量測
async function viewSession(main, sid) {
  const s = await api(`/api/sessions/${sid}`);
  const r = s.result, f = r.features;
  const u = await api(`/api/users/${s.user_id}/summary`);
  const chNames = r.mode === 'bilateral' ? ['左股外側肌', '右股外側肌'] : ['股外側肌（前）', '股二頭肌（後）'];
  const labels = new Set(s.labels || []);
  main.innerHTML = `
  <div class="row" style="margin-bottom:10px">${backBtn(`#/patient/${s.user_id}`, `回到 ${u.user.name} 的個案頁`)}
    <span class="spacer" style="flex:1"></span>
    <a class="btn soft back ${s.prev_id ? '' : 'disabled'}" ${s.prev_id ? `href="#/session/${s.prev_id}"` : 'aria-disabled="true"'} title="鍵盤 ←">‹ 前一筆</a>
    <a class="btn soft back ${s.next_id ? '' : 'disabled'}" ${s.next_id ? `href="#/session/${s.next_id}"` : 'aria-disabled="true"'} title="鍵盤 →">下一筆 ›</a></div>
  <div class="card"><div class="row"><div style="flex:1">
    <h1>${fmtDate(s.started_at)} 量測</h1><span class="muted small">5 次起立 ${num(s.sts5_time)} 秒・完成 ${s.n_reps} 次・訊號品質 ${Math.round((f.quality_frac || 0) * 100)}%・
    ${s.arm_support ? '有扶手' : '無扶手'}・AI 權重 ${num(r.ml_weight, 2)}${r.has_baseline ? '' : '・尚未建立個人基準'}</span>
    <div class="small" style="margin-top:6px">${statusPill(r.status)}
      ${r.baseline_status ? `<span class="muted">基準期：${({ none: '—', familiarization: '熟悉期', building: '建立中', ready: '已建立' })[r.baseline_status.phase] || ''}・有效 ${r.baseline_status.valid_days}／${r.baseline_status.min_valid_days} 天${r.baseline_status.reject_rate != null ? `・閘門剔除率 ${Math.round(r.baseline_status.reject_rate * 100)}%` : ''}</span>` : ''}
      ${r.amp_ready === false ? '<span class="pill building">振幅類建立中（需基準期結束＋治療師初評）</span>' : ''}</div>
    ${(r.calibration_warnings || []).map((w) => `<p class="pill yellow">⚙ ${esc(w)}</p>`).join('')}</div>${pill(r.level)}</div></div>
  <div class="card" style="margin-top:16px"><h2>🔎 發力問題判讀（規則＋AI）</h2><div class="tablewrap"><table>
    <thead><tr><th>問題</th><th>綜合機率</th><th>規則</th><th>AI</th><th>證據</th><th>AI 主要依據</th></tr></thead><tbody>
    ${(r.scores || []).map((x) => `<tr><td>${esc(x.name)}${x.preliminary ? ' <span class="pill building" title="切點【估計】待 T4′；基準建立前的初步結果">初步</span>' : ''}</td><td style="min-width:120px"><div class="bar"><div style="width:${x.p * 100}%;background:${x.p >= .8 ? 'var(--attn)' : x.p >= .5 ? 'var(--watch)' : 'var(--good)'}"></div></div>${num(x.p, 2)}</td>
      <td>${num(x.p_rule, 2)}</td><td>${num(x.p_ml, 2)}</td><td class="small">${Object.entries(x.evidence || {}).map(([k, v]) => `${esc(k)}：${esc(v)}`).join('<br>')}</td>
      <td class="small">${(x.ml_top || []).map((t) => `${esc(t[0])}（${t[1] > 0 ? '+' : ''}${t[1]}）`).join('<br>')}</td></tr>`).join('')}
    </tbody></table></div>
    ${r.quality.reasons.length ? `<p class="pill yellow">品質問題：${r.quality.reasons.join('、')}</p>` : ''}
    <p class="small muted">電極接觸：${r.quality.contact.map((c, i) => `${chNames[i]} ${({ good: '良好', fair: '尚可', poor: '不良' })[c]}`).join('、')}　靜息 RMS：${r.quality.rest_rms_uv.map((x) => num(x)).join(' / ')} µV</p></div>
  <div class="grid two" style="margin-top:16px">
    <div class="card"><h2>大腿角度與起立分段</h2><canvas class="chart" id="c-ang"></canvas></div>
    <div class="card"><h2>肌電包絡線</h2><div class="legend" style="justify-content:flex-start"><span><i style="background:var(--brand)"></i>${chNames[0]}</span><span><i style="background:var(--watch)"></i>${chNames[1]}</span><span><i style="background:rgba(31,213,255,.25)"></i>起身階段</span></div><canvas class="chart" id="c-env"></canvas></div>
  </div>
  <div class="card" style="margin-top:16px"><h2>每次起立</h2><div class="tablewrap"><table><thead><tr><th>#</th><th>起身(秒)</th><th>峰值角速度</th><th>LDLJ</th><th>停頓峰</th>
    ${chNames.map((n) => `<th>${n} RMS</th><th>MDF</th><th>啟動(ms)</th>`).join('')}<th>CCI</th><th>品質</th></tr></thead><tbody>
    ${(r.reps || []).map((p) => `<tr><td>${p.idx + 1}</td><td>${num(p.rise_time, 2)}</td><td>${num(p.peak_rate, 0)}</td><td>${num(p.ldlj, 1)}</td><td>${p.vel_peaks}</td>
      ${p.ch.map((c) => `<td>${num(c.rms, 0)}</td><td>${num(c.mdf, 0)}</td><td>${num(c.onset_ms, 0)}</td>`).join('')}<td>${num(p.cci, 2)}</td>
      <td>${p.ch.every((c) => c.quality.pass) ? '✔' : '✘ ' + p.ch.flatMap((c) => c.quality.reasons).join(',')}</td></tr>`).join('')}
  </tbody></table></div></div>
  <div class="grid two" style="margin-top:16px">
    <div class="card"><h2>🏷 治療師標記（AI 訓練資料）</h2><p class="small muted">勾選您判斷這次「確實存在」的問題；全部不勾＝沒有問題。
      <span class="hide-sm">快捷鍵：數字鍵 1–${Object.keys(S.catalog).length} 勾選、Enter 儲存、← → 換一筆。</span></p>
      ${Object.entries(S.catalog).map(([k, v], i) => `<label class="chk"><input type="checkbox" value="${k}" ${labels.has(k) ? 'checked' : ''}> <kbd class="hide-sm">${i + 1}</kbd> ${esc(v.name)}</label>`).join('')}
      <button class="btn" id="save-label">儲存標記</button>${s.label_by ? `<span class="small muted">　上次：${esc(s.label_by)} ${fmtDate(s.labeled_at)}</span>` : ''}</div>
    <div class="card"><h2>💡 建議（治療師版）</h2><div id="tadv"></div><details><summary>長者看到的版本</summary><div id="eadv"></div></details></div>
  </div>`;

  const ser = r.series;
  if (ser) {
    const t = (i) => i / ser.fs;
    const shade = (r.reps || []).map((p) => ({ x0: p.t_start, x1: p.t_stand, color: 'rgba(31,213,255,.12)' }));
    LGChart.line($('#c-ang'), { yLabel: '度', xFmt: (v) => v + 's', shade, series: [{ name: '角度', color: '--brand', points: ser.angle.map((y, i) => ({ x: t(i), y })) }] });
    LGChart.line($('#c-env'), { yLabel: 'µV', xFmt: (v) => v + 's', shade, series: ser.env.map((e, c) => ({ name: chNames[c], color: c ? '--watch' : '--brand', points: e.map((y, i) => ({ x: t(i), y })) })) });
  } else {
    ['#c-ang', '#c-env'].forEach((id) => { $(id).outerHTML = '<p class="muted">這筆量測已壓縮為「只留特徵」，原始曲線不再保存。</p>'; });
  }
  renderAdvice($('#tadv'), r.advice_therapist);
  renderAdvice($('#eadv'), r.advice_elder);
  $('#save-label').onclick = async () => {
    const ls = $$('.chk input:checked', main).map((x) => x.value);
    try { await api(`/api/sessions/${sid}/label`, { body: { labels: ls } }); } catch (e) { return toast(e.message); }
    toast('已儲存。累積足夠標記後，請在個案列表頁按「重新訓練」');
  };
  // 鍵盤快捷鍵（大量標記用）；換頁後自動解除，打字時不觸發
  const boxes = $$('.chk input', main);
  const onKey = (e) => {
    if (location.hash !== `#/session/${sid}`) return document.removeEventListener('keydown', onKey);
    if (e.target.matches('input[type=text],textarea,select') || e.ctrlKey || e.metaKey || e.altKey || $('.modal')) return;
    const n = +e.key;
    if (n >= 1 && n <= boxes.length) { boxes[n - 1].checked = !boxes[n - 1].checked; e.preventDefault(); }
    else if (e.key === 'Enter' && !e.target.matches('a,button')) { $('#save-label').click(); e.preventDefault(); }
    else if (e.key === 'ArrowLeft' && s.prev_id) location.hash = `#/session/${s.prev_id}`;
    else if (e.key === 'ArrowRight' && s.next_id) location.hash = `#/session/${s.next_id}`;
  };
  document.addEventListener('keydown', onKey);
}

// ------------------------------------------------------------------ 啟動
async function boot() {
  const h = await api('/api/health', { noRedirect: true }).catch(() => null);
  // 版本檢查：網頁和伺服器不同版時（常見原因：舊伺服器視窗沒關、瀏覽器快取），整個畫面都可能出錯
  if (h) { S.catalog = h.catalog; checkServerVersion(h.version || '舊版'); }
  const root = document.documentElement;
  root.dataset.size = pref.get('size', 'M');
  const theme = pref.get('theme', ''); if (theme) root.dataset.theme = theme;
  // 字體三段循環：標準 → 大 → 特大
  const SIZES = { M: '標準', L: '大', XL: '特大' }, NEXT = { M: 'L', L: 'XL', XL: 'M' };
  if (!SIZES[root.dataset.size]) root.dataset.size = 'M';
  const sizeLabel = () => $('#bigger').setAttribute('aria-label', `字體：${SIZES[root.dataset.size]}（按一下切換）`);
  sizeLabel();
  $('#bigger').onclick = () => {
    root.dataset.size = NEXT[root.dataset.size]; pref.set('size', root.dataset.size); sizeLabel();
    toast(`字體：${SIZES[root.dataset.size]}`, 1200);
  };
  // 深淺色只要重畫圖表，不重新向伺服器抓資料
  $('#theme').onclick = () => {
    const dark = root.dataset.theme !== 'light';   // 預設為科技深色
    root.dataset.theme = dark ? 'light' : 'dark'; pref.set('theme', root.dataset.theme); LGChart.redrawAll();
  };
  // Esc 關閉最上層的視窗（強制改密碼的視窗除外）
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const m = $$('.modal').pop();
    if (m && m.id !== 'pwmodal') $('#mclose, #sclose, #no', m)?.click();
  });
  window.addEventListener('hashchange', router);
  try { S.me = await api('/api/auth/me', { noRedirect: true }); } catch { S.me = null; }   // cookie 還有效就自動登入
  renderTopbar();
  if (S.me && !S.me.must_change) connectSSE();
  router();
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => { });
}
boot();
