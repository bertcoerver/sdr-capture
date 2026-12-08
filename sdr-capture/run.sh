#!/usr/bin/with-contenv bashio
# Record radio activity into a new folder under /share/sdr-capture, in one of
# two modes:
#
#   power    rtl_power logs the power in every slice of a frequency range once
#            per interval. Finds weak or long signals that never trip rtl_433's
#            burst detector (a LoRa uplink, for one).
#              power.csv   date, time, Hz low, Hz high, Hz step, samples, dB…
#              power.log   rtl_power's start-up messages
#
#   analyze  rtl_433 with the pulse analyzer on.
#              analyzer.log   every detected burst: time, length, RSSI/SNR,
#                             frequency offsets
#              decoded.json   messages from device types rtl_433 knows
#              g###_*.cu8     raw samples of saved bursts, for URH or `rtl_433 -r`

MODE="analyze"
if bashio::config.has_value 'mode'; then
  MODE=$(bashio::config 'mode')
fi
GAIN=$(bashio::config 'gain')
EXTRA=""
if bashio::config.has_value 'extra_args'; then
  EXTRA=$(bashio::config 'extra_args')
fi

# bashio runs this with errexit and pipefail, so catch the exit status of the
# pipelines below rather than have the script stop silently on them.
rc=0

if [ "$MODE" = "power" ]; then
  RANGE=$(bashio::config 'power_range')
  INTERVAL=$(bashio::config 'power_interval')
  LOG=power.log
  TOOL=rtl_power

  OUT="/share/sdr-capture/$(date +%Y%m%d-%H%M%S)_power"
  mkdir -p "$OUT" && cd "$OUT" || bashio::exit.nok "Cannot create $OUT"

  bashio::log.info "Logging power over ${RANGE} every ${INTERVAL} s, gain ${GAIN}"
  bashio::log.info "Writing to ${OUT}/power.csv"

  # Gain 0 means automatic in this add-on. rtl_power is automatic when -g is
  # left out; "-g 0" would ask it for the tuner step nearest to 0 dB instead.
  GAIN_ARG=""
  if [ "$GAIN" != "0" ]; then
    GAIN_ARG="-g $GAIN"
  fi

  # shellcheck disable=SC2086  # GAIN_ARG and EXTRA are meant to split
  rtl_power -f "$RANGE" -i "$INTERVAL" $GAIN_ARG $EXTRA power.csv \
    2>&1 | tee -a "$LOG" || rc=$?
else
  FREQ=$(bashio::config 'frequency')
  RATE=$(bashio::config 'sample_rate')
  MINSNR=$(bashio::config 'min_snr')
  SAVE=$(bashio::config 'save_signals')
  LOG=analyzer.log
  TOOL=rtl_433

  # rtl_433 saves .cu8 files in its working directory and has no option to put
  # them elsewhere, hence the cd.
  OUT="/share/sdr-capture/$(date +%Y%m%d-%H%M%S)_${FREQ}"
  mkdir -p "$OUT" && cd "$OUT" || bashio::exit.nok "Cannot create $OUT"

  bashio::log.info "Listening at ${FREQ} (${RATE}), gain ${GAIN}, min SNR ${MINSNR} dB"
  bashio::log.info "Writing to ${OUT}"

  # The analyzer is switched on through a config file, not with -A. rtl_433
  # reads -A's (non-existent) argument from getopt's optarg, and musl (Alpine,
  # this image) never clears optarg: it still holds an earlier option's
  # argument, even with -A first, because rtl_433 walks the options once before
  # parsing them. That argument parses as 0 and silently turns the analyzer off.
  echo "analyze_pulses true" > rtl_433.conf

  # shellcheck disable=SC2086  # EXTRA is meant to split into separate arguments
  rtl_433 \
    -c rtl_433.conf \
    -f "$FREQ" -s "$RATE" -g "$GAIN" -Y "minsnr=${MINSNR}" \
    -S "$SAVE" \
    -M time:iso:usec -M level -M noise:600 \
    -F json:decoded.json -F kv \
    $EXTRA \
    2>&1 | tee -a "$LOG" || rc=$?
fi

# Most likely failure: the stick isn't visible inside the container. Say what is.
if grep -q "No supported devices" "$LOG" 2>/dev/null; then
  bashio::log.error "${TOOL} found no SDR stick. USB devices visible to this add-on:"
  for d in /sys/bus/usb/devices/*; do
    [ -f "$d/idVendor" ] || continue
    bashio::log.error "  $(cat "$d/idVendor"):$(cat "$d/idProduct") $(cat "$d/manufacturer" 2>/dev/null) $(cat "$d/product" 2>/dev/null)"
  done
  bashio::log.error "An RTL-SDR stick shows up as 0bda:2838 (or 0bda:2832). /dev/bus/usb:"
  ls -lR /dev/bus/usb 2>&1 | while read -r line; do bashio::log.error "  $line"; done
fi

bashio::exit.nok "${TOOL} stopped (exit ${rc})"
