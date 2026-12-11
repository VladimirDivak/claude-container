ARG DEBIAN_IMAGE=debian:trixie-20261123-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

FROM ${DEBIAN_IMAGE} AS xray-release
ARG XRAY_VERSION=26.11.9

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /tmp/xray-release
RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
        amd64) asset=Xray-linux-64.zip; checksum=b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82 ;; \
        arm64) asset=Xray-linux-arm64-v8a.zip; checksum=64ed6858982a7f5eb85d88b811089063bd4f17561f4c8f44e0f1dc8e6f6430be ;; \
        *) echo 'Xray requires an amd64 or arm64 gateway image.' >&2; exit 1 ;; \
    esac; \
    curl --fail --silent --show-error --location --proto '=https' --retry 3 \
        --connect-timeout 15 --max-time 180 \
        --output "$asset" "https://github.com/XTLS/Xray-core/releases/download/v$XRAY_VERSION/$asset"; \
    printf '%s  %s\n' "$checksum" "$asset" | sha256sum --check --strict; \
    unzip -q "$asset" xray geoip.dat geosite.dat LICENSE; \
    printf 'Xray-core source for v%s is available at https://github.com/XTLS/Xray-core/tree/v%s\n' \
        "$XRAY_VERSION" "$XRAY_VERSION" > SOURCE; \
    chmod 0755 xray

FROM ${DEBIAN_IMAGE}

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates curl iproute2 nftables python3 socat util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --user-group --no-log-init --shell /usr/sbin/nologin xray \
    && mkdir -p /run/xray

COPY --from=xray-release /tmp/xray-release/xray /usr/local/bin/xray
COPY --from=xray-release /tmp/xray-release/geoip.dat /tmp/xray-release/geosite.dat /usr/local/share/xray/
COPY --from=xray-release /tmp/xray-release/LICENSE /tmp/xray-release/SOURCE /usr/share/doc/xray-core/
COPY --chmod=0755 entrypoint /usr/local/bin/xray-gateway
COPY render-config.py /usr/local/lib/agent-workspace/render-config.py

ENV XRAY_LOCATION_ASSET=/usr/local/share/xray
ENTRYPOINT ["/usr/local/bin/xray-gateway"]
