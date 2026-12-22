# FAQ

**Getting started**
- [What does LoRaRead actually do?](#what-does-loraread-actually-do)
- [Do I need a Heltec V3?](#do-i-need-a-heltec-v3)
- [Can I try it without a radio?](#can-i-try-it-without-a-radio)
- [Which operating systems and Python versions work?](#which-operating-systems-and-python-versions-work)
- [Windows or macOS won't let me open the launcher](#windows-or-macos-wont-let-me-open-the-launcher)
- [Is it free? What's the license?](#is-it-free-whats-the-license)

**Hardware and flashing**
- [The radio isn't detected / "No radio connected"](#the-radio-isnt-detected--no-radio-connected)
- [It says the port is busy or "Access is denied"](#it-says-the-port-is-busy-or-access-is-denied)
- [It's connected, but no other nodes show up](#its-connected-but-no-other-nodes-show-up)
- [What does "REGION NOT SET" mean?](#what-does-region-not-set-mean)
- [Can I damage the board?](#can-i-damage-the-board)
- [How do I update the firmware?](#how-do-i-update-the-firmware)
- [Do I need a battery?](#do-i-need-a-battery)

**Messages and replies**
- [Why does it only answer DMs?](#why-does-it-only-answer-dms)
- [How do I reply only to my own or my friends' nodes?](#how-do-i-reply-only-to-my-own-or-my-friends-nodes)
- [Someone sent two DMs quickly. Why did the second say "reply after cooldown"?](#someone-sent-two-dms-quickly-why-did-the-second-say-reply-after-cooldown)
- [How do I send messages myself?](#how-do-i-send-messages-myself)
- [What does "relayed" vs "acked" mean?](#what-does-relayed-vs-acked-mean)
- [The sender says the DM was delivered, but LoRaRead doesn't have it](#the-sender-says-the-dm-was-delivered-but-loraread-doesnt-have-it)
- [Should it reply to DMs that arrive over MQTT?](#should-it-reply-to-dms-that-arrive-over-mqtt)
- [Can I change the canned phrases?](#can-i-change-the-canned-phrases)

**LLM**
- [Does the LLM send my messages to the cloud?](#does-the-llm-send-my-messages-to-the-cloud)
- [Replies are slow or say "LLM failed"](#replies-are-slow-or-say-llm-failed)
- [The model got a number wrong](#the-model-got-a-number-wrong)
- [How do I keep replies appropriate?](#how-do-i-keep-replies-appropriate)

**Link checks and signal**
- [What are ★ and ◆?](#what-are--and-)
- [Do link checks spam the mesh?](#do-link-checks-spam-the-mesh)
- [Why is a node's signal "1/5" when its SNR looks fine?](#why-is-a-nodes-signal-15-when-its-snr-looks-fine)

**Running it**
- [How do I keep it running all the time?](#how-do-i-keep-it-running-all-the-time)
- [I closed the window. Is it still logging?](#i-closed-the-window-is-it-still-logging)
- [Can I view it from my phone?](#can-i-view-it-from-my-phone)
- [Is it secure? There's no login.](#is-it-secure-theres-no-login)
- [Can I change the port?](#can-i-change-the-port)
- [Where is my data, and how do I back it up or reset it?](#where-is-my-data-and-how-do-i-back-it-up-or-reset-it)
- [Can I run two radios?](#can-i-run-two-radios)
- [The page looks out of date after an update](#the-page-looks-out-of-date-after-an-update)
- [How do I report a bug or contribute?](#how-do-i-report-a-bug-or-contribute)

---

## Getting started

### What does LoRaRead actually do?
It turns a USB-connected Meshtastic radio into a **base station** on your computer. It:
- **logs** every text (channel broadcasts and DMs), node, position, telemetry packet and link it hears into a local SQLite database;
- **answers DMs** with a canned phrase or a local LLM, or not at all;
- **watches your own nodes** with scheduled pings and traceroutes, and shows signal levels and links between them;
- shows it all in a **web dashboard** (map, network graph, node table, message threads, exports) you can open from any device on your Tailscale network.

### Do I need a Heltec V3?
No. It was built and tested on the Heltec WiFi LoRa 32 V3, but any Meshtastic radio that appears as a USB serial port should work
(T-Beam, T-Echo, RAK4631, Station G2…). See [HARDWARE.md](HARDWARE.md#other-boards).

### Can I try it without a radio?
Yes: `run_loraread.bat --demo` (Windows) or `./run_loraread.sh --demo`. It opens a simulated mesh on port 39518 with made-up nodes,
messages and link checks. Ping and traceroute even answer. Your real database is never touched.

### Which operating systems and Python versions work?
Windows 10/11, macOS 12+, and Linux (including Raspberry Pi OS), with **Python 3.11 or newer**.

### Windows or macOS won't let me open the launcher
That's the operating system's guard against unsigned downloads. **Windows:** click **More info → Run anyway** on the SmartScreen box.
**macOS:** go to **System Settings → Privacy & Security**, scroll to *Security*, and click **Open Anyway** next to `run_loraread.command`
(on macOS 14 and older, right-click the file → **Open** also works). Step by step: [INSTALL.md → First run](INSTALL.md#first-run-what-to-expect-and-how-to-approve-it).

### Is it free? What's the license?
Yes. LoRaRead is released under the **MIT License** by Jeremy Riel ([www.jeremyriel.com](https://www.jeremyriel.com)). See [LICENSE](../LICENSE).

## Hardware and flashing

### The radio isn't detected / "No radio connected"
1. Use a **data** USB-C cable (many are charge-only) and a USB port directly on the computer.
2. Windows: install the [CP210x driver](https://www.silabs.com/developers/usb-to-uart-bridge-vcp-drivers). Linux: join the `dialout` group.
3. Check the **Flash** tab. It lists every serial port and marks likely Meshtastic radios with ✅.
4. A brand-new board needs Meshtastic firmware first ([FLASHING.md](FLASHING.md)).
5. If you have several serial devices, set `[radio] port = "COM5"` in `config.toml` or start with `--serial COM5`.

### It says the port is busy or "Access is denied"
Only one program can use a serial port. Close the Meshtastic app or CLI, the web flasher, the Arduino IDE or any serial monitor. If you're flashing,
use **Flash → Release radio ports** first, then **Reconnect radios** afterwards.

### It's connected, but no other nodes show up
- Is the **region** set? (A red "REGION NOT SET" in the top bar means no.)
- Is the **antenna** attached, and is it for the right band?
- Does your **modem preset** match the local mesh? Most public meshes use `LONG_FAST`.
- On a quiet mesh it can take a while for nodes to announce themselves. Placement matters a lot ([HARDWARE.md](HARDWARE.md#placement-and-antenna-tips)).

### What does "REGION NOT SET" mean?
A freshly flashed Meshtastic radio doesn't transmit or receive until you choose a region. Go to **Radio → Quick setup**, pick your region,
and press **Write to radio**. The region is your legal choice, and LoRaRead never changes it by itself.

### Can I damage the board?
Two real risks: **transmitting without an antenna** (always attach it before power) and **a LiPo with reversed polarity** (check before
plugging in). LoRaRead itself blocks the two settings that would lock you out of a button-less board.

### How do I update the firmware?
Same as flashing, but **leave "Full erase" unticked** to keep your settings. See [FLASHING.md](FLASHING.md).

### Do I need a battery?
No. USB powers the board. A small LiPo just rides through short power or USB interruptions.

## Messages and replies

### Why does it only answer DMs?
Answering channel broadcasts would flood a shared mesh. LoRaRead replies only to **DMs sent to your node**, and only to the sender.

### How do I reply only to my own or my friends' nodes?
**Settings → Replies → Reply to:** *Everyone*, *Only my nodes (★) and friends (◆)*, or *Only my nodes (★)*. Mark nodes on the
**Nodes** tab. DMs from others are still logged (labelled *not on reply list*). The top bar shows when a filter is active.

### Someone sent two DMs quickly. Why did the second say "reply after cooldown"?
Each sender gets at most one reply every 5 seconds (adjustable). A DM inside that window isn't dropped: it's answered once the gap passes.
If several arrive, the newest is answered and the older ones show *covered by next reply*.

### How do I send messages myself?
Press **Take manual control** in the top bar, then type in **Messages** (choose a channel or a node). Automatic replies pause while you're in
control, and LoRaRead hands control back after 10 minutes without activity.

### What does "relayed" vs "acked" mean?
*Relayed* means a neighbouring node was heard repeating your message: the first hop worked. *Acked* means the **destination** confirmed it.
Only *acked* proves delivery.

### The sender says the DM was delivered, but LoRaRead doesn't have it
The radio acknowledges DMs by itself, even when the computer is asleep or LoRaRead isn't running. Check **Dashboard → Coverage gaps**, and see
[ALWAYS_ON.md](ALWAYS_ON.md) to keep the computer awake.

### Should it reply to DMs that arrive over MQTT?
That's up to you (Settings → Replies). An MQTT DM came through an internet gateway, so the sender may be far away.

### Can I change the canned phrases?
Yes: **Settings → Auto-reply phrases**, one per line, up to 200 bytes each. **Reset to defaults** restores the built-in 20.

## LLM

### Does the LLM send my messages to the cloud?
No. LoRaRead talks only to the Ollama URL you set, by default `http://127.0.0.1:11434` on your own computer.

### Replies are slow or say "LLM failed"
The first call loads the model (several seconds). After that, a 1B model on a modern CPU replies in about 2–4 s. "LLM failed" means Ollama
didn't answer, so a canned phrase was sent instead. Check the **LLM** tab for the exact error, and see [LLM.md](LLM.md#troubleshooting).

### The model got a number wrong
Small models sometimes invent details. For exact figures, your ★ nodes can DM the **status commands** (`status`, `links`, `<node>?`),
which are answered from LoRaRead's own data without the LLM.

### How do I keep replies appropriate?
The default system prompt asks for friendly, all-ages replies, and LoRaRead blocks romance and sexual topics in code, not just in the prompt.
You can also limit replies to your own and friends' nodes, or switch to **Log only** at any time.

## Link checks and signal

### What are ★ and ◆?
★ marks **your own** nodes: they get link checks, alerts and network status. ◆ marks **friends'** nodes: checked rarely, with no network status.
See the [User guide](USER_GUIDE.md#my-nodes--friends--link-checks-and-signal-levels).

### Do link checks spam the mesh?
No. They run one node at a time, every 30 minutes for your nodes and every 6 hours for friends (both adjustable). A ping is about one packet
each way. You can turn them off (interval 0).

### Why is a node's signal "1/5" when its SNR looks fine?
The level is the **weakest hop** on the round trip, not the last hop into your radio. The tooltip and the node card name that hop
(e.g. `−17.8 dB · RLY2 → RLY1`).

## Running it

### How do I keep it running all the time?
Settings → **Start LoRaRead automatically when I log in**. Then see [ALWAYS_ON.md](ALWAYS_ON.md) for power settings, unattended reboots, and
a systemd service for Linux and Raspberry Pi.

### I closed the window. Is it still logging?
Yes. Closing the window never stops LoRaRead. Use **Settings → Stop LoRaRead** to stop it.

### Can I view it from my phone?
Yes, through [Tailscale](https://tailscale.com): LoRaRead listens on your Tailscale address, so any device in your tailnet can open it.
See [TAILSCALE.md](TAILSCALE.md).

### Is it secure? There's no login.
By design, LoRaRead listens only on `127.0.0.1` and your private Tailscale address, never on your whole network unless you enable `bind_lan`.
Stopping the app and changing autostart work only from the computer itself. Anyone who can reach the page can read your logs and,
in manual mode, transmit, so don't expose it to the internet. See [SECURITY.md](../SECURITY.md).

### Can I change the port?
Yes: `[web] port` in `config.toml`, or `--port N`. The default is 39517.

### Where is my data, and how do I back it up or reset it?
In `data/loraread.db` (SQLite) next to the app. Back up by copying `data/` while LoRaRead is stopped. Reset by stopping it and deleting
`data/loraread.db*`.

### Does it work with MeshCore?
Yes, with the USB companion firmware. See [MESHCORE.md](MESHCORE.md).

### Can I run two radios?
Yes: one Meshtastic and one MeshCore board at the same time. Plug both in; LoRaRead works out which is which, and the flip switch at the top
picks the network the tabs show. See [MESHCORE.md](MESHCORE.md#two-radios-at-once). Two radios of the *same* network need two copies of the
folder, each with its own `config.toml` (a different `[web] port` and `meshtastic_port`).

### The page looks out of date after an update
Press **Ctrl+F5** once. The dashboard also tells you when a newer page is available.

### How do I report a bug or contribute?
Open an issue on GitHub with your OS, Python version, radio model and firmware, and the relevant lines from `data/loraread.log`
(remove anything private). Pull requests are welcome; see [CONTRIBUTING.md](../CONTRIBUTING.md).
