# Hardware: the Heltec V3 and how to connect it

LoRaRead was built and tested with the **Heltec WiFi LoRa 32 V3** running Meshtastic firmware, connected to a computer by USB.
Any Meshtastic radio that shows up as a USB serial port should also work (see [Other boards](#other-boards)).

![How to connect the Heltec V3](images/heltec-v3-connections.svg)

## The board at a glance

| Part | Heltec WiFi LoRa 32 **V3** |
|---|---|
| Microcontroller | Espressif **ESP32-S3** (dual-core, Wi-Fi + Bluetooth LE) with 8 MB flash |
| LoRa radio | Semtech **SX1262**, up to about +21 dBm transmit power |
| Frequency | Sold in two versions: **863–928 MHz** (US 915 / EU 868 / AU 915…) and a low-band 433/470 MHz version. **Buy the one for your region.** |
| Display | 0.96" 128×64 OLED (shows node name, battery and messages) |
| USB | **USB-C** with a Silicon Labs **CP2102** USB-to-serial chip. This is how LoRaRead talks to it. |
| Buttons | **PRG** (BOOT) and **RST** (reset). Meshtastic uses PRG to page the screen. LoRaRead never needs them, except for flashing. |
| LoRa antenna jack | **U.FL / IPEX** (MHF1) micro-coax connector |
| Battery | **SH1.25 2-pin** JST socket for a single-cell 3.7 V LiPo, charged over USB |
| GPS | None. LoRaRead uses the fixed home position you enter in Settings. |

## What to buy

| Item | Notes |
|---|---|
| Heltec WiFi LoRa 32 V3 | Make sure it's the **V3** (ESP32-S3) and the right frequency band. Many kits include a small antenna. |
| LoRa antenna for your band | 915 MHz for the Americas, Australia and New Zealand. 868 MHz for Europe and the UK. The small spring antenna that comes with the kit works, and a tuned whip or outdoor antenna works much better. |
| USB-C **data** cable | Charge-only cables are the most common reason the board isn't detected. If no port appears, try another cable first. |
| *(optional)* U.FL → SMA pigtail | Lets you use a larger SMA antenna. Keep it short; every bit of thin coax loses signal. |
| *(optional)* 3.7 V LiPo with SH1.25 plug | Keeps the radio running through short power blips. LoRaRead powers the board over USB, so it isn't required. |
| *(optional)* Case | Plenty of 3D-printable cases exist. Leave room for the antenna lead. |

## Connecting it (no soldering or wiring needed)

LoRaRead uses the board exactly as it comes. The GPIO header pins aren't used, so you don't have to solder them.

1. **Antenna first.** Press the antenna's U.FL plug straight down onto the gold jack at the board's edge until it clicks.
   **Never power the board without an antenna attached.** If the radio transmits into nothing, the reflected power can damage the SX1262.
2. **USB-C to the computer** that runs LoRaRead. The cable carries both power and the serial link.
   - **Windows:** a new `COMx` port appears under Device Manager → *Ports (COM & LPT)* as "Silicon Labs CP210x USB to UART Bridge".
     If it doesn't, install the [CP210x driver](https://www.silabs.com/developers/usb-to-uart-bridge-vcp-drivers).
   - **macOS:** appears as `/dev/cu.usbserial-XXXX` (driver built in on macOS 11 and later).
   - **Linux:** appears as `/dev/ttyUSB0`. Add yourself to the `dialout` group (Debian/Ubuntu) or `uucp` (Arch), then log out and in:
     `sudo usermod -aG dialout $USER`
3. *(optional)* **Battery.** Plug a 3.7 V LiPo into the small white SH1.25 socket. **Check the polarity before you plug it in.** Battery makers
   don't agree on which wire goes where. The board's `+` pad must meet the battery's red wire. A reversed battery can destroy the charger.
4. **Flash Meshtastic** if the board is new: see [FLASHING.md](FLASHING.md) or the **Flash** tab inside LoRaRead.
5. Start LoRaRead. It finds the CP210x port by itself (it also recognizes CH340/CH9102 and ESP32 native USB). The top bar turns green
   with your node's name.

> LoRaRead picks the first port that looks like a Meshtastic radio. If you have several, set the port in `config.toml`
> (`[radio] port = "COM5"`) or start with `--serial COM5`.

## Placement and antenna tips

Your base station hears only as well as its antenna lets it.

- **Height beats power.** A window on an upper floor, an attic, or a mast often doubles the number of nodes you hear.
- **Keep it vertical** and away from metal, monitors and the computer itself. USB 3 ports and cables put out noise at LoRa
  frequencies. A short USB 2 extension cable that moves the board away from the PC helps.
- **Coax costs signal.** Thin cable such as RG-174 loses a lot over a few meters. For outdoor antennas use short runs of low-loss cable (400-type).
- **Measure, don't guess:** LoRaRead's SNR/RSSI columns, link checks and "Links between my nodes" panel show what each change does.

## Power and running 24/7

- The board takes about 0.5 W from USB. Any always-on PC, mini PC or Raspberry Pi can host it.
- If the **computer** sleeps, the radio keeps receiving and even acknowledges DMs, but LoRaRead never sees them. LoRaRead keeps
  the computer awake while it runs and records any gaps. See [ALWAYS_ON.md](ALWAYS_ON.md).
- On Windows, turn off **USB selective suspend** in your power plan, and untick *"Allow the computer to turn off this device"* for the
  CP210x port in Device Manager.

## Radio settings LoRaRead expects

LoRaRead works with any normal Meshtastic configuration. For a base station:

| Setting | Recommended | Why |
|---|---|---|
| Region | Your country (e.g. `US`, `EU_868`) | Required. The radio is silent until it's set. Choosing the right one is your legal responsibility. |
| Modem preset | `LONG_FAST` | The default public mesh. It must match the nodes you want to hear. |
| Role | `CLIENT` | Right for a base station. Pick `ROUTER` only if it's well sited and the community wants a router there. |
| Hop limit | 3 (default) | Raise it only if your mesh is sparse. |
| NeighborInfo module | On | Lets LoRaRead draw links between other nodes. |

All of these can be set from **Radio → Quick setup** over USB. LoRaRead blocks the two settings that could lock you out of a
button-less board: `device.is_managed = true` and `device.serial_enabled = false`.

## MeshCore

The same Heltec V3 works with MeshCore's USB companion firmware. See [MESHCORE.md](MESHCORE.md).

## Other boards

LoRaRead talks to the radio through the official Meshtastic Python library over USB serial, so it isn't tied to the Heltec. It should work with:

- **LILYGO T-Beam / T-Echo / T-Deck**, **RAK WisBlock (RAK4631)**, **Station G2**, **Heltec T114 / Wireless Tracker**, **Seeed** boards
- Anything that appears as a serial port when plugged in and runs Meshtastic 2.x

Differences: drivers may differ (CH340/CH9102 chips instead of CP2102). Boards with GPS report their own position. Boards with buttons can also be
configured on the device. The Flash tab's steps are the same: pick your board in the web flasher.
