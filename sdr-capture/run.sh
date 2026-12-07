#!/usr/bin/with-contenv bashio
# Run rtl_433 with the pulse analyzer on, writing everything into a new folder
# under /share/sdr-capture:
#   analyzer.log   every detected burst: time, length, RSSI/SNR, frequency offsets
#   decoded.json   messages from device types rtl_433 knows
#   g###_*.cu8     raw samples of saved bursts, for URH or `rtl_433 -r`
# rtl_433 saves .cu8 files in its working directory and has no option to put
# them elsewhere, hence the cd.

FREQ=$(bashio::config 'frequency')
RATE=$(bashio::config 'sample_rate')
GAIN=$(bashio::config 'gain')
MINSNR=$(bashio::config 'min_snr')
SAVE=$(bashio::config 'save_signals')
EXTRA=""
if bashio::config.has_value 'extra_args'; then
  EXTRA=$(bashio::config 'extra_args')
fi

OUT="/share/sdr-capture/$(date +%Y%m%d-%H%M%S)_${FREQ}"
mkdir -p "$OUT" && cd "$OUT" || bashio::exit.nok "Cannot create $OUT"

bashio::log.info "Listening at ${FREQ} (${RATE}), gain ${GAIN}, min SNR ${MINSNR} dB"
bashio::log.info "Writing to ${OUT}"

# bashio runs this with errexit and pipefail, so catch rtl_433's exit status
# here rather than have the script stop silently on the pipeline.
rc=0
# shellcheck disable=SC2086  # EXTRA is meant to split into separate arguments
# The analyzer is switched on through a config file, not with -A. rtl_433 reads
# -A's (non-existent) argument from getopt's optarg, and musl (Alpine, this
# image) never clears optarg: it still holds an earlier option's argument, even
# with -A first, because rtl_433 walks the options once before parsing them.
# That argument parses as 0 and silently turns the analyzer off.
echo "analyze_pulses true" > rtl_433.conf

rtl_433 \
  -c rtl_433.conf \
  -f "$FREQ" -s "$RATE" -g "$GAIN" -Y "minsnr=${MINSNR}" \
  -S "$SAVE" \
  -M time:iso:usec -M level -M noise:600 \
  -F json:decoded.json -F kv \
  $EXTRA \
  2>&1 | tee -a analyzer.log || rc=$?

# Most likely failure: the stick isn't visible inside the container. Say what is.
if grep -q "No supported devices" analyzer.log 2>/dev/null; then
  bashio::log.error "rtl_433 found no SDR stick. USB devices visible to this add-on:"
  for d in /sys/bus/usb/devices/*; do
    [ -f "$d/idVendor" ] || continue
    bashio::log.error "  $(cat "$d/idVendor"):$(cat "$d/idProduct") $(cat "$d/manufacturer" 2>/dev/null) $(cat "$d/product" 2>/dev/null)"
  done
  bashio::log.error "An RTL-SDR stick shows up as 0bda:2838 (or 0bda:2832). /dev/bus/usb:"
  ls -lR /dev/bus/usb 2>&1 | while read -r line; do bashio::log.error "  $line"; done
fi

bashio::exit.nok "rtl_433 stopped (exit ${rc})"
