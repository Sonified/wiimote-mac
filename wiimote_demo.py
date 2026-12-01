#!/usr/bin/env python3
"""Core Wiimote module for macOS: pairing (with the raw binary PIN), report parsing, rumble,
One Euro smoothing, register writes. wiimote_web.py builds on this and is the thing to run.

Run directly it's a legacy terminal demo that opens raw L2CAP channels. On modern macOS that
only works for UNPAIRED Wiimotes; once paired, macOS's HID driver owns the channels (0xe00002bc).

  .venv/bin/python wiimote_demo.py <address> [...]          # live terminal display
  .venv/bin/python wiimote_demo.py <address> [...] --log    # plain event log
"""
import sys, time, threading
import objc
from Foundation import NSObject, NSRunLoop, NSDate
import IOBluetooth

# Bluetooth addresses of Wiimotes to pair, from the command line (find them with `blueutil --inquiry`).
# Already-paired Wiimotes don't need to be listed: the web tester finds them through HID.
ADDRESSES = [a.lower().replace(":", "-") for a in sys.argv[1:] if not a.startswith("--")]
PSM_CTRL, PSM_INTR = 0x11, 0x13
LOG = "--log" in sys.argv

BTN1 = {0x01: "LEFT", 0x02: "RIGHT", 0x04: "DOWN", 0x08: "UP", 0x10: "+"}
BTN2 = {0x01: "2", 0x02: "1", 0x04: "B", 0x08: "A", 0x10: "-", 0x80: "HOME"}


def log(*a):
    if LOG:
        print(time.strftime("%H:%M:%S"), *a, flush=True)


def to_bytes(ptr, n):
    if isinstance(ptr, (bytes, bytearray, memoryview)):
        return bytes(ptr[:n])
    try:
        return bytes(ptr.as_tuple(n))
    except Exception:
        return bytes(ptr[i] for i in range(n))


class OneEuro:
    """One Euro filter (Casiez et al. 2012). Tight tuning: min_cutoff 2 Hz kills jitter at rest,
    beta 0.05 opens the cutoff quickly on motion (~27 Hz at 500 counts/s), so lag stays tiny."""

    def __init__(self, min_cutoff=2.0, beta=0.05, d_cutoff=1.0):
        self.mc, self.beta, self.dc = min_cutoff, beta, d_cutoff
        self.x = self.dx = self.t = None

    @staticmethod
    def _alpha(cutoff, dt):
        tau = 1.0 / (2 * 3.141592653589793 * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, v, t):
        if self.t is None:
            self.x, self.dx, self.t = float(v), 0.0, t
            return self.x
        dt = max(t - self.t, 1e-4)
        self.t = t
        a_d = self._alpha(self.dc, dt)
        self.dx += a_d * ((v - self.x) / dt - self.dx)
        a = self._alpha(self.mc + self.beta * abs(self.dx), dt)
        self.x += a * (v - self.x)
        return self.x


class Remote:
    def __init__(self, addr, player):
        self.addr, self.player = addr or f"slot-{player}", player
        self.dev = IOBluetooth.IOBluetoothDevice.deviceWithAddressString_(addr) if addr else None
        self.ctrl = self.intr = None
        self.buttons, self.accel, self.battery = set(), (128, 128, 128), None
        self.rumble = False
        self.last_try = 0
        self.packets = 0
        self.hid = self.hid_path = None
        self.lock = threading.Lock()
        self.euro = [OneEuro() for _ in range(3)]  # smooths X/Y/Z before anything else sees them
        self.rumble_mode, self.rumble_level, self.a_rumble = "off", 0.6, True
        self.audio_playing, self.audio_status, self.audio = False, "", None
        self.pin_mode = 1        # 1 = red SYNC PIN (WiimotePair's method, start here), 0 = 1+2 sync PIN
        self.pairer = self.pair_obj = None

    @property
    def connected(self):
        return self.intr is not None or self.hid is not None

    def send(self, *payload):
        p = list(payload)
        p[1] = (p[1] & 0xFE) | (1 if self.rumble else 0)  # rumble bit rides on every output report
        if self.hid is not None:          # macOS owns the link; HID reports have no 0xA2 prefix
            try:
                with self.lock:           # audio thread and main loop both write
                    self.hid.write(bytes(p))
            except Exception as e:
                log(self.addr, f"HID write failed: {e}")
            return
        if not self.intr:
            return
        data = bytes([0xA2] + p)
        self.intr.writeSync_length_(data, len(data))

    def setup(self):
        led = 0x10 << (self.player - 1)
        self.send(0x11, led)            # player LED
        self.send(0x12, 0x04, 0x31)     # continuous reports: buttons + accelerometer
        self.send(0x15, 0x00)           # ask for status (battery)

    def set_rumble(self, on):
        if on != self.rumble:
            self.rumble = on
            if not self.audio_playing:  # while audio streams, the rumble bit rides on the speaker reports
                self.send(0x11, 0x10 << (self.player - 1))

    def rumble_desired(self, t):
        """Motor is on/off only; intensity and patterns come from switching it in time (PWM)."""
        if self.a_rumble and "A" in self.buttons:
            return True
        mode, lvl = self.rumble_mode, self.rumble_level

        def pwm(d, period=0.04):
            return d >= 0.99 or (d > 0.01 and (t % period) < d * period)

        if mode == "constant":
            return pwm(lvl)
        if mode == "pulse":
            return (t % 0.4) < 0.15 and pwm(lvl)
        if mode == "heartbeat":
            ph = t % 1.0
            return (ph < 0.12 or 0.22 < ph < 0.34) and pwm(lvl)
        if mode == "ramp":
            return pwm(lvl * ((t % 2.0) / 2.0))
        if mode == "tilt":
            x, y, _ = self.accel
            return pwm(lvl * min(1.0, ((x - 128) ** 2 + (y - 128) ** 2) ** 0.5 / 26))
        return False

    def write_reg(self, addr, data):
        data = list(data)
        self.send(0x16, 0x04, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF, len(data),
                  *(data + [0] * (16 - len(data))))

    def on_data(self, b):
        self.packets += 1
        if len(b) < 4 or b[0] != 0xA1:
            return
        rid = b[1]
        self.buttons = {n for m, n in BTN1.items() if b[2] & m} | {n for m, n in BTN2.items() if b[3] & m}
        if rid == 0x20 and len(b) >= 8:     # status report; must re-send report mode after it
            self.battery = b[7]
            log(self.addr, "battery raw", b[7])
            self.send(0x12, 0x04, 0x31)
        elif rid == 0x31 and len(b) >= 7:
            t = time.perf_counter()
            self.accel = tuple(round(f(v, t), 2) for f, v in zip(self.euro, (b[4], b[5], b[6])))
        if LOG:  # the terminal demo has no rumble ticker; keep hold-A-to-rumble there
            self.set_rumble("A" in self.buttons)

    def close(self):
        if self.hid is not None:
            try:
                self.hid.close()
            except Exception:
                pass
            self.hid = self.hid_path = None
            return  # macOS owns the Bluetooth link; leave it alone
        for ch in (self.intr, self.ctrl):
            try:
                ch and ch.closeChannel()
            except Exception:
                pass
        try:
            self.dev.closeConnection()
        except Exception:
            pass
        self.ctrl = self.intr = None


class Delegate(NSObject):
    def initWithRemote_(self, remote):
        self = objc.super(Delegate, self).init()
        self.remote = remote
        return self

    def l2capChannelData_data_length_(self, channel, data, length):
        self.remote.on_data(to_bytes(data, length))

    def l2capChannelClosed_(self, channel):
        log(self.remote.addr, "channel closed")
        self.remote.ctrl = self.remote.intr = None

    def connectionComplete_status_(self, device, status):
        global PAGING
        PAGING = None
        r = self.remote
        if status != 0:
            log(r.addr, f"no answer (0x{status & 0xffffffff:08x}), will retry")
            return
        if r.dev.isPaired():  # paired: macOS's HID driver takes it from here, don't fight it
            log(r.addr, "radio link up, waiting for macOS to attach it as HID")
            return
        log(r.addr, "radio link up, opening data channels")
        open_channels(r, self)


PAGING = None          # only one page/pair at a time; the radio can't page two devices at once
PAGING_SINCE = 0
PAGE_TIMEOUT = 8000    # in 0.625 ms slots = 5 s, so each Wiimote is tried every ~10 s, inside its 20 s blink window


def addr_bytes_reversed(addr):
    return bytes(int(x, 16) for x in addr.replace(":", "-").split("-"))[::-1]


class Pairer(NSObject):
    """Pairs a Wiimote by answering the PIN request in code (the PIN is raw bytes no one can type).
    1+2 sync wants the Wiimote's own address reversed; red SYNC wants the Mac's address reversed."""

    def initWithRemote_delegate_(self, remote, delegate):
        self = objc.super(Pairer, self).init()
        self.remote, self.delegate = remote, delegate
        return self

    def devicePairingPINCodeRequest_(self, sender):
        r = self.remote
        if r.pin_mode == 0:
            pin, why = addr_bytes_reversed(r.addr), "Wiimote address (1+2 mode)"
        else:
            host = IOBluetooth.IOBluetoothHostController.defaultController().addressAsString()
            pin, why = addr_bytes_reversed(host), "Mac address (red SYNC mode)"
        log(r.addr, f"answering PIN with {why}")
        # Same as Dolphin's WiimotePair: replyPINCode:PINCode: turns the PIN into a string and mangles
        # the raw bytes, so hand the key straight to the private CoreBluetooth coordinator instead.
        key = int.from_bytes(pin + b"\x00\x00", "little")
        coord = objc.lookUpClass("IOBluetoothCoreBluetoothCoordinator").sharedInstance()
        coord.pairPeer_forType_withKey_(r.dev.classicPeer(), sender.currentPairingType(), key)

    def devicePairingFinished_error_(self, sender, err):
        global PAGING
        PAGING = None
        r = self.remote
        r.pairer = None
        if err == 4:  # page timeout: Wiimote not in sync mode right now, PIN never got tried
            log(r.addr, "no answer (not blinking?), will retry")
            return
        if err != 0:
            r.pin_mode ^= 1  # PIN rejected: try the other PIN style next time
            log(r.addr, f"pairing failed (0x{err & 0xffffffff:08x}), will retry with the other PIN")
            return
        log(r.addr, "PAIRED. waiting for macOS to attach it as HID")


def try_connect(r, delegate):
    """Non-blocking: pair if needed, else start a short radio page; callbacks finish the job."""
    global PAGING, PAGING_SINCE
    if PAGING is not None:
        if time.time() - PAGING_SINCE < 30:
            return
        log(PAGING, "gave up waiting on that attempt")
        PAGING = None
    r.last_try = time.time()
    if r.dev.isConnected():
        if not r.dev.isPaired():
            open_channels(r, delegate)
        return  # paired + linked: just wait for the HID device to appear
    if not r.dev.isPaired():
        r.pairer = Pairer.alloc().initWithRemote_delegate_(r, delegate)
        pair = IOBluetooth.IOBluetoothDevicePair.pairWithDevice_(r.dev)
        pair.setDelegate_(r.pairer)
        pair.setUserDefinedPincode_(True)  # private: always ask our delegate for the PIN, no system dialog
        r.pair_obj = pair
        st = pair.start()
        if st == 0:
            PAGING, PAGING_SINCE = r.addr, time.time()
            log(r.addr, "pairing...")
        else:
            log(r.addr, f"pair start failed: 0x{st & 0xffffffff:08x}")
        return
    st = r.dev.openConnection_withPageTimeout_authenticationRequired_(delegate, PAGE_TIMEOUT, False)
    if st == 0:
        PAGING, PAGING_SINCE = r.addr, time.time()
        log(r.addr, "paging...")
    else:
        log(r.addr, f"page start failed: 0x{st & 0xffffffff:08x}")


def open_channels(r, delegate):
    st, ctrl = r.dev.openL2CAPChannelSync_withPSM_delegate_(None, PSM_CTRL, delegate)
    if st != 0 or ctrl is None:
        log(r.addr, f"control channel failed: 0x{st & 0xffffffff:08x}")
        r.dev.closeConnection()
        return
    st, intr = r.dev.openL2CAPChannelSync_withPSM_delegate_(None, PSM_INTR, delegate)
    if st != 0 or intr is None:
        log(r.addr, f"interrupt channel failed: 0x{st & 0xffffffff:08x}")
        ctrl.closeChannel()
        r.dev.closeConnection()
        return
    r.ctrl, r.intr = ctrl, intr
    log(r.addr, "CONNECTED as player", r.player)
    r.setup()


def bar(v, width=21):
    pos = max(0, min(width - 1, round((v - 128) / 30 * (width // 2)) + width // 2))
    return "".join("#" if i == pos else ("|" if i == width // 2 else "-") for i in range(width))


def draw(remotes):
    out = ["\033[H\033[J", "Wiimote demo  (press 1+2 to connect, hold A to rumble, Ctrl-C quits)\n"]
    for r in remotes:
        out.append(f"\nPlayer {r.player}  {r.addr}  ")
        if not r.connected:
            out.append("waiting... press 1+2\n")
            continue
        batt = f"{min(100, round(r.battery / 0xC8 * 100))}%" if r.battery is not None else "?"
        out.append(f"CONNECTED  battery {batt}  packets {r.packets}\n")
        out.append(f"  buttons: {' '.join(sorted(r.buttons)) or '-'}\n")
        for axis, v in zip("XYZ", r.accel):
            out.append(f"  {axis} {v:5.1f} {bar(v)}\n")
    sys.stdout.write("".join(out))
    sys.stdout.flush()


def main():
    if not ADDRESSES:
        sys.exit("usage: wiimote_demo.py <wiimote-address> [...]   (legacy raw-L2CAP mode; "
                 "use wiimote_web.py on modern macOS)")
    remotes = [Remote(a, i + 1) for i, a in enumerate(ADDRESSES)]
    delegates = [Delegate.alloc().initWithRemote_(r) for r in remotes]
    loop = NSRunLoop.currentRunLoop()
    last_draw, last_btn = 0, {}
    try:
        while True:
            for r, d in zip(remotes, delegates):
                if not r.connected and time.time() - r.last_try > 1.5:
                    try_connect(r, d)
            loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.02))
            if LOG:
                for r in remotes:
                    if r.connected and r.buttons != last_btn.get(r.addr):
                        last_btn[r.addr] = set(r.buttons)
                        log(r.addr, "buttons", sorted(r.buttons), "accel", r.accel)
            elif time.time() - last_draw > 0.05:
                draw(remotes)
                last_draw = time.time()
    except KeyboardInterrupt:
        pass
    finally:
        for r in remotes:
            r.close()
        print("\nbye")


if __name__ == "__main__":
    main()
