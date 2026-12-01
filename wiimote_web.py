#!/usr/bin/env python3
"""Visual Wiimote tester: Bluetooth loop on the main thread, live page at http://localhost:8765

  .venv/bin/python wiimote_web.py [wiimote-address ...] [--open]

Addresses are only needed for Wiimotes that aren't paired yet. --open opens the page in your browser.
"""
import json, sys, threading, time, subprocess
from collections import deque
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from Foundation import NSRunLoop, NSDate
import os, re
from urllib.parse import urlparse, parse_qs
import hid
import wiimote_demo as wd
import wiimote_audio as wa

UPLOADS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads")

PORT = 8765
LOGS = deque(maxlen=200)


def web_log(*a):
    LOGS.append(time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a))


wd.log = web_log  # route connection attempts / errors to the page

_slots = max(2, len(wd.ADDRESSES))  # at least two cards; unlisted slots fill with paired Wiimotes via HID
remotes = [wd.Remote(wd.ADDRESSES[i] if i < len(wd.ADDRESSES) else None, i + 1) for i in range(_slots)]


def state():
    return {
        "remotes": [{
            "addr": r.addr, "player": r.player, "connected": r.connected,
            "battery": r.battery, "buttons": sorted(r.buttons), "accel": list(r.accel),
            "packets": r.packets, "rumble": r.rumble,
            "rumble_mode": r.rumble_mode, "rumble_level": r.rumble_level,
            "audio_playing": r.audio_playing, "audio_status": r.audio_status,
        } for r in remotes],
        "log": list(LOGS)[-40:],
    }


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Wiimote Tester</title>
<style>
:root{--bg:#101318;--card:#1a1f27;--ink:#e8edf3;--dim:#7d8896;--on:#4fd1ff;--hot:#ffcc33;--ok:#3ddc84;--bad:#ff6b6b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px -apple-system,system-ui,sans-serif;padding:20px}
h1{margin:0 0 4px;font-size:22px}.sub{color:var(--dim);margin-bottom:18px}
.row{display:flex;gap:20px;flex-wrap:wrap}.card{background:var(--card);border-radius:16px;padding:18px;flex:1;min-width:360px}
.head{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}
.pill{padding:4px 10px;border-radius:99px;font-size:13px;font-weight:600}.pill.ok{background:#173d2a;color:var(--ok)}.pill.wait{background:#3d1d1d;color:var(--bad)}
.body{display:flex;gap:22px}
.remote{width:120px;background:#eef1f4;border-radius:40px;padding:16px 0;display:flex;flex-direction:column;align-items:center;gap:10px;position:relative}
.b{background:#c9ced5;color:#333;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:12px;transition:.05s}
.b.on{background:var(--on);color:#000;box-shadow:0 0 14px var(--on);transform:scale(1.12)}
.dpad{display:grid;grid-template-columns:repeat(3,26px);grid-template-rows:repeat(3,26px)}
.dpad .b{border-radius:5px}
.A{width:44px;height:44px;font-size:18px}.sm{width:26px;height:26px}.trio{display:flex;gap:8px}
.Bt{position:absolute;top:-28px;left:calc(50% - 26px);width:52px;height:24px;border-radius:9px}
.remote{margin-top:30px}
.ctl{margin-top:12px;border-top:1px solid #2a313b;padding-top:10px}.lbl{color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.08em;margin:8px 0 6px}
button,.file{background:#262d38;color:var(--ink);border:0;border-radius:8px;padding:6px 10px;margin:0 6px 6px 0;font:inherit;font-size:13px;cursor:pointer;display:inline-block}
button:hover,.file:hover{background:#323b48}button.act{background:var(--on);color:#000}.file input{display:none}
input[type=range]{flex:1}select{background:#262d38;color:var(--ink);border:0;border-radius:6px;padding:4px}
#synth{font-size:15px;padding:10px 16px;margin-bottom:16px}#synth.act{background:var(--hot)}
.leds{display:flex;gap:6px;margin-top:8px}.led{width:9px;height:9px;border-radius:50%;background:#555}.led.on{background:#39f;box-shadow:0 0 8px #39f}
.rum{position:absolute;top:-8px;left:-8px;font-size:22px;display:none}.rum.on{display:block;animation:sh .08s infinite}
@keyframes sh{0%{transform:translate(-2px,0)}50%{transform:translate(2px,1px)}}
.right{flex:1;min-width:0}.ax{display:flex;align-items:center;gap:8px;margin:6px 0;font-variant-numeric:tabular-nums}
.track{flex:1;height:14px;background:#0d1015;border-radius:7px;position:relative;overflow:hidden}
.track .mid{position:absolute;left:50%;top:0;bottom:0;width:1px;background:#444}
.fill{position:absolute;top:0;bottom:0;border-radius:7px}
canvas{width:100%;height:110px;background:#0d1015;border-radius:10px;margin-top:8px}
.tilt{width:90px;height:90px;border-radius:50%;background:#0d1015;position:relative;margin:10px auto 0}
.bar{position:absolute;left:10px;right:10px;top:42px;height:6px;background:var(--hot);border-radius:3px}
.dot{position:absolute;width:14px;height:14px;border-radius:50%;background:var(--on);left:38px;top:38px}
.meta{color:var(--dim);font-size:13px;margin-top:8px}.pressed{font-size:18px;font-weight:700;min-height:26px;color:var(--hot)}
pre{background:#0d1015;border-radius:12px;padding:12px;color:var(--dim);font-size:12px;max-height:200px;overflow:auto;margin-top:20px}
</style></head><body>
<h1>Wiimote Tester</h1><div class="sub">Press <b>1 + 2</b> (or red <b>SYNC</b>) on a Wiimote to pair/connect; macOS attaches it, then it lights up here. Hold <b>A</b> to rumble. Tilt and shake to see the accelerometer.</div>
<button id="synth" onclick="toggleSynth()">🎹 Browser synth: OFF</button> <span class="sub">buttons = notes (pentatonic) · roll = pitch bend · tilt fwd/back = filter</span>
<div class="row" id="cards"></div><pre id="log">starting...</pre>
<script>
const COLORS=['#ff6b6b','#3ddc84','#4fd1ff'];const hist={};
function card(p){return `<div class="card" id="c${p}"><div class="head"><b style="font-size:18px">Player ${p}</b><span class="pill wait" id="st${p}">waiting</span></div>
<div class="body"><div class="remote"><span class="rum" id="rum${p}">〰️</span>
<div class="dpad"><span></span><div class="b" data-k="UP">▲</div><span></span><div class="b" data-k="LEFT">◀</div><span></span><div class="b" data-k="RIGHT">▶</div><span></span><div class="b" data-k="DOWN">▼</div><span></span></div>
<div class="b A" data-k="A">A</div><div class="b Bt" data-k="B">B</div>
<div class="trio"><div class="b sm" data-k="-">−</div><div class="b sm" data-k="HOME">⌂</div><div class="b sm" data-k="+">+</div></div>
<div class="b sm" data-k="1" style="margin-top:14px">1</div><div class="b sm" data-k="2">2</div>
<div class="leds">${[1,2,3,4].map(i=>`<div class="led ${i==p?'lit':''}"></div>`).join('')}</div></div>
<div class="right"><div class="pressed" id="pr${p}"></div>
${['X','Y','Z'].map((a,i)=>`<div class="ax"><b style="color:${COLORS[i]}">${a}</b><div class="track"><div class="mid"></div><div class="fill" id="f${p}${a}" style="background:${COLORS[i]}"></div></div><span id="v${p}${a}" style="width:34px;text-align:right">-</span></div>`).join('')}
<canvas id="g${p}" width="600" height="110"></canvas><div class="tilt"><div class="bar" id="tb${p}"></div><div class="dot" id="td${p}"></div></div>
<div class="meta" id="m${p}"></div>
<div class="ctl"><div class="lbl">Rumble (motor is on/off; intensity = PWM)</div>
${['off','constant','pulse','heartbeat','ramp','tilt'].map(m=>`<button class="mb" data-p="${p}" data-m="${m}">${m}</button>`).join('')}
<div class="ax"><span>intensity</span><input type="range" min="0" max="100" value="60" oninput="ctl(${p},{rumble_level:this.value/100})"></div>
<div class="lbl">Wiimote speaker</div>
<button onclick="act(${p},'tone')">test tone</button><button onclick="act(${p},'melody')">melody</button><button onclick="act(${p},'live')">🎹 live synth</button><button onclick="act(${p},'stop')">■ stop</button>
<label class="file">♪ play a file…<input type="file" accept="audio/*" onchange="upload(${p},this.files[0]);this.value=''"></label>
<div class="ax"><span>volume</span><input type="range" id="vol${p}" min="0" max="255" value="96" onchange="act(${p},'volume')"><select id="rate${p}"><option>6000</option><option>4000</option><option>3000</option><option selected>2000</option><option>1500</option></select><span>Hz</span></div>
<div class="meta" id="as${p}"></div></div></div></div></div>`}
function ctl(p,o){fetch('/control',{method:'POST',body:JSON.stringify(Object.assign({player:p},o))})}
const rv=p=>({rate:+document.getElementById('rate'+p).value,volume:+document.getElementById('vol'+p).value});
function act(p,a){ctl(p,Object.assign({action:a},rv(p)))}
async function upload(p,f){if(!f)return;document.getElementById('as'+p).textContent='uploading '+f.name+'…';const v=rv(p);
 await fetch(`/upload?player=${p}&rate=${v.rate}&volume=${v.volume}&name=${encodeURIComponent(f.name)}`,{method:'POST',body:f})}
document.addEventListener('click',e=>{const b=e.target.closest('.mb');if(b)ctl(+b.dataset.p,{rumble_mode:b.dataset.m})});
// ---- browser synth: Web Audio, one voice per held button ----
const NOTES={LEFT:0,DOWN:3,RIGHT:5,UP:7,'1':10,'2':12,B:15,A:17,'-':19,HOME:22,'+':24};
let AC=null,master=null,synthOn=false;const voices={},filters={};
function toggleSynth(){
 if(!AC){AC=new AudioContext();master=AC.createGain();master.gain.value=0.22;master.connect(AC.destination)}
 AC.resume();synthOn=!synthOn;const b=document.getElementById('synth');b.textContent='🎹 Browser synth: '+(synthOn?'ON':'OFF');b.classList.toggle('act',synthOn);
 [1,2].forEach(p=>ctl(p,{a_rumble:!synthOn}));if(!synthOn)Object.keys(voices).forEach(k=>release(k))}
function filt(p){if(!filters[p]){const f=AC.createBiquadFilter();f.type='lowpass';f.Q.value=6;f.frequency.value=1500;f.connect(master);filters[p]=f}return filters[p]}
function release(k){const v=voices[k];if(!v)return;const t=AC.currentTime;v.g.gain.cancelScheduledValues(t);v.g.gain.setTargetAtTime(0,t,0.06);v.o.stop(t+0.5);delete voices[k]}
function synth(r){if(!synthOn||!AC)return;const p=r.player,t=AC.currentTime,[x,y]=r.accel;
 const bend=Math.max(-1,Math.min(1,(x-128)/26))*2,bright=Math.max(0,Math.min(1,(y-128+26)/52));
 filt(p).frequency.setTargetAtTime(250+bright*5000,t,0.03);const base=p==1?261.63:130.81;
 for(const [btn,semi] of Object.entries(NOTES)){const k=p+':'+btn,on=r.connected&&r.buttons.includes(btn);
  if(on){let v=voices[k];if(!v){const o=AC.createOscillator(),g=AC.createGain();o.type=p==1?'sawtooth':'square';g.gain.value=0;
    o.connect(g);g.connect(filt(p));o.start();g.gain.setTargetAtTime(0.5,t,0.01);v=voices[k]={o,g}}
   v.o.frequency.setTargetAtTime(base*Math.pow(2,(semi+bend)/12),t,0.015)}
  else release(k)}}
let built=false;
function render(s){
 if(!built){document.getElementById('cards').innerHTML=s.remotes.map(r=>card(r.player)).join('');built=true}
 for(const r of s.remotes){const p=r.player,c=document.getElementById('c'+p);
  const st=document.getElementById('st'+p);st.textContent=r.connected?'CONNECTED':'waiting: press 1+2';st.className='pill '+(r.connected?'ok':'wait');
  c.querySelectorAll('.b').forEach(b=>b.classList.toggle('on',r.connected&&r.buttons.includes(b.dataset.k)));
  c.querySelectorAll('.led').forEach(l=>l.classList.toggle('on',r.connected&&l.classList.contains('lit')));
  document.getElementById('rum'+p).classList.toggle('on',r.rumble);
  document.getElementById('pr'+p).textContent=r.connected?(r.buttons.join('  ')||''):'';
  const h=hist[p]=hist[p]||[];if(r.connected){h.push(r.accel);if(h.length>300)h.shift()}
  ['X','Y','Z'].forEach((a,i)=>{const v=r.accel[i],d=Math.max(-1,Math.min(1,(v-128)/60)),f=document.getElementById('f'+p+a);
   f.style.left=(d<0?50+d*50:50)+'%';f.style.width=Math.abs(d*50)+'%';document.getElementById('v'+p+a).textContent=r.connected?Math.round(v):'-'});
  const [x,y,z]=r.accel.map(v=>v-128);const roll=Math.atan2(x,z)*180/Math.PI,pitch=Math.atan2(y,Math.hypot(x,z));
  document.getElementById('tb'+p).style.transform=`rotate(${roll}deg)`;document.getElementById('td'+p).style.transform=`translateY(${pitch*40}px)`;
  const g=document.getElementById('g'+p),ctx=g.getContext('2d');ctx.clearRect(0,0,600,110);ctx.strokeStyle='#333';ctx.beginPath();ctx.moveTo(0,55);ctx.lineTo(600,55);ctx.stroke();
  [0,1,2].forEach(i=>{ctx.strokeStyle=COLORS[i];ctx.lineWidth=2;ctx.beginPath();h.forEach((s,j)=>{const yy=55-(s[i]-128)*0.8;j?ctx.lineTo(j*2,yy):ctx.moveTo(0,yy)});ctx.stroke()});
  const batt=r.battery==null?'?':Math.min(100,Math.round(r.battery/200*100))+'%';
  document.getElementById('m'+p).textContent=`${r.addr}  ·  battery ${batt}  ·  packets ${r.packets}`;
  c.querySelectorAll('.mb').forEach(b=>b.classList.toggle('act',b.dataset.m===r.rumble_mode));
  document.getElementById('as'+p).textContent=r.audio_status||'';synth(r);}
 const lg=document.getElementById('log');lg.textContent=s.log.join('\n')||'(no events yet)';lg.scrollTop=1e9;}
// Poll instead of a held-open stream: Chrome allows only 6 connections per site across ALL tabs,
// so long-lived streams from a few tabs starve the button clicks.
async function poll(){try{const s=await (await fetch('/state',{cache:'no-store'})).json();render(s)}
 catch(e){document.getElementById('log').textContent='lost connection to the Python app (is it still running?)'}
 setTimeout(poll,16)}
poll();
</script></body></html>"""


def play(r, samples, rate, volume, label, gen=None):
    if r.audio is not None and r.audio.is_alive():
        r.audio.stop_flag = True
        r.audio.join(2)
    r.audio_status = f"starting {label}..."
    r.audio = wa.Player(r, samples, rate, volume, label, web_log, gen)
    r.audio.start()
    web_log(r.addr, f"speaker: {label} at {rate} Hz, volume {volume}")


def control(msg):
    r = remotes[int(msg["player"]) - 1]
    if "rumble_mode" in msg:
        r.rumble_mode = msg["rumble_mode"]
    if "rumble_level" in msg:
        r.rumble_level = max(0.0, min(1.0, float(msg["rumble_level"])))
    if "a_rumble" in msg:  # synth modes turn off hold-A-to-rumble, since A is a note there
        r.a_rumble = bool(msg["a_rumble"])
    act = msg.get("action")
    if not act:
        return
    if not r.connected or r.hid is None:
        r.audio_status = "not connected"
        return
    rate, vol = int(msg.get("rate", 6000)), int(msg.get("volume", 96))
    if act == "stop" and r.audio is not None:
        r.audio.stop_flag = True
    elif act == "volume" and r.audio_playing:
        r.write_reg(0xA20005, [vol])
    elif act == "tone":
        play(r, wa.tone(rate), rate, vol, "test tone 440 Hz")
    elif act == "melody":
        play(r, wa.melody(rate), rate, vol, "melody")
    elif act == "live":
        r.a_rumble = False
        play(r, [], rate, vol, "live button synth", gen=wa.LiveSynth(r, rate))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        u = urlparse(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            if u.path == "/control":
                control(json.loads(body))
            elif u.path == "/upload":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                r = remotes[int(q["player"]) - 1]
                rate, vol = int(q.get("rate", 6000)), int(q.get("volume", 96))
                name = re.sub(r"[^\w.\- ]", "_", q.get("name", "upload"))[:80]
                os.makedirs(UPLOADS, exist_ok=True)
                path = os.path.join(UPLOADS, name)
                with open(path, "wb") as f:
                    f.write(body)
                if r.hid is None:
                    r.audio_status = "not connected"
                else:
                    r.audio_status = f"decoding {name}..."
                    play(r, wa.normalize(wa.decode_file(path, rate)), rate, vol, name)
            self.send_response(204)
            self.end_headers()
        except Exception as e:
            web_log("control error:", e)
            self.send_response(500)
            self.end_headers()

    def do_GET(self):
        if self.path == "/events":  # old tabs: a non-200 makes EventSource give up for good
            self.send_response(410)
            self.end_headers()
            return
        if self.path.startswith("/state"):
            body = json.dumps(state()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def is_wiimote(info):
    name = info.get("product_string") or ""
    return "RVL-CNT-01" in name or (info["vendor_id"] == 0x057E and info["product_id"] in (0x0306, 0x0330))


def scan_hid():
    """Dolphin's macOS method: once paired, macOS exposes the Wiimote as a HID device; open it."""
    open_paths = {r.hid_path for r in remotes if r.hid_path}
    for info in hid.enumerate():
        if not is_wiimote(info) or info["path"] in open_paths:
            continue
        serial = (info.get("serial_number") or "").lower().replace(":", "-")
        r = next((x for x in remotes if x.addr == serial), None) or next(
            (x for x in remotes if x.hid is None and x.intr is None), None)
        if r is None:
            continue
        try:
            h = hid.device()
            h.open_path(info["path"])
            h.set_nonblocking(1)
        except Exception as e:
            web_log(r.addr, f"found HID '{info.get('product_string')}' but couldn't open it: {e}")
            continue
        r.hid, r.hid_path = h, info["path"]
        if serial and r.addr.startswith("slot-"):
            r.addr = serial
        web_log(r.addr, f"CONNECTED via macOS HID ({info.get('product_string')}, serial {serial or '?'})")
        r.setup()


def pump_hid():
    for r in remotes:
        if r.hid is None:
            continue
        try:
            for _ in range(50):
                d = r.hid.read(64)
                if not d:
                    break
                r.on_data(bytes([0xA1]) + bytes(d))
        except Exception as e:
            web_log(r.addr, f"HID disconnected: {e}")
            r.close()


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    web_log(f"page live at http://localhost:{PORT}; pairing: "
            f"{', '.join(wd.ADDRESSES) or 'none listed (already-paired Wiimotes connect via HID)'}")
    if "--open" in sys.argv:  # don't spawn a new tab on every restart
        subprocess.Popen(["open", f"http://localhost:{PORT}"])
    delegates = [wd.Delegate.alloc().initWithRemote_(r) for r in remotes]
    loop = NSRunLoop.currentRunLoop()
    last_scan = 0
    try:
        while True:
            if time.time() - last_scan > 1:
                last_scan = time.time()
                scan_hid()
            pump_hid()
            now = time.time()
            for r in remotes:
                if r.hid is not None:
                    r.set_rumble(r.rumble_desired(now))
            waiting = sorted((r.last_try, i) for i, r in enumerate(remotes)
                             if not r.connected and r.dev is not None)
            if waiting and time.time() - waiting[0][0] > 0.5:
                i = waiting[0][1]
                wd.try_connect(remotes[i], delegates[i])  # oldest attempt first, so both get turns
            loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.01))
    except KeyboardInterrupt:
        pass
    finally:
        for r in remotes:
            r.close()


if __name__ == "__main__":
    main()
