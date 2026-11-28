"""Read-only field network status. Never changes host networking."""
from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import threading
import time

HOTSPOT_NETWORK = ipaddress.ip_network("10.77.0.0/24")
HOTSPOT_CONNECTION = "RealLines-Setup"


class NetworkStatusService:
    def __init__(self, runner=subprocess.run, clock=time.monotonic, cache_seconds=2.0):
        self.runner = runner
        self.clock = clock
        self.cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._cached = None
        self._cached_at = 0.0

    def _run(self, command):
        return self.runner(command, capture_output=True, text=True, timeout=1.0, check=True).stdout

    def _collect(self):
        if os.name != "posix":
            return {"available": False, "detail": "Linux network status is unavailable on this host",
                    "interfaces": [], "hotspot": {"active": False}, "conflicts": [], "engineering_urls": []}
        try:
            addresses = json.loads(self._run(["ip", "-j", "address", "show"]))
            device_rows = self._run([
                "nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"
            ]).splitlines()
        except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError) as exc:
            return {"available": False, "detail": f"Network status unavailable: {exc}",
                    "interfaces": [], "hotspot": {"active": False}, "conflicts": [], "engineering_urls": []}

        nm = {}
        for row in device_rows:
            fields = row.split(":", 3)
            if len(fields) == 4:
                nm[fields[0]] = {"type": fields[1], "state": fields[2], "connection": fields[3]}
        interfaces = []
        conflicts = []
        urls = []
        for item in addresses:
            name = item.get("ifname", "")
            meta = nm.get(name, {})
            values = []
            for address in item.get("addr_info", []):
                if address.get("family") != "inet" or address.get("scope") == "host":
                    continue
                cidr = f"{address.get('local')}/{address.get('prefixlen')}"
                values.append(cidr)
                try:
                    interface = ipaddress.ip_interface(cidr)
                    if meta.get("type") == "ethernet" and interface.network.overlaps(HOTSPOT_NETWORK):
                        conflicts.append(f"{name} {cidr} overlaps hotspot {HOTSPOT_NETWORK}")
                    urls.append(f"http://{interface.ip}:8080/engineering")
                except ValueError:
                    pass
            interfaces.append({
                "name": name,
                "type": meta.get("type", "unknown"),
                "link": meta.get("state", "connected" if "UP" in item.get("flags", []) else "disconnected"),
                "connection": meta.get("connection") or None,
                "addresses": values,
            })
        hotspot = next((entry for entry in interfaces
                        if entry["connection"] == HOTSPOT_CONNECTION), None)
        return {
            "available": True,
            "detail": "NetworkManager read-only status",
            "interfaces": interfaces,
            "hotspot": {"active": hotspot is not None, "ssid": HOTSPOT_CONNECTION,
                        "address": "10.77.0.1/24", "interface": hotspot["name"] if hotspot else None},
            "conflicts": conflicts,
            "engineering_urls": sorted(set(urls)),
        }

    def status(self):
        now = self.clock()
        with self._lock:
            if self._cached is not None and now - self._cached_at < self.cache_seconds:
                return self._cached
            self._cached = self._collect()
            self._cached_at = now
            return self._cached
