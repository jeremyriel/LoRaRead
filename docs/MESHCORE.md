# Using LoRaRead with MeshCore

LoRaRead works with boards flashed with **Meshtastic** and with **MeshCore**, **at the same time**: plug in one of each
and both are logged, answered and checked side by side. It asks each USB port what the board on it runs, and keeps a
separate history for each network.

> **Status:** MeshCore support has been tested against simulated radios, not yet against real MeshCore hardware.
> Please report what you find.

## Two radios at once

- **Ports:** LoRaRead asks every likely USB port (CP210x, CH34x, ESP32 native USB...) what firmware it runs, and gives
  each port to the matching radio. Two boards with the same USB chip, such as two Heltec V3s, are fine. A port that
  answers nothing is asked again less and less often. To skip the question, fix the ports in `config.toml`:
  `meshtastic_port = "COM4"`, `meshcore_port = "COM5"`.
- **The flip switch** at the top picks the network every tab shows (Messages, Nodes, Map, Settings, Radio...). A lamp
  beside each side shows that radio's link: green connected, amber connecting or released, red error, grey no board.
  An amber dot on the other side means new messages there. With the keyboard, Tab to the switch and use the arrow keys.
- **The Dashboard** shows both: a column per network (radio, mode, counts, your ★ nodes and their last check) and one
  recent-messages feed. Click a message to open its conversation.
- **Settings:** your home position, Ollama host and model, and the alert thresholds are shared. Reply mode, who gets
  replies, the persona prompt, canned phrases and link checks are set per network. **Manual control** is per network, so
  taking over MeshCore doesn't pause your Meshtastic replies.
- **The LLM** answers one DM at a time across both networks, so a CPU-only computer isn't asked for two replies at once.
- To run only one network: `networks = ["meshtastic"]` (or `["meshcore"]`) in `config.toml`, or `--network meshcore`.

## Flash the right firmware

LoRaRead needs the **Companion Radio – USB** build.

1. Attach the antenna.
2. In LoRaRead, open **Flash** and press **Release radio ports**. Both radios pause, and LoRaRead stops asking ports
   what they run: opening a port can reset a board that's in boot mode, and a probe would block the flasher.
3. Open [flasher.meshcore.io](https://flasher.meshcore.io) in Chrome or Edge, pick your board (for example *Heltec V3*),
   and choose **Companion Radio – USB**. Erase first if the board ran other firmware.
4. Press **Reconnect radios**. The MeshCore lamp turns green.

The Bluetooth and Wi-Fi companion builds don't talk over USB. Repeater and room server builds are recognised: they can't be the
base station, though a new repeater can be [set up](#set-up-a-new-repeater) from LoRaRead.

## First setup

1. **Radio tab** (take manual control): pick the preset your local mesh uses and write it. LoRaRead never changes
   radio settings on its own, except the two noted below. A legal frequency and power are your responsibility.
2. **Advertise** so others learn your public key.
3. **Nodes tab:** open a node and press **Add to radio**.

On connect, LoRaRead sets the radio's clock and switches the radio to **manual contact approval**.

## Contacts

A MeshCore radio can only decrypt DMs from nodes in its contact list, which has a fixed size. Nodes you haven't added
show as **not added**. Their DMs can't be read. When LoRaRead sees an unreadable DM addressed to you, it says so.
Adding or removing a contact doesn't need manual mode, so approving someone doesn't pause your automatic replies.

## What gets answered

Only DMs from chat nodes. Channel messages, room posts, repeaters and sensors are logged and never auto-replied to.
Messages are limited to 133 bytes.

## Repeaters and room servers

Open the node and save its login. A blank password means guest access without a password. With a login, LoRaRead reads:

- a repeater's status (battery, uptime, noise floor) and neighbor list,
- a room's posts. You can post to a room in manual mode.

Save a repeater's **admin** password to also manage it over the air ([Remote admin](#remote-admin-of-a-repeater)).

Passwords are stored unencrypted in `data/meshcore.db` and are never sent back to the browser. LoRaRead has no web
login, so anyone who can open your dashboard can use a saved login. With an admin password saved, that includes
changing the repeater. Keep the dashboard on your own network or tailnet (see [TAILSCALE.md](TAILSCALE.md)).

## Discover nodes

Nodes tab → **Discover nodes** (with the switch on MeshCore). It finds nodes in three ways, as one scan:

1. **Nearby.** A zero-hop *discover request* (MeshCore v1.9+). Every repeater and sensor in direct range answers after a short random delay.
   Each answer gives its full key, how well this radio heard it (SNR, RSSI), and how well it heard this radio ("heard us").
   Chat nodes and room servers never answer this. They only show up when they send an advert.
2. **Announce this radio** (optional). An advert to neighbours only, or flooded across the whole mesh, so distant companions can add you
   and DM you. Their own adverts then reach you the same way.
3. **Further out** (*How far* = 1 to 6 repeaters out). LoRaRead logs in to each repeater it can reach, using the saved password or else a
   blank guest login. It reads that repeater's **neighbour list** (the repeaters it hears directly), then asks those repeaters in turn.
   - A repeater whose **admin** password you saved first runs its own discover (`discover.neighbors`) so its list is fresh. A
     well-placed repeater, such as one in the attic with a good antenna, finds much more than the desk radio can.
   - A repeater can only be asked if it is in the radio's contact list. A repeater found on the way is listed but not explored
     unless you tick **Add repeaters it finds as contacts**. Contacts added this way are logged on the Radio tab's change log,
     and 5 contact slots are always left free.

Everything found goes into the node list (as *not added* until you add it) and the Network graph. A node first found by a scan shows its ID
until its next advert brings its name. A scan to 1 or 2 repeaters out asks at most 12 repeaters and stops after 15 minutes. Deeper scans may ask more and run longer
(3 out: 20 repeaters / 25 min, 4: 30 / 35, 5: 40 / 45, 6: 50 / 60). Nearer repeaters are asked first, and each repeater's
strongest neighbours come first, so a limit cuts off the far, weak end. **Stop** ends a scan early. A deep scan uses shared airtime
for many minutes: run it now and then, not on a schedule.
Repeaters accept only 4 discover requests per 2 minutes, so LoRaRead waits 30 s between scans.

A scan is a diagnostic like a ping, so it doesn't need manual mode. It transmits only what you choose: one discover request, plus the
advert if you picked one, plus a login and a neighbour request for each repeater asked.

## Remote admin of a repeater

For a repeater that's already up, for example in an attic or on a mast. Open it on the **Nodes** tab (it must be a contact),
save its **admin** password, and open **Remote admin (over the air)** on its card.

- **Read settings** (any mode): name, position, radio settings, TX power, advert interval, firmware, board and clock.
  Each action logs in and sends console commands over the mesh. A read is about ten round trips, so allow up to a minute
  or two for a distant repeater.
- **Save changes, Sync clock, Send advert now, Reboot** need manual control.
- **Radio settings** are behind a warning: if they don't match your mesh, the repeater goes silent and only USB can fix it.
- **Change a password:** type it twice and tick the box. After a new admin password, LoRaRead saves it as the login and checks
  it by logging in again. Passwords are never logged, shown or sent back to the browser. A mistyped admin password locks you
  out until you bring the repeater down and use USB.

Every change goes into the Radio tab's change log, with passwords masked.

## Set up a new repeater

LoRaRead can configure a freshly flashed repeater on your desk, before you put it up.

1. Flash it with the MeshCore **Repeater** firmware for your board (for example *Heltec V4*, role **Repeater**) and attach its antenna.
2. Plug the repeater into this computer. LoRaRead sees it runs repeater firmware and leaves it alone, so your radios keep logging.
3. Open **Flash → Set up a new MeshCore repeater**, choose its port (marked *repeater*) and press **Read repeater**.
4. Set the name, position, radio preset, TX power and passwords, then **Write to repeater**. It restarts if the radio
   settings changed, and LoRaRead reads it back.
5. Press **Finished** and unplug it.

This works only from the computer the repeater is plugged into. A new repeater's admin password is `password`, so set
your own. LoRaRead does not keep the passwords you set here. Once it is up, add it on the **Nodes** tab and save its admin
password there for [remote admin](#remote-admin-of-a-repeater), or its guest password to monitor it only.

## Link checks

| Node | "Ping" | "Traceroute" |
|---|---|---|
| Chat node | telemetry request, then path discovery. Both are silent | not available |
| Repeater, room | login and status request, then neighbors | path trace with SNR for every hop, both ways |

A chat node can refuse telemetry. **Settings → Link checks** has an option to send a ★ chat node a short visible DM
when the silent checks get no answer. It is off by default.

Signal levels are scored against the spreading factor in use (SF7 −7.5 dB to SF12 −20 dB).

## Differences from Meshtastic

| | Meshtastic | MeshCore |
|---|---|---|
| Node ID | `!a1b2c3d4` | first 12 characters of the public key |
| Channel messages | carry the sender's ID | carry only a name |
| Delivery status | relayed, acked, failed | sent, acked, failed |
| Position | broadcast, or on request | in adverts and telemetry |
| History file | `data/loraread.db` | `data/meshcore.db` |

The first time the MeshCore history is created, your home position, reply phrases and LLM settings are copied into it.

## Options

- `config.toml` → `[radio] networks = ["meshtastic", "meshcore"]` picks which radios run. `meshtastic_port` and
  `meshcore_port` fix their ports and skip the question asked at connect time. (The older `firmware = "meshcore"` still
  works and means MeshCore only.)
- `python -m loraread --demo` simulates both meshes at once without a radio. In the demo, ★ repeaters' admin password is
  `attic`. `--demo --network meshcore` simulates only MeshCore.
