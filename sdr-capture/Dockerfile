ARG BUILD_FROM
FROM ${BUILD_FROM}

# The base image has librtlsdr but not the rtl-sdr command-line tools.
# rtl_power (power mode) is one of them. `command -v` makes the build fail
# here, visibly, if the package ever stops shipping it.
RUN apk add --no-cache rtl-sdr && command -v rtl_power

COPY run.sh /run-capture.sh
RUN chmod a+x /run-capture.sh

CMD [ "/run-capture.sh" ]
