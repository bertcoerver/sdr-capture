# sdr-capture

A Home Assistant add-on that runs [rtl_433](https://github.com/merbanan/rtl_433)
with an RTL-SDR stick to *record* radio bursts rather than decode known sensors:
every burst it detects is analysed and logged, and the raw samples of the ones
no decoder recognises are saved, all to `/share/sdr-capture/<start time>/`.

Made to catch the daily "bubble-up" of a Coronis/Wavenis water meter module
around 868 MHz, but the frequency and thresholds are options.

For decoding known devices into Home Assistant over MQTT, use the
[rtl_433 add-on](https://github.com/pbkhrv/rtl_433-hass-addons) instead. This
add-on is built on its image. Only one of the two can use the stick at a time.

## Install

1. Settings → Add-ons → Add-on Store → ⋮ → Repositories, add
   `https://github.com/bertcoerver/sdr-capture`.
2. Install **SDR capture**, plug in the stick, start the add-on.
3. Read the results over the Samba share add-on, under `share/sdr-capture/`.

## Options

| Option         | Default   | Meaning                                                           |
|----------------|-----------|-------------------------------------------------------------------|
| `frequency`    | `868.95M` | Centre frequency; with 2400k this covers ~867.75–870.15 MHz        |
| `sample_rate`  | `2400k`   | Bandwidth; 2400k is the most an RTL-SDR does reliably             |
| `gain`         | `17.9`    | Tuner gain in dB, one of the tuner's steps; `0` is automatic       |
| `min_snr`      | `12`      | Ignore bursts weaker than this above the noise floor (dB)         |
| `save_signals` | `unknown` | Which bursts to save as `.cu8`: `unknown`, `all`, `known`, `none`  |
| `extra_args`   |           | Passed to rtl_433 as is                                           |

Each start makes a new folder, so changing an option and restarting never
mixes two settings in one log.
