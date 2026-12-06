# Remote access with Tailscale

LoRaRead has **no login**. Instead of exposing it to your network, it listens only on `127.0.0.1` and on this computer's private
**Tailscale** address (100.x.y.z), if Tailscale is running. Only devices signed in to your own tailnet can reach it.

## Set it up

1. Install Tailscale on the computer running LoRaRead (<https://tailscale.com/download>) and sign in.
2. Install it on your phone or laptop too, signed in to the same account.
3. Restart LoRaRead **after** Tailscale is up (it binds the address at start). The log shows a line like
   `web UI: http://100.101.102.103:39517`.
4. On your other device, open `http://<that-100.x-address>:39517`, or `http://<computer-name>:39517` if MagicDNS is on.

## Optional: a nicer HTTPS address

`tailscale serve` gives LoRaRead an HTTPS name inside your tailnet. HTTPS also lets *Use this device's location* work in mobile browsers.

Serve it at the root:

```bash
tailscale serve --bg 39517
# -> https://<computer-name>.<your-tailnet>.ts.net/
```

…or under a path, so it can sit beside other apps on the same machine:

```bash
tailscale serve --bg --set-path /loraread http://127.0.0.1:39517
# -> https://<computer-name>.<your-tailnet>.ts.net/loraread
```

- `serve` stays inside your tailnet. Don't use `funnel`, which publishes to the internet.
- Check it with `tailscale serve status`, and remove it with `tailscale serve --https=443 --set-path /loraread off` (or `tailscale serve reset`).
- The setting survives reboots. With Serve, LoRaRead doesn't need to bind the Tailscale address itself.
- The UI uses relative URLs, so it also works behind any reverse proxy at any path. Proxy `/loraread/` → `http://<computer>:39517/`,
  including WebSocket upgrades on `/loraread/ws`.

## Settings (`config.toml` → `[web]`)

| Key | Default | Meaning |
|---|---|---|
| `bind_localhost` | `true` | listen on 127.0.0.1 |
| `bind_tailscale` | `true` | also listen on this machine's Tailscale 100.x address |
| `bind_lan` | `false` | listen on **all** interfaces (0.0.0.0). There's no login, so only on a network you fully trust. |
| `extra_hosts` | `[]` | additional IPs to listen on |

## What remote users can and can't do

- They **can** see everything logged, use the dashboard, run pings and traceroutes, change settings, and (after taking manual control) transmit
  and change radio settings.
- They **can't** stop LoRaRead, release the serial port, or change autostart. Those refuse proxied or remote requests and work only on the computer itself.

If your tailnet is shared with other people, use Tailscale's access controls (ACLs/grants) to limit who can reach port 39517 (or 443 for Serve).
