"""What the thermostat and the heat pump last said, worked out frame by frame.

The messages, as far as they were worked out by listening; all are frames whose
data starts with 000c0010. Values are two bytes, temperatures in tenths of a
degree:

  write   thermostat  48  …01 <item> 0002      a value for <item> follows
          thermostat  4a  <seq> 0001 <value>   the value
  read    thermostat  46  …01|02 <item> 0000   asks for <item>
          thermostat  4a  <seq> 0001           and gives the question a number
          heat pump   4b  <seq> 0001 80 <value>   the answer, under that number

The frames that belong together are only tied by coming right after each other
(48 → 4a, 46 → 4a) and by <seq> (4a → 4b), and frames do get lost. So each
step has to follow the one before it within a short time, and a temperature
has to look like one, or the value is dropped.
"""

PREFIX = bytes.fromhex("000c0010")

ROOM = "018a"
OVERRIDE_TEMPERATURE = "010a"
OVERRIDE_HOURS = "011b"
OVERRIDE = "02dd"
ACTIVE_TARGET = "00f1"      # only in the heat pump's answers
PROGRAMME = "009a"          # same

# Seconds a frame may come after the one it belongs to. Frames in one exchange
# are ~30 ms apart, ~210 ms when the sender hops to another channel first. The
# next exchange starts ~90 ms after a write and ~125 ms after a read, which is
# why the read's window cannot cover a hop.
WRITE_WINDOW = 0.25
READ_WINDOW = 0.10
ANSWER_WINDOW = 2.0

FROM_THERMOSTAT = ("46", "48", "4a")
FROM_HEAT_PUMP = ("47", "49", "4b")


def _temperature(raw):
    """Tenths of a degree as °C, or None when it cannot be a room's."""
    return raw / 10 if 30 <= raw <= 400 else None


class Tracker:
    """Follows the frames; `values()` is what to show."""

    def __init__(self, programme_temperature, thermostat="", heat_pump="", saved=None,
                 on_value=None):
        # Called as on_value(time, item, raw value, who said it) for every
        # value heard, also the ones not understood: the research log.
        self.on_value = on_value
        self.thermostat = thermostat.lower()
        self.heat_pump = heat_pump.lower()
        self.fallback = programme_temperature

        self.room = None
        self.override = None            # True, False, or None: not heard yet
        self.override_since = None      # time the override was first heard on
        self.override_temperature = None
        self.override_hours = 24
        self.programme = None           # the heat pump's own word for it
        self.target = programme_temperature
        self.target_source = "programme"
        self.items = {}                 # item -> raw value, everything heard
        self.last_heard = None          # time of the thermostat's last frame
        for key, value in (saved or {}).items():
            if key in self.SAVED:
                setattr(self, key, value)
        if self.target_source == "programme":
            self.target = self.programme or self.fallback

        self._write = None              # (item, time) of the last 48
        self._read = None               # (item, time) of the last 46
        self._asked = {}                # seq -> (item, time)

    SAVED = ("room", "override", "override_since", "override_temperature",
             "override_hours", "programme", "target", "target_source", "items",
             "last_heard")

    def saved(self):
        return {key: getattr(self, key) for key in self.SAVED}

    def _role(self, frame):
        """'thermostat', 'heat pump' or None for a frame that is not theirs."""
        src, dst, cmd = frame["src"], frame["dst"], frame["cmd"]
        if frame.get("mode") != "2W":
            return None
        if cmd in FROM_THERMOSTAT:
            role, a, b = "thermostat", src, dst
        elif cmd in FROM_HEAT_PUMP:
            role, a, b = "heat pump", dst, src
        else:
            return None
        if self.thermostat and a != self.thermostat:
            return None
        if self.heat_pump and b != self.heat_pump:
            return None
        return role

    def frame(self, t, frame):
        """Take one decoded frame, heard at time t. True if a value changed."""
        role = self._role(frame)
        if role is None:
            return False
        data = bytes.fromhex(frame["data"])
        cmd = frame["cmd"]
        before = self._shown()

        if role == "thermostat":
            self.last_heard = t
            if cmd in ("46", "48"):
                if len(data) != 9 or data[:4] != PREFIX:
                    return False
                item = data[5:7].hex()
                if cmd == "48" and data[4] == 1 and data[7:] == b"\x00\x02":
                    self._write, self._read = (item, t), None
                elif cmd == "46":
                    self._read, self._write = (item, t), None
            elif cmd == "4a" and data[1:3] == b"\x00\x01":
                if len(data) == 5 and self._write and 0 <= t - self._write[1] <= WRITE_WINDOW:
                    self._set(self._write[0], int.from_bytes(data[3:], "big"), t)
                elif len(data) == 3 and self._read and 0 <= t - self._read[1] <= READ_WINDOW:
                    self._asked[data[0]] = (self._read[0], t)
        elif cmd == "4b" and len(data) in (5, 6) and data[1:4] == b"\x00\x01\x80":
            # Status 80: a value follows. Any other status has none.
            item, asked = self._asked.pop(data[0], (None, 0))
            if item and 0 <= t - asked <= ANSWER_WINDOW:
                self._set(item, int.from_bytes(data[4:], "big"), t, answer=True)

        return self._shown() != before

    def _set(self, item, raw, t, answer=False):
        if self.on_value:
            self.on_value(t, item, raw, "heat pump" if answer else "thermostat")
        degrees = _temperature(raw)
        if item == ROOM:
            if degrees is None:
                return
            self.room = degrees
        elif item == OVERRIDE_TEMPERATURE:
            if degrees is None:
                return
            self.override_temperature = degrees
            if not answer:
                # The thermostat only sends this when someone sets a
                # temperature by hand, which starts an override. Its own
                # "override on" follows some seconds later and can get lost.
                self._set_override(True, t)
            if self.override:
                self.target, self.target_source = degrees, "override"
        elif item == OVERRIDE_HOURS:
            if not 1 <= raw <= 240:
                return
            self.override_hours = raw
        elif item == OVERRIDE:
            if raw not in (0, 1):
                return
            self._set_override(bool(raw), t)
        elif item == ACTIVE_TARGET and answer:
            if degrees is None:
                return
            self.target, self.target_source = degrees, "heat pump"
        elif item == PROGRAMME and answer:
            if degrees is None:
                return
            self.programme = degrees
            if self.target_source == "programme":
                self.target = degrees
        self.items[item] = raw

    def _set_override(self, on, t):
        if on == self.override:
            return
        self.override = on
        if on:
            self.override_since = t
            if self.override_temperature is not None:
                self.target, self.target_source = self.override_temperature, "override"
        else:
            # Ending an override sends no temperature: back to the programme's.
            self.override_since = None
            self.target = self.programme or self.fallback
            self.target_source = "programme"

    def tick(self, now):
        """End an override that has run its hours. True if that happened.

        Whether the thermostat says so itself when the time is up is not
        known; without this the override's temperature could stay forever.
        """
        if self.override and self.override_since is not None:
            if now - self.override_since > self.override_hours * 3600:
                self._set_override(False, now)
                return True
        return False

    def _shown(self):
        """The values without the time of the last frame, which always moves."""
        return {**self.values(), "last_heard": None}

    def values(self):
        return {
            "room": self.room,
            "target": self.target,
            "target_source": self.target_source,
            "override": self.override,
            "override_since": self.override_since,
            "override_temperature": self.override_temperature,
            "override_hours": self.override_hours,
            "programme": self.programme,
            "items": dict(self.items),
            "last_heard": self.last_heard,
        }
