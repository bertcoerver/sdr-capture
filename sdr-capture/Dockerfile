ARG BUILD_FROM
FROM ${BUILD_FROM}

COPY run.sh /run-capture.sh
RUN chmod a+x /run-capture.sh

CMD [ "/run-capture.sh" ]
