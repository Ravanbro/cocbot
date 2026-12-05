"""Web based template calibration.

Captures the current screen, serves it on http://127.0.0.1:8765 and lets you
drag a box around each button. The crop is stored as templates/<name>.png with
the source screen width recorded, so matching rescales on other resolutions.
"""
from __future__ import annotations

import json
import logging
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

from .bot import OPTIONAL, REQUIRED
from .device import BaseDevice, DeviceError, make_device
from .vision import TemplateSet

log = logging.getLogger("cocbot")

DEFAULT_PORT = 8765

PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>cocbot calibrate</title>
<style>
:root{color-scheme:dark}
body{margin:0;background:#111;color:#ddd;font:14px system-ui,sans-serif}
header{position:sticky;top:0;background:#181818;padding:8px 12px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;z-index:5;border-bottom:1px solid #333}
button{background:#2d6cdf;color:#fff;border:0;border-radius:6px;padding:8px 12px;font:inherit}
button.ghost{background:#333}
input{background:#222;color:#eee;border:1px solid #444;border-radius:6px;padding:8px;width:150px;font:inherit}
#wrap{position:relative;display:inline-block;margin:10px;touch-action:none}
#wrap img{display:block;max-width:calc(100vw - 20px);height:auto;user-select:none;-webkit-user-drag:none}
#box{position:absolute;border:2px solid #4ade80;background:rgba(74,222,128,.18);display:none;pointer-events:none}
#hint{font-size:12px;color:#888;padding:0 12px 8px}
#names{padding:0 12px 24px;display:flex;flex-wrap:wrap;gap:6px}
.chip{background:#222;border:1px solid #3a3a3a;border-radius:999px;padding:5px 10px;font-size:12px;cursor:pointer;color:#bbb}
.chip.done{border-color:#3f7d4f;color:#8fe3a5}
.chip.sel{background:#14361f;border-color:#4ade80;color:#d9ffe4}
#status{padding:0 12px;min-height:18px;color:#9fd;font-size:12px}
</style></head><body>
<header>
  <input id="name" placeholder="template name" autocomplete="off">
  <button onclick="save()">Save crop</button>
  <button class="ghost" onclick="refresh()">Refresh screen</button>
  <button class="ghost" onclick="window.location.reload()">Reload page</button>
</header>
<div id="hint">Drag a tight box around one button. Names turn green once recorded.</div>
<div id="status"></div>
<div id="wrap"><img id="shot" src="/screen.png"><div id="box"></div></div>
<div id="names"></div>
<script>
let sel=null, shot=document.getElementById('shot'), box=document.getElementById('box');
const chips=document.getElementById('names');
function draw(){
  if(!sel){box.style.display='none';return}
  const r=shot.getBoundingClientRect();
  box.style.display='block';
  box.style.left=(sel.x0)+'px'; box.style.top=(sel.y0)+'px';
  box.style.width=(sel.x1-sel.x0)+'px'; box.style.height=(sel.y1-sel.y0)+'px';
}
function pos(ev){
  const r=shot.getBoundingClientRect();
  return [Math.max(0,Math.min(ev.clientX-r.left,r.width)), Math.max(0,Math.min(ev.clientY-r.top,r.height))];
}
const wrap=document.getElementById('wrap');
wrap.addEventListener('pointerdown',e=>{
  e.preventDefault(); const [x,y]=pos(e); sel={x0:x,y0:y,x1:x,y1:y}; draw();
  wrap.setPointerCapture(e.pointerId);
});
wrap.addEventListener('pointermove',e=>{
  if(!sel) return; const [x,y]=pos(e);
  sel.x1=Math.max(0,Math.min(x,shot.clientWidth)); sel.y1=Math.max(0,Math.min(y,shot.clientHeight));
  draw();
});
wrap.addEventListener('pointerup',()=>{
  if(!sel) return;
  const x=Math.min(sel.x0,sel.x1), y=Math.min(sel.y0,sel.y1);
  const w=Math.abs(sel.x1-sel.x0), h=Math.abs(sel.y1-sel.y0);
  sel={x0:x,y0:y,x1:x+w,y1:y+h}; draw();
  if(w<6||h<6) sel=null;
});
async function save(){
  if(!sel){status('draw a box first');return}
  const name=document.getElementById('name').value.trim();
  if(!name){status('enter a template name');return}
  const s=shot.naturalWidth/shot.clientWidth;
  const body={name, x:Math.round(sel.x0*s), y:Math.round(sel.y0*s),
              w:Math.round((sel.x1-sel.x0)*s), h:Math.round((sel.y1-sel.y0)*s)};
  const r=await fetch('/api/save',{method:'POST',body:JSON.stringify(body)});
  const j=await r.json();
  status(j.ok?('saved '+body.name):('error: '+j.error));
  if(j.ok){sel=null;draw();load()}
}
async function del(name){
  await fetch('/api/delete',{method:'POST',body:JSON.stringify({name})});
  load();
}
async function refresh(){
  status('capturing...');
  const r=await fetch('/api/refresh',{method:'POST'});
  const j=await r.json();
  status(j.ok?'new screen captured':('error: '+j.error));
  if(j.ok){shot.src='/screen.png?t='+Date.now(); sel=null; draw()}
}
function status(t){document.getElementById('status').textContent=t}
async function load(){
  const r=await fetch('/api/list'); const j=await r.json();
  chips.innerHTML='';
  const all=[...j.required.map(n=>[n,true]),...j.optional.map(n=>[n,false])];
  for(const [name,req] of all){
    const b=document.createElement('button');
    b.className='chip'+(j.templates.includes(name)?' done':'');
    b.textContent=(req?'* ':'')+name+(j.templates.includes(name)?' ✓':'');
    b.onclick=()=>{document.getElementById('name').value=name};
    chips.appendChild(b);
  }
  for(const name of j.templates){
    if(all.some(a=>a[0]===name)) continue;
    const b=document.createElement('button');
    b.className='chip done'; b.textContent=name+' ✕';
    b.onclick=()=>{ if(confirm('delete '+name+'?')) del(name) };
    chips.appendChild(b);
  }
}
shot.addEventListener('load',()=>{document.getElementById('wrap').style.width=shot.clientWidth+'px'});
load();
</script></body></html>
"""


class Calibrator:
    def __init__(self, screen: np.ndarray, templates: TemplateSet, device: BaseDevice | None = None):
        self.screen = screen
        self.templates = templates
        self.device = device
        self.lock = threading.Lock()
        self.ref_width = int(screen.shape[1])

    def png(self) -> bytes:
        import cv2

        with self.lock:
            ok, encoded = cv2.imencode(".png", self.screen)
        return encoded.tobytes() if ok else b""

    def refresh(self) -> bool:
        if self.device is None:
            return False
        image = self.device.screencap()
        with self.lock:
            self.screen = image
            self.ref_width = int(image.shape[1])
        return True

    def save(self, name: str, x: int, y: int, w: int, h: int) -> None:
        with self.lock:
            height, width = self.screen.shape[:2]
            x = max(0, min(int(x), width - 2))
            y = max(0, min(int(y), height - 2))
            w = max(2, min(int(w), width - x))
            h = max(2, min(int(h), height - y))
            crop = self.screen[y : y + h, x : x + w].copy()
            ref = self.ref_width or width
        self.templates.save(name, crop, ref, [x, y, w, h])


def make_handler(calibrator: Calibrator):
    class Handler(BaseHTTPRequestHandler):
        server_version = "cocbot-calibrate"

        def log_message(self, fmt, *args):  # quiet
            log.debug("http: " + fmt, *args)

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: dict) -> None:
            self._send(code, json.dumps(payload).encode(), "application/json")

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if isinstance(body, dict):
                    return body
                return {}
            except (ValueError, UnicodeDecodeError):
                return {}

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(HTTPStatus.OK, PAGE.encode(), "text/html; charset=utf-8")
            elif self.path.startswith("/screen.png"):
                self._send(HTTPStatus.OK, calibrator.png(), "image/png")
            elif self.path.startswith("/api/list"):
                calibrator.templates.reload()
                self._json(
                    HTTPStatus.OK,
                    {
                        "templates": calibrator.templates.names,
                        "required": REQUIRED,
                        "optional": OPTIONAL,
                        "ref_width": calibrator.templates.ref_width,
                    },
                )
            else:
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

        def do_POST(self):
            if self.path.startswith("/api/save"):
                body = self._body()
                try:
                    calibrator.save(
                        str(body.get("name", "")),
                        int(body.get("x", 0)),
                        int(body.get("y", 0)),
                        int(body.get("w", 0)),
                        int(body.get("h", 0)),
                    )
                except (ValueError, OSError) as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._json(HTTPStatus.OK, {"ok": True})
            elif self.path.startswith("/api/delete"):
                name = str(self._body().get("name", ""))
                calibrator.templates.remove(name)
                self._json(HTTPStatus.OK, {"ok": True})
            elif self.path.startswith("/api/refresh"):
                try:
                    ok = calibrator.refresh()
                except DeviceError as exc:
                    self._json(HTTPStatus.OK, {"ok": False, "error": str(exc)})
                    return
                self._json(HTTPStatus.OK, {"ok": ok} if ok else {"ok": False, "error": "no device"})
            else:
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

    return Handler


def serve(
    screen: np.ndarray,
    device: BaseDevice | None = None,
    port: int = DEFAULT_PORT,
    templates_dir: Path | None = None,
    open_browser: bool = True,
) -> None:
    templates = TemplateSet(templates_dir)
    calibrator = Calibrator(screen, templates, device)
    handler = make_handler(calibrator)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"calibration UI: {url}")
    print("required templates are marked with *")
    if open_browser:
        try:
            import subprocess

            subprocess.Popen(
                ["xdg-open", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass
    print("press Ctrl+C to stop")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def load_device_capture(cfg: dict) -> tuple[np.ndarray, BaseDevice]:
    device = make_device(cfg)
    image = device.screencap()
    return image, device
