FROM amazonlinux:2023

RUN dnf install -y \
    httpd \
    procps \
    less \
    tar \
    gzip \
    hostname \
    libxcrypt-compat \
    libnsl \
    && dnf clean all

RUN rm -f /etc/httpd/conf.modules.d/00-dav.conf

ARG OTEL_WEBSERVER_SDK_VERSION=v1.1.0
RUN curl -fSL https://github.com/open-telemetry/opentelemetry-cpp-contrib/releases/download/webserver/${OTEL_WEBSERVER_SDK_VERSION}/opentelemetry-webserver-sdk-x64-linux.tgz \
    -o /tmp/otel-webserver.tgz && \
    cd /opt && tar xzf /tmp/otel-webserver.tgz && \
    chmod -R a+rX /opt/opentelemetry-webserver-sdk && \
    cd /opt/opentelemetry-webserver-sdk && ./install.sh --ignore-permissions && \
    rm /tmp/otel-webserver.tgz

ENV LD_LIBRARY_PATH="/opt/opentelemetry-webserver-sdk/sdk_lib/lib"

EXPOSE 80

CMD ["httpd", "-DFOREGROUND"]
