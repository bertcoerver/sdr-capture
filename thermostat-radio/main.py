#!/usr/bin/env python3
"""Listen to the thermostat and the heat pump, and tell Home Assistant.

Starts rtl_sdr, decodes the io-homecontrol frames in its samples (iohc.py),
follows what they say (state.py) and sets these entities in Home Assistant:

  sensor.thermostat_radio_room_temperature
  sensor.thermostat_radio_target_temperature      attribute `source`
  sensor.thermostat_radio_override_temperature
  binary_sensor.thermostat_radio_override
  sensor.thermostat_radio_last_heard              attribute `items`: all raw values

For working out what the rest of the traffic means, it also keeps a log under
/share/thermostat-radio (see Recorder).

Receive-only: nothing here can transmit, and an RTL-SDR stick cannot either.
"""
import argparse
import json
import os
import queue
import select
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

import iohc
import watch
from state import Tracker

FC = 868.95e6           # the middle io-homecontrol channel
FS = 2.4e6              # wide enough for all three
CHUNK = int(FS * 0.5)   # samples per round
LOOK = int(FS * 0.05)   # kept back for a burst that straddles two rounds
MARGIN = int(FS * 0.002)    # saved before and after a weak burst
CLIPPING = 150          # level from which a burst is the thermostat or heat pump
STALL = 30              # seconds without samples before rtl_sdr is restarted
BACKLOG = 60            # half seconds of samples that may wait to be decoded
REPEAT = 60             # seconds between repeats of unchanged states


def log(*words):
    print(datetime.now().strftime("%H:%M:%S"), *words, flush=True)


class HomeAssistant:
    """Sets states over the REST API, from a thread of its own.

    States set this way are gone after a restart of Home Assistant, hence the
    repeat every minute. The thread keeps a slow Home Assistant from holding
    up the samples.
    """

    def __init__(self, url, token):
        self.url, self.token = url.rstrip("/"), token
        self.wanted, self.sent, self.sent_at = {}, {}, 0
        self.lock, self.wake = threading.Lock(), threading.Event()
        self.failing = False
        threading.Thread(target=self._run, daemon=True).start()

    def set(self, states):
        with self.lock:
            self.wanted = states
        self.wake.set()

    def _run(self):
        while True:
            self.wake.wait(REPEAT)
            self.wake.clear()
            with self.lock:
                wanted = self.wanted
            repeat = time.time() - self.sent_at >= REPEAT
            try:
                for entity, body in wanted.items():
                    if repeat or self.sent.get(entity) != body:
                        self._post(entity, body)
                        self.sent[entity] = body
                if repeat:
                    self.sent_at = time.time()
                if self.failing:
                    log("Home Assistant reachable again")
                self.failing = False
            except OSError as err:
                if not self.failing:
                    log(f"cannot reach Home Assistant ({err}); will keep trying")
                self.failing = True
                self.sent = {}
                time.sleep(10)
                self.wake.set()

    def get(self, entity):
        request = urllib.request.Request(
            f"{self.url}/states/{entity}",
            headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(request, timeout=10) as answer:
            return json.load(answer)

    def follow(self, entity, recorder, every=2):
        """Log an entity's state to the recorder whenever it has changed.

        For the electricity meter's power sensor: Home Assistant itself only
        keeps its full history for some days, and what the heat pump draws is
        the best lead on when it is heating.
        """
        def run():
            seen, failing = None, False
            while True:
                try:
                    state = self.get(entity)
                    if state["last_updated"] != seen:
                        seen = state["last_updated"]
                        recorder.power(datetime.fromisoformat(seen).timestamp(),
                                       state["state"])
                    if failing:
                        log(f"{entity} readable again")
                    failing = False
                except (OSError, KeyError, ValueError) as err:
                    if not failing:
                        log(f"cannot read {entity} ({err}); will keep trying")
                    failing = True
                time.sleep(every)
        threading.Thread(target=run, daemon=True).start()

    def _post(self, entity, body):
        request = urllib.request.Request(
            f"{self.url}/states/{entity}",
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json"},
        )
        urllib.request.urlopen(request, timeout=10).close()


def states(values, now, stale_after):
    """The tracker's values as Home Assistant states."""
    heard = values["last_heard"]
    silent = heard is None or now - heard > stale_after

    def number(value):
        if silent:
            return "unavailable"
        return "unknown" if value is None else f"{value:.1f}"

    def temperature(name, value, **extra):
        return {"state": number(value),
                "attributes": {"friendly_name": name, "unit_of_measurement": "°C",
                               "device_class": "temperature",
                               "state_class": "measurement", **extra}}

    def iso(t):
        return None if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")

    override = values["override"]
    return {
        "sensor.thermostat_radio_room_temperature":
            temperature("Thermostat radio room temperature", values["room"]),
        "sensor.thermostat_radio_target_temperature":
            temperature("Thermostat radio target temperature", values["target"],
                        source=values["target_source"]),
        "sensor.thermostat_radio_override_temperature":
            temperature("Thermostat radio override temperature",
                        values["override_temperature"]),
        "binary_sensor.thermostat_radio_override": {
            "state": "unavailable" if silent else
                     "unknown" if override is None else "on" if override else "off",
            "attributes": {"friendly_name": "Thermostat radio override",
                           "since": iso(values["override_since"]),
                           "hours": values["override_hours"]}},
        "sensor.thermostat_radio_last_heard": {
            "state": iso(heard) or "unknown",
            "attributes": {"friendly_name": "Thermostat radio last heard",
                           "device_class": "timestamp",
                           "programme_temperature": values["programme"],
                           "items": values["items"]}},
    }


class Recorder:
    """The research log, in one folder:

      frames-<date>.jsonl   every decoded frame, and one line per burst that
                            did not decode (as ~/sdr-coronis/iohc_live.py)
      values-<date>.csv     time, item, raw value, who said it: every value
                            heard, with the heat pump's answers already paired
                            to the item that was asked for
      undecoded/*.cu8       raw samples of the bursts that did not decode
      power-<date>.csv      time, state of the `power_entity` option's entity,
                            one line per change
      band-<date>.csv       the power in each of 128 slices of the band, once
                            a second, in rtl_power's format; kept `band_days`
      wakeups/*.cu8         everything the stick received, half a second per
                            file, around the moments the thermostat asks the
                            heat pump for values (its screen waking up): the
                            material for finding the heat pump's answers

    Times are local, with their offset from UTC.

    The .cu8 files are the bulk: at most KEEP of the bursts and KEEP_WAKEUPS
    of the half seconds (2.4 MB each) stay, the oldest go.
    """

    KEEP = 2000
    KEEP_WAKEUPS = 80

    def __init__(self, folder, frames, undecoded, power=False, wakeups=False,
                 band_days=0):
        self.band_days, self.band_day = band_days, None
        self.folder = (Path(folder) if frames or undecoded or power or wakeups
                       or band_days else None)
        self.frames, self.undecoded, self.wakeups = frames, undecoded, wakeups
        self.wakeup_until = 0       # keep saving half seconds until this time
        self.saved = None           # number of .cu8 files, once counted
        if self.folder:
            self.folder.mkdir(parents=True, exist_ok=True)
            log(f"logging to {self.folder}")

    @staticmethod
    def _stamp(t):
        return datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")

    def _append(self, t, kind, line):
        day = datetime.fromtimestamp(t).strftime("%Y-%m-%d")
        try:
            with open(self.folder / kind.format(day), "a") as out:
                out.write(line + "\n")
        except OSError as err:
            log(f"cannot write the log ({err})")

    def frame(self, t, mhz, level, ms, frame):
        if self.frames:
            self._append(t, "frames-{}.jsonl", json.dumps(
                {"time": self._stamp(t), "mhz": mhz, "level": level, "ms": ms, **frame}))
        if frame["cmd"] == "46":
            self.wakeup_until = t + 1.5

    def half_second(self, t0, raw, previous):
        """Called per round with its samples, t0 their start, and the round
        before as (t0, samples). Saves them while the thermostat is asking."""
        if not self.wakeups or t0 > self.wakeup_until:
            return
        folder = self.folder / "wakeups"
        try:
            folder.mkdir(exist_ok=True)
            for start, samples in (previous, (t0, raw)):
                name = f"{self._stamp(start)[:23].replace(':', '')}_{FS / 1e3:.0f}k.cu8"
                if samples and not (folder / name).exists():
                    (folder / name).write_bytes(samples)
            files = sorted(folder.glob("*.cu8"))
            for old in files[: max(0, len(files) - self.KEEP_WAKEUPS)]:
                old.unlink()
        except OSError as err:
            log(f"cannot save a wake-up ({err})")

    def value(self, t, item, raw, who):
        if self.frames:
            self._append(t, "values-{}.csv", f"{self._stamp(t)},{item},{raw},{who}")

    def band(self, second, samples, db):
        """One second of band power, as a line in rtl_power's format."""
        if not self.band_days:
            return
        when = datetime.fromtimestamp(second)
        low, step = FC - FS / 2, FS / len(db)
        self._append(second, "band-{}.csv",
                     f"{when:%Y-%m-%d}, {when:%H:%M:%S}, {low:.0f}, {low + FS:.0f}, "
                     f"{step:.2f}, {samples}, " + ", ".join(f"{v:.2f}" for v in db))
        if when.date() != self.band_day:        # a new day: drop the old files
            self.band_day = when.date()
            try:
                for old in sorted(self.folder.glob("band-*.csv"))[: -self.band_days]:
                    old.unlink()
            except OSError as err:
                log(f"cannot remove old band files ({err})")

    def power(self, t, state):
        self._append(t, "power-{}.csv", f"{self._stamp(t)},{state}")

    def burst(self, t, mhz, level, ms, info, segment):
        """A burst no frame was found in."""
        if not (self.frames or self.undecoded):
            return
        record = {"time": self._stamp(t), "mhz": mhz, "level": level, "ms": ms,
                  "undecoded": info}
        if self.undecoded:
            folder = self.folder / "undecoded"
            name = f"{self._stamp(t)[:23].replace(':', '')}_{FS / 1e3:.0f}k.cu8"
            iq = np.empty(2 * len(segment), dtype=np.uint8)
            iq[0::2] = np.clip(segment.real + 127.5, 0, 255)
            iq[1::2] = np.clip(segment.imag + 127.5, 0, 255)
            try:
                folder.mkdir(exist_ok=True)
                if self.saved is None:
                    self.saved = len(list(folder.glob("*.cu8")))
                iq.tofile(folder / name)
                self.saved += 1
                record["raw"] = name
                if self.saved > self.KEEP:
                    # The names start with the time, so sorted is oldest first.
                    for old in sorted(folder.glob("*.cu8"))[: self.KEEP // 10]:
                        old.unlink()
                        self.saved -= 1
            except OSError as err:
                log(f"cannot save a burst ({err})")
        if self.frames:
            self._append(t, "frames-{}.jsonl", json.dumps(record))


def samples(command):
    """Yield (time, raw bytes) per half second from rtl_sdr, restarting it when
    it stops or stalls. Gives up when it cannot be started three times running."""
    failures = 0
    while failures < 3:
        log("starting:", " ".join(command))
        proc = subprocess.Popen(command, stdout=subprocess.PIPE)
        fd = proc.stdout.fileno()
        got, parts, size = 0, [], 0
        while True:
            ready, _, _ = select.select([fd], [], [], STALL)
            if not ready:
                # Happens when the stick is knocked: rtl_sdr lives, no samples.
                log(f"no samples for {STALL} s; restarting rtl_sdr")
                break
            part = os.read(fd, CHUNK * 2 - size)
            if not part:
                log(f"rtl_sdr stopped (exit {proc.poll()})")
                break
            parts.append(part)
            size += len(part)
            if size == CHUNK * 2:
                got += 1
                yield time.time(), b"".join(parts)
                parts, size = [], 0
        proc.kill()
        proc.wait()
        failures = 0 if got > 20 else failures + 1
        time.sleep(5)
    log("rtl_sdr gives no samples. Is the stick plugged in, and is no other "
        "add-on (SDR capture, rtl_433) using it?")


def buffered(source):
    """The same half seconds, read by a thread of their own.

    While the thermostat and the heat pump talk, decoding takes longer than
    the talking does. rtl_sdr throws samples away when nobody reads them, so
    the reading must not wait for the decoding: the half seconds queue up
    here, with the time they arrived, and the decoding catches up after.
    """
    waiting = queue.Queue()
    dropped = [0]

    def read():
        for item in source:
            if waiting.qsize() >= BACKLOG:
                dropped[0] += 1         # never seen on a Pi 4; a safety valve
                continue
            waiting.put(item)
        waiting.put(None)

    threading.Thread(target=read, daemon=True).start()
    while True:
        item = waiting.get()
        if item is None:
            return
        if dropped[0]:
            log(f"decoding fell behind: {dropped[0]} half seconds of samples skipped")
            dropped[0] = 0
        yield item


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--options", default="/data/options.json")
    ap.add_argument("--state", default="/data/state.json")
    ap.add_argument("--api", default="http://supervisor/core/api")
    ap.add_argument("--rtl-sdr", default="rtl_sdr", help="command that writes samples to stdout")
    ap.add_argument("--log", default="/share/thermostat-radio")
    a = ap.parse_args()

    options = json.loads(Path(a.options).read_text())
    stale_after = options.get("stale_minutes", 10) * 60
    state_file = Path(a.state)
    saved = json.loads(state_file.read_text()) if state_file.exists() else None
    power_entity = options.get("power_entity") or ""
    recorder = Recorder(a.log, options.get("log_frames", True),
                        options.get("save_undecoded", True), bool(power_entity),
                        options.get("save_wakeups", True),
                        options.get("band_days", 14) if options.get("log_band", True) else 0)
    band = watch.Band()
    tracker = Tracker(options.get("programme_temperature", 17.0),
                      options.get("thermostat_address") or "",
                      options.get("heat_pump_address") or "", saved,
                      on_value=recorder.value)
    if not tracker.thermostat:
        log("no thermostat_address set: listening to every io-homecontrol "
            "thermostat in range. The addresses heard are logged below.")
    ha = HomeAssistant(a.api, os.environ.get("SUPERVISOR_TOKEN", ""))
    if power_entity:
        ha.follow(power_entity, recorder)

    command = a.rtl_sdr.split() + ["-f", str(int(FC)), "-s", str(int(FS))]
    if str(options.get("gain", "7.1")) != "0":      # 0: automatic, rtl_sdr's default
        command += ["-g", str(options.get("gain", "7.1"))]
    command.append("-")

    buf = np.zeros(0, dtype=np.complex64)
    noise = None
    pairs, shown, was_silent = set(), None, None
    previous = (0, b"")
    for now, raw in buffered(samples(command)):
        x = iohc.to_complex(np.frombuffer(raw, dtype=np.uint8))
        buf = np.concatenate([buf, x])
        # The last sample is from just now. Set against the clock every round:
        # counting samples instead would drift, and jump when rtl_sdr restarts.
        buf_t0 = now - len(buf) / FS
        limit = len(buf) - LOOK

        bursts, median = iohc.find_bursts(buf, FS, noise=noise)
        noise = median if noise is None else 0.95 * noise + 0.05 * median
        done_to, changed = 0, False
        loud, unread = [], []       # spans of their bursts; bursts without a frame
        for start, end in bursts:
            if start >= limit:
                break               # next round, with its tail complete
            done_to = end
            t = float(buf_t0 + start / FS)
            segment = buf[start:end]
            level = round(float(np.abs(segment).max()), 1)
            if level >= CLIPPING:
                loud.append((start, end))
            if end - start < FS * 0.002:
                continue            # too short for a frame: interference
            frames, offset = iohc.decode_frames(segment, FS)
            ms = round((end - start) / FS * 1000, 1)
            if not frames:
                unread.append((start, end, t, round((FC + (offset or 0)) / 1e6, 4),
                               level, ms))
            else:
                loud.append((start, end))
            # One burst is often two frames: the thermostat's and, right
            # behind it, the heat pump's answer.
            for offset, begins, frame in frames:
                at = float(t + begins / FS)
                # Everything goes in the log, other people's devices too;
                # only the tracker looks at the addresses.
                recorder.frame(at, round((FC + offset) / 1e6, 4), level, ms, frame)
                pair = (frame["src"], frame["dst"])
                if pair not in pairs and len(pairs) < 50:
                    pairs.add(pair)
                    log(f"hearing {frame['src']} -> {frame['dst']}")
                changed |= tracker.frame(at, frame)

        # What stands out near 868.95 MHz without being theirs: saved whole,
        # with a little before and after, also when the detector above saw
        # only pieces of it or nothing.
        weak = []
        for start, end in watch.weak_bursts(buf):
            if start >= limit:
                break
            if any(a < end and start < b for a, b in loud):
                continue
            weak.append((start, end))
            done_to = max(done_to, end)
            segment = buf[max(0, start - MARGIN) : end + MARGIN]
            recorder.burst(float(buf_t0 + start / FS),
                           round((FC + watch.peak_offset(buf[start:end], FS)) / 1e6, 4),
                           round(float(np.abs(buf[start:end]).max()), 1),
                           round((end - start) / FS * 1000, 1),
                           "weak, near the centre", segment)
        for start, end, t, mhz, level, ms in unread:
            if not any(a < end and start < b for a, b in weak):
                recorder.burst(t, mhz, level, ms, "no frame", buf[start:end])

        chunk_t0 = now - len(x) / FS
        second = band.add(chunk_t0, x)
        if second:
            recorder.band(*second)
        recorder.half_second(chunk_t0, raw, previous)
        previous = (chunk_t0, raw)
        buf = buf[min(len(buf), max(limit, done_to)):]

        changed |= tracker.tick(now)
        values = tracker.values()
        if changed:
            state_file.write_text(json.dumps(tracker.saved()))
            line = (f"room {values['room']}, target {values['target']} "
                    f"({values['target_source']}), override {values['override']}")
            if line != shown:
                log(line)
                shown = line
        silent = values["last_heard"] is None or now - values["last_heard"] > stale_after
        if was_silent is not None and silent != was_silent:
            log("nothing heard from the thermostat for "
                f"{stale_after // 60} minutes" if silent else "thermostat heard again")
        was_silent = silent
        ha.set(states(values, now, stale_after))
    sys.exit(1)


if __name__ == "__main__":
    main()
