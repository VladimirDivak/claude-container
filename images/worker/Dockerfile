ARG DEBIAN_IMAGE=debian:trixie-20261123-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

FROM ${DEBIAN_IMAGE} AS claude-release
ARG CLAUDE_CODE_VERSION=2.1.341

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gpg gpgv jq \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /tmp/claude-release
RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
        amd64) platform=linux-x64 ;; \
        arm64) platform=linux-arm64 ;; \
        *) echo 'Claude Code requires an amd64 or arm64 worker image.' >&2; exit 1 ;; \
    esac; \
    release="https://downloads.claude.ai/claude-code-releases/$CLAUDE_CODE_VERSION"; \
    fetch() { curl --fail --silent --show-error --location --proto '=https' \
        --retry 3 --connect-timeout 15 --max-time 300 --output "$2" "$1"; }; \
    fetch https://downloads.claude.ai/keys/claude-code.asc claude-release.asc; \
    gpg --batch --with-colons --show-keys claude-release.asc > key-info; \
    fingerprint=$(awk -F: '$1 == "pub" { primary=1 } $1 == "fpr" && primary { print $10; primary=0 }' key-info); \
    if [ "$fingerprint" != '31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE' ]; then \
        echo 'Unexpected Anthropic release signing key.' >&2; exit 1; \
    fi; \
    gpg --batch --dearmor --output /tmp/claude-release/claude-release.gpg claude-release.asc; \
    fetch "$release/manifest.json" manifest.json; \
    fetch "$release/manifest.json.sig" manifest.json.sig; \
    gpgv --keyring /tmp/claude-release/claude-release.gpg manifest.json.sig manifest.json; \
    checksum=$(jq -er --arg platform "$platform" \
        '.platforms[$platform].checksum | strings | select(test("^[a-f0-9]{64}$"))' manifest.json); \
    fetch "$release/$platform/claude" claude; \
    printf '%s  claude\n' "$checksum" | sha256sum --check --strict; \
    chmod 0755 claude

FROM ${DEBIAN_IMAGE}
ARG DEVELOPER_UID=1000
ARG DEVELOPER_GID=1000
ARG REGION_LOCALES

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates curl git jq locales tzdata util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && printf '%s\n' 'en_US.UTF-8 UTF-8' 'en_GB.UTF-8 UTF-8' > /etc/locale.gen \
    && (set -f; for regional_locale in $REGION_LOCALES; do \
        if ! grep -Fxq -- "$regional_locale UTF-8" /usr/share/i18n/SUPPORTED; then \
            echo 'REGION_LOCALES contains an unsupported UTF-8 locale.' >&2; exit 1; \
        fi; \
        printf '%s UTF-8\n' "$regional_locale" >> /etc/locale.gen; \
    done) \
    && locale-gen \
    && test "$DEVELOPER_UID" -gt 0 \
    && test "$DEVELOPER_GID" -gt 0 \
    && (getent group "$DEVELOPER_GID" >/dev/null || groupadd --gid "$DEVELOPER_GID" developer) \
    && useradd --uid "$DEVELOPER_UID" --gid "$DEVELOPER_GID" --create-home --no-log-init --shell /bin/bash developer \
    && install -d -o developer -g "$DEVELOPER_GID" -m 0700 /home/developer/.claude \
    && install -d -o developer -g "$DEVELOPER_GID" -m 0700 /var/lib/claude-region \
    && install -d -o developer -g "$DEVELOPER_GID" -m 0755 /workspace

COPY --from=claude-release /tmp/claude-release/claude /usr/local/bin/claude
COPY --from=region-scripts --chmod=0755 /region-init /usr/local/bin/region-init

ENV HOME=/home/developer \
    CLAUDE_CONFIG_DIR=/home/developer/.claude \
    DISABLE_UPDATES=1 \
    TZ=Etc/UTC \
    LANG=en_US.UTF-8 \
    LANGUAGE=en_US:en \
    LC_MESSAGES=en_US.UTF-8 \
    LC_NUMERIC=en_US.UTF-8 \
    LC_COLLATE=C

USER developer
WORKDIR /workspace
ENTRYPOINT ["region-init", "run"]
CMD ["bash"]
