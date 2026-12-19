# Security

## Design

LoRaRead is a single-user tool for your own computer. It has **no login**. It protects itself by limiting where it listens:

- It binds only to `127.0.0.1` and, if present, the machine's private **Tailscale** address. It never binds to `0.0.0.0` unless you set
  `bind_lan = true` in `config.toml`.
- **Stop LoRaRead**, **Release radio port** and **autostart** changes are local-only. Requests that arrive through a proxy (Tailscale Serve,
  `X-Forwarded-For`, `Forwarded`) or from another machine are refused.
- Transmitting and writing radio settings require **manual mode**, so they can't happen by accident.
- Radio settings that would lock you out of a button-less board (`device.is_managed = true`, `device.serial_enabled = false`) are blocked.
- Wi-Fi and MQTT passwords from the radio are never shown in the UI.
- MeshCore repeater and room logins are stored **unencrypted** in `data/meshcore.db`. They are never sent back to the browser, but anyone
  who can open the web page can use them for read-only checks.
- Adding or removing a MeshCore contact is a single click and does not require manual mode.
- LLM calls go only to the Ollama URL you configure (local by default). No telemetry or analytics are sent anywhere.

Anyone who can open the web page can read your logs and change settings. **Don't expose LoRaRead to the internet**: no port forwarding,
no `tailscale funnel`, no public reverse proxy.

## Reporting a vulnerability

Please **don't open a public issue** for security problems. Use GitHub's **private vulnerability reporting**
(*Security → Report a vulnerability* on the repository page), with steps to reproduce and the version you tested.
You should get a reply within a week.
