# wiimote-mac

Connect real Nintendo Wii Remotes to a modern Mac and see everything live in your browser: every button, the accelerometer, rumble, the speaker, plus a little two-player button synth.

Tested on macOS 26.6.2 (Apple M1 Max) with an original Wii Remote (RVL-CNT-01) and a Wii Remote Plus (RVL-CNT-01-TR). No Dolphin, no OSCulator, no extra hardware.

## Quick start

```bash
brew install blueutil ffmpeg          # blueutil to find addresses, ffmpeg to play audio files
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

1. **Find your Wiimote's address.** Hold **1 + 2** (the LEDs blink for about 20 seconds) and run `blueutil --inquiry`. Wiimotes often show up with no name, just the bare address. Ours were `00:1E:A9:...` and `CC:FB:65:...`. If you're unsure, scan once with the Wiimote blinking and once without.
2. **Run the tester** with the address(es):
   ```bash
   .venv/bin/python wiimote_web.py 00:1E:A9:xx:xx:xx CC:FB:65:xx:xx:xx --open
   ```
3. **Press 1 + 2** again (repeat whenever the blinking stops). The tester pairs it, macOS attaches it, and the card turns green.

Once a Wiimote is paired you don't need its address anymore: `wiimote_web.py` alone finds paired Wiimotes when they connect. Your terminal app needs Bluetooth permission (System Settings → Privacy & Security → Bluetooth).

## How it works

Getting from "macOS won't talk to this thing" to live data took four discoveries. If you're writing your own Wiimote code for the Mac, this is the part worth reading.

### 1. The passcode is raw bytes nobody can type

Modern macOS insists on pairing a Wiimote and pops up a "Please enter a passcode" dialog. A Wiimote's PIN is six **raw binary bytes**:

- Paired via **1 + 2**: the Wiimote's own Bluetooth address, reversed.
- Paired via the red **SYNC** button: the Mac's Bluetooth address, reversed.

No keyboard can type those, so the pairing has to happen in code with `IOBluetoothDevicePair`.

### 2. Apple's own PIN reply mangles the bytes

`IOBluetoothDevicePair`'s `replyPINCode:PINCode:` converts the PIN to a string internally, which corrupts bytes like `0x9C`. Pairing fails with `0x1f` even when the PIN is correct. Dolphin's [WiimotePair](https://github.com/dolphin-emu/WiimotePair) works around it with two private APIs, and we do the same (`Pairer` in `wiimote_demo.py`):

```python
pair.setUserDefinedPincode_(True)   # always ask our delegate, never show the dialog
# in devicePairingPINCodeRequest_:
key = int.from_bytes(pin + b"\x00\x00", "little")
coord = objc.lookUpClass("IOBluetoothCoreBluetoothCoordinator").sharedInstance()
coord.pairPeer_forType_withKey_(device.classicPeer(), sender.currentPairingType(), key)
```

In our testing, the Wii Remote Plus paired with the 1 + 2 PIN (the Wiimote's own address). The tester tries both PIN styles.

### 3. Once paired, don't open raw channels: use HID

The classic approach (DarwiinRemote, old Dolphin) opens L2CAP channels 0x11 and 0x13 directly. On a paired Wiimote that now fails with `0xe00002bc`, because **macOS's HID driver owns those channels**. Dolphin dropped its raw-Bluetooth Mac backend for exactly this reason and reads Wiimotes through **hidapi**. Once paired and connected, the Wiimote appears as a HID device named `Nintendo RVL-CNT-01` or `Nintendo RVL-CNT-01-TR`.

Over HID, output reports go out **without** the `0xA2` prefix, and input reports arrive **without** the `0xA1` prefix. Everything else follows the [WiiBrew](https://wiibrew.org/wiki/Wiimote) protocol.

### 4. Timing: catch the 20-second window

A Wiimote stays discoverable for only about 20 seconds after you press 1 + 2. A blocking connect attempt can take 20 seconds by itself and miss the window. The tester pages asynchronously with a 5-second timeout and alternates between Wiimotes, so each one gets a try about every 10 seconds.

## The tester page

- **Live drawing** of each Wiimote: buttons light up as you press them (the B trigger sits on top).
- **Accelerometer:** X/Y/Z bars, a scrolling graph, and a tilt dial. All motion data runs through a tightly tuned [One Euro filter](https://gery.casiez.net/1euro/) (min cutoff 2 Hz, beta 0.05): less jitter at rest, very little lag in motion.
- **Rumble:** the motor is only on or off (one bit on every output report), so intensity is PWM. Modes: constant, pulse, heartbeat, ramp, and tilt (vibration follows how far you tip it). Hold A to rumble.
- **🎹 Browser synth:** each button is a note on a minor pentatonic scale, played through your Mac's speakers with Web Audio. Roll the Wiimote for pitch bend, tilt forward/back to sweep a filter. Player 2 plays an octave lower.
- **Wiimote speaker:** test tone, a short original melody, a live button synth on the speaker in your hand, or any audio file (decoded with ffmpeg).
- **Connection log** at the bottom, with the raw macOS error codes.

## The speaker, honestly

The speaker takes 4-bit Yamaha ADPCM through output report `0x18`, 20 bytes (40 samples) per report. The register map and init sequence come from Dolphin's [`Speaker.h`](https://github.com/dolphin-emu/dolphin/blob/master/Source/Core/Core/HW/WiimoteEmu/Speaker.h).

The limit on a Mac is the Bluetooth link. Through macOS's HID path we measured about **50 output reports per second**. That supports **2000 Hz** audio cleanly. 3000 Hz falls behind within a second, and 6000 Hz (what Wii games use) is out of reach. So it plays, but it sounds like a walkie-talkie. The page shows write time and a late-report count, so you can see the ceiling for yourself.

## Files

| File | What it is |
|---|---|
| `wiimote_web.py` | **Run this.** Local web server and Bluetooth loop: pairing, HID connection, the page, controls. |
| `wiimote_demo.py` | Core module: pairing with the raw PIN, report parsing, rumble, One Euro, register writes. Run directly, it's a legacy terminal demo using raw L2CAP (unpaired Wiimotes only). |
| `wiimote_audio.py` | Speaker: Yamaha ADPCM encoder, speaker init, tone/melody/file sources, live button synth, timed streaming thread. |

## Gotchas we hit

- **LED count while blinking = battery level.** One blinking LED means low batteries, and a low Wiimote may not answer pages at all.
- **Chrome allows 6 connections per site across all tabs.** An early version used a held-open stream per tab, and with a few tabs open the button clicks never got sent. The page now polls.
- **Not tested yet:** the IR camera (pointer), extensions (Nunchuk, Classic Controller), and MotionPlus gyro data.

## Credits

- [Dolphin](https://github.com/dolphin-emu/dolphin) and [WiimotePair](https://github.com/dolphin-emu/WiimotePair): the private-API pairing trick, the hidapi approach on macOS, and the speaker register map.
- [WiiBrew](https://wiibrew.org/wiki/Wiimote): the Wiimote protocol.
- Casiez, Roussel & Vogel, *1€ Filter* (CHI 2012).

## License

GPL-2.0-or-later, matching Dolphin and WiimotePair. See [LICENSE](LICENSE).
