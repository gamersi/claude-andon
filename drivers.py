"""Output drivers for the andon.

A driver receives the aggregated lamp picture and turns it into something
physical (or not).  The daemon calls ``apply(lamps, buzz)`` every time the
picture changes:

    lamps = {"red": "blink", "yellow": "off", "green": "on"}   # off | on | blink
    buzz  = True   # a buzzer-worthy event just happened (pulse once)

The virtual tower in the browser is fed separately over SSE, so it needs no
driver.  To support a new physical light, subclass ``HardwareDriver`` and
implement ``set_lamp`` (and optionally ``set_buzzer`` / ``reset``); blinking
and buzzer timing are handled for you.
"""

from __future__ import annotations

import logging
import shlex
import subprocess
import threading
import time

log = logging.getLogger("andon.driver")


class Driver:
    name = "base"

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def apply(self, lamps: dict[str, str], buzz: bool) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class LogDriver(Driver):
    """Prints every change. Handy as a dry run for hardware configs."""

    name = "log"

    def apply(self, lamps, buzz):
        log.info("lamps %s%s", " ".join(f"{k}={v}" for k, v in lamps.items()), " BUZZ" if buzz else "")


class HardwareDriver(Driver):
    """Base for real lights that only understand lamp on/off.

    Runs one worker thread that owns the device: it emulates blinking,
    times the buzzer pulse, only sends commands when a lamp actually changes,
    and reconnects after errors (USB unplugged, etc.).
    """

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.blink_interval = float(cfg.get("blink_interval", 0.5))
        self.buzz_seconds = float(cfg.get("buzzer_seconds", 0.6))
        # Re-send the full state every N s (0 = only on change). Needed for
        # devices with a silence watchdog, and heals a device that reset.
        self.refresh_seconds = float(cfg.get("refresh_seconds", 0))
        self._lock = threading.Lock()
        self._desired: dict[str, str] = {}
        self._buzz_until = 0.0
        self._physical: dict[str, bool] = {}
        self._buzzing: bool | None = None
        self._wake = threading.Event()
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name=f"driver-{self.name}", daemon=True)
        self._thread.start()

    # -- implement these -------------------------------------------------
    def set_lamp(self, lamp: str, on: bool) -> None:
        raise NotImplementedError

    def set_buzzer(self, on: bool) -> None:
        pass

    def reset(self) -> None:
        """Called after an error; drop the connection so the next write reopens it."""

    # -- machinery -------------------------------------------------------
    def apply(self, lamps, buzz):
        with self._lock:
            self._desired = dict(lamps)
            if buzz:
                self._buzz_until = time.monotonic() + self.buzz_seconds
        self._wake.set()

    def close(self):
        self._stopping = True
        self._wake.set()
        self._thread.join(timeout=2)
        try:
            for lamp in list(self._physical):
                self.set_lamp(lamp, False)
            self.set_buzzer(False)
        except Exception:
            pass
        self.reset()

    def _run(self):
        phase = True
        next_toggle = time.monotonic() + self.blink_interval
        next_refresh = time.monotonic() + self.refresh_seconds if self.refresh_seconds else float("inf")
        while not self._stopping:
            now = time.monotonic()
            if now >= next_refresh:
                self._physical.clear()
                self._buzzing = None
                next_refresh = now + self.refresh_seconds
            if now >= next_toggle:
                phase = not phase
                next_toggle = now + self.blink_interval
            with self._lock:
                desired = dict(self._desired)
                buzz_until = self._buzz_until
            buzz = now < buzz_until
            try:
                for lamp, mode in desired.items():
                    on = mode == "on" or (mode == "blink" and phase)
                    if self._physical.get(lamp) != on:
                        self.set_lamp(lamp, on)
                        self._physical[lamp] = on
                if self._buzzing != buzz:
                    self.set_buzzer(buzz)
                    self._buzzing = buzz
            except Exception as exc:  # device gone, permission denied, ...
                log.warning("%s driver error: %s (retrying)", self.name, exc)
                self._physical.clear()
                self._buzzing = None
                try:
                    self.reset()
                except Exception:
                    pass
                self._wake.wait(timeout=3)
                self._wake.clear()
                continue
            deadline = min(next_toggle, next_refresh)
            if buzz:
                deadline = min(deadline, buzz_until)
            self._wake.wait(timeout=max(0.02, deadline - time.monotonic()))
            self._wake.clear()


class CommandDriver(HardwareDriver):
    """Runs a shell command per lamp change. The universal escape hatch.

    Works with anything that has a CLI: usbrelay, hidapitester, a vendor
    tool, mosquitto_pub for an ESP32, curl to a network tower light...

        lamp_command   = "usbrelay ANDON_{lamp_index}={on}"
        buzzer_command = "usbrelay ANDON_4={on}"

    Placeholders: {lamp} (red/yellow/green), {lamp_index} (1-based, from
    `lamps`), {on} (1/0), {state} (on/off).
    """

    name = "command"

    def __init__(self, cfg):
        self.lamp_order = list(cfg.get("lamps", ["red", "yellow", "green"]))
        super().__init__(cfg)

    def _run_cmd(self, template: str, **kw):
        cmd = template.format(**kw)
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                             start_new_session=True, timeout=float(self.cfg.get("timeout", 5)))
        if res.returncode != 0:
            raise RuntimeError(f"`{cmd}` exited {res.returncode}: {res.stderr.strip()[:200]}")

    def set_lamp(self, lamp, on):
        tpl = self.cfg.get("lamp_command")
        if not tpl:
            return
        idx = self.lamp_order.index(lamp) + 1 if lamp in self.lamp_order else 0
        self._run_cmd(tpl, lamp=shlex.quote(lamp), lamp_index=idx, on=int(on), state="on" if on else "off")

    def set_buzzer(self, on):
        tpl = self.cfg.get("buzzer_command")
        if tpl:
            self._run_cmd(tpl, on=int(on), state="on" if on else "off")


class SerialDriver(HardwareDriver):
    """Sends raw bytes over a serial port (most cheap USB tower lights and
    CH340 relay boards are serial devices). Needs `pyserial`.

        port = "/dev/ttyUSB0"
        baudrate = 9600
        format = "hex"            # or "text"
        [driver.lamps.red]
        on  = "A0 01 01 A2"
        off = "A0 01 00 A1"
    """

    name = "serial"

    def __init__(self, cfg):
        self._port = None
        super().__init__(cfg)

    def _send(self, payload: str):
        if self._port is None:
            import serial  # lazy: only needed when this driver is configured

            self._port = serial.Serial(self.cfg["port"], int(self.cfg.get("baudrate", 9600)),
                                       timeout=1, write_timeout=2)
            log.info("serial: opened %s", self.cfg["port"])
            # Opening the port resets Arduino-style boards; wait out the bootloader.
            time.sleep(float(self.cfg.get("open_delay", 0)))
        data = bytes.fromhex(payload) if self.cfg.get("format", "hex") == "hex" else payload.encode()
        self._port.write(data)
        self._port.flush()

    def set_lamp(self, lamp, on):
        cmd = self.cfg.get("lamps", {}).get(lamp, {}).get("on" if on else "off")
        if cmd:
            self._send(cmd)

    def set_buzzer(self, on):
        cmd = self.cfg.get("buzzer", {}).get("on" if on else "off")
        if cmd:
            self._send(cmd)

    def reset(self):
        if self._port is not None:
            try:
                self._port.close()
            finally:
                self._port = None


DRIVERS = {cls.name: cls for cls in (LogDriver, CommandDriver, SerialDriver)}


def build_drivers(cfgs: list[dict]) -> list[Driver]:
    out = []
    for cfg in cfgs:
        if not cfg.get("enabled", True):
            continue
        kind = cfg.get("type")
        if kind not in DRIVERS:
            log.error("unknown driver type %r (known: %s)", kind, ", ".join(DRIVERS))
            continue
        out.append(DRIVERS[kind](cfg))
        log.info("driver enabled: %s", kind)
    return out
