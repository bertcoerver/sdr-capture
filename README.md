# sdr-capture

Two Home Assistant add-ons for an RTL-SDR stick. Only one add-on can use the
stick at a time.

- **SDR capture** (`sdr-capture/`) records radio activity to files; the rest of
  this page up to "Thermostat radio" is about it.
- **Thermostat radio** (`thermostat-radio/`) reads the temperatures an Atlantic
  io-homecontrol thermostat sends its heat pump, and sets them as sensors in
  Home Assistant. See [Thermostat radio](#thermostat-radio) below.

## SDR capture

A Home Assistant add-on that uses an RTL-SDR stick to *record* radio activity
rather than decode known sensors. Everything goes to
`/share/sdr-capture/<start time>_…/`. It has two modes:

- **`power`** runs `rtl_power`: once per interval it logs the power in every
  slice of a frequency range to `power.csv`. Use it to find weak or long signals
  that never trip a burst detector, such as a LoRaWAN uplink.
- **`analyze`** runs [rtl_433](https://github.com/merbanan/rtl_433) with its
  pulse analyzer: every burst it detects is analysed and logged, and the raw
  samples of the ones no decoder recognises are saved as `.cu8` files.

Made to find the transmissions of a water meter's radio module around 868 MHz.

For decoding known devices into Home Assistant over MQTT, use the
[rtl_433 add-on](https://github.com/pbkhrv/rtl_433-hass-addons) instead. This
add-on is built on its image. Only one of the two can use the stick at a time.

## Install

1. Settings → Add-ons → Add-on Store → ⋮ → Repositories, add
   `https://github.com/bertcoerver/sdr-capture`.
2. Install **SDR capture**, plug in the stick, start the add-on.
3. Read the results over the Samba share add-on, under `share/sdr-capture/`.

## Options

| Option           | Default             | Mode    | Meaning                                                          |
|------------------|---------------------|---------|------------------------------------------------------------------|
| `mode`           | `power`             |         | `power` or `analyze`                                             |
| `power_range`    | `866.6M:869.0M:25k` | power   | `lower:upper:bin`; up to 2.8 MHz is sampled without hopping      |
| `power_interval` | `1`                 | power   | Seconds per CSV line                                             |
| `gain`           | `17.9`              | both    | Tuner gain in dB, one of the tuner's steps; `0` is automatic     |
| `frequency`      | `868.95M`           | analyze | Centre frequency; with 2400k this covers ~867.75–870.15 MHz      |
| `sample_rate`    | `2400k`             | analyze | Bandwidth; 2400k is the most an RTL-SDR does reliably            |
| `min_snr`        | `12`                | analyze | Ignore bursts weaker than this above the noise floor (dB)        |
| `save_signals`   | `unknown`           | analyze | Which bursts to save as `.cu8`: `unknown`, `all`, `known`, `none` |
| `extra_args`     |                     | both    | Passed to `rtl_power` or `rtl_433` as is                         |

Each start makes a new folder, so changing an option and restarting never
mixes two settings in one log.

## Output

**power** (`<start time>_power/`): `power.csv` in `rtl_power`'s format, one line
per interval: date, time, Hz low, Hz high, Hz step, sample count, then one dB
value per frequency slice. With the defaults that is 128 slices of 18.75 kHz and
roughly 85 MB a day.

**analyze** (`<start time>_<frequency>/`): `analyzer.log` (every detected burst),
`decoded.json` (messages from device types rtl_433 knows) and `g###_*.cu8` (raw
samples). Roughly 450 MB a day next to a chatty device.

## Thermostat radio

Listens to the link between an Atlantic room thermostat and its heat pump
(io-homecontrol, around 868.95 MHz) and sets these entities in Home Assistant.
It only receives.

| Entity                                         | Value                                                        |
|------------------------------------------------|--------------------------------------------------------------|
| `sensor.thermostat_radio_room_temperature`     | The thermostat's own reading, sent every 105 s               |
| `sensor.thermostat_radio_target_temperature`   | See below; attribute `source` says where it came from        |
| `binary_sensor.thermostat_radio_override`      | On while the temperature is raised by hand                   |
| `sensor.thermostat_radio_override_temperature` | The temperature last set by hand                             |
| `sensor.thermostat_radio_last_heard`           | When the thermostat last spoke; attribute `items` has every raw value heard |

The target temperature is never broadcast, so it is pieced together, the latest
of these winning:

- `override`: an override is on, and this is the temperature set by hand.
- `heat pump`: the heat pump's own answer when the thermostat's screen woke up
  and asked. Only heard if the heat pump is in range of the stick.
- `programme`: no override. Ending one sends no temperature, so this is the
  programme temperature the heat pump last gave, or else the
  `programme_temperature` option. An override also ends here on its own once
  its hours (24) are up.

Install it from the same repository as SDR capture, stop any other add-on that
uses the stick, set the two addresses and start it. The entities appear when
the thermostat is first heard, and turn unavailable when it has been silent
for `stale_minutes`.

| Option                  | Default | Meaning                                                              |
|-------------------------|---------|----------------------------------------------------------------------|
| `thermostat_address`    |         | Six hex digits. Empty: any thermostat in range; the log shows what it hears |
| `heat_pump_address`     |         | Same, for the heat pump                                              |
| `programme_temperature` | `17.0`  | Target to show while nothing better is known                         |
| `gain`                  | `7.1`   | Tuner gain in dB; `0` is automatic                                   |
| `stale_minutes`         | `10`    | Silence after which the entities turn unavailable                    |
| `log_frames`            | `true`  | Keep the research log below                                          |
| `save_undecoded`        | `true`  | Also keep the raw samples of bursts that did not decode              |
| `save_wakeups`          | `true`  | Also keep everything received while the thermostat asks the heat pump |
| `log_band`              | `true`  | Log the power per frequency slice once a second                      |
| `band_days`             | `14`    | Days of those logs to keep (~60 MB a day)                            |
| `power_entity`          |         | An entity to log as well, e.g. the electricity meter's power sensor  |

For working out what the rest of the traffic means, it logs to
`/share/thermostat-radio/` while it runs:

- `frames-<date>.jsonl`: every decoded frame (time, frequency, level, addresses,
  command, data), from any device, and one line per burst that did not decode.
  The same format as `iohc_live.py` writes.
- `values-<date>.csv`: `time,item,raw value,who said it` for every value heard.
  The heat pump's answers are already paired to the item that was asked for,
  so an item can be followed over days and set against other data.
- `undecoded/*.cu8`: raw samples of the bursts no frame was found in. That
  includes weak ones near 868.95 MHz (a wM-Bus meter's frequency), which get
  a detector of their own and are saved whole, with 2 ms either side. Only
  the newest 2000 are kept, some 200 MB at most.
- `band-<date>.csv`: the power in each of 128 slices of 867.75–870.15 MHz,
  one line a second, in `rtl_power`'s format, as SDR capture's `power` mode
  writes it. For signals too weak to be bursts, such as a LoRaWAN uplink.

- `wakeups/*.cu8`: everything the stick received, half a second per file,
  around the moments the thermostat asks the heat pump for values (its screen
  waking up). Only the newest 80 are kept, some 190 MB.
- `power-<date>.csv`: `time,state` of the `power_entity`, one line per change.
  What the heat pump draws is the best lead on when it is heating, and Home
  Assistant keeps a sensor's full history for 10 days only.

Times are local, with their offset from UTC. These files hold this household's
radio addresses; the share is not public.

The entities are set through Home Assistant's REST API, so they have no unique
id and cannot be renamed in the UI. No MQTT broker is needed.
