# sdr-capture

A Home Assistant add-on that uses an RTL-SDR stick to *record* radio activity
rather than decode known sensors. Everything goes to
`/share/sdr-capture/<start time>_…/`. It has two modes:

- **`power`** runs `rtl_power`: once per interval it logs the power in every
  slice of a frequency range to `power.csv`. Use it to find weak or long signals
  that never trip a burst detector, such as a LoRaWAN uplink.
- **`analyze`** runs [rtl_433](https://github.com/merbanan/rtl_433) with its
  pulse analyzer: every burst it detects is analysed and logged, and the raw
  samples of the ones no decoder recognises are saved as `.cu8` files.

Made to find the transmissions of a water meter's radio module around 868 MHz;
see [FINDINGS.md](FINDINGS.md) for what that turned up.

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
