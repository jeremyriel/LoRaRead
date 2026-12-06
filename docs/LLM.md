# LLM replies with a local model (Ollama)

In **LLM** mode, each DM to your node is answered by a language model running **on your own computer** through [Ollama](https://ollama.com).
Nothing is sent to a cloud service. If the model fails or is too slow, LoRaRead falls back to a canned phrase, so every DM still gets a reply.

![The LLM console](screenshots/llm-console.png)

## 1. Install Ollama

| OS | How |
|---|---|
| Windows | Download the installer from <https://ollama.com/download>. It runs in the tray and starts with Windows. |
| macOS | Download the app from <https://ollama.com/download>, or `brew install ollama`. |
| Linux | `curl -fsSL https://ollama.com/install.sh \| sh` (installs a systemd service) |

Check that it's running: open <http://127.0.0.1:11434>. It should say *"Ollama is running"*.

## 2. Download a model

```bash
ollama pull llama3.2:1b
```

| Model | Size | Speed on a typical 4-core CPU, no GPU | Notes |
|---|---|---|---|
| `llama3.2:1b` | ~1.3 GB | about 2–4 s per reply | **Recommended default.** Fast and friendly, but it sometimes makes up numbers. |
| `llama3.2:3b` | ~2 GB | about 3× slower | More accurate, still OK on a modern CPU |
| `qwen2.5:0.5b`, `gemma3:1b` | 0.4–0.8 GB | fastest | Worth a try on a Raspberry Pi |
| 7–8B models | 4–5 GB | needs a GPU to feel responsive | Best answers, if you have the hardware |

A reply has to fit in one Meshtastic text (200 bytes), so a small model is usually all you need.

> **Tag names matter.** `llama3.2` means `llama3.2:latest`, which is the 3B model. If you installed only `llama3.2:1b`, LoRaRead resolves
> `llama3.2` to the one installed tag. Otherwise, use the exact name that `ollama list` shows.

## 3. Connect LoRaRead

1. **Settings → LLM (Ollama):**
   - **Ollama URL:** `http://127.0.0.1:11434` (default).
   - **Model:** press **List** to pick from the installed models, e.g. `llama3.2:1b`.
   - **System prompt:** the personality and rules (see below).
   - **History messages** (default 8) and **History max age** (default 30 min): how much of the conversation is sent with each DM.
2. Press **Save & test model**. It sends a sample DM to the model and shows the reply and timing. **Nothing is transmitted**, and the test
   also appears in the LLM console.
3. In the top bar, switch the mode to **LLM**.

## 4. Choose who gets replies

**Settings → Replies → Reply to** controls who gets automatic replies, in both Auto-reply and LLM mode:

| Option | Who gets a reply |
|---|---|
| **Everyone who DMs this node** | Anyone on the mesh (default) |
| **Only my nodes (★) and friends (◆)** | Nodes you starred as yours, plus nodes you marked as friends |
| **Only my nodes (★)** | Only your own starred nodes |

Mark nodes on the **Nodes** tab: click the grey ★ (mine) or ◆ (friend) in the first column, or tick the boxes in a node's card.

DMs from anyone outside the list are still logged and shown in Messages, labelled *"not on reply list"*, but get no answer.
When a filter is active, the top bar shows **replies: ★ only** (or **★ + ◆ only**). Click it to jump to the setting.

Other reply rules that always apply:

- Only **DMs** are answered, never channel broadcasts, and the reply goes only to the sender.
- Every DM gets its own reply, at least **5 s apart** per sender (*Min. seconds between replies*). An early DM is delayed, never dropped.
- DMs that arrived over MQTT can be excluded (*Reply to DMs that came in via MQTT*).
- **Manual mode** and **Log only** never auto-reply.

## The system prompt

The default prompt makes the model a cheerful pen pal that follows the sender's topic. It answers in one or two short sentences, in plain text,
and stays appropriate for all ages. Edit it freely, but keep the safety lines:

> Be courteous and stay appropriate for minors. Do not allow inappropriate comments or content; politely change the subject instead.

Tips for small models:

- Ask for **one or two sentences under 180 characters**. Replies are cut at 200 bytes.
- Say what **not** to do in plain words. A 1B model follows short, direct rules best.
- Give it a name and personality. It makes the replies far more consistent.

## Guard rails built into LoRaRead

Small models aren't reliable rule-followers, so some rules are enforced in code, not just in the prompt:

- **Blocked topics:** romance, dating, crushes, flirting and sexual content. A DM on a blocked topic gets a fixed, friendly redirect
  without asking the model. If a model reply touches one, it's asked again once, then replaced by a redirect. These show as ⛔ in the console.
- **Anti-repetition:** small models copy their own recent replies (the "I'm a bot" loop). LoRaRead leaves terse or deflecting replies out of
  the history, adds a reminder, and if a reply still repeats a recent one, asks once more without history (↻ in the console).
- **History window:** only the last N messages from the last 30 minutes are sent, so each new chat starts fresh.
- **Fallback:** if Ollama is down or times out (default 45 s), a canned phrase is sent and the console shows the error.

## The LLM console tab

Every model call, live: the incoming DM, the exact request (system prompt collapsed; click to expand), the response with timing and token
counts, whether it was trimmed, and what was finally sent. Filters: *errors only*, *show system prompt*, *show request messages*, *follow newest*.
Status-command answers and Settings tests appear here too.

## Network status for your own nodes

If you own several nodes, they can ask your base station about the mesh, but only nodes you starred ★:

- **Status commands** (exact answers, no LLM): DM `status`, `links`, `<node>?` (e.g. `r2?` or `status r2`), or `help`.
- **LLM network context:** when a ★ node asks a network question in LLM mode ("is r2 up?", "how's the signal to the roof?"), live link
  status is added to the prompt. Small models can still mix up numbers, so use the commands for exact values.
- Settings → *Network health for my ★ nodes* turns each of these on or off. *Preview what my nodes get* shows the exact text.

Friends ◆ and everyone else never get network data.

## Running Ollama on another computer

A GPU box on your network can answer much faster:

1. On that machine, make Ollama listen on the network: set the environment variable `OLLAMA_HOST=0.0.0.0`, then restart Ollama
   ([Ollama FAQ](https://github.com/ollama/ollama/blob/main/docs/faq.md)).
2. In LoRaRead, set **Ollama URL** to `http://<that-machine>:11434`. A Tailscale name or 100.x address works well.
3. **Save & test model.**

Don't expose Ollama to the internet: it has no authentication.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Ollama not reachable" | Ollama isn't running, or the URL is wrong. Open `http://127.0.0.1:11434` in a browser. |
| HTTP 404 | The model name doesn't match an installed tag. Press **List** and pick one, or `ollama pull <model>`. |
| First reply takes 10+ s | The model is loading into memory. LoRaRead keeps it loaded for 30 minutes after each call. |
| Replies are slow | Use a smaller model, fewer history messages, or a GPU machine. |
| Replies are off-topic or repetitive | Shorten the system prompt, keep history at 8 or less, and check the console for ↻ retries. |
| A stranger keeps chatting | Set **Reply to → Only my nodes (★) and friends (◆)**, or switch to **Log only**. |
