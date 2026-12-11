# Running LoRaRead always-on

A base station is most useful when it never misses a packet. LoRaRead is designed to run unattended: it starts at login, survives a
closed window, reconnects to the radio by itself, keeps the computer awake, and records any time it couldn't listen.

## The basics (all platforms)

- **Closing the window doesn't stop logging.** LoRaRead keeps running in the background. Open the shortcut again to get the window back,
  or click the LoRaRead icon in the system tray (Windows; it may be under the **^** overflow, drag it onto the taskbar to keep it visible)
  or the menu bar (macOS). The tray menu also has *Start at login* and *Quit LoRaRead*.
  A second launch never starts a second logger; it just opens a window onto the running one.
- **To really stop it:** tray icon → **Quit LoRaRead**, or Settings → **Stop LoRaRead**. This only works from the computer itself, never from a remote browser.
- **Reconnects by itself** when the USB cable is unplugged, the radio reboots, or the serial link stalls.
- **Keeps the computer awake** while running (`[power] prevent_sleep = true`). The display can still turn off.
- **Coverage gaps:** if the computer slept anyway, or the radio was unreachable, the Dashboard lists the gap (start, end, reason).
  DMs sent to you during a gap were **not** logged, even though the sender's app may show them as delivered.

## Start at login

In the app: **Settings → This computer → Start LoRaRead automatically when I log in** (and *Create desktop shortcut*).

From a terminal:

```bash
python -m loraread --install-autostart      # --remove-autostart to undo
python -m loraread --install-shortcut
```

| OS | What it creates |
|---|---|
| Windows | `LoRaRead.lnk` in your Startup folder (`shell:startup`), running `.venv\Scripts\pythonw.exe -m loraread` without a console |
| macOS | `~/Library/LaunchAgents/com.loraread.app.plist` |
| Linux | `~/.config/autostart/loraread.desktop` (desktop sessions) |

`--install-shortcut` (Settings → *Create desktop shortcut*) makes a one-click launcher with the LoRaRead icon:

| OS | What it creates |
|---|---|
| Windows | `LoRaRead.lnk` on the Desktop and in the Start Menu (search "LoRaRead", or right-click → *Pin to taskbar*) |
| macOS | `~/Applications/LoRaRead.app` (Launchpad, Spotlight, drag it to the Dock) and a link to it on the Desktop. It runs in the menu bar with no Terminal window. |
| Linux | `~/Desktop/loraread.desktop` |

The launcher scripts (`run_loraread.bat`, `run_loraread.command`) create these automatically on first run. If you move the LoRaRead
folder, create the shortcut again.

## Windows

1. **Power plan:** Settings → System → Power → *Screen and sleep*. Sleep can stay on, because LoRaRead blocks it while running.
   But **hibernate** and lid-close actions on laptops still win, so set *When I close the lid* to **Do nothing** if it lives on a laptop.
2. **USB selective suspend:** Control Panel → Power Options → *Change plan settings* → *Change advanced power settings* →
   *USB settings* → **USB selective suspend setting: Disabled**.
3. **Device Manager** → *Ports (COM & LPT)* → *Silicon Labs CP210x…* → Properties → *Power Management* → untick
   *Allow the computer to turn off this device to save power* (if the tab exists). Do the same for the *USB Root Hub* it hangs off.
4. **Surviving reboots (Windows Update):** the Startup shortcut runs when you **log in**. For a machine that reboots unattended, either
   - turn on automatic sign-in for that account (`netplwiz`; only on a physically secure machine), or
   - use **Task Scheduler**: *Create Task* → *Run whether user is logged on or not* → trigger *At startup* →
     action `C:\path\to\LoRaRead\.venv\Scripts\pythonw.exe` with arguments `-m loraread --no-browser` and *Start in* `C:\path\to\LoRaRead`.
     (Remove the Startup shortcut so it doesn't start twice. A second copy would just exit anyway.)

## macOS

1. System Settings → *Lock Screen*: displays may turn off. LoRaRead runs `caffeinate` to prevent idle sleep while it's open.
2. On a MacBook, closing the lid sleeps the Mac unless it's on power with an external display. A Mac mini is the easy choice.
3. Autostart uses a LaunchAgent, which starts when you log in. For unattended reboots, turn on automatic login
   (System Settings → Users & Groups).

## Linux / Raspberry Pi (systemd)

For a headless server, run LoRaRead as a **systemd user service**. It keeps the web UI but doesn't try to open a window:

```ini
# ~/.config/systemd/user/loraread.service
[Unit]
Description=LoRaRead Meshtastic base station
After=network-online.target

[Service]
WorkingDirectory=%h/LoRaRead
ExecStart=%h/LoRaRead/.venv/bin/python -m loraread --no-browser
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now loraread
sudo loginctl enable-linger $USER      # keep user services running without a login session
journalctl --user -u loraread -f       # follow the log
```

- You need serial permission: `sudo usermod -aG dialout $USER` (log out and in once).
- Keep-awake uses `systemd-inhibit` when available. On a Pi there's normally no sleep to worry about.
- Run the launcher once first (`./run_loraread.sh`) so `.venv` exists.
- Want to see the UI from other devices? Use Tailscale ([TAILSCALE.md](TAILSCALE.md)).

## Checking that it's healthy

- **Dashboard → This radio:** *Last packet* should be recent (seconds to a few minutes on an active mesh).
- **Coverage gaps** list: should be empty or short.
- **My nodes:** link checks every 30 minutes (adjustable) show whether your own nodes are reachable.
- Logs: `data/loraread.log` (rotating). On Windows, troubleshoot with `run_loraread.bat --console --debug`.
