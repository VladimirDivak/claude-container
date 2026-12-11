import argparse
from getpass import getpass, GetPassWarning
import ipaddress
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import warnings
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


ROOT = Path(__file__).resolve().parents[1]
RENDERER = runpy.run_path(str(ROOT / "images/gateway/render-config.py"))
DEFAULT_HEALTH_URL = "https://example.com/"


def prompt(label, default=None):
    suffix = f" [{default}]" if default else ""
    return input(f"{label}{suffix}: ").strip() or default


def read_vless_link():
    label = "VLESS link (hidden): "
    if os.name != "nt":
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            return getpass(label).strip()

    from ctypes import byref, windll
    from ctypes.wintypes import DWORD, HANDLE
    from msvcrt import get_osfhandle

    console = windll.kernel32
    stdin_handle = HANDLE(get_osfhandle(sys.stdin.fileno()))
    original = DWORD()
    if not console.GetConsoleMode(stdin_handle, byref(original)):
        raise ValueError("Use Windows Terminal, PowerShell, or WSL2 for hidden input.")
    enable_line_input = 0x0002
    enable_echo_input = 0x0004
    hidden = DWORD((original.value | enable_line_input) & ~enable_echo_input)
    if not console.SetConsoleMode(stdin_handle, hidden):
        raise ValueError("The Windows console could not hide the link input.")
    try:
        print(label, end="", flush=True)
        line = sys.stdin.readline()
        if not line:
            raise EOFError
        return line.strip()
    finally:
        console.SetConsoleMode(stdin_handle, original)
        print()


def project_directory(value):
    workspace = Path(value).expanduser().resolve(strict=True)
    if not workspace.is_dir():
        raise ValueError("Choose an existing project directory.")
    if workspace == workspace.parent or Path.home().resolve().is_relative_to(workspace):
        raise ValueError("Choose a project directory outside the host root or home mount.")
    return workspace


def relay_settings(link, request_ip):
    _, host, port, _ = RENDERER["parse_link"](link)
    link_ip = RENDERER["validate_host"](host)
    try:
        address = ipaddress.IPv4Address(request_ip(str(link_ip) if link_ip else None) or "")
    except ValueError:
        raise ValueError("Enter a public IPv4 address for the relay.") from None
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise ValueError("Enter a public IPv4 address for the relay.")
    source = json.dumps({"vless_url": link}).encode()
    RENDERER["render"](source, address, port)
    return str(address), str(port), source


def health_url(value):
    url = urlsplit(value)
    if url.port == 0:
        raise ValueError("Enter a valid HTTPS port.")
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or any(character.isspace() for character in value)):
        raise ValueError("Enter an HTTPS health URL without credentials.")
    return value


def display_timezone(value):
    if value != "Etc/UTC":
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise ValueError("Enter an installed IANA time zone, or use Etc/UTC.") from None
    if value.startswith(("posix/", "right/")) or value in {"localtime", "posixrules"}:
        raise ValueError("Enter an installed IANA time zone, or use Etc/UTC.")
    return value


def image_settings():
    mode = prompt("Image source (build or pull)", "build").lower()
    if mode == "build":
        return {}
    if mode != "pull":
        raise ValueError("Choose build or pull for the image source.")
    settings = {}
    for key, label in (("CLAUDE_WORKER_IMAGE", "Claude worker image"), ("XRAY_GATEWAY_IMAGE", "Xray gateway image")):
        reference = prompt(label)
        if not reference or reference.startswith("-") or "://" in reference or any(c.isspace() for c in reference):
            raise ValueError("Enter a Docker image reference such as ghcr.io/owner/image:version.")
        settings[key] = reference
    return settings


def dotenv_line(name, value):
    if "\n" in value or "\r" in value or "\x00" in value:
        raise ValueError("A setting contains a line break or NUL character.")
    return name + "='" + value.replace("'", "\\'") + "'\n"


def create_settings(env_file, private_root, workspace, values, source):
    private_root = private_root.resolve()
    if private_root.is_relative_to(workspace):
        raise ValueError("The VLESS file must be outside the mounted project directory.")
    if os.name == "nt" and sys.version_info < (3, 13):
        raise ValueError("Use Python 3.13 or newer on Windows, or run the bootstrap in WSL2.")
    private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    secret_dir = Path(tempfile.mkdtemp(prefix="relay-", dir=private_root))
    secret_file = secret_dir / "vless.json"
    temporary_env = None
    try:
        if os.name == "posix" and stat.S_IMODE(secret_dir.stat().st_mode) != 0o700:
            raise ValueError("Store the VLESS file on a filesystem that supports private directories.")
        with secret_file.open("xb") as file:
            file.write(source + b"\n")
        if os.name == "posix":
            secret_file.chmod(0o600)
        settings = {**values, "XRAY_CONFIG": secret_file.as_posix()}
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", prefix=".env.", suffix=".tmp",
            dir=env_file.parent, delete=False,
        ) as file:
            temporary_env = Path(file.name)
            for key, value in settings.items():
                file.write(dotenv_line(key, value))
        # Publish the complete file without replacing a concurrently created .env.
        os.link(temporary_env, env_file)
    except (OSError, ValueError, KeyboardInterrupt):
        secret_file.unlink(missing_ok=True)
        secret_dir.rmdir()
        raise
    finally:
        if temporary_env is not None:
            temporary_env.unlink()


def configure(env_file):
    if not sys.stdin.isatty():
        raise ValueError("Initial setup needs an interactive terminal to hide the VLESS link.")
    home = Path.home().resolve()
    cwd = Path.cwd().resolve()
    default_workspace = str(cwd) if cwd != cwd.parent and not home.is_relative_to(cwd) else None
    directory = prompt("Project folder on this host", default_workspace)
    if not directory:
        raise ValueError("Choose an existing project directory.")
    workspace = project_directory(directory)
    link = read_vless_link()
    address, port, source = relay_settings(link, lambda default: prompt("Relay IPv4", default))
    print(f"Using relay port {port} from the link.")
    values = {
        "WORKSPACE_DIR": workspace.as_posix(),
        "XRAY_RELAY_IP": address,
        "XRAY_RELAY_PORT": port,
        "XRAY_HEALTH_URL": health_url(prompt("HTTPS health URL", DEFAULT_HEALTH_URL)),
        "REGION_MODE": "manual",
        "REGION_TZ": display_timezone(prompt("Display time zone", "Etc/UTC")),
    }
    values.update(image_settings())
    if os.name == "posix" and os.getuid() != 0 and os.getgid() != 0:
        values.update(DEVELOPER_UID=str(os.getuid()), DEVELOPER_GID=str(os.getgid()))
    create_settings(env_file, home / ".claude-workspace", workspace, values, source)
    print("Saved .env and a private VLESS input file.")


def main():
    parser = argparse.ArgumentParser(description="Set up and start the Claude Code workspace.")
    parser.add_argument("--setup-only", action="store_true", help="Save settings without starting Docker.")
    args = parser.parse_args()
    env_file = ROOT / ".env"
    try:
        if not env_file.is_file():
            configure(env_file)
        else:
            print("Using the existing .env.")
    except RENDERER["ConfigError"] as error:
        sys.exit(f"Setup failed: {error}")
    except (GetPassWarning, EOFError, KeyboardInterrupt):
        sys.exit("Setup cancelled. Run it in a terminal that supports hidden input.")
    except (OSError, ValueError) as error:
        sys.exit(f"Setup failed: {error}")
    if args.setup_only:
        return 0

    compose = ["docker", "compose", "--env-file", str(env_file), "-f", "compose.yaml", "-f", "compose.gateway.yaml"]
    # The settings chosen in the wizard take precedence over stale exports from a manual launch.
    env = os.environ.copy()
    for key in ("WORKSPACE_DIR", "XRAY_CONFIG", "XRAY_RELAY_IP", "XRAY_RELAY_PORT", "XRAY_HEALTH_URL",
                "REGION_MODE", "REGION_TZ", "CLAUDE_WORKER_IMAGE", "XRAY_GATEWAY_IMAGE"):
        env.pop(key, None)
    try:
        model = subprocess.run([*compose, "config", "--format", "json"], cwd=ROOT, env=env, stdout=subprocess.PIPE)
        if model.returncode:
            return model.returncode
        services = json.loads(model.stdout)["services"]
        worker_image = services["claude-worker"].get("image")
        gateway_image = services["xray-gateway"].get("image")
        if bool(worker_image) != bool(gateway_image):
            sys.exit("Set both CLAUDE_WORKER_IMAGE and XRAY_GATEWAY_IMAGE in .env, or leave both unset to build locally.")
        image_args = ["--build"]
        if worker_image:
            compose.extend(["-f", "compose.registry.yaml"])
            image_args = ["--no-build", "--pull", "missing"]
        result = subprocess.run([*compose, "up", *image_args, "--wait", "--wait-timeout", "60"], cwd=ROOT, env=env)
    except FileNotFoundError:
        sys.exit("Docker Compose is required. The local setup has been saved.")
    if result.returncode:
        return result.returncode

    print("From the repository directory, open Claude Code with:")
    print("  docker compose -f compose.yaml -f compose.gateway.yaml exec claude-worker region-init run claude")
    try:
        status = subprocess.run(
            [*compose, "exec", "-T", "claude-worker", "claude", "auth", "status"],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        if status.returncode:
            print("If you need to sign in, use /login in Claude Code.")
    except subprocess.TimeoutExpired:
        print("Claude Code authentication status timed out. If needed, sign in with /login.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
