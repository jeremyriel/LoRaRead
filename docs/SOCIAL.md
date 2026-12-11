# Social preview cards and share metadata

Ready-made images and copy for sharing LoRaRead. Every card uses the LoRaRead logo and brand colours (background `#0f1418`,
accent `#67e8a5`, text `#e6eef3`, Segoe UI 800/300) and crops of the **demo-mode** screenshots, so no real messages or node IDs appear.

Regenerate after the UI or screenshots change:

```bash
python tools/make_social.py              # all cards → assets/social/
python tools/make_social.py og-llm       # one card
python tools/make_social.py --html       # also keep the HTML sources in assets/social/src/
```

## The cards

| File | Size | Use it for |
|---|---|---|
| [`github-social-preview.png`](../assets/social/github-social-preview.png) | 1280×640 | GitHub repo **Settings → General → Social preview** |
| [`og-overview.png`](../assets/social/og-overview.png) | 1200×630 | Default `og:image` / `twitter:image`; first post about the project |
| [`og-llm.png`](../assets/social/og-llm.png) | 1200×630 | Local LLM replies |
| [`og-health.png`](../assets/social/og-health.png) | 1200×630 | Link checks and mesh health |
| [`og-network.png`](../assets/social/og-network.png) | 1200×630 | Map, network graph, node table |
| [`og-private.png`](../assets/social/og-private.png) | 1200×630 | Always-on, private, radio config over USB |

Each is 150–400 KB, well under GitHub's 1 MB limit. 1200×630 is the size Facebook, LinkedIn, X/Twitter (`summary_large_image`), Mastodon,
Discord, Slack and iMessage expect; important content stays clear of the edges so a center crop still works.

### GitHub social preview

GitHub has no API for this; it's set in the browser:
1. Open the repo → **Settings** → **General**.
2. Under **Social preview**, click **Edit → Upload an image…** and pick `assets/social/github-social-preview.png`.

After that, any link to the repo (README shares, issues, chats) unfurls with the card. GitHub already supplies the page's `og:` tags.

## Repo description and topics

**Description (≤350 chars):**
> Your Meshtastic radio is now a base station: over USB it logs every message and node, answers DMs with presets or a local LLM (Ollama), checks your nodes' links, and shows it all in a web dashboard with a map and network graph. No cloud.

**Topics** (current: fastapi, heltec, llm, lora, mesh-network, meshtastic, ollama, python). Worth adding:
`lora-mesh`, `heltec-v3`, `base-station`, `sqlite`, `tailscale`, `off-grid`, `self-hosted`, `local-llm`.

## Meta tags for a web page about LoRaRead

For a project page or blog post. The image URLs point at the public repo's `main` branch.

```html
<title>LoRaRead: Your Meshtastic Radio is Now a Base Station</title>
<meta name="description" content="Open-source (MIT) app that turns a Meshtastic radio over USB into a base station: logs every message and node, answers DMs with presets or a local LLM, checks your nodes' links on a schedule, and shows it all in a live dashboard, map and network graph. No cloud.">
<meta name="theme-color" content="#0f1418">

<meta property="og:type" content="website">
<meta property="og:site_name" content="LoRaRead">
<meta property="og:title" content="LoRaRead: Your Meshtastic Radio is Now a Base Station">
<meta property="og:description" content="Logs everything your LoRa radio hears, answers DMs with presets or a local LLM, pings and traceroutes your nodes, and maps the mesh. Windows, macOS, Linux. Open-Source (MIT).">
<meta property="og:url" content="https://github.com/jeremyriel/LoRaRead">
<meta property="og:image" content="https://raw.githubusercontent.com/jeremyriel/LoRaRead/main/assets/social/og-overview.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="LoRaRead logo beside its dashboard: Your Meshtastic Radio is Now a Base Station. Logs everything, answers DMs with presets or local LLM, link checks, live dashboard.">

<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="LoRaRead: Your Meshtastic Radio is Now a Base Station">
<meta name="twitter:description" content="Logs everything your LoRa radio hears, answers DMs with presets or a local LLM, checks your nodes' links, and maps the mesh. Open-Source (MIT).">
<meta name="twitter:image" content="https://raw.githubusercontent.com/jeremyriel/LoRaRead/main/assets/social/og-overview.png">
<meta name="twitter:image:alt" content="LoRaRead logo beside its dashboard: Your Meshtastic Radio is Now a Base Station.">
```

For a page about one feature, swap `og:image` / `twitter:image` for that feature's card and use its title and alt text below.

## Copy for each card

Each block: a title for `og:title`, a post you can paste (fits X's 280 characters with the link), and alt text for the image.

### og-overview: Your Meshtastic Radio is Now a Base Station
- **Title:** LoRaRead: Your Meshtastic Radio is Now a Base Station
- **Post:** I built LoRaRead: plug a Meshtastic radio into USB and your computer becomes a base station. It logs every message and node, answers DMs with presets or a local LLM, checks your nodes' links, and maps the mesh. Open-Source (MIT). https://github.com/jeremyriel/LoRaRead
- **Alt:** LoRaRead logo and headline "Your Meshtastic Radio is Now a Base Station" beside a screenshot of its dashboard: nodes heard, messages, DMs, replies, and a list of the user's nodes with signal bars.

### og-llm: your radio talks back
- **Title:** LoRaRead: your Meshtastic radio talks back with a local LLM
- **Post:** DM my base station over LoRa and it answers. LoRaRead sends each DM to a model on my own PC through Ollama (llama3.2:1b, CPU only, ~3 s), replies only to the sender, and shows every model call in a live console. https://github.com/jeremyriel/LoRaRead
- **Alt:** "Your radio talks back." A LoRa chat thread where the base station replies to a cyclist's messages, above a console log of the model call. Badge: about 3 seconds from DM in to reply sent, llama3.2:1b on a CPU.

### og-health: find the weak hop
- **Title:** LoRaRead: find the weak hop in your mesh before it drops
- **Post:** Which of my Meshtastic relays is about to drop? LoRaRead pings or traceroutes each of my nodes every 30 min, rates them 0–5 by their weakest hop in both directions, alerts on offline or low battery, and answers a `status` DM from the field. https://github.com/jeremyriel/LoRaRead
- **Alt:** "Find the weak hop before it drops." The dashboard's My nodes panel with signal bars and ping results, and the links between the user's nodes with SNR in each direction. Badge: automatic ping or traceroute every 30 minutes.

### og-network: who hears whom
- **Title:** LoRaRead: see who hears whom on your mesh, and how well
- **Post:** See the mesh you're on: LoRaRead maps every node it hears on OpenStreetMap, draws a network graph of direct, relayed and traceroute links, and tracks SNR, RSSI, hops, distance and battery for each one. https://github.com/jeremyriel/LoRaRead
- **Alt:** "Who hears whom, and how well." A map of Chicago with mesh nodes and links, overlapped by a network graph of the same nodes coloured by signal level.

### og-private: set it up once
- **Title:** LoRaRead: an always-on, private Meshtastic base station
- **Post:** Set it up once and it keeps listening: LoRaRead starts at login, keeps the PC awake, reconnects on its own and logs any coverage gaps. Configure every radio setting over USB. It listens only on localhost and Tailscale. No cloud, no account. https://github.com/jeremyriel/LoRaRead
- **Alt:** "Set it up once. It keeps listening." LoRaRead's radio quick-setup form with region, modem preset and role. Badges: listens only on localhost and Tailscale; runs on Windows, macOS and Linux in its own app window.

## Facts used on the cards

So the claims stay true when the app changes:
- ~3 s reply: measured with `llama3.2:1b` on an Intel i7-6700 with no GPU (LLM ~2–2.8 s, plus ~1 s hand-off to the radio; airtime comes on top).
- 30 min: default `probe_interval_min`. 0–5 signal: weakest hop to or from the base station, both directions.
- Listens only on localhost and the Tailscale address by default (`[web]` in `config.toml`); LAN binding is opt-in.
- Platforms: Windows 10/11, macOS 12+, Linux incl. Raspberry Pi 4/5, Python 3.11+.
