import json
import subprocess
import unittest
from unittest.mock import patch

from app.network_status import NetworkStatusService


class Runner:
    def __init__(self):
        self.calls = 0

    def __call__(self, command, **_kwargs):
        self.calls += 1
        if command[0] == "ip":
            value = [
                {"ifname": "wlan0", "flags": ["UP"], "addr_info": [
                    {"family": "inet", "local": "10.77.0.1", "prefixlen": 24, "scope": "global"}]},
                {"ifname": "eth0", "flags": ["UP"], "addr_info": [
                    {"family": "inet", "local": "10.77.0.50", "prefixlen": 24, "scope": "global"}]},
            ]
            return subprocess.CompletedProcess(command, 0, json.dumps(value), "")
        value = "wlan0:wifi:connected:RealLines-Setup\neth0:ethernet:connected:Venue LAN\n"
        return subprocess.CompletedProcess(command, 0, value, "")


class NetworkStatusTests(unittest.TestCase):
    def test_reports_addresses_links_hotspot_urls_and_conflict(self):
        runner = Runner()
        with patch("app.network_status.os.name", "posix"):
            result = NetworkStatusService(runner=runner, clock=lambda: 10).status()
        self.assertTrue(result["available"])
        self.assertTrue(result["hotspot"]["active"])
        self.assertEqual(result["hotspot"]["interface"], "wlan0")
        self.assertEqual(result["interfaces"][1]["connection"], "Venue LAN")
        self.assertIn("http://10.77.0.1:8080/engineering", result["engineering_urls"])
        self.assertEqual(len(result["conflicts"]), 1)

    def test_status_is_cached(self):
        runner = Runner()
        now = [10.0]
        with patch("app.network_status.os.name", "posix"):
            service = NetworkStatusService(runner=runner, clock=lambda: now[0], cache_seconds=2)
            service.status()
            service.status()
            self.assertEqual(runner.calls, 2)
            now[0] = 13
            service.status()
            self.assertEqual(runner.calls, 4)

    def test_non_linux_host_is_read_only_unavailable(self):
        with patch("app.network_status.os.name", "nt"):
            result = NetworkStatusService().status()
        self.assertFalse(result["available"])
        self.assertEqual(result["interfaces"], [])


if __name__ == "__main__":
    unittest.main()
