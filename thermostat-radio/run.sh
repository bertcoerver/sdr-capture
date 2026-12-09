#!/usr/bin/with-contenv bashio
# with-contenv hands main.py the SUPERVISOR_TOKEN it sets states with.
cd /app || bashio::exit.nok "no /app"
python3 -u main.py || bashio::exit.nok "thermostat radio stopped"
