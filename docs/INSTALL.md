# Installing and running LoRaRead

LoRaRead is a Python app with a web interface. It runs on **Windows 10/11, macOS 12+ and Linux** (including a Raspberry Pi 4/5).

## Requirements

| | |
|---|---|
| Python | **3.11 or newer** ([python.org](https://www.python.org/downloads/); on Windows tick **"Add python.exe to PATH"**) |
| Radio | A Meshtastic radio on USB, e.g. the Heltec V3 ([HARDWARE.md](HARDWARE.md)), flashed with Meshtastic ([FLASHING.md](FLASHING.md)) |
| Browser | Edge or Chrome, so LoRaRead can open as its own app window (any modern browser works for the web UI) |
| Optional | [Ollama](https://ollama.com) for LLM replies ([LLM.md](LLM.md)), and [Tailscale](https://tailscale.com) for remote access ([TAILSCALE.md](TAILSCALE.md)) |

## 1. Get the code

```bash
git clone https://github.com/jeremyriel/LoRaRead.git
cd LoRaRead
```

…or download the ZIP from the GitHub page (**Code → Download ZIP**) and unzip it somewhere permanent, e.g. `Documents\LoRaRead`.
Autostart and shortcuts point at this folder, so don't run it from your Downloads folder.

## 2. Start it with the launcher

| OS | Launcher |
|---|---|
| Windows | double-click **`run_loraread.bat`** |
| macOS | double-click **`run_loraread.command`**. The first time, macOS asks you to approve it (see [First run on a Mac](#macos)). |
| Linux | `./run_loraread.sh` |

On every start, the launcher:

1. finds Python 3.11+ (`py -3` or `python` on Windows, `python3` elsewhere),
2. creates a private virtual environment in `.venv/` the first time,
3. installs `requirements.txt` the first time, and again only when that file changes,
4. starts LoRaRead and opens it in its own window at **http://127.0.0.1:39517**.

On Windows, LoRaRead runs without a console window (`pythonw`). To see its output, run `run_loraread.bat --console`.

## First run: what to expect and how to approve it

The first start takes **2–5 minutes**: the launcher creates `.venv` and downloads about 100 MB of Python packages. Later starts take a few
seconds. LoRaRead isn't a signed app from an app store, so Windows and macOS ask you to confirm it the first time. That's normal for open-source
scripts. Here is what you'll see and what to click.

### Windows

1. **Install Python from python.org** and tick **"Add python.exe to PATH"** on the installer's first screen.
   If typing `python` opens the Microsoft Store instead, either install from python.org anyway (the launcher prefers the `py` launcher
   that comes with it), or turn off the Store shortcut: Settings → Apps → Advanced app settings → **App execution aliases** →
   switch off *python.exe* and *python3.exe*.
2. **If you downloaded the ZIP**, unblock it *before* unzipping: right-click the ZIP → **Properties** → tick **Unblock** → OK.
   This stops the per-file warnings. (A `git clone` doesn't need this.)
3. **"Windows protected your PC"** (SmartScreen) when you double-click `run_loraread.bat`: click **More info** → **Run anyway**.
   You only see this once per file.
4. **A black console window** appears during the first run and shows *Creating virtual environment…* and *Installing dependencies…*.
   Leave it open. When LoRaRead starts, the console closes and LoRaRead opens in its own window.
5. **Windows Defender Firewall** may ask whether *Python* can communicate on networks. Choose **Private networks** only and click **Allow**.
   That's only needed so other devices on your Tailscale network can open the dashboard. On this computer it works either way.
6. **Antivirus** tools sometimes quarantine `pythonw.exe` from a new virtual environment. If LoRaRead starts and then disappears, check
   your antivirus history and allow the LoRaRead folder.
7. **USB driver:** if no `COM` port appears for the radio, install the
   [CP210x driver](https://www.silabs.com/developers/usb-to-uart-bridge-vcp-drivers) (see [HARDWARE.md](HARDWARE.md)).

If nothing seems to happen, open a Command Prompt in the LoRaRead folder (type `cmd` in File Explorer's address bar and press Enter) and run
`run_loraread.bat --console`. The window stays open and shows the error message.

### macOS

1. **Install Python 3.11+** from [python.org](https://www.python.org/downloads/macos/) (or `brew install python@3.12`).
   The `python3` built into macOS is too old, and running it may pop up an offer to install the *Command Line Tools*.
   That download is harmless, but it won't give you Python 3.11.
2. **Make the launchers executable** (needed after a ZIP download; a `git clone` keeps the setting). In Terminal:
   ```bash
   cd ~/Documents/LoRaRead        # wherever you put it
   chmod +x run_loraread.command run_loraread.sh
   ```
3. **Approve the launcher (Gatekeeper).** The first double-click on `run_loraread.command` shows
   *"run_loraread.command" Not Opened* / *"Apple could not verify… is free of malware"*. Click **Done** (not *Move to Trash*), then:
   - open **System Settings → Privacy & Security**,
   - scroll down to the **Security** section. It says *"run_loraread.command" was blocked to protect your Mac*.
   - click **Open Anyway**, confirm with your password or Touch ID, then click **Open** in the final dialog.

   On macOS 14 and older you can instead **right-click** (or Control-click) the file → **Open** → **Open**. macOS 15 *Sequoia* removed that
   shortcut, so use *Open Anyway* there. You only need to do this once.

   *Terminal alternative:* remove the download quarantine flag from the whole folder:
   `xattr -dr com.apple.quarantine ~/Documents/LoRaRead`
4. **Terminal opens** and shows the first-run setup, and creates **LoRaRead.app** in your Applications folder and on the Desktop.
   This first time LoRaRead runs inside that Terminal window (closing Terminal stops it). From then on, start it by double-clicking
   **LoRaRead.app**: no Terminal, just a LoRaRead icon in the menu bar.
5. **Permission prompts you may see.** Click **Allow** for each one:
   - *"Terminal" would like to access files in your Documents folder* (or Desktop/Downloads), if the LoRaRead folder lives there.
   - *Do you want the application "Python" to accept incoming network connections?* That's the macOS firewall, and it's needed only for access
     from other devices over Tailscale.
   - *"Python" would like to find and connect to devices on your local network* (macOS 15). Allow it if you use Tailscale or a remote Ollama.
   - The USB radio needs **no** permission prompt. It appears as `/dev/cu.usbserial-…` on macOS 11 and later, without a driver.
6. **Start at login** (Settings → This computer) adds a LaunchAgent. macOS shows a *"Background Items Added"* notification, and you can review
   or remove it under **System Settings → General → Login Items & Extensions**.

### Linux

```bash
chmod +x run_loraread.sh                 # if the ZIP lost the executable bit
sudo usermod -aG dialout $USER           # serial port access (Arch: uucp); then log out and back in
./run_loraread.sh
```

On Debian/Ubuntu, `python3 -m venv` may need `sudo apt install python3-venv` first.

### Manual install (any OS)

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate        macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
python -m loraread
```

## 3. First run checklist

1. **Settings → Home position:** enter your latitude/longitude (the Heltec has no GPS), or press *Use this device's location*. This drives
   distances, bearings and the map.
2. **Radio → Quick setup:** set the region, names and modules (see [FLASHING.md](FLASHING.md#first-boot-set-your-region-required)).
3. **Top bar → mode:** pick **Auto-reply**, **LLM** or **Log only**.
4. **Nodes:** star ★ your own nodes and diamond ◆ your friends' nodes. Starred nodes get link checks, alerts and network status.
5. **Settings → This computer:** tick *Start LoRaRead automatically when I log in*, and create a desktop shortcut.

**Try it without a radio:** `run_loraread.bat --demo` (or `./run_loraread.sh --demo`) opens a simulated mesh on port 39518. It uses a
separate `data/demo.db`, so your real log is never touched.

## Command-line options

```
python -m loraread [options]
```

| Option | What it does |
|---|---|
| `--demo` | Simulated mesh, no radio, `data/demo.db` (rebuilt each start), port 39518, localhost only |
| `--network meshcore` | What the board runs: `auto` (default), `meshtastic` or `meshcore`. With `--demo`, which mesh to simulate |
| `--serial COM5` | Use this serial port instead of auto-detect (`/dev/ttyUSB0` on Linux) |
| `--port 40000` | Web UI port (default 39517) |
| `--no-browser` | Don't open a window (for servers and autostart without a desktop) |
| `--no-tray` | No system tray / menu bar icon (`[web] tray = false` in `config.toml` does the same) |
| `--headless` | Radio and logging only, with no web UI at all |
| `--debug` | Verbose logging |
| `--install-autostart` / `--remove-autostart` | Start at login on/off (Windows Startup folder, macOS LaunchAgent, Linux `~/.config/autostart`) |
| `--install-shortcut` | One-click launcher with icon: Desktop + Start Menu shortcuts (Windows), `LoRaRead.app` (macOS) |
| `--console` | *(Windows launcher only)* run in a visible console window |

## Configuration file (`config.toml`)

Created from `config.example.toml` on the first run. Edit it while LoRaRead is stopped. Day-to-day settings (home position, reply mode,
phrases, LLM, link checks) live in the web UI's **Settings** tab, not here.

```toml
[web]
port = 39517               # web UI port
bind_localhost = true      # 127.0.0.1
bind_tailscale = true      # also listen on this machine's Tailscale 100.x address, if any
bind_lan = false           # all interfaces (0.0.0.0). There is no login, so only on a trusted network!
extra_hosts = []           # extra IPs to listen on, e.g. ["192.168.1.50"]
open_browser = true        # open the window at start
ui_mode = "app"            # "app" = its own window (Edge/Chrome app mode); "browser" = a normal tab

[radio]
networks = ["meshtastic", "meshcore"]   # which radios to run (both can be plugged in at once)
meshtastic_port = ""       # "" = find it (each likely USB port is asked what it runs), or "COM4", "/dev/ttyUSB0"
meshcore_port = ""         # the same for the MeshCore USB companion
port = ""                  # older single-port setting; "none" = no radio
send_interval_s = 3.0      # minimum gap between transmissions (airtime courtesy)
reconnect_max_s = 30       # longest wait between reconnect attempts
nodedb_sync_s = 60         # how often to copy the radio's node list into the database
sleep_detect_s = 30        # a clock jump larger than this means the PC slept: reconnect and record a gap
stale_link_s = 600         # no packets for this long: assume a stalled link and reconnect

[power]
prevent_sleep = true       # keep the computer awake while LoRaRead runs (the screen can still turn off)

[manual]
idle_timeout_s = 600       # manual mode returns to automatic after this many idle seconds

[storage]
db_path = "data/loraread.db"           # Meshtastic history
meshcore_db_path = "data/meshcore.db"  # MeshCore history
export_dir = "exports"
```

## Where your data lives

| Path | Contents |
|---|---|
| `data/loraread.db` | Everything logged: messages, nodes, positions, telemetry, links, link checks, LLM calls, settings (SQLite) |
| `data/meshcore.db` | The same for MeshCore, plus saved repeater and room logins |
| `data/loraread.log` | Rotating log file (`data/console.log` holds output when run without a console) |
| `exports/` | Files you export from the Export tab |
| `config.toml` | Startup configuration |

All of it stays on your computer. To back up, copy `data/` while LoRaRead is stopped. To start fresh, stop LoRaRead and delete `data/loraread.db*`.

## Updating

```bash
git pull            # or download the new ZIP and copy your data/ and config.toml into it
```

Then restart LoRaRead (Settings → Stop LoRaRead, then open it again). The launcher reinstalls dependencies only if
`requirements.txt` changed, and the database upgrades itself. If the page looks stale afterwards, press **Ctrl+F5** once.

## Uninstalling

1. Settings → untick *Start automatically*, or run `python -m loraread --remove-autostart`.
2. Stop LoRaRead, then delete the folder (this includes `.venv/` and your `data/`) and the desktop shortcut.

## Running the tests

```bash
.venv/Scripts/python -m pip install -r requirements-dev.txt     # macOS/Linux: .venv/bin/python
.venv/Scripts/python -m pytest -q
```

The tests use a fake radio and a fake Ollama server, so they need no hardware.
