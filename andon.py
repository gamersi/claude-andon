#!/usr/bin/env python3
"""claude-andon: a stack light for Claude Code sessions.

    andon.py serve              run the daemon (web UI at http://127.0.0.1:7771)
    andon.py status             print the current lamps and sessions
    andon.py lamp red blink 5   force lamps for N seconds (hardware testing)
    andon.py install-hooks      register the hook in ~/.claude/settings.json
    andon.py uninstall-hooks    remove it again
    andon.py install-service    run the daemon as a systemd --user service

Stdlib only (pyserial only if you use the serial driver).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from drivers import build_drivers

ROOT = Path(__file__).resolve().parent
HOOK_SCRIPT = ROOT / "hooks" / "andon-hook.sh"
SETTINGS = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "settings.json"
DEFAULT_PORT = 7771

# Hook events forwarded to the daemon.
HOOK_EVENTS = [
    "SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse",
    "PostToolUseFailure", "PermissionRequest", "Notification", "Stop", "StopFailure",
]

# Tools that mean "Claude is waiting on the human" while they run.
ASKING_TOOLS = {"AskUserQuestion", "ExitPlanMode"}

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": DEFAULT_PORT,
    "lamps": ["red", "yellow", "green"],          # top to bottom
    "working_timeout_min": 20,                     # no events while working -> assume interrupted
    "done_timeout_min": 0,                         # 0 = yellow stays until you act
    "blocked_timeout_min": 30,                     # Esc at a prompt fires no hook; give up eventually
    "forget_after_hours": 12,
    "states": {
        "working": {"lamp": "green", "mode": "on"},
        "done":    {"lamp": "yellow", "mode": "blink", "seconds": 5},  # seconds: lamp only lit that long
        "blocked": {"lamp": "red", "mode": "blink", "buzzer": True},
        "error":   {"lamp": "red", "mode": "on", "buzzer": True},
    },
    "driver": [],
}

MODE_RANK = {"off": 0, "on": 1, "blink": 2}
PRIVATE = {"pid", "pre_children", "blocked_by"}  # internal session fields, not sent to the page
log = logging.getLogger("andon")


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------
def config_candidates(explicit: str | None):
    if explicit:
        return [Path(explicit)]
    env = os.environ.get("CLAUDE_ANDON_CONFIG")
    return [Path(env)] if env else [
        Path.home() / ".config" / "claude-andon" / "config.toml",
        ROOT / "andon.toml",
    ]


def load_config(explicit: str | None = None) -> tuple[dict, Path | None]:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    for path in config_candidates(explicit):
        if path.is_file():
            with path.open("rb") as fh:
                user = tomllib.load(fh)
            for key, val in user.items():
                if key == "states" and isinstance(val, dict):
                    for state, spec in val.items():
                        cfg["states"].setdefault(state, {}).update(spec)
                else:
                    cfg[key] = val
            validate_config(cfg, path)
            return cfg, path
        if explicit:
            sys.exit(f"config not found: {path}")
    return cfg, None


def validate_config(cfg, path):
    for name, spec in cfg["states"].items():
        if spec.get("mode", "on") not in MODE_RANK:
            sys.exit(f"{path}: states.{name}.mode must be one of {list(MODE_RANK)}")
        if spec.get("lamp") not in cfg["lamps"]:
            sys.exit(f"{path}: states.{name}.lamp {spec.get('lamp')!r} is not in lamps {cfg['lamps']}")


# --------------------------------------------------------------------------
# process watching (Linux): Claude Code fires no hook when you approve a
# permission dialog, but an approved Bash command appears as a new child
# process of `claude` ("zsh -c source .../shell-snapshots/..."). Spotting it
# lets the red lamp go out right after you click "allow".
# --------------------------------------------------------------------------
def _cmdline(pid) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return ""


def _ppid(pid) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def find_claude_pid(hook_pid) -> int | None:
    """Walk up from the hook's shell to the claude process that ran it."""
    pid = hook_pid
    for _ in range(8):
        if not pid or pid <= 1:
            return None
        argv0 = _cmdline(pid).split(" ", 1)[0]
        if Path(argv0).name == "claude" or "claude-code" in _cmdline(pid)[:300]:
            return pid
        pid = _ppid(pid)
    return None


def bash_tool_children(claude_pid) -> set[int]:
    try:
        kids = Path(f"/proc/{claude_pid}/task/{claude_pid}/children").read_text().split()
    except OSError:
        return set()
    return {int(k) for k in kids if "/shell-snapshots/" in _cmdline(k)}


# --------------------------------------------------------------------------
# state
# --------------------------------------------------------------------------
def _short(text, n=90):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def describe_tool(payload: dict) -> str:
    tool = payload.get("tool_name", "tool")
    inp = payload.get("tool_input") or {}
    for key in ("description", "command", "file_path", "pattern", "url", "prompt"):
        if isinstance(inp, dict) and inp.get(key):
            return f"{tool}: {_short(inp[key], 70)}"
    return tool


class Andon:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.sessions: dict[str, dict] = {}
        self.override: tuple[dict, float] | None = None
        self.buzz_seq = 0
        self.listeners: list[queue.Queue] = []
        self.drivers = build_drivers(cfg.get("driver", []))
        self._last_lamps: dict | None = None

    # -- hook events -----------------------------------------------------
    def handle_hook(self, p: dict, hook_pid: int | None = None):
        if not isinstance(p, dict):
            return
        event = str(p.get("hook_event_name", ""))
        sid = p.get("session_id")
        if not sid or not isinstance(sid, str):
            return
        with self.lock:
            if event == "SessionEnd":
                self.sessions.pop(sid, None)
                return self._changed(buzz=False)
            s = self.sessions.setdefault(sid, {
                "id": sid, "state": "idle", "detail": "", "since": time.time(), "last": time.time(),
            })
            s["cwd"] = str(p.get("cwd") or s.get("cwd", ""))
            if hook_pid and not s.get("pid"):
                s["pid"] = find_claude_pid(hook_pid)
            s["project"] = Path(s["cwd"]).name if s["cwd"] else sid[:8]
            s["last"] = time.time()
            new, detail = self._interpret(event, p, s)
            if new is None:
                return self._changed(buzz=False)
            if detail is not None:
                s["detail"] = detail
            buzz = False
            if new != s["state"]:
                s["state"] = new
                s["since"] = time.time()
                if new != "blocked":
                    s.pop("blocked_by", None)
                buzz = bool(self.cfg["states"].get(new, {}).get("buzzer"))
            self._changed(buzz=buzz)

    def _interpret(self, event, p, s):
        """Return (new_state or None, detail or None)."""
        if event == "SessionStart":
            return ("idle" if s["state"] == "idle" else None), "Session started"
        if event == "UserPromptSubmit":
            return "working", "Prompt: " + _short(p.get("prompt", ""), 70)
        tool = p.get("tool_name")
        blocked = s["state"] == "blocked"
        if event == "PreToolUse":
            if tool in ASKING_TOOLS:
                s["blocked_by"] = tool
                return "blocked", "Asking you: " + tool
            # Parallel tool calls fire PreToolUse together right before a permission
            # prompt; only a PreToolUse well after the block means Claude moved on
            # (e.g. you denied the permission).
            if blocked and time.time() - s["since"] < 3:
                return None, None
            return "working", describe_tool(p)
        if event in ("PostToolUse", "PostToolUseFailure"):
            if event == "PostToolUseFailure" and p.get("is_interrupt"):
                return "done", "Interrupted"
            if blocked and s.get("blocked_by") not in (None, tool):
                return None, None  # a different parallel tool finished; still waiting on you
            stale = s["state"] != "working" or s["detail"].startswith("Approved")
            return "working", (describe_tool(p) if stale else None)
        if event == "PermissionRequest":
            s["blocked_by"] = tool
            if s.get("pid"):
                s["pre_children"] = bash_tool_children(s["pid"])
            return "blocked", "Permission needed: " + describe_tool(p)
        if event == "Notification":
            kind = p.get("notification_type", "")
            if kind in ("permission_prompt", "elicitation_dialog"):
                # keep the more specific PermissionRequest detail if we already have it
                detail = None if s["state"] == "blocked" else _short(p.get("message", "Needs your input"))
                return "blocked", detail
            if kind == "idle_prompt" and s["state"] == "working":
                return "done", None
            return None, None
        if event == "Stop":
            return "done", "Finished — your turn"
        if event == "StopFailure":
            return "error", "Stopped with an error: " + _short(p.get("error") or p.get("message") or "API error")
        return None, None

    # -- manual actions --------------------------------------------------
    def ack(self, sid: str):
        with self.lock:
            s = self.sessions.get(sid)
            if s and s["state"] in ("done", "error", "blocked"):
                s["state"], s["detail"], s["since"] = "idle", "Acknowledged", time.time()
            self._changed(buzz=False)

    def set_override(self, lamps: dict, seconds: float, buzz: bool):
        with self.lock:
            self.override = (lamps, time.time() + seconds) if seconds > 0 else None
            self._changed(buzz=buzz)

    # -- housekeeping ----------------------------------------------------
    def watch_approvals(self):
        """Blocked on a Bash permission + a new Bash child process = you approved it."""
        with self.lock:
            dirty = False
            for s in self.sessions.values():
                if s["state"] != "blocked" or s.get("blocked_by") != "Bash" or not s.get("pid"):
                    continue
                if bash_tool_children(s["pid"]) - s.get("pre_children", set()):
                    s["state"], s["since"] = "working", time.time()
                    s["detail"] = s["detail"].replace("Permission needed: ", "Approved, running: ")
                    s.pop("blocked_by", None)
                    dirty = True
            if dirty:
                self._changed(buzz=False)

    def tick(self):
        now = time.time()
        wt = float(self.cfg["working_timeout_min"]) * 60
        dt = float(self.cfg["done_timeout_min"]) * 60
        bt = float(self.cfg["blocked_timeout_min"]) * 60
        forget = float(self.cfg["forget_after_hours"]) * 3600
        with self.lock:
            dirty = False
            for sid, s in list(self.sessions.items()):
                idle_for = now - s["last"]
                if idle_for > forget:
                    del self.sessions[sid]
                    dirty = True
                elif any(s["state"] == st and t and idle_for > t for st, t in (("working", wt), ("done", dt), ("blocked", bt))):
                    s["state"], s["detail"], s["since"] = "idle", "Timed out (no activity)", now
                    dirty = True
            if self.override and now > self.override[1]:
                self.override = None
                dirty = True
            # Also catch lamps that went dark on their own (a state's "seconds" ran out).
            if dirty or self.lamps() != self._last_lamps:
                self._changed(buzz=False)

    # -- output ----------------------------------------------------------
    def lamps(self) -> dict[str, str]:
        if self.override and time.time() <= self.override[1]:
            return {lamp: self.override[0].get(lamp, "off") for lamp in self.cfg["lamps"]}
        out = {lamp: "off" for lamp in self.cfg["lamps"]}
        now = time.time()
        for s in self.sessions.values():
            spec = self.cfg["states"].get(s["state"])
            if spec and spec.get("seconds") and now - s["since"] > float(spec["seconds"]):
                continue
            if spec and spec.get("lamp") in out:
                mode = spec.get("mode", "on")
                if MODE_RANK[mode] > MODE_RANK[out[spec["lamp"]]]:
                    out[spec["lamp"]] = mode
        return out

    def snapshot(self) -> dict:
        with self.lock:
            sessions = sorted(self.sessions.values(), key=lambda s: -s["last"])
            return {
                "lamps": self.lamps(),
                "lamp_order": self.cfg["lamps"],
                "states": self.cfg["states"],
                "override": bool(self.override),
                "buzz_seq": self.buzz_seq,
                "sessions": [{k: v for k, v in s.items() if k not in PRIVATE} for s in sessions],
                "now": time.time(),
            }

    def _changed(self, buzz: bool):
        if buzz:
            self.buzz_seq += 1
        lamps = self.lamps()
        if lamps != self._last_lamps or buzz:
            self._last_lamps = lamps
            for d in self.drivers:
                try:
                    d.apply(lamps, buzz)
                except Exception as exc:
                    log.warning("driver %s: %s", d.name, exc)
        msg = json.dumps(self.snapshot())
        for q in list(self.listeners):
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass

    def close(self):
        for d in self.drivers:
            d.close()


# --------------------------------------------------------------------------
# http
# --------------------------------------------------------------------------
def make_handler(andon: Andon):
    page = (ROOT / "web" / "index.html").read_bytes()
    port = andon.cfg["port"]
    allowed_hosts = {f"{h}:{port}" for h in ("127.0.0.1", "localhost", "[::1]", andon.cfg["host"])}

    class Handler(BaseHTTPRequestHandler):
        server_version = "claude-andon"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, code, body=b"", ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json_body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 2_000_000:
                raise ValueError("bad length")
            raw = self.rfile.read(n) if n else b"{}"
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError("not an object")
            return body

        def _host_ok(self):
            # Blocks DNS rebinding: a foreign site re-pointed at 127.0.0.1 still sends its own Host.
            if self.headers.get("Host", "") in allowed_hosts:
                return True
            self._send(403, b'{"error":"bad host"}')
            return False

        def do_GET(self):
            if not self._host_ok():
                return
            if self.path in ("/", "/index.html"):
                return self._send(200, page, "text/html; charset=utf-8")
            if self.path == "/state":
                return self._send(200, json.dumps(andon.snapshot()).encode())
            if self.path == "/events":
                return self._sse()
            self._send(404, b'{"error":"not found"}')

        def do_POST(self):
            if not self._host_ok():
                return
            # Only accept browser POSTs from our own page (blocks drive-by CSRF from other sites).
            origin = self.headers.get("Origin")
            if origin and origin.split("://", 1)[-1] not in allowed_hosts:
                return self._send(403, b'{"error":"bad origin"}')
            try:
                body = self._json_body()
            except ValueError:
                return self._send(400, b'{"error":"bad json"}')
            if self.path == "/hook":
                try:
                    hook_pid = int(self.headers.get("X-Andon-Pid", ""))
                except ValueError:
                    hook_pid = None
                andon.handle_hook(body, hook_pid)
            elif self.path == "/ack":
                andon.ack(str(body.get("session_id", "")))
            elif self.path == "/override":
                lamps = {k: v for k, v in (body.get("lamps") or {}).items() if v in MODE_RANK}
                andon.set_override(lamps, float(body.get("seconds", 5)), bool(body.get("buzz")))
            else:
                return self._send(404, b'{"error":"not found"}')
            self._send(200, b'{"ok":true}')

        def _sse(self):
            q: queue.Queue = queue.Queue(maxsize=50)
            andon.listeners.append(q)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(f"data: {json.dumps(andon.snapshot())}\n\n".encode())
                self.wfile.flush()
                while True:
                    try:
                        msg = q.get(timeout=15)
                        self.wfile.write(f"data: {msg}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                andon.listeners.remove(q)

    return Handler


def cmd_serve(args):
    cfg, path = load_config(args.config)
    if args.port:
        cfg["port"] = args.port
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    log.info("config: %s", path or "built-in defaults")
    andon = Andon(cfg)
    server = ThreadingHTTPServer((cfg["host"], int(cfg["port"])), make_handler(andon))
    server.daemon_threads = True

    def ticker():
        while True:
            time.sleep(1)
            try:
                andon.tick()
            except Exception:
                log.exception("tick failed")

    def on_term(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_term)
    with andon.lock:
        andon._changed(buzz=False)  # push "all off" to hardware so a stale lamp doesn't linger

    threading.Thread(target=ticker, daemon=True).start()

    def approval_watcher():
        while True:
            time.sleep(0.4)
            try:
                andon.watch_approvals()
            except Exception:
                log.exception("approval watcher failed")

    if Path("/proc/self/task").is_dir():
        threading.Thread(target=approval_watcher, daemon=True).start()
    log.info("virtual andon at http://%s:%s", cfg["host"], cfg["port"])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        andon.close()


# --------------------------------------------------------------------------
# client commands
# --------------------------------------------------------------------------
def base_url(args):
    return os.environ.get("CLAUDE_ANDON_URL", f"http://127.0.0.1:{args.port or DEFAULT_PORT}")


def cmd_status(args):
    try:
        with urllib.request.urlopen(base_url(args) + "/state", timeout=2) as r:
            st = json.load(r)
    except OSError as exc:
        sys.exit(f"daemon not reachable: {exc}")
    print("lamps:", "  ".join(f"{k}={st['lamps'][k]}" for k in st["lamp_order"]), "(override)" if st["override"] else "")
    for s in st["sessions"]:
        print(f"  {s['state']:8} {s['project']:24} {s['detail']}")


def cmd_lamp(args):
    lamps = {}
    for lamp in args.lamps.split(","):
        lamps[lamp] = args.mode
    body = json.dumps({"lamps": lamps, "seconds": args.seconds, "buzz": args.buzz}).encode()
    req = urllib.request.Request(base_url(args) + "/override", data=body, headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=2).read()
    print(f"{args.lamps} -> {args.mode} for {args.seconds}s")


def _read_settings():
    if SETTINGS.exists():
        return json.loads(SETTINGS.read_text())
    return {}


def _write_settings(data):
    if SETTINGS.exists():
        backup = SETTINGS.with_name(f"settings.json.bak-andon-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(SETTINGS, backup)
        print(f"backup: {backup}")
    target = SETTINGS.resolve()  # keep a symlinked (dotfiles) settings.json a symlink
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.andon-tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    if target.exists():
        shutil.copymode(target, tmp)
    tmp.replace(target)


def _is_ours(cmd: str) -> bool:
    try:
        parts = shlex.split(cmd or "")
    except ValueError:
        return False
    return len(parts) == 1 and Path(parts[0]).resolve() == HOOK_SCRIPT


def _strip_ours(hooks: dict):
    for event in list(hooks):
        if not isinstance(hooks[event], list):
            continue
        groups = []
        for g in hooks[event]:
            if not g.get("hooks"):
                groups.append(g)
                continue
            kept = [h for h in g["hooks"] if not _is_ours(h.get("command", ""))]
            if kept:
                groups.append({**g, "hooks": kept})
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]


def cmd_install_hooks(args):
    HOOK_SCRIPT.chmod(0o755)
    data = _read_settings()
    hooks = data.setdefault("hooks", {})
    _strip_ours(hooks)
    for event in HOOK_EVENTS:
        hooks.setdefault(event, []).append(
            {"hooks": [{"type": "command", "command": shlex.quote(str(HOOK_SCRIPT)), "timeout": 3}]}
        )
    _write_settings(data)
    print(f"registered {len(HOOK_EVENTS)} hook events in {SETTINGS}")
    print("new Claude Code sessions will drive the andon (restart running ones, or open /hooks).")


def cmd_uninstall_hooks(args):
    data = _read_settings()
    _strip_ours(data.get("hooks", {}))
    _write_settings(data)
    print(f"removed andon hooks from {SETTINGS}")


def cmd_install_service(args):
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit = unit_dir / "claude-andon.service"
    unit.write_text(f"""[Unit]
Description=Claude Code andon light

[Service]
ExecStart={sys.executable} {ROOT / 'andon.py'} serve
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
""")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "claude-andon.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", "claude-andon.service"], check=True)
    print(f"installed {unit}; logs: journalctl --user -u claude-andon -f")


def main():
    ap = argparse.ArgumentParser(description="Andon light for Claude Code")
    ap.add_argument("--port", type=int, help=f"daemon port (default {DEFAULT_PORT})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("serve", help="run the daemon")
    sp.add_argument("--config", help="path to config TOML")
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.set_defaults(fn=cmd_serve)

    sub.add_parser("status", help="show lamps and sessions").set_defaults(fn=cmd_status)

    sp = sub.add_parser("lamp", help="force lamps for testing, e.g. `lamp red,green blink 10`")
    sp.add_argument("lamps")
    sp.add_argument("mode", choices=list(MODE_RANK))
    sp.add_argument("seconds", type=float, nargs="?", default=5)
    sp.add_argument("--buzz", action="store_true")
    sp.set_defaults(fn=cmd_lamp)

    sub.add_parser("install-hooks", help="register hooks in ~/.claude/settings.json").set_defaults(fn=cmd_install_hooks)
    sub.add_parser("uninstall-hooks", help="remove the hooks").set_defaults(fn=cmd_uninstall_hooks)
    sub.add_parser("install-service", help="install + start a systemd --user service").set_defaults(fn=cmd_install_service)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
