import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import parse_qsl, unquote, urlsplit
from uuid import UUID


class ConfigError(Exception):
    pass


def validate_host(value):
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        labels = value.removesuffix(".").split(".")
        if len(value) > 253 or not all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in labels
        ):
            raise ConfigError("Use a DNS name or IPv4 address in the VLESS link.") from None
        return None

    if ip.version != 4:
        raise ConfigError("The VLESS relay must use IPv4.")
    return ip


def parse_link(link):
    if not isinstance(link, str) or not link.startswith("vless://") or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 for char in link
    ):
        raise ConfigError("Set vless_url to a single VLESS share link.")
    try:
        parts = urlsplit(link)
        port = parts.port
        user = unquote(parts.username or "", errors="strict")
        identifier = str(UUID(user))
        if re.search(r"%(?![0-9A-Fa-f]{2})", parts.query):
            raise ValueError
        pairs = parse_qsl(
            parts.query, keep_blank_values=True, strict_parsing=True,
            errors="strict", max_num_fields=16,
        )
    except ValueError:
        raise ConfigError("Malformed VLESS address, UUID, port or query.") from None

    if (user.lower() != identifier or not parts.hostname or parts.password is not None
            or not port or parts.path not in ("", "/")):
        raise ConfigError("Use a UUID and an explicit relay host and port in the VLESS link.")
    options = dict(pairs)
    if len(options) != len(pairs):
        raise ConfigError("VLESS query options must be unique.")
    return identifier, parts.hostname, port, options


def build_stream(host, options):
    security = options.pop("security", None)
    if security not in {"tls", "reality"}:
        raise ConfigError("VLESS links require security=tls or security=reality.")
    transport = options.pop("type", "tcp")
    if transport not in {"tcp", "raw", "ws"}:
        raise ConfigError("Supported VLESS transports are TCP and WebSocket.")
    if options.pop("allowInsecure", "0") not in {"0", "false"}:
        raise ConfigError("VLESS links require peer verification.")

    server_name = options.pop("sni", "")
    if security == "reality" and not server_name:
        raise ConfigError("REALITY links require an explicit sni.")
    server_name = server_name or host
    validate_host(server_name)
    if server_name.removesuffix(".").lower() == "frommitm":
        raise ConfigError("Use a literal relay certificate name in the VLESS link.")
    if transport != "ws" and options.pop("headerType", "none") != "none":
        raise ConfigError("VLESS TCP links require a plain TCP transport.")
    if security == "reality":
        if transport == "ws":
            raise ConfigError("REALITY links require TCP.")
        return build_reality_stream(server_name, options)

    # Xray names its native Go TLS mode "unsafe". Certificate validation is enabled.
    tls = {"serverName": server_name, "fingerprint": "unsafe"}
    if "alpn" in options:
        protocols = options.pop("alpn").split(",")
        if any(protocol not in {"h2", "http/1.1"} for protocol in protocols):
            raise ConfigError("Unsupported VLESS ALPN value.")
        tls["alpn"] = protocols

    stream = {"network": "raw", "security": "tls", "tlsSettings": tls}
    if transport == "ws":
        path = options.pop("path", "/")
        if (not path.startswith("/") or path.startswith("//") or "#" in path
                or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in path)):
            raise ConfigError("Invalid WebSocket path in the VLESS link.")
        ws = {"path": path}
        ws_host = options.pop("host", "")
        if ws_host:
            validate_host(ws_host)
            ws["host"] = ws_host
        stream.update(network="ws", wsSettings=ws)
    return stream


def build_reality_stream(server_name, options):
    public_key = options.pop("pbk", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", public_key):
        raise ConfigError("REALITY links require a valid public key (pbk).")
    short_id = options.pop("sid", "")
    if not re.fullmatch(r"(?:[A-Fa-f0-9]{2}){0,8}", short_id):
        raise ConfigError("Invalid REALITY short ID (sid).")
    fingerprint = options.pop("fp", "")
    if not fingerprint:
        raise ConfigError("REALITY links require an explicit fp value.")
    return {
        "network": "raw",
        "security": "reality",
        "realitySettings": {
            "serverName": server_name,
            "password": public_key,
            "shortId": short_id,
            "fingerprint": fingerprint,
        },
    }


def render(contents, approved_address, approved_port):
    try:
        document = json.loads(contents)
    except (UnicodeDecodeError, json.JSONDecodeError):
        # Native Xray JSONC is validated by Xray itself.
        return contents
    if not isinstance(document, dict) or "vless_url" not in document:
        return contents
    if document.keys() != {"vless_url"}:
        raise ConfigError("Use a standalone vless_url field or a native Xray configuration.")

    identifier, host, port, options = parse_link(document["vless_url"])
    link_ip = validate_host(host)
    if port != approved_port or (link_ip is not None and link_ip != approved_address):
        raise ConfigError("The VLESS link must match the configured relay IP and port.")

    if options.pop("encryption", "none") != "none":
        raise ConfigError("VLESS links use encryption=none with TLS or REALITY.")
    flow = options.pop("flow", "")
    stream = build_stream(host, options)
    if flow and (stream["network"] != "raw" or flow != "xtls-rprx-vision"):
        raise ConfigError("The VLESS flow must be empty or xtls-rprx-vision with TCP.")
    if options:
        raise ConfigError("The VLESS link contains unsupported query options.")

    settings = {"address": str(approved_address), "port": port, "id": identifier, "encryption": "none"}
    if flow:
        settings["flow"] = flow
    config = {
        "log": {"loglevel": "warning"},
        "inbounds": [{"listen": "0.0.0.0", "port": 1080, "protocol": "http", "tag": "worker"}],
        "outbounds": [
            {"protocol": "blackhole", "tag": "blocked"},
            {"protocol": "vless", "tag": "approved-relay", "settings": settings, "streamSettings": stream},
        ],
        "routing": {"rules": [{"type": "field", "inboundTag": ["worker"], "outboundTag": "approved-relay"}]},
    }
    return json.dumps(config).encode()


def main(source, destination, relay_ip, relay_port):
    target = Path(destination)
    try:
        config = render(Path(source).read_bytes(), ipaddress.IPv4Address(relay_ip), int(relay_port))
        descriptor, name = tempfile.mkstemp(dir=target.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as file:
                file.write(config)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("Could not prepare the Xray configuration.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
