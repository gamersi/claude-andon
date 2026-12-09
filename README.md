# claude-andon

> [!WARNING]
> **Work in progress, the hardware is not built yet.** The software (daemon, hooks,
> web tower) works and has been tested with a hand-wired prototype. The PCB
> (`pcb/`), the 3D-printed base (`case/`) and the parts list
> (`parts-reichelt.csv`) are untested: the boards and parts are still on their
> way. Expect changes, possibly breaking ones.
>
> If you order boards or parts from these files, you do so at your own risk. I
> give no guarantee that they are correct, compatible or work, and I'm not liable
> for wasted parts, money or damage (see also the warranty disclaimer in the
> [LICENSE](LICENSE)). This section will be updated once the hardware is built
> and verified.

A stack light for Claude Code. Every session reports in through hooks, and the
tower shows at a glance what needs you:

| Lamp | Meaning |
|---|---|
| 🟢 green | a session is working |
| 🟡 yellow | a session finished: blinks for 5 s, then goes dark (`seconds` in `[states.done]`) |
| 🔴 red, blinking + beep | a session is blocked on you: a permission prompt, a question (AskUserQuestion), or plan approval |
| 🔴 red, solid + beep | a turn died with an API error |

With several sessions open, several lamps light at once, like a real tower.
The web page lists each session with what it's doing. **Dismiss** turns its
lamp off.

## Install

**Requirements:** Linux, Python 3.11+, `curl`, and Claude Code. There are no
Python dependencies. `pyserial` is needed only if you use the serial driver.
macOS works too, without the systemd service and without
[approval detection](#how-it-works).

1. **Clone the repo** to a permanent location. The hooks point at the script's
   path, so if you move the folder later, re-run step 3.

   ```sh
   git clone git@github.com:gamersi/claude-andon.git ~/claude-andon
   cd ~/claude-andon
   ```

2. **Start the daemon.** On Linux, use a systemd user service, which starts at
   login and restarts on failure:

   ```sh
   python3 andon.py install-service
   ```

   To run it in the foreground instead (for example on macOS):
   `python3 andon.py serve -v`.

3. **Register the Claude Code hooks.** This adds a hook to
   `~/.claude/settings.json`. It saves a timestamped backup first and leaves
   your other settings and hooks untouched.

   ```sh
   python3 andon.py install-hooks
   ```

4. **Open <http://127.0.0.1:7771>** and start a **new** Claude Code session.
   Sessions that were already running don't pick up the hooks until you
   restart them. Turn on **Sound** on the page if you want the beep.

5. **Optional: add a physical light.** See
   [Hooking up a real light](#hooking-up-a-real-light).

**Check that it works:** run `python3 andon.py status` while a session is
working, or click **Lamp test** on the page.

**Uninstall:**

```sh
python3 andon.py uninstall-hooks
systemctl --user disable --now claude-andon
rm ~/.config/systemd/user/claude-andon.service
```

## Usage

Other commands:

```sh
python3 andon.py status                      # lamps + sessions in the terminal
python3 andon.py lamp red,yellow blink 10    # force lamps for 10 s (hardware testing)
python3 andon.py uninstall-hooks
systemctl --user disable --now claude-andon  # stop the service
```

## How it works

```
Claude Code hook ──stdin JSON──> hooks/andon-hook.sh ──POST /hook──> andon.py daemon
                                                                     ├── SSE ──> browser tower
                                                                     └── drivers ──> real light
```

- **Hook.** `andon-hook.sh` pipes the hook payload to the daemon with a 1 s cap.
  It prints nothing and always exits 0, so a stopped daemon never slows or
  breaks Claude.
- **Events.** These are forwarded: `SessionStart`, `SessionEnd`,
  `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`,
  `PermissionRequest`, `Notification`, `Stop` and `StopFailure`.
  `SubagentStop` is deliberately ignored, because a subagent finishing doesn't
  mean it's your turn.
- **Approval detection.** Claude Code fires no hook when you click *allow* on
  a permission dialog. On Linux, the daemon therefore watches for the approved
  Bash command to appear as a child process of `claude`, so the red lamp goes
  out within about 0.5 s instead of staying on until the command finishes. For
  other tools, red clears when the tool completes.
- **Interrupts.** Pressing Esc fires no hook. A session that has been
  "working" with no events for 20 min drops to idle (`working_timeout_min`).
- **Network.** The daemon listens on localhost only. It rejects browser POSTs
  from other origins.

## Hooking up a real light

Copy `andon.example.toml` to `~/.config/claude-andon/config.toml`, enable a
driver, then run `systemctl --user restart claude-andon`. Test with
`python3 andon.py lamp red on 5` or the **Lamp test** button.

| Driver | Use for |
|---|---|
| `command` | Anything with a CLI: USB HID relay boards (`usbrelay`), vendor tools, `mosquitto_pub` to an ESP32, `curl` to a network tower |
| `serial` | USB-serial towers and CH340 relay boards; you configure the raw on/off bytes per lamp |
| `log` | Dry run |

Blinking and buzzer pulses are emulated in software, so the hardware only needs
on/off. On Linux you may need a udev rule or the `dialout`/`uucp` group to
access the device.

**Buying tips:** a USB tower that shows up as a serial port (CH340/CP210x) or a
24 V tower switched by a USB relay board are the easiest to drive. For a
network-connected tower, use the `command` driver with `curl`. For a model that
fits neither, add a subclass of `HardwareDriver` in `drivers.py` that
implements `set_lamp(lamp, on)`. It's about 15 lines.

## License

MIT, see [LICENSE](LICENSE). This covers everything in the repo: the daemon,
firmware, KiCad PCB and the 3D-printed base.
