"""網頁自動測試：用無頭 Chrome（DevTools Protocol）實際操作 App，收集 JavaScript 錯誤、截圖、檢查各項功能。

用法（需要 Chrome 與 `pip install websockets`；請用示範資料庫，不要對正式資料跑）：
    python run.py --demo --port 8765 --db data/ui_test/ui.sqlite3     # 另開一個視窗（獨立資料夾，不影響正式資料）
    python tools/ui_smoke.py [http://127.0.0.1:8765]
截圖存在 server/data/ui_shots/。
"""
import asyncio, base64, json, subprocess, sys, time, urllib.request
from pathlib import Path
import websockets

OUT = Path(__file__).resolve().parents[1] / "data" / "ui_shots"; OUT.mkdir(parents=True, exist_ok=True)
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
CHROME = next((c for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                           r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe") if Path(c).exists()), "chrome")
results, errors = [], []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail)); print(("PASS " if ok else "FAIL ") + name, detail, flush=True)


class Page:
    def __init__(self, ws):
        self.ws, self.n, self.pending = ws, 0, {}

    async def loop(self):
        async for raw in self.ws:
            m = json.loads(raw)
            if "id" in m and m["id"] in self.pending:
                self.pending.pop(m["id"]).set_result(m)
            elif m.get("method") == "Runtime.exceptionThrown":
                d = m["params"]["exceptionDetails"]
                errors.append((d.get("exception", {}).get("description") or d.get("text"))[:300])
            elif m.get("method") == "Runtime.consoleAPICalled" and m["params"]["type"] == "error":
                errors.append("console.error: " + " ".join(str(a.get("value", a.get("description"))) for a in m["params"]["args"])[:300])

    async def cmd(self, method, **params):
        self.n += 1; f = asyncio.get_event_loop().create_future(); self.pending[self.n] = f
        await self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        r = await asyncio.wait_for(f, 30)
        if "error" in r: raise RuntimeError(f"{method}: {r['error']}")
        return r.get("result", {})

    async def js(self, expr):
        r = await self.cmd("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r: raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description"))
        return r["result"].get("value")

    async def shot(self, name):
        r = await self.cmd("Page.captureScreenshot", format="png", captureBeyondViewport=False)
        (OUT / f"{name}.png").write_bytes(base64.b64decode(r["data"]))

    async def key(self, key, code=None, text=None):
        for t in ("keyDown", "keyUp"):
            await self.cmd("Input.dispatchKeyEvent", type=t, key=key, code=code or key, text=text or "",
                           windowsVirtualKeyCode={"Escape": 27, "ArrowLeft": 37, "ArrowRight": 39, "Enter": 13}.get(key, ord(key[0].upper())))


async def wait_for(p, expr, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if await p.js(expr): return True
        except RuntimeError:
            pass
        await asyncio.sleep(0.2)
    return False


async def login(p, user, pw, portal):
    await p.js("fetch('/api/auth/logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'})")
    r = await p.js(f"""fetch('/api/auth/login',{{method:'POST',headers:{{'Content-Type':'application/json'}},
        body:JSON.stringify({{username:'{user}',password:'{pw}',portal:'{portal}'}})}}).then(r=>r.json())""")
    assert r.get("ok"), r
    await p.cmd("Page.navigate", url=BASE + "/"); await asyncio.sleep(2.5)
    return r["me"]


async def main():
    prof = OUT / "chrome-profile"
    proc = subprocess.Popen([CHROME, "--headless=new", "--remote-debugging-port=9333", f"--user-data-dir={prof}",
                             "--no-first-run", "--window-size=1280,900", "about:blank"])
    try:
        for _ in range(50):
            try:
                tabs = json.load(urllib.request.urlopen("http://127.0.0.1:9333/json")); break
            except OSError:
                time.sleep(0.3)
        ws_url = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]
        async with websockets.connect(ws_url, max_size=50_000_000) as ws:
            p = Page(ws); asyncio.create_task(p.loop())
            await p.cmd("Runtime.enable"); await p.cmd("Page.enable")
            await p.cmd("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
            await p.cmd("Page.navigate", url=BASE + "/"); await asyncio.sleep(2)
            check("首頁載入（JS 無語法錯誤）", await p.js("typeof viewHome === 'function' && !!document.querySelector('.roles')"))
            await p.shot("01_home")

            # ---------------- 長者
            await login(p, "wang", "123456", "patient")
            check("長者登入後進入首頁", await wait_for(p, "!!document.querySelector('#measure')"))
            await asyncio.sleep(1)
            check("一週進度點", await p.js("document.querySelectorAll('.weekdots i').length === 7"),
                  await p.js("document.querySelector('.card.week b')?.textContent"))
            check("檢測按鈕依今天狀態顯示", await p.js("/今天已完成|開始今日檢測/.test(document.querySelector('#measure').textContent)"),
                  await p.js("document.querySelector('#measure').textContent"))
            check("圖表文字摘要", await p.js("[...document.querySelectorAll('.chartsum')].every(e=>e.textContent.length>5)"),
                  await p.js("[...document.querySelectorAll('.chartsum')].map(e=>e.textContent).join(' / ')"))
            check("狀態用白話（不含英文術語）", await p.js("!/RMS|CCI|LDLJ|MDF/.test(document.querySelector('.status').textContent)"),
                  await p.js("document.querySelector('.status .txt span:nth-of-type(2)')?.textContent"))
            await p.shot("02_elder")
            # 深色模式：不重新載入，只重畫
            await p.js("window.__mark = 1; document.querySelector('#theme').click()")
            await asyncio.sleep(0.5)
            check("切換深淺色不重新抓資料", await p.js("window.__mark === 1 && !!document.querySelector('#c-sts')._draw && !document.querySelector('.spinner')"))
            await p.shot("03_elder_dark")
            await p.js("document.querySelector('#theme').click()")
            # 字體三段
            sizes = await p.js("(()=>{const b=document.querySelector('#bigger'),o=[];for(let i=0;i<3;i++){b.click();o.push(document.documentElement.dataset.size)}return o.join(',')})()")
            check("字體三段循環", sizes == "L,XL,M", sizes)
            # 量測視窗 + Esc
            await p.js("document.querySelector('#measure').click()")
            check("量測視窗打開", await wait_for(p, "!!document.querySelector('.modal')"))
            await p.key("Escape")
            check("Esc 關閉量測視窗", await wait_for(p, "!document.querySelector('.modal')", 3))
            # 觸控點圖表
            await p.cmd("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
            await p.cmd("Emulation.setTouchEmulationEnabled", enabled=True)
            await asyncio.sleep(0.8)
            pt = await p.js("""(()=>{const c=document.querySelector('#c-sts');c.scrollIntoView({block:'center'});const r=c.getBoundingClientRect();
                 const h=(c._pts||[])[Math.floor((c._pts||[]).length/2)];return h?{x:r.left+h.px,y:r.top+h.py}:null})()""")
            if pt:
                await asyncio.sleep(0.3)
                pt = await p.js("""(()=>{const c=document.querySelector('#c-sts');const r=c.getBoundingClientRect();
                     const h=c._pts[Math.floor(c._pts.length/2)];return {x:r.left+h.px,y:r.top+h.py}})()""")
                for t in ("touchStart", "touchEnd"):
                    await p.cmd("Input.dispatchTouchEvent", type=t, touchPoints=[] if t == "touchEnd" else [{"x": pt["x"], "y": pt["y"]}])
                await asyncio.sleep(0.3)
                check("手機點圖表顯示數值", await p.js("getComputedStyle(document.querySelector('.charttip')||document.body).display==='block' && !!document.querySelector('.charttip')"),
                      await p.js("document.querySelector('.charttip')?.textContent"))
            else:
                check("手機點圖表顯示數值", False, "圖表沒有資料點")
            await p.js("scrollTo(0,0)")
            wide = await p.js("""[...document.querySelectorAll('body *')].filter(e=>e.getBoundingClientRect().right>391 && !e.closest('.tablewrap,.heat'))
                 .slice(0,6).map(e=>e.tagName+'.'+e.className+'#'+e.id+' '+Math.round(e.getBoundingClientRect().right)).join(' | ')""")
            check("手機寬度沒有水平捲動", await p.js("innerWidth <= 391 && document.documentElement.scrollWidth <= innerWidth + 1"),
                  await p.js("document.documentElement.scrollWidth + ' vs ' + innerWidth") + ' ' + wide)
            await p.shot("04_elder_mobile")
            await p.cmd("Emulation.setTouchEmulationEnabled", enabled=False)
            await p.cmd("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
            await p.cmd("Emulation.setEmulatedMedia", media="print"); await asyncio.sleep(0.5)
            check("列印版隱藏按鈕、顯示報告標題", await p.js("getComputedStyle(document.querySelector('#measure')).display==='none' && getComputedStyle(document.querySelector('.print-only')).display==='block'"))
            await p.shot("05_print")
            await p.cmd("Emulation.setEmulatedMedia", media="")

            # ---------------- 治療師
            await login(p, "demo_pt", "demo1234", "therapist")
            check("治療師個案列表", await wait_for(p, "document.querySelectorAll('#u-rows tr[data-u]').length > 0"),
                  f"{await p.js('document.querySelectorAll(\"#u-rows tr[data-u]\").length')} 位")
            await p.shot("06_therapist")
            n_all = await p.js("document.querySelectorAll('#u-rows tr[data-u]').length")
            first = await p.js("document.querySelector('#u-rows tr[data-u] td').textContent.replace(/⚠/,'').trim()")
            await p.js("{const q=document.querySelector('#u-q'); q.value=" + json.dumps(first[:1]) + "; q.dispatchEvent(new Event('input'))}")
            n_q = await p.js("document.querySelectorAll('#u-rows tr[data-u]').length")
            check("搜尋篩選", 0 < n_q <= n_all, f"搜尋「{first[:1]}」：{n_q}/{n_all}")
            await p.js("{const q=document.querySelector('#u-q'); q.value=''; q.dispatchEvent(new Event('input'))}")
            await p.js("document.querySelector('#u-filter [data-f=attn]').click()")
            n_attn = await p.js("document.querySelectorAll('#u-rows tr[data-u]').length")
            badge = await p.js("document.querySelector('#u-filter [data-f=attn]').textContent")
            check("需要關注篩選數量一致", str(n_attn) in badge or (n_attn == 0 and '0' in badge), f"{badge} → 列出 {n_attn}")
            await p.js("document.querySelector('#u-filter [data-f=all]').click()")
            names = await p.js("(()=>{document.querySelector('th.sort[data-k=name]').click();return [...document.querySelectorAll('#u-rows tr[data-u] td:first-child')].map(t=>t.textContent.replace('⚠','').trim())})()")
            check("點表頭排序", names == sorted(names), " , ".join(names))
            await p.js("document.querySelector('#u-filter [data-f=all]').click(); localStorage.clear()")
            # 個案頁
            uid = await p.js("document.querySelector('#u-rows tr[data-u]').dataset.u")
            await p.js(f"location.hash='#/patient/{uid}'")
            check("個案頁載入", await wait_for(p, "!!document.querySelector('#trend') && !document.querySelector('.spinner')"))
            await asyncio.sleep(1)
            await p.shot("07_patient")
            await p.js("scrollTo(0,0); window.__mark2=1; document.querySelector('#note').value='UI 測試紀錄'; document.querySelector('#addnote').click()")
            check("新增紀錄不重新載入", await wait_for(p, "document.querySelector('#notes .advice')?.textContent.includes('UI 測試紀錄')", 5)
                  and await p.js("window.__mark2===1"))
            # 單次量測頁
            sid = await p.js("document.querySelectorAll('[data-s]')[1].dataset.s")
            await p.js(f"location.hash='#/session/{sid}'")
            check("量測頁載入", await wait_for(p, "!!document.querySelector('#save-label')"))
            await asyncio.sleep(0.6)
            await p.shot("08_session")
            before = await p.js("document.querySelectorAll('.chk input')[0].checked")
            await p.js("document.activeElement.blur()")
            await p.key("1", "Digit1", "1")
            check("數字鍵勾選標記", await p.js("document.querySelectorAll('.chk input')[0].checked") != before)
            await p.key("1", "Digit1", "1")
            has_prev = await p.js("!!document.querySelector('a.btn[title*=\"←\"]:not(.disabled)')")
            await p.key("ArrowLeft")
            moved = await wait_for(p, f"location.hash !== '#/session/{sid}'", 3)
            check("← 換到前一筆", moved == has_prev, f"有前一筆={has_prev}")
            await wait_for(p, "!!document.querySelector('#save-label') && !document.querySelector('.spinner')", 5); await asyncio.sleep(0.3)
            await p.key("ArrowRight")
            check("→ 回到後一筆", await wait_for(p, f"location.hash === '#/session/{sid}'", 3) if has_prev else True)

            # 舊分頁版本檢查（伺服器版本 = 網頁版本）
            v = await p.js("fetch('/api/health').then(r=>r.json()).then(h=>h.version+'/'+APP_VERSION)")
            check("網頁與伺服器版本一致", v.split('/')[0] == v.split('/')[1], v)
    finally:
        proc.terminate()
    check("整個過程沒有 JavaScript 錯誤", not errors, "\n".join(errors))
    print(f"\n{sum(r[1] for r in results)}/{len(results)} passed")
    return all(r[1] for r in results)


sys.exit(0 if asyncio.run(main()) else 1)
