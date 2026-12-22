# User guide: every tab, step by step

All screenshots come from demo mode (`python -m loraread --demo`), a simulated mesh around Chicago. You can open it yourself and click around
without a radio.

- [The top bar and modes](#the-top-bar-and-modes)
- [Dashboard](#dashboard) · [Messages](#messages) · [LLM](#llm) · [Nodes](#nodes) · [Network](#network) · [Map](#map)
- [Export](#export) · [Settings](#settings) · [Radio](#radio) · [Flash](#flash) · [About](#about)
- [My nodes ★, friends ◆, link checks and signal levels](#my-nodes--friends--link-checks-and-signal-levels)

---

With a MeshCore radio some tabs differ. See [MESHCORE.md](MESHCORE.md).

## The top bar and modes

- **Flip switch** (shown when two networks run): a see-saw rocker, **MESHTASTIC | MESHCORE**. The pressed-down side is the network every
  tab shows; press the other side, or Tab to it and use the arrow keys, to flip. The lamp beside each side is that radio's link (green
  connected, amber connecting or released, red error, grey no board), and an amber dot means new messages on the other network.
  The mode switch, manual control and the radio pill below all follow the chosen network. See [MESHCORE.md](MESHCORE.md#two-radios-at-once).
- **Radio pill**: green `● NAME on COM4` when connected. Other states: *connecting*, *no radio*, *port released* (for flashing),
  *REGION NOT SET* (red). Hover for the error text.
- **Mode switch:** what happens to incoming DMs while nobody is in manual control:

| Mode | Incoming DMs | Who transmits |
|---|---|---|
| **Auto-reply** | one random canned phrase back to the sender | LoRaRead |
| **LLM** | a reply written by your local Ollama model, or a canned phrase if it fails ([LLM.md](LLM.md)) | LoRaRead |
| **Log only** | logged, never answered | nobody |
| **Manual** (overlay) | logged, no automatic replies | **you**, from Messages; returns to automatic after 10 min idle |

- **Take manual control:** pauses automatic replies and unlocks sending messages and changing radio settings. A countdown shows when it will
  hand back control. Any activity resets it.
- **replies: ★ only** (shown only when set): automatic replies are limited by Settings → Replies → *Reply to*. Click it to change.
- **Alert bar** (under the tabs): your ★ nodes that went offline or have a low battery.

---

## Dashboard

![Dashboard](screenshots/dashboard.png)

The overview of your station.

1. **A column per network:** its radio, reply mode, counts for the last 24 h (nodes, messages, DMs, replies), your ★ nodes with their
   latest link check, and the last coverage gap. The column of the network the switch shows is highlighted; **Show in tabs** flips to the other.
2. **Recent messages:** one feed across both networks, newest first, each marked **MT** or **MC**. Click one to open its conversation.
3. **Details** for the network the switch shows:
   **This radio:** connection state, node name and ID, hardware, firmware, port, region, modem preset, hop limit, role, home position,
   transmit queue and time since the last packet.
3. **Coverage gaps:** times LoRaRead couldn't hear the radio (computer asleep, cable unplugged, stalled link). DMs during a gap are missing.
4. **My nodes:** your ★ nodes with battery, distance, hop count, last heard, a 0–5 signal meter and the latest link check
   (`ping ✓ 1.1 s · 28m ago`). **Ping all** and **Traceroute all** check every ★ node, one at a time.
5. **Friends:** the same for ◆ nodes, which are checked less often.
6. **Links between my nodes:** the signal on each hop between your own nodes and this base station, in both directions, as measured by the
   receiving node. It comes from traceroutes, NeighborInfo reports (marked *NI*), and relay evidence ("relayed 27× in 24 h").
7. **Live traffic:** every packet as it arrives (texts, positions, telemetry, routing…) with SNR, RSSI and hops.
8. **Ctrl+F5 hint:** after an update it turns into a highlighted notice. Press *Reload* to load the new page.

If no radio is connected, a box explains why and links to the **Flash** guide.

---

## Messages

![Messages](screenshots/messages.png)

1. **Conversation list** (left): *All messages*, each **channel** (e.g. Primary LongFast), and each **DM** partner, with counts and last activity.
2. **Search** across all messages.
3. **Thread** (right): each message shows sender, time, SNR, hops and, for DMs you received, **what LoRaRead did**:
   *auto-replied*, *replying…*, *reply after cooldown*, *covered by next reply*, *manual mode – no auto-reply*, *log-only mode*,
   *via MQTT – not replied*, *not on reply list*, *LLM failed – canned reply sent*. Your own messages show their delivery state:
   *sent*, *relayed* (a neighbour repeated it), *acked* (the destination confirmed it), or *failed*.
4. **Compose** (bottom): take manual control first. Pick a channel or a node, type up to 200 bytes (the counter shows how many), press Enter.
5. **Export…** downloads the open conversation (see [Export](#export)).

---

## LLM

![LLM console](screenshots/llm-console.png)

A live console of every call to the local model: the DM, the request (system prompt collapsed; click to expand), the response with timing
and tokens, the outcome (*sent*, *canned fallback*, *not sent*), retries ↻ and blocked-topic redirects ⛔. Status-command answers and
Settings tests appear here too. Filters: *errors only*, *show system prompt*, *show request messages*, *follow newest*. The tab badge counts new calls.
Details: [LLM.md](LLM.md).

---

## Nodes

![Nodes](screenshots/nodes.png)

Every node your radio has heard.

1. **Filters:** *All*, *Mine* ★, *Friends* ◆, *Others*, *Heard < 2h*, plus a name/ID search.
2. **Columns:** hops, link signal (0–5 meter with dB/dBm and the weakest hop), SNR, RSSI, distance from home, battery, voltage, channel
   utilisation, airtime, temperature, hardware, last heard. Click a header to sort.
3. **Discover nodes** (MeshCore): find the repeaters around you, then repeaters further out through their neighbour lists, and
   optionally announce your radio across the mesh. Pick *How far*, press **Discover**, and watch the results fill in. Click a row to
   open that node. Details in [MESHCORE.md](MESHCORE.md#discover-nodes).
4. **★ / ◆:** click the grey star to mark a node as **yours**, or the diamond to mark it as a **friend's**. A node can't be both.
5. **Click a row** to open the node card:

![Node card](screenshots/node-card.png)

- Details: hardware, role, hops, SNR/RSSI, distance and bearing, position, battery, uptime, first and last seen.
- **Link:** signal level with an explanation (which hop is weakest and how it was measured).
- **Message…** opens a DM, and **Ping** / **Traceroute** / **Request position** work in any mode (they're diagnostics, not chat).
- **Priority** (for sorting your nodes) and **Notes** (free text, saved automatically).
- **Link checks:** history of pings and traceroutes. Traceroutes show every hop's SNR out and back, with the weakest hop highlighted.
- Telemetry sparklines for the last 7 days (battery, voltage, temperature).

---

## Network

![Network graph](screenshots/network-graph.png)

A graph of who hears whom.

- **Layouts:** *Distance-weighted* (force layout, edges about as long as the real distance), *Rings by hops* (this radio in the centre),
  *Geographic* (real positions).
- **Edges:** green = heard directly by this radio, blue = NeighborInfo reports, purple dashed = traceroute hops, orange dotted =
  relayed. Labels show km and SNR.
- **Nodes:** red = this radio, yellow = mine, teal diamond = friend, grey = others. Rings and ▮▯ meters show signal level.
- **Window** (24 h, 7 days, 30 days or all) and **my nodes + their links only** cut the clutter. Click a node to open its card.

---

## Map

![Map](screenshots/map.png)

OpenStreetMap with every node that has a position.

- **links:** draw the same links as the graph. **trails (my nodes):** movement history of your nodes.
- **include nodes > 24h:** also show nodes not heard recently. **Fit all** zooms to everything.
- **Alt+click** on the map sets your home position. **Double-click** a node for its card.
- Map tiles load from the internet. Everything else works offline.

---

## Export

![Export](screenshots/export.png)

Pick a conversation (a channel, a DM, or everything), a format (**md**, **txt**, **csv**, **docx**, **pdf**) and an optional date range,
then **Download**. Files are also saved in `exports/`. (PDF uses a basic font, so emoji and non-Latin text may not show.)

---

## Settings

![Settings](screenshots/settings.png)

- **Home position:** latitude/longitude/altitude for distances and the map. *Use this device's location* works over HTTPS or localhost.
- **Replies:**
  - **Reply to:** everyone / my nodes ★ + friends ◆ / my nodes ★ only.
  - **Min. seconds between replies** to the same sender (default 5). Early DMs wait instead of being dropped.
  - **Reply to DMs that came in via MQTT.**
  - Manual-mode idle timeout (set in `config.toml`).
- **Alerts for my nodes:** offline after N minutes, low battery %.
- **Link checks for my nodes:** interval (default 30 min, 0 = off) and kind (*Auto*: ping direct nodes, traceroute relayed ones).
  **Friends** interval (default 6 h, minimum 1 h).
- **Auto-reply phrases:** one per line; a random one is used, never the same one twice in a row to the same sender.
- **LLM (Ollama):** URL, model (**List** shows installed ones), system prompt, history size and age, **Save & test model**.
- **Network health for my ★ nodes:** status commands, live network context for the LLM, and *Preview what my nodes get*.
- **This computer:** start at login, desktop shortcut (Desktop + Start Menu on Windows, `LoRaRead.app` on macOS), **Stop LoRaRead** (only from this computer).
- **Save settings** at the bottom.

---

## Radio

![Radio](screenshots/radio.png)

Configure the radio over USB (the Heltec has no menu buttons). **Changes need manual control.**

1. **Quick setup:** the settings that matter for a base station: long/short name, **region**, modem preset, hop limit, TX power,
   transmit enabled, role, broadcast intervals, NeighborInfo, telemetry, screen timeout, Bluetooth, and fixed position from home.
   **Write to radio** applies them in one transaction. The radio reboots at most once, and LoRaRead reconnects.
2. **Owner & position:** set the owner name, push your home position to the radio as its fixed position, or remove it. Lists serial ports.
3. **Channels:** current channels with role and key type. Paste a channel **URL** to apply it. **Reboot radio.**
4. **Device & module configuration:** every scalar setting the firmware exposes, grouped by section (device, lora, position, power,
   display, network, bluetooth, telemetry, neighbor_info, mqtt, …). **Load from radio** refreshes them.
5. **Change log:** every setting LoRaRead has written, with old and new values.

Safety: `device.is_managed = true` and `device.serial_enabled = false` are **blocked**. On a button-less board they would lock you out.
LoRaRead never changes the region by itself.

---

## Flash

![Flash guide](screenshots/flash.png)

A guided walkthrough for flashing Meshtastic with the official web flasher. It shows your radio's state and the detected serial ports,
and has buttons to **Release radio ports** (both radios let go, and LoRaRead stops asking ports what they run, so the flasher can use them)
and **Reconnect radios** afterwards. It also sets up a new MeshCore repeater over USB. Full details: [FLASHING.md](FLASHING.md).

---

## About

![About](screenshots/about.png)

Version, credits (created by **Jeremy Riel**, [www.jeremyriel.com](https://www.jeremyriel.com)), the MIT license, and the open-source
projects LoRaRead is built on.

---

## My nodes ★, friends ◆, link checks and signal levels

**★ My nodes** are radios you own. They get:
- scheduled **link checks** (every 30 min by default): a **ping** for nodes heard directly, a **traceroute** for relayed ones;
- offline and low-battery **alerts**;
- the **Links between my nodes** panel and coloured edges on the graph;
- **network status** by DM (`status`, `links`, `<node>?`, `help`) and in LLM answers.

**◆ Friends** are other people's nodes you keep an eye on. They're checked rarely (default every 6 h) to save shared airtime, and they never
get your network status.

**Ping vs. traceroute.** Meshtastic has no ICMP. A LoRaRead *ping* is a tiny packet with *want ACK*. It counts as **ok** only when the ACK comes
from the destination itself, which gives a round-trip time. A *traceroute* returns the route and the SNR of every hop in both directions.

| Result | Meaning |
|---|---|
| ok | the destination answered |
| reached | the destination answered with an error (e.g. a key problem): alive, but something's misconfigured |
| relayed | a neighbour repeated it (first hop works); still waiting |
| failed / timeout | no answer from the destination |
| abandoned | interrupted by a LoRaRead restart; ignored |

**Signal level 0–5.** A node's level is its **weakest hop** to or from this base station (both directions count, because a round trip needs both).
For each measurement, the weaker of the SNR level and the RSSI level wins:

| Level | SNR above the preset's decode floor (LongFast floor −17.5 dB) | RSSI |
|---|---|---|
| 5 | ≥ +22.5 dB (≥ 5 dB) | ≥ −100 dBm |
| 4 | ≥ +17.5 dB (≥ 0 dB) | ≥ −110 dBm |
| 3 | ≥ +12.5 dB (≥ −5 dB) | ≥ −118 dBm |
| 2 | ≥ +7.5 dB (≥ −10 dB) | ≥ −125 dBm |
| 1 | weaker | weaker |
| 0 | last check failed | |

All checks work in any mode, never trigger replies, and run one at a time so they don't flood the mesh.
