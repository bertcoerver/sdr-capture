ARG BUILD_FROM
FROM ${BUILD_FROM}

# rtl_sdr is in the rtl-sdr tools, which the base image lacks. `command -v`
# and the import make the build fail here, visibly, if a package ever stops
# providing them.
RUN apk add --no-cache rtl-sdr python3 py3-numpy \
    && command -v rtl_sdr && python3 -c "import numpy"

COPY iohc.py state.py main.py /app/
COPY run.sh /run-thermostat.sh
RUN chmod a+x /run-thermostat.sh

CMD [ "/run-thermostat.sh" ]
