"""Wiimote speaker: 4-bit Yamaha ADPCM streaming over output report 0x18.

Register map and init sequence follow Dolphin's WiimoteEmu/Speaker.h (speaker registers at 0xa20000):
  0x01 flags, 0x02 format (0x00 ADPCM, 0x40 s8 PCM), 0x03-04 rate divisor LE (12 MHz / divisor),
  0x05 volume, 0x06 0x0c, 0x07 0x0e (decoder reset), 0x08 playback enable, 0x09 input enable.
Each 0x18 report carries 20 bytes = 40 ADPCM samples, high nibble first (as Dolphin decodes it).
"""
import math, subprocess, threading, time
from array import array

DIFF = [1, 3, 5, 7, 9, 11, 13, 15, -1, -3, -5, -7, -9, -11, -13, -15]
SCALE = [230, 230, 230, 230, 307, 409, 512, 614] * 2


class YamahaADPCM:
    def __init__(self):
        self.pred, self.step = 0, 127

    def nibble(self, s):
        delta = s - self.pred
        n = min(7, abs(delta) * 4 // self.step) + (8 if delta < 0 else 0)
        d = self.step * DIFF[n]
        self.pred = max(-32768, min(32767, self.pred + (d // 8 if d >= 0 else -((-d) // 8))))
        self.step = max(127, min(24576, (self.step * SCALE[n]) >> 8))
        return n

    def encode(self, samples):  # even-length list of int16 -> bytes, high nibble first
        out = bytearray()
        for i in range(0, len(samples), 2):
            out.append((self.nibble(samples[i]) << 4) | self.nibble(samples[i + 1]))
        return bytes(out)


def normalize(samples, peak=0.95):
    m = max(1, max((abs(s) for s in samples), default=1))
    g = peak * 32767 / m
    return [int(s * g) for s in samples]


def tone(rate, freq=440, secs=2.0):
    n = int(rate * secs)
    return [int(20000 * math.sin(2 * math.pi * freq * i / rate) * min(1, i / 200, (n - i) / 400)) for i in range(n)]


def melody(rate):
    """An original little arpeggio tune in square waves (squares cut through a tiny speaker best)."""
    A4 = 440.0 if rate >= 4000 else 220.0  # keep the top notes under Nyquist at low rates
    seq = [  # (semitones from A4, beats); None = rest
        (0, 1), (3, 1), (7, 1), (12, 1), (10, 1), (7, 1), (3, 2),
        (5, 1), (8, 1), (12, 1), (15, 1), (14, 1), (12, 1), (8, 2),
        (3, 1), (7, 1), (10, 1), (15, 1), (14, .5), (12, .5), (10, 1), (7, 2),
        (2, 1), (5, 1), (9, 1), (14, 1), (12, 3), (None, 1),
    ]
    beat = 0.17
    out = []
    for semi, beats in seq:
        n = int(rate * beat * beats)
        if semi is None:
            out += [0] * n
            continue
        f = A4 * 2 ** (semi / 12)
        per = rate / f
        for i in range(n):
            env = min(1, i / 30) * max(0.0, 1 - i / n) ** 0.6
            out.append(int((14000 if (i % per) < per / 2 else -14000) * env))
    return out


def decode_file(path, rate):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(rate),
                          "-af", "highpass=f=250,acompressor=threshold=-20dB:ratio=6:makeup=6",
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    a = array("h")
    a.frombytes(raw[: len(raw) // 2 * 2])
    return list(a)


def speaker_on(r, rate, volume):
    div = 12_000_000 // rate
    steps = [
        lambda: r.send(0x14, 0x04),                                    # speaker enable
        lambda: r.send(0x19, 0x04),                                    # mute
        lambda: r.write_reg(0xA20009, [0x01]),                         # audio input enable
        lambda: r.write_reg(0xA20001, [0x08]),
        lambda: r.write_reg(0xA20001, [0x00, 0x00, div & 0xFF, div >> 8, volume, 0x0C, 0x0E]),
        lambda: r.write_reg(0xA20008, [0x01]),                         # playback enable
        lambda: r.send(0x19, 0x00),                                    # unmute
    ]
    for s in steps:
        s()
        time.sleep(0.03)


def speaker_off(r):
    r.send(0x19, 0x04)
    time.sleep(0.02)
    r.send(0x14, 0x00)


# Buttons -> semitones above C4: a minor-pentatonic run, so any combination sounds good together.
NOTE_SEMIS = {"LEFT": 0, "DOWN": 3, "RIGHT": 5, "UP": 7, "1": 10, "2": 12,
              "B": 15, "A": 17, "-": 19, "HOME": 22, "+": 24}


class LiveSynth:
    """Generates the next 40 samples from whatever buttons are held right now.
    Roll = pitch bend (+/-2 semitones), forward/back tilt = pulse width (timbre)."""

    def __init__(self, remote, rate):
        self.r, self.rate = remote, rate
        self.base = (261.63 if remote.player == 1 else 130.81) / (2 if rate < 4000 else 1)
        self.phase, self.gain = {}, {}

    def __call__(self):
        r = self.r
        x, y, _ = r.accel
        bend = max(-1.0, min(1.0, (x - 128) / 26)) * 2
        duty = 0.5 - 0.4 * max(0.0, min(1.0, (y - 128 + 26) / 52))
        held = set(r.buttons)
        out = [0.0] * 40
        for b, semi in NOTE_SEMIS.items():
            target = 1.0 if b in held else 0.0
            g = self.gain.get(b, 0.0)
            if g < 0.001 and target == 0.0:
                continue
            inc = self.base * 2 ** ((semi + bend) / 12) / self.rate
            ph = self.phase.get(b, 0.0)
            for i in range(40):
                g += (target - g) * 0.08          # tiny attack/release so notes don't click
                ph = (ph + inc) % 1.0
                out[i] += g if ph < duty else -g
            self.phase[b], self.gain[b] = ph, g
        return [max(-32767, min(32767, int(v * 11000))) for v in out]


class Player(threading.Thread):
    def __init__(self, remote, samples, rate, volume, label, log, gen=None):
        super().__init__(daemon=True)
        self.r, self.rate, self.volume, self.label, self.log = remote, rate, volume, label, log
        self.samples = samples + [0] * (-len(samples) % 40)
        self.gen = gen  # live mode: a callable returning the next 40 samples, runs until stopped
        self.stop_flag = False

    def run(self):
        r = self.r
        r.audio_playing = True
        try:
            speaker_on(r, self.rate, self.volume)
            enc = YamahaADPCM()
            period = 40 / self.rate
            t0 = time.perf_counter()
            late, wsum = 0, 0.0
            total = len(self.samples) // 40
            k = -1
            while True:
                k += 1
                if self.stop_flag or r.hid is None or (self.gen is None and k >= total):
                    break
                src = self.gen() if self.gen else self.samples[k * 40:(k + 1) * 40]
                chunk = enc.encode(src)
                due = t0 + k * period
                wait = due - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
                elif wait < -period:
                    late += 1
                tw = time.perf_counter()
                r.send(0x18, 20 << 3, *chunk)
                wsum += time.perf_counter() - tw
                if k % 25 == 0:
                    length = "live" if self.gen else f"{total * period:.1f}s"
                    need = 1000 * period
                    r.audio_status = (f"playing {self.label}: {k * period:5.1f}s / {length}  ·  {self.rate} Hz"
                                      f"  ·  write {1000 * wsum / (k + 1):.1f} ms (need < {need:.1f})"
                                      f"  ·  late reports {late}")
            r.audio_status = f"stopped: {self.label} (late reports {late} of {k})"
        except Exception as e:
            r.audio_status = f"audio error: {e}"
            self.log(r.addr, f"audio error: {e}")
        finally:
            try:
                speaker_off(r)
            except Exception:
                pass
            r.audio_playing = False
