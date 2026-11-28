#!/usr/bin/env python3
"""Configure an isolated RealLines hotspot and rollback-safe Ethernet via NetworkManager."""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

HOTSPOT_NAME = "RealLines-Setup"
HOTSPOT_ADDRESS = "10.77.0.1/24"
HOTSPOT_NETWORK = ipaddress.ip_network("10.77.0.0/24")
HOTSPOT_UUID = "f21793a7-8769-4c37-83d4-3eb624d6eaba"
HOTSPOT_PROFILE = Path("/etc/NetworkManager/system-connections/RealLines-Setup.nmconnection")
DHCP_UNIT = Path("/etc/systemd/system/kairix-reallines-hotspot-dhcp.service")
INSTALLED_HELPER = Path("/usr/local/sbin/reallines-network")
ROLLBACK_STATE = Path("/run/kairix-reallines-network-rollback.json")
ROLLBACK_SECONDS = 120


class NetworkConfigError(RuntimeError):
    pass


def safe_interface(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", value or ""):
        raise NetworkConfigError("Interface name is invalid")
    return value


def validate_password(value: str) -> str:
    if not 8 <= len(value) <= 63 or any(ord(char) < 32 or ord(char) > 126 for char in value):
        raise NetworkConfigError("WPA2 password must contain 8-63 printable ASCII characters")
    return value


def validate_ethernet(address=None, gateway=None, dns=()):
    if not address:
        if gateway or dns:
            raise NetworkConfigError("Gateway and DNS overrides require a static Ethernet address")
        return {"method": "auto", "address": None, "gateway": None, "dns": []}
    try:
        interface = ipaddress.ip_interface(address)
    except ValueError as exc:
        raise NetworkConfigError(f"Invalid static address/subnet: {address}") from exc
    if interface.version != 4:
        raise NetworkConfigError("Only IPv4 Ethernet configuration is supported")
    if interface.network.overlaps(HOTSPOT_NETWORK):
        raise NetworkConfigError(f"Ethernet subnet conflicts with hotspot {HOTSPOT_NETWORK}")
    if interface.ip in (interface.network.network_address, interface.network.broadcast_address):
        raise NetworkConfigError("Static address cannot be the subnet network or broadcast address")
    gateway_value = None
    if gateway:
        try:
            gateway_value = ipaddress.ip_address(gateway)
        except ValueError as exc:
            raise NetworkConfigError(f"Invalid gateway: {gateway}") from exc
        if gateway_value.version != 4 or gateway_value not in interface.network or gateway_value == interface.ip:
            raise NetworkConfigError("Gateway must be another IPv4 address inside the Ethernet subnet")
    dns_values = []
    for value in dns or ():
        try:
            parsed = ipaddress.ip_address(value)
        except ValueError as exc:
            raise NetworkConfigError(f"Invalid DNS address: {value}") from exc
        if parsed.version != 4:
            raise NetworkConfigError("Only IPv4 DNS addresses are supported")
        dns_values.append(str(parsed))
    return {"method": "manual", "address": str(interface),
            "gateway": str(gateway_value) if gateway_value else None, "dns": dns_values}


def hotspot_profile(password: str, interface="wlan0") -> str:
    safe_interface(interface)
    validate_password(password)
    return f"""[connection]
id={HOTSPOT_NAME}
uuid={HOTSPOT_UUID}
type=wifi
interface-name={interface}
autoconnect=true
autoconnect-priority=100

[wifi]
mode=ap
band=bg
ssid={HOTSPOT_NAME}

[wifi-security]
key-mgmt=wpa-psk
psk={password}

[ipv4]
address1={HOTSPOT_ADDRESS}
method=manual
never-default=true
may-fail=false

[ipv6]
method=disabled
"""


def hotspot_dhcp_unit(interface="wlan0") -> str:
    safe_interface(interface)
    return f"""[Unit]
Description=Kairix RealLines isolated setup-hotspot DHCP
After=NetworkManager.service
Requires=NetworkManager.service

[Service]
Type=simple
ExecStartPre=/usr/bin/nmcli connection up {HOTSPOT_NAME} ifname {interface}
ExecStart=/usr/sbin/dnsmasq --keep-in-foreground --interface={interface} --bind-dynamic --port=0 --dhcp-authoritative --dhcp-range=10.77.0.20,10.77.0.200,255.255.255.0,12h --dhcp-option=option:router --dhcp-option=option:dns-server
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
"""


class Runner:
    def run(self, command, *, check=True):
        return subprocess.run(command, check=check, text=True, capture_output=True)


def require_root():
    if os.name != "posix" or os.geteuid() != 0:
        raise NetworkConfigError("Run this command with sudo on the Raspberry Pi")


def atomic_write(path: Path, content: str, mode: int):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def require_network_manager(runner: Runner):
    if not shutil.which("nmcli"):
        raise NetworkConfigError("NetworkManager is required (nmcli was not found)")
    result = runner.run(["systemctl", "is-active", "NetworkManager.service"], check=False)
    if result.returncode != 0:
        raise NetworkConfigError("NetworkManager.service is not active; do not install a competing network manager")


def ssh_uses_interface(runner: Runner, interface: str) -> bool:
    connection = os.getenv("SSH_CONNECTION", "").split()
    if not connection:
        return False
    route = runner.run(["ip", "route", "get", connection[0]], check=False).stdout
    return bool(re.search(rf"\bdev\s+{re.escape(interface)}\b", route))


def install_hotspot(password: str, interface: str, runner: Runner, allow_wifi_ssh=False):
    require_root()
    require_network_manager(runner)
    safe_interface(interface)
    if not shutil.which("dnsmasq"):
        raise NetworkConfigError("dnsmasq-base is required: sudo apt-get install dnsmasq-base")
    if ssh_uses_interface(runner, interface) and not allow_wifi_ssh:
        raise NetworkConfigError(
            f"Current SSH route uses {interface}; reconnect over Ethernet or repeat with --allow-wifi-ssh-disconnect"
        )
    atomic_write(HOTSPOT_PROFILE, hotspot_profile(password, interface), 0o600)
    atomic_write(DHCP_UNIT, hotspot_dhcp_unit(interface), 0o644)
    shutil.copy2(Path(__file__).resolve(), INSTALLED_HELPER)
    os.chmod(INSTALLED_HELPER, 0o755)
    runner.run(["nmcli", "connection", "reload"])
    runner.run(["systemctl", "daemon-reload"])
    runner.run(["systemctl", "enable", "--now", DHCP_UNIT.name])


def remove_hotspot(interface: str, runner: Runner, allow_wifi_ssh=False):
    require_root()
    if ssh_uses_interface(runner, interface) and not allow_wifi_ssh:
        raise NetworkConfigError(
            f"Current SSH route uses {interface}; removal would disconnect it. Use Ethernet or confirm explicitly."
        )
    runner.run(["systemctl", "disable", "--now", DHCP_UNIT.name], check=False)
    runner.run(["nmcli", "connection", "down", HOTSPOT_NAME], check=False)
    DHCP_UNIT.unlink(missing_ok=True)
    HOTSPOT_PROFILE.unlink(missing_ok=True)
    runner.run(["systemctl", "daemon-reload"])
    runner.run(["nmcli", "connection", "reload"], check=False)


def _connection_uuid(runner: Runner, name: str):
    if not name or name == "--":
        return None
    result = runner.run(["nmcli", "-g", "connection.uuid", "connection", "show", name], check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def apply_ethernet(settings, interface: str, runner: Runner):
    require_root()
    require_network_manager(runner)
    safe_interface(interface)
    if ROLLBACK_STATE.exists():
        raise NetworkConfigError("Another Ethernet change is awaiting confirmation or rollback")
    current = runner.run(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", interface], check=False)
    previous_name = current.stdout.strip() if current.returncode == 0 else None
    previous_uuid = _connection_uuid(runner, previous_name)
    token = secrets.token_hex(8)
    candidate_name = f"RealLines-Ethernet-{token}"
    add = ["nmcli", "connection", "add", "type", "ethernet", "ifname", interface,
           "con-name", candidate_name, "connection.autoconnect", "no",
           "ipv4.method", settings["method"]]
    runner.run(add)
    candidate_uuid = _connection_uuid(runner, candidate_name)
    if not candidate_uuid:
        raise NetworkConfigError("NetworkManager did not return the candidate connection UUID")
    modify = ["nmcli", "connection", "modify", candidate_uuid, "ipv4.never-default", "no"]
    if settings["method"] == "manual":
        modify += ["ipv4.addresses", settings["address"]]
        if settings["gateway"]:
            modify += ["ipv4.gateway", settings["gateway"]]
        if settings["dns"]:
            modify += ["ipv4.dns", ",".join(settings["dns"]), "ipv4.ignore-auto-dns", "yes"]
    runner.run(modify)
    state = {"token": token, "interface": interface, "candidate_uuid": candidate_uuid,
             "candidate_name": candidate_name, "previous_uuid": previous_uuid,
             "previous_name": previous_name, "settings": settings}
    atomic_write(ROLLBACK_STATE, json.dumps(state, indent=2) + "\n", 0o600)
    unit = f"kairix-network-rollback-{token}"
    helper = INSTALLED_HELPER if INSTALLED_HELPER.exists() else Path(__file__).resolve()
    try:
        runner.run(["systemd-run", "--unit", unit, "--on-active", f"{ROLLBACK_SECONDS}s",
                    sys.executable, str(helper), "ethernet", "rollback", token])
        runner.run(["nmcli", "connection", "up", candidate_uuid, "ifname", interface])
    except Exception:
        rollback_ethernet(token, runner)
        raise
    return state


def _load_rollback(token: str):
    if not ROLLBACK_STATE.exists():
        raise NetworkConfigError("No Ethernet change is awaiting confirmation")
    state = json.loads(ROLLBACK_STATE.read_text(encoding="utf-8"))
    if not secrets.compare_digest(str(state.get("token", "")), token):
        raise NetworkConfigError("Ethernet rollback token does not match")
    return state


def _stop_rollback_timer(state, runner: Runner):
    unit = f"kairix-network-rollback-{state['token']}"
    runner.run(["systemctl", "stop", unit + ".timer"], check=False)
    runner.run(["systemctl", "stop", unit + ".service"], check=False)


def confirm_ethernet(token: str, runner: Runner):
    require_root()
    state = _load_rollback(token)
    _stop_rollback_timer(state, runner)
    runner.run(["nmcli", "connection", "modify", state["candidate_uuid"],
                "connection.autoconnect", "yes", "connection.autoconnect-priority", "50"])
    if state.get("previous_uuid") and state["previous_uuid"] != state["candidate_uuid"]:
        runner.run(["nmcli", "connection", "modify", state["previous_uuid"],
                    "connection.autoconnect", "no"])
    ROLLBACK_STATE.unlink(missing_ok=True)


def rollback_ethernet(token: str, runner: Runner):
    require_root()
    state = _load_rollback(token)
    _stop_rollback_timer(state, runner)
    runner.run(["nmcli", "connection", "down", state["candidate_uuid"]], check=False)
    runner.run(["nmcli", "connection", "delete", state["candidate_uuid"]], check=False)
    if state.get("previous_uuid"):
        runner.run(["nmcli", "connection", "up", state["previous_uuid"],
                    "ifname", state["interface"]], check=False)
    else:
        runner.run(["nmcli", "device", "connect", state["interface"]], check=False)
    ROLLBACK_STATE.unlink(missing_ok=True)


def show_hotspot():
    if not HOTSPOT_PROFILE.exists():
        print("RealLines hotspot is not installed")
        return
    values = {}
    for line in HOTSPOT_PROFILE.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    print(f"SSID: {HOTSPOT_NAME}")
    print(f"Password: {values.get('psk', '<unavailable>')}")
    print(f"Address: {HOTSPOT_ADDRESS}")
    print("Engineering: http://10.77.0.1:8080/engineering")
    print("Internet forwarding: disabled (local setup network only)")


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="group", required=True)
    hotspot = commands.add_parser("hotspot")
    hotspot_commands = hotspot.add_subparsers(dest="action", required=True)
    install = hotspot_commands.add_parser("install")
    install.add_argument("--password")
    install.add_argument("--interface", default="wlan0")
    install.add_argument("--allow-wifi-ssh-disconnect", action="store_true")
    remove = hotspot_commands.add_parser("remove")
    remove.add_argument("--interface", default="wlan0")
    remove.add_argument("--allow-wifi-ssh-disconnect", action="store_true")
    hotspot_commands.add_parser("show")

    ethernet = commands.add_parser("ethernet")
    ethernet_commands = ethernet.add_subparsers(dest="action", required=True)
    apply = ethernet_commands.add_parser("apply")
    apply.add_argument("--interface", default="eth0")
    apply.add_argument("--address", help="Static address with prefix, for example 192.168.20.10/24; omit for DHCP")
    apply.add_argument("--gateway")
    apply.add_argument("--dns", action="append", default=[])
    apply.add_argument("--yes", action="store_true", help="Acknowledge the disruptive change warning")
    for action in ("confirm", "rollback"):
        command = ethernet_commands.add_parser(action)
        command.add_argument("token")
    return root


def main(argv=None, runner=None):
    args = parser().parse_args(argv)
    runner = runner or Runner()
    try:
        if args.group == "hotspot" and args.action == "install":
            password = args.password or getpass.getpass("RealLines-Setup WPA2 password: ")
            install_hotspot(password, args.interface, runner, args.allow_wifi_ssh_disconnect)
            show_hotspot()
        elif args.group == "hotspot" and args.action == "remove":
            remove_hotspot(args.interface, runner, args.allow_wifi_ssh_disconnect)
        elif args.group == "hotspot":
            show_hotspot()
        elif args.action == "apply":
            if not args.yes:
                raise NetworkConfigError(
                    "Ethernet activation can interrupt SSH. Re-run with --yes to arm a two-minute automatic rollback."
                )
            settings = validate_ethernet(args.address, args.gateway, args.dns)
            state = apply_ethernet(settings, args.interface, runner)
            print("Ethernet candidate is active. Confirm from a working connection within two minutes:")
            print(f"  sudo reallines-network ethernet confirm {state['token']}")
        elif args.action == "confirm":
            confirm_ethernet(args.token, runner)
            print("Ethernet configuration confirmed and persistent")
        else:
            rollback_ethernet(args.token, runner)
            print("Previous Ethernet configuration restored")
        return 0
    except NetworkConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
