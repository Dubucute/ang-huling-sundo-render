import asyncio, base64, json, os, shutil, subprocess, sys, time, urllib.request
from pathlib import Path
import websockets

# Usage (from inside v8_render/): python3 render_chunk.py <OUT_DIR> <FPS> <START_IDX> <END_IDX>
ROOT = Path('.').resolve()
HTML_PATH = ROOT / 'story_offline.html'
OUT_DIR = Path(sys.argv[1])
OUT_DIR.mkdir(parents=True, exist_ok=True)
FPS = float(sys.argv[2])
START_IDX = int(sys.argv[3])
END_IDX = int(sys.argv[4])
PORT = int(os.environ.get('CDP_PORT', '9333'))
W, H = 1080, 1920

CHROME_BIN = os.environ.get('CHROME_BIN', '')
if not CHROME_BIN:
    for cand in ('/usr/bin/google-chrome', '/opt/google/chrome/chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/google-chrome-stable'):
        if Path(cand).exists():
            CHROME_BIN = cand
            break
if not CHROME_BIN:
    # Local Windows dev fallback (not used on GitHub runners)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        CHROME_BIN = p.chromium.executable_path

class CDPClient:
    def __init__(self, ws):
        self.ws = ws
        self.mid = 0
    async def send(self, method, params=None):
        self.mid += 1
        cid = self.mid
        await self.ws.send(json.dumps({'id': cid, 'method': method, 'params': params or {}}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get('id') == cid:
                if 'error' in msg:
                    raise RuntimeError(msg['error'])
                return msg.get('result', {})

def start_chrome(port):
    proc = subprocess.Popen([
        CHROME_BIN,
        '--headless=new', '--no-sandbox', '--disable-gpu-sandbox',
        '--disable-dev-shm-usage', '--allow-file-access-from-files',
        '--use-gl=angle', '--use-angle=swiftshader-webgl',
        '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist',
        f'--remote-debugging-port={port}', f'--window-size={W},{H}', 'about:blank',
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(80):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list', timeout=1) as r:
                for tab in json.loads(r.read().decode()):
                    if tab.get('type') == 'page' and 'webSocketDebuggerUrl' in tab:
                        return proc, tab['webSocketDebuggerUrl']
        except Exception:
            time.sleep(0.25)
    proc.terminate()
    raise RuntimeError('Chromium CDP failed to start')

async def main():
    t_start = time.time()
    proc, ws_url = start_chrome(PORT)
    try:
        async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
            cdp = CDPClient(ws)
            await cdp.send('Runtime.enable')
            await cdp.send('Page.enable')
            # Stop kit's rAF _tick loop so each frame renders once deterministically
            await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
                'source': 'window.requestAnimationFrame = function(){ return 0; };'
            })
            await cdp.send('Emulation.setDeviceMetricsOverride', {
                'width': W, 'height': H, 'deviceScaleFactor': 1, 'mobile': False
            })
            await cdp.send('Page.navigate', {'url': f'file://{HTML_PATH}'})
            for _ in range(120):
                res = await cdp.send('Runtime.evaluate', {'expression': 'typeof window.__renderFrameAt === "function"', 'returnByValue': True})
                if res.get('result', {}).get('value') is True:
                    break
                await asyncio.sleep(0.25)
            else:
                raise RuntimeError('window.__renderFrameAt never became available')

            await cdp.send('Runtime.evaluate', {'expression': """
              document.getElementById('hud') && (document.getElementById('hud').style.display='none');
              document.getElementById('audio-panel') && (document.getElementById('audio-panel').style.display='none');
              document.getElementById('caption') && (document.getElementById('caption').style.display='none');
              (function(){ const sw = document.getElementById('stage-wrap'); if (sw) { sw.style.width='100vw'; sw.style.height='100vh'; sw.style.borderRadius='0'; sw.style.boxShadow='none'; } window.dispatchEvent(new Event('resize')); })();
            """})
            await asyncio.sleep(0.4)

            for i in range(START_IDX, END_IDX):
                t = i / FPS
                await cdp.send('Runtime.evaluate', {'expression': f'window.__renderFrameAt({t:.4f});'})
                shot = await cdp.send('Page.captureScreenshot', {'format': 'jpeg', 'quality': 92})
                (OUT_DIR / f'f{i:05d}.jpg').write_bytes(base64.b64decode(shot['data']))
                done = i - START_IDX + 1
                if done % 20 == 0 or done == (END_IDX - START_IDX):
                    el = time.time() - t_start
                    print(f'[{START_IDX}..{END_IDX}] {done}/{END_IDX - START_IDX} frames ({el:.1f}s, {done/max(el,0.01):.2f} fps)', flush=True)
            print(f'DONE {START_IDX}..{END_IDX} in {time.time()-t_start:.1f}s', flush=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

asyncio.run(main())
