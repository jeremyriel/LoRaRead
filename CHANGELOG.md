# Changelog

## 2.2.1

- **Discover nodes reaches further:** *How far* now goes up to 6 repeaters out. Deeper scans may ask more repeaters and run longer
  (up to 50 repeaters and 60 minutes at 6 out), and the panel warns about the airtime a deep scan uses.

## 2.2.0: Discover MeshCore nodes

- **Discover nodes** (Nodes tab, MeshCore): one scan that finds the repeaters and sensors in direct range (a zero-hop discover request,
  with the SNR each side heard), then walks outward through repeaters' neighbour lists, 1 to 3 repeaters out. Repeaters you administer
  run their own discover first, so a well-placed repeater does the finding. Optionally announce this radio to neighbours or the whole mesh,
  and add repeaters found as contacts so the scan can go through them. Results go into the node list and the Network graph.
- Tested against the simulated mesh. Not yet tested on real hardware.

## 2.1.0: Meshtastic and MeshCore at the same time

- **Both radios at once:** plug in a Meshtastic board and a MeshCore companion together. LoRaRead asks each USB port what firmware it runs
  and gives it to the matching radio, so two boards with the same USB chip (for example two Heltec V3s) just work. Fix a port with
  `[radio] meshtastic_port` / `meshcore_port`, or run one network with `networks = ["meshtastic"]` in `config.toml`.
- **Flip switch:** a see-saw rocker at the top picks the network every tab shows. A lamp beside each side shows that radio's link
  (green connected, amber connecting or released, red error, grey no board), and a dot marks new messages on the other side.
- **Dashboard:** a column for each network (radio, mode, counts, ★ nodes and their last check) and one recent-messages feed across both.
- **Remote admin for MeshCore repeaters** (node card → Remote admin): read settings over the air, change name, position, TX power, advert
  interval and radio settings, sync its clock, send an advert, reboot, and change the admin or guest password. Writes need manual control.
- **Shared and separate settings:** home position, Ollama host and model, and alert thresholds are shared. Reply mode, reply filter, persona,
  canned phrases and link checks stay per network. Manual control is per network.
- **One LLM at a time:** the two networks take turns with Ollama, so a CPU-only machine isn't asked for two replies at once.
- **Flashing:** *Release radio ports* lets go of both radios and stops LoRaRead asking ports what they run (which would reset a board
  in boot mode). A USB repeater being set up no longer needs the radios released.
- `--network` now takes `both` (default), `meshtastic` or `meshcore`. `--demo` simulates both meshes at once.
- Tested against simulated radios. Not yet tested with two real boards.

## 2.0.0: MeshCore support

- **Two networks:** LoRaRead now works with a board running **MeshCore** (USB companion firmware) as well as Meshtastic. It detects which
  one the board runs and keeps a separate history for each. See [docs/MESHCORE.md](docs/MESHCORE.md).
- **MeshCore:** DMs with auto-reply and LLM, channels, contact approval, repeater status and neighbors, room server posts, silent link
  checks, path traces, radio settings, and a MeshCore demo (`--demo --network meshcore`).
- **Set up a new MeshCore repeater** (Flash tab): configure a freshly flashed repeater over USB before mounting it.
- Tested against a simulated MeshCore radio. Not yet tested on real MeshCore hardware.
- New settings: `[radio] firmware` and `[storage] meshcore_db_path` in `config.toml`, and `--network` on the command line.
- New dependency: `meshcore`.

## 1.0.1: tray icon and one-click launchers

- **One-click launchers and a tray icon:** a LoRaRead icon in the Windows system tray / macOS menu bar while it runs (Open, Open in
  browser, radio status, Start at login, Quit). *Create desktop shortcut* now makes Desktop **and** Start Menu shortcuts on Windows, and
  on macOS a real `LoRaRead.app` (with icon) in `~/Applications` plus a Desktop link. The launcher scripts create them on first run.
  Turn the tray off with `[web] tray = false` or `--no-tray`. New dependency: `pystray` (Windows/macOS only).
- **Branding in the app:** the top bar shows the LoRaRead logo, and the browser tab, app window, taskbar and phone home-screen icons
  use the app icon (`static/icon*.png`, `favicon.ico`, `manifest.json`). `tools/make_logos.py --icons` regenerates them all.
- **Accessibility (WCAG 2.1 AA):** stronger contrast for help text, console timestamps, message metadata, off-state ★/◆/signal icons and
  form-field borders; a visible focus ring for keyboard users. Primary buttons are now solid brand green.
- **Social preview cards:** `assets/social/` (GitHub preview and 1200×630 share images), copy and meta tags in `docs/SOCIAL.md`,
  regenerated with `tools/make_social.py`.

## 1.0.0: first public release

- **Logging:** every text (channel broadcasts and DMs), node, position, telemetry, NeighborInfo, traceroute and routing packet, in SQLite.
- **DM replies:** Auto-reply (20 editable canned phrases), LLM (local Ollama), Log only, and a Manual overlay that reverts after 10 min idle.
  Replies go to DMs only and to the sender only, with a per-sender cooldown that delays instead of dropping.
- **Reply filter:** reply to everyone, to my nodes ★ and friends ◆, or to my nodes only.
- **LLM:** conversation history with a max age, blocked topics enforced in code, anti-repetition retries, canned fallback, and a live LLM console.
- **My nodes ★ and friends ◆:** scheduled pings and traceroutes, 0–5 signal levels based on the weakest hop, links between my nodes
  (traceroute, NeighborInfo and relay evidence), offline/low-battery alerts, and status commands (`status`, `links`, `<node>?`, `help`).
- **Web UI:** Dashboard, Messages, LLM, Nodes, Network graph, Map, Export (md/txt/csv/docx/pdf), Settings, Radio (full config over USB),
  **Flash** guide, **About**.
- **Always-on:** own app window, start at login, single instance, keeps the computer awake, auto-reconnect, coverage-gap records.
- **Remote access:** binds to localhost and Tailscale only; works under Tailscale Serve at any path.
- **Demo mode:** a simulated mesh (`--demo`) with a fake radio that answers pings and traceroutes.
