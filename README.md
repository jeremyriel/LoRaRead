<div align="center">

![LoRaRead](assets/logo-banner.png)

</div>

<p align="center">
  <b>Turn a USB Meshtastic or MeshCore radio into a logging, auto-replying, mesh-watching base station on your computer.</b>
</p>

<p align="center">
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-green.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-blue.svg">
  <img alt="Meshtastic 2.x" src="https://img.shields.io/badge/Meshtastic-2.x-67e8a5.svg">
  <img alt="Windows | macOS | Linux" src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg">
</p>

<p align="center">
  <a href="docs/INSTALL.md">Install</a> ·
  <a href="docs/HARDWARE.md">Hardware</a> ·
  <a href="docs/FLASHING.md">Flashing</a> ·
  <a href="docs/USER_GUIDE.md">User guide</a> ·
  <a href="docs/MESHCORE.md">MeshCore</a> ·
  <a href="docs/LLM.md">Local LLM</a> ·
  <a href="docs/ALWAYS_ON.md">Always-on</a> ·
  <a href="docs/FAQ.md">FAQ</a>
</p>

---

LoRaRead connects to a [Meshtastic](https://meshtastic.org) or [MeshCore](https://meshcore.io) radio, such as a **Heltec WiFi LoRa 32 V3**, over USB and turns your computer into a base station.
It **logs everything** the radio hears and **answers DMs** with a canned phrase or a **local LLM**. It also **watches your own nodes** with scheduled link checks,
and shows it all in a fast web dashboard you can open from any device on your Tailscale network.

![Dashboard](docs/screenshots/dashboard.png)

## Features

- **Meshtastic and MeshCore, at the same time:** plug in one of each. It works out which board runs what, keeps a separate history for each,
  and a flip switch at the top picks the network the tabs show. MeshCore repeaters can be managed over the air. See [docs/MESHCORE.md](docs/MESHCORE.md).
- **Logs everything:** channel broadcasts and DMs, nodes, positions, telemetry, NeighborInfo and traceroutes, with SNR/RSSI/hops, in a local SQLite database.
- **Answers DMs, only DMs, and only to the sender:**
  - **Auto-reply:** a random friendly phrase from 20 editable ones.
  - **LLM:** a reply from a model running on your own machine through [Ollama](https://ollama.com), with history, guard rails, and a canned fallback.
  - **Log only**, or **Manual**: take over and chat yourself; it hands back after 10 minutes idle.
  - **Reply to:** everyone, only your nodes ★ and friends ◆, or only your nodes.
- **Watches your mesh:** star ★ your own nodes and ◆ your friends'. It pings and traceroutes them on a schedule, gives each a 0–5 signal level from the
  weakest hop, shows the links between your nodes, and alerts when one goes offline or runs low on battery. Your nodes can DM `status` for a readout.
- **Sees the network:** node table with distances and telemetry, an interactive **network graph**, an OpenStreetMap **map** with trails.
- **Configures the radio over USB:** quick setup (region, names, role, modules) and every firmware setting, with lockout protection for button-less boards.
- **Flashing guide built in:** step-by-step instructions, port detection, and one click to free the USB port for the web flasher.
- **Exports** any conversation to Markdown, text, CSV, Word or PDF.
- **Runs unattended:** its own app window, start at login, single instance, keeps the computer awake, auto-reconnects, and records coverage gaps.
- **Private by default:** no cloud. It listens only on localhost and your Tailscale address.

## Screenshots

| | |
|---|---|
| ![Messages](docs/screenshots/messages.png) **Messages:** threads with reply status | ![LLM console](docs/screenshots/llm-console.png) **LLM console:** every model call, live |
| ![Nodes](docs/screenshots/nodes.png) **Nodes:** signal, distance, telemetry | ![Node card](docs/screenshots/node-card.png) **Node card:** link checks hop by hop |
| ![Network graph](docs/screenshots/network-graph.png) **Network graph** | ![Map](docs/screenshots/map.png) **Map** |
| ![Settings](docs/screenshots/settings.png) **Settings** | ![Radio](docs/screenshots/radio.png) **Radio:** full configuration over USB |
| ![Flash](docs/screenshots/flash.png) **Flash guide** | ![About](docs/screenshots/about.png) **About** |

*All screenshots use LoRaRead's built-in demo mode: a simulated mesh with made-up nodes and messages.*

## What you need

| | |
|---|---|
| **Radio** | [Heltec WiFi LoRa 32 V3](docs/HARDWARE.md) (or another Meshtastic board with USB), an antenna for your band, and a USB-C **data** cable |
| **Computer** | Windows 10/11, macOS 12+, or Linux / Raspberry Pi, with **Python 3.11+** |
| **Optional** | [Ollama](https://ollama.com) for LLM replies, and [Tailscale](https://tailscale.com) to open the dashboard from your phone |

Connecting the board needs no wiring: antenna on, USB-C in. See [docs/HARDWARE.md](docs/HARDWARE.md).

## Quick start

1. **Flash Meshtastic** onto the board if it's new: [docs/FLASHING.md](docs/FLASHING.md) (or the **Flash** tab in the app).
2. **Get LoRaRead:**
   ```bash
   git clone https://github.com/jeremyriel/LoRaRead.git
   ```
   (or *Code → Download ZIP* and unzip it somewhere permanent).
3. **Plug in the radio and start the launcher:**
   - Windows: double-click **`run_loraread.bat`**
   - macOS: double-click **`run_loraread.command`** (first time: `chmod +x run_loraread.command run_loraread.sh`)
   - Linux: **`./run_loraread.sh`**

   The launcher sets up a virtual environment, installs dependencies, and opens LoRaRead at **http://127.0.0.1:39517**.
   The first start takes a few minutes, and Windows (SmartScreen) or macOS (Gatekeeper) will ask you to approve it once:
   see [First run](docs/INSTALL.md#first-run-what-to-expect-and-how-to-approve-it).
4. **Set it up:** enter your home position in **Settings**. In **Radio → Quick setup**, choose your region and names, then press *Write to radio*.
5. **Pick a mode** in the top bar (Auto-reply, LLM or Log only), and star ★ your own nodes on the **Nodes** tab.

**No radio yet?** Run `run_loraread.bat --demo` (or `./run_loraread.sh --demo`) to explore a simulated mesh.

## Documentation

| Guide | What's in it |
|---|---|
| [Install](docs/INSTALL.md) | Installing on Windows, macOS and Linux, command-line options, `config.toml`, updating, uninstalling |
| [Hardware](docs/HARDWARE.md) | The Heltec V3, what to buy, how to connect it, antenna and placement tips, other boards |
| [Flashing](docs/FLASHING.md) | Meshtastic web flasher and command line, first-boot region setup, troubleshooting |
| [User guide](docs/USER_GUIDE.md) | Every tab and control, modes, ★/◆ nodes, link checks, signal levels |
| [MeshCore](docs/MESHCORE.md) | Two radios at once, flashing, contacts, repeaters (incl. remote admin), room servers, and how it differs from Meshtastic |
| [Local LLM](docs/LLM.md) | Ollama setup, choosing a model, prompts, guard rails, reply filter, status commands |
| [Always-on](docs/ALWAYS_ON.md) | Start at login, power settings, unattended reboots, systemd service |
| [Remote access](docs/TAILSCALE.md) | Opening LoRaRead from your phone with Tailscale |
| [FAQ](docs/FAQ.md) | Answers to common questions |

## Privacy and security

LoRaRead keeps everything on your computer and has no login. It listens only on `127.0.0.1` and your private Tailscale address, and the
"stop" and "autostart" controls work only from the computer itself. Don't expose it to the internet. See [SECURITY.md](SECURITY.md).

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). The tests and demo mode need no hardware.

## Credits

Created by **Jeremy Riel** · [www.jeremyriel.com](https://www.jeremyriel.com)

Built with [Meshtastic](https://meshtastic.org), [FastAPI](https://fastapi.tiangolo.com), [Leaflet](https://leafletjs.com) and
[OpenStreetMap](https://www.openstreetmap.org/copyright), [Cytoscape.js](https://js.cytoscape.org), and [Ollama](https://ollama.com).
LoRaRead is an independent project, not affiliated with Meshtastic LLC, the MeshCore project or Heltec Automation.

## License

[MIT](LICENSE) © 2026 Jeremy Riel
