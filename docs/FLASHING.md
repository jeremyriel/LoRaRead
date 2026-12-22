# Flashing Meshtastic onto the Heltec V3

For **MeshCore**, see [MESHCORE.md](MESHCORE.md#flash-the-right-firmware).

You only need to do this once for a new board, or later to update the firmware. LoRaRead also has a **Flash** tab with these same
steps, live port detection, and a button that frees the USB port for the flasher.

![The Flash tab](screenshots/flash.png)

## Before you start

- **Antenna attached.** Never power the board without one (see [HARDWARE.md](HARDWARE.md)).
- **USB-C data cable.** If no port appears, try another cable first.
- **Chrome or Edge on a desktop.** The web flasher uses Web Serial, which Firefox and Safari don't support.
- **USB driver** for the board's CP2102 chip:
  - **Windows:** install the [Silicon Labs CP210x driver](https://www.silabs.com/developers/usb-to-uart-bridge-vcp-drivers) if no `COMx` port appears.
  - **macOS 11+:** built in. The port is `/dev/cu.usbserial-XXXX`.
  - **Linux:** built in (`cp210x`). The port is `/dev/ttyUSB0`. You need to be in the `dialout` group (`sudo usermod -aG dialout $USER`, then log out and in).

## Option A: Meshtastic Web Flasher (recommended)

1. **Plug in the board.** In LoRaRead's **Flash** tab the port shows up with a ✅. Otherwise check Device Manager (Windows)
   or `ls /dev/tty*` (macOS/Linux).
2. **Free the port.** Only one program can use it at a time. In LoRaRead press **Flash → Release radio ports**, or stop LoRaRead
   (Settings → Stop LoRaRead). Also close the Meshtastic app, any serial monitor, and the Meshtastic CLI.
3. Open **<https://flasher.meshtastic.org>**.
4. **Device:** *Heltec V3*. **Firmware:** the newest **stable** release (avoid alpha/beta for a base station).
5. Press **Flash** and choose the *CP210x* port when the browser asks.
   - **New board, or behaving oddly:** tick **Full erase and install**. This wipes all settings.
   - **Updating:** leave it unticked to keep your settings, name and keys.
6. **If it can't connect** or stalls at "Connecting…": put the board in **bootloader mode**. Hold **PRG**, tap **RST**, release **PRG**, then
   try again. (Some cables and hubs also cause this, so try a port directly on the computer.)
7. Wait 1–2 minutes. When the OLED shows the Meshtastic boot screen, you're done.
8. **Reconnect LoRaRead:** press **Flash → Reconnect radios** (or start LoRaRead again).

## Option B: command line (esptool)

Useful on a headless machine or a Raspberry Pi. Free the port first.

```bash
pip install meshtastic esptool
```

1. Download the firmware zip for **heltec-v3** (ESP32-S3) from the [Meshtastic firmware releases](https://github.com/meshtastic/firmware/releases)
   and unzip it.
2. Run the included script with your port:
   - **Full erase and install:** `./device-install.sh -p /dev/ttyUSB0 -f firmware-heltec-v3-X.Y.Z.bin`
     (Windows: `device-install.bat -p COM4 -f firmware-heltec-v3-X.Y.Z.bin`)
   - **Update, keep settings:** `./device-update.sh -p /dev/ttyUSB0 -f firmware-heltec-v3-X.Y.Z-update.bin`
3. The script names and file names change from release to release. Follow the README in the zip if they differ.

## First boot: set your region (required)

A freshly flashed radio is **silent until a region is set**. LoRaRead shows a red **REGION NOT SET** warning until you do.
The Heltec V3 has no menu buttons, so set it over USB:

1. Start LoRaRead. The top bar turns green with a name like *Meshtastic 1a2b*.
2. Go to **Radio → Quick setup**.
3. Choose your **Region** (`US`, `EU_868`, `ANZ`, …), enter a **long name** and a **short name** (≤ 4 characters), and optionally turn on
   NeighborInfo and device telemetry.
4. Press **Write to radio**. LoRaRead switches to manual mode, writes everything in one transaction, waits for the radio to reboot,
   and reconnects.

CLI alternative (with LoRaRead stopped): `meshtastic --port COM4 --set lora.region US`

> Choosing the region is your responsibility: use the one where you are, so you stay inside your country's legal frequencies and power limits.
> LoRaRead never changes the region by itself.

## Check that it worked

- **Dashboard → This radio** shows *connected*, your node name, firmware, region and preset.
- **Nodes** fills up as other nodes are heard (this can take a few minutes on a quiet mesh).
- Send a DM to your node from the Meshtastic phone app. It appears in **Messages**, and in **Auto-reply** mode you get an answer.

## Troubleshooting

| Problem | Fix |
|---|---|
| No port appears | Try another (data) cable and a USB port directly on the computer, and install the CP210x driver (Windows). |
| "Port is busy" / "Access is denied" | Something else has the port open: LoRaRead, the Meshtastic app or CLI, Arduino IDE, a serial monitor. Release or close it. |
| Flasher stuck at "Connecting…" | Bootloader mode: hold PRG, tap RST, release PRG. Retry. |
| Board boot-loops after flashing | Re-flash with **Full erase and install**. |
| Connected, but no nodes ever appear | Region not set, the antenna isn't attached, or your preset doesn't match the local mesh (most use `LONG_FAST`). |
| Screen stays dark | Press PRG once (it pages the screen). Check `display.screen_on_secs` on the Radio tab. |
