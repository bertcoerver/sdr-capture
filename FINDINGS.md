# Findings

What we learned listening around 868 MHz with a cheap RTL-SDR stick in a house in
France, December 2026. Two subjects: the water meter's radio module (the original
goal, not caught yet) and the io-homecontrol link between an Atlantic room thermostat
and an Alfea Excellia Duo heat pump (found by accident, largely decoded).

Household-specific identifiers (radio addresses, meter serial numbers, account
details) are deliberately left out of this public file; they live in `private/`,
which is git-ignored.

## Hardware

- Stick: generic blue "DVB-T+DAB+FM" RTL2832U with a **Fitipower FC0012** tuner
  (~22–950 MHz). Gain steps: -9.9, -4.0, 7.1, 17.9, 19.2 dB.
- **Automatic gain is unusable**: it triggered on noise ~15 times a minute. Fixed
  gain 17.9 with `minsnr=12` gave a clean log.
- Stock antenna works fine at 868 MHz.
- Sample rate 2400k centred on 868.95 MHz covers ~867.75–870.15 MHz: both 868 MHz
  sub-bands and all three io-homecontrol channels.

## Water meter (Saur)

- Saur's customer portal (via the SAURon HACS integration) reports the meter's
  remote-reading technology as **"TeleCoronis"**: a Coronis/Wavenis module (later
  Elster, now Honeywell), *not* the 169 MHz wireless M-Bus that Saur uses elsewhere.
- Wavenis, per the Elster Waveflow datasheet: 433/868/915 MHz ISM, FHSS, GFSK
  9.6 kbit/s, interleaving + BCH FEC, mostly woken and polled by a reader, plus an
  **automatic one-way daily "bubble-up"** broadcast. No mention of encryption.
- Saur's data in the portal was 4 weeks old when checked, which fits drive-by
  collection rather than a fixed network.
- No open-source Wavenis decoder exists that we know of. rtl_433 has none.
- **Not caught yet.** The first ~8 minutes of recording at 868.95 MHz were dominated
  by io-homecontrol (below). The plan is a 24–48 h capture, discarding
  io-homecontrol bursts (868.25 / 868.95 / 869.85 MHz, every 105 s from the
  thermostat), and looking for a strong unknown burst that repeats about daily.
  If nothing shows up at 868 MHz, try 433.92 MHz.

## Thermostat ↔ heat pump (io-homecontrol, two-way mode)

### Radio

- Three hop channels **868.25 / 868.95 / 869.85 MHz**, FSK 38.4 kbit/s,
  UART-framed bytes, preamble `55…`, sync `ff33`, CRC-16/KERMIT. Frame layout as
  in rtl_433's `somfy_iohc.c`:
  `[ctrl1: end,start,mode,len] [ctrl2] [dst 3] [src 3] [cmd] [data…] [CRC 2]`.
- The thermostat's frames have a long wake-up preamble (~21 ms per frame); the
  heat pump's are short (~9 ms). Each exchange ends with a ~3 ms unmodulated carrier.
- **rtl_433's io-homecontrol decoder (`-R 189`) decodes nothing here**: at a few
  metres the thermostat overloads the stick (65–74% of samples clipped, at every
  gain). A small numpy demodulator does decode it, clipping and all: centre on the
  strongest tone, FM-demodulate, smooth over **41 samples** at 2.4 MS/s, slice at
  38.4 kbit/s with transition-based clock recovery, look for the UART-framed sync.
- Frames in this two-way mode carry **no counter or MAC**; payloads are plain.
  Whether the devices authenticate in some other way (e.g. io-homecontrol's
  challenge/response) could not be determined. We only listened.

### Messages

All values are 2-byte big-endian; temperatures in tenths of a degree.

**Write** (thermostat → heat pump):

```
48  000c0010 01 <item> 0002      announce: a value for <item> follows
4a  <seq> 0001 <value>           the value      (seq: 1-byte counter, +1 per 4a)
4a  <seq> 0000                   end
```

The heat pump acknowledges with `49 <seq> 000002`.

**Read** (when the thermostat's screen wakes up):

```
thermostat  46  000c0010 01|02 <item> 0000      request, sent per item
heat pump   47  <seq> 01 00 <len>
heat pump   4b  <seq> 0001 <status> <value>      status 80 = value follows
heat pump   4b  <seq> 0000
```

Status `41 ffff`, `81 ffff` and `40` were also seen (probably "not available").

The thermostat sends the room temperature every **105 s** (1 min 45 s), sent again on
another channel when not acknowledged.

### Items

Confirmed (values matched the thermostat's and heat pump's displays):

| item   | meaning                                   | values seen                 |
|--------|-------------------------------------------|-----------------------------|
| `018a` | room temperature (thermostat's sensor)    | 17.8–18.0 °C                |
| `010a` | override set temperature                  | 17.5, 18.0, 19.5            |
| `011b` | override duration, hours                  | 24 (heat pump: "24:00")     |
| `02dd` | override ("dérogation") on/off            | 1 when raised, 0 when ended |

Returning to the programmed temperature never sends a setpoint, only `02dd` = 0:
the thermostat ends the override and the heat pump falls back to its programme
(17.0 °C ECO here).

From the heat pump's answers to read requests. These were matched to the requests
**by order**, because most requests were lost at the recording position, so the
mapping is likely but not proven:

| item   | no override | override 19.5 | guess                          |
|--------|-------------|---------------|--------------------------------|
| `00f1` | 17.0        | 19.5          | active target temperature      |
| `009a` | –           | 17.0          | programme (ECO) temperature    |
| `0273` | 18.0        | –             | room temperature per heat pump |
| `0365` | 35.0        | 35.0          | a water temperature?           |
| `0063` | 2           | 7             | operating mode?                |
| `020d` | 80          | –             | ?                              |
| `0355` | 50          | –             | ?                              |
| `02da` | 0           | 0             | ?                              |
| `0171` | 2           | –             | ?                              |
| `0027` | 1           | –             | ?                              |
| `002a` | 1           | 1             | ?                              |
| `002f` | 3           | 3             | ?                              |

The meaning of the `000c0010` prefix and of the `01`/`02` byte in `46` requests is
unknown.

## Lessons

- **Keep the antenna away from the heat pump.** With the antenna stuck on the
  indoor unit (stick tuned to 868.95 MHz, one of its channels), the heat pump showed
  "Erreur communication" and restarted. That may be a coincidence (it has
  happened before), but a receiver's local oscillator does leak a little at the
  tuned frequency, so 1–2 m of distance costs nothing.
- **rtl_sdr's stream can stall when the Mac or stick is moved.** The process stays
  alive but no samples arrive. Restart it after moving anything.
- A Home Assistant add-on can't build on rtl_433's `-S` (signal grabber) output
  without `cd`-ing first: rtl_433 writes the files to its working directory and
  has no option for another folder. That's why `run.sh` does the `cd`.
- For control of the heat pump from Home Assistant, the supported route is a
  Cozytouch bridge with the built-in Overkiz integration, not radio.

## Tools

Kept outside this repository, in `~/sdr-coronis/` on the Mac:

| file              | purpose                                                     |
|-------------------|-------------------------------------------------------------|
| `capture.sh`      | rtl_433 analyzer capture (same command as this add-on)      |
| `summarize.py`    | one line per burst from an `analyzer.log`, sortable by SNR  |
| `iohc.py`         | io-homecontrol demodulator and frame parser (numpy)         |
| `iohc_decode.py`  | decode io-homecontrol frames in a `.cu8` recording          |
| `iohc_live.py`    | live decoder: `rtl_sdr … - \| iohc_live.py --out frames.jsonl` |
| `iohc_start.sh`   | start the live decoder detached                             |
| `NOTES.md`        | the same findings, with this household's identifiers        |
