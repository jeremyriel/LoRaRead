# Using LoRaRead with MeshCore

LoRaRead works with a board flashed with **Meshtastic** or with **MeshCore**. It asks the board what it runs when it
connects, and keeps a separate history for each network. One board is connected at a time.

> **Status:** MeshCore support has been tested against a simulated radio, not yet against real MeshCore hardware.
> Please report what you find.

## Flash the right firmware

LoRaRead needs the **Companion Radio – USB** build.

1. Attach the antenna.
2. In LoRaRead, open **Flash** and press **Release radio port**.
3. Open [flasher.meshcore.io](https://flasher.meshcore.io) in Chrome or Edge, pick your board (for example *Heltec V3*),
   and choose **Companion Radio – USB**. Erase first if the board ran other firmware.
4. Press **Reconnect radio**.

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

Open the node and save its login. A blank password means guest access without a password. LoRaRead only reads:

- a repeater's status (battery, uptime, noise floor) and neighbor list,
- a room's posts. You can post to a room in manual mode.

Passwords are stored unencrypted in `data/meshcore.db` and are never sent back to the browser. LoRaRead has no web
login, so anyone who can open your dashboard can use a saved login to run these read-only checks.

## Set up a new repeater

LoRaRead can configure a freshly flashed repeater on your desk, before you put it up.

1. Flash it with the MeshCore **Repeater** firmware and attach its antenna.
2. Open **Flash → Set up a new MeshCore repeater** and press **Release radio port**. The base station stops logging for now.
3. Plug the repeater into this computer, choose its port and press **Read repeater**.
4. Set the name, position, radio preset, TX power and passwords, then **Write to repeater**. It restarts if the radio
   settings changed, and LoRaRead reads it back.
5. Unplug it, plug your base station back in and press **Finished: reconnect base radio**.

This works only from the computer the repeater is plugged into. A new repeater's admin password is `password`, so set
your own. LoRaRead does not keep the passwords you set here. To monitor the repeater later, add it on the **Nodes** tab
and save its guest login. Once mounted, LoRaRead can monitor it but not change it.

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

- `config.toml` → `[radio] firmware = "auto"`, `"meshtastic"` or `"meshcore"`. Setting it skips the question asked at
  connect time.
- `python -m loraread --demo --network meshcore` explores a simulated MeshCore mesh without a radio.
