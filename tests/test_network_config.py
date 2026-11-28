import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import reallines_network as network


class FakeRunner:
    def __init__(self):
        self.commands = []

    def run(self, command, *, check=True):
        self.commands.append(list(command))
        stdout = ""
        if command[:5] == ["nmcli", "-g", "GENERAL.CONNECTION", "device", "show"]:
            stdout = "Venue DHCP\n"
        elif command[:5] == ["nmcli", "-g", "connection.uuid", "connection", "show"]:
            stdout = "previous-uuid\n" if command[-1] == "Venue DHCP" else "candidate-uuid\n"
        return subprocess.CompletedProcess(command, 0, stdout, "")


class NetworkValidationTests(unittest.TestCase):
    def test_hotspot_profile_is_persistent_local_only_wpa2(self):
        profile = network.hotspot_profile("correct-horse", "wlan0")
        unit = network.hotspot_dhcp_unit("wlan0")
        self.assertIn("id=RealLines-Setup", profile)
        self.assertIn("uuid=f21793a7-8769-4c37-83d4-3eb624d6eaba", profile)
        self.assertIn("autoconnect=true", profile)
        self.assertIn("key-mgmt=wpa-psk", profile)
        self.assertIn("address1=10.77.0.1/24", profile)
        self.assertIn("method=manual", profile)
        self.assertIn("never-default=true", profile)
        self.assertIn("--interface=wlan0", unit)
        self.assertIn("--port=0", unit)
        self.assertIn("--dhcp-option=option:router", unit)
        self.assertNotIn("bridge", (profile + unit).lower())
        self.assertNotIn("masquerade", (profile + unit).lower())
        self.assertNotIn("eth0", unit)

    def test_invalid_password_and_interface_are_rejected(self):
        with self.assertRaisesRegex(network.NetworkConfigError, "8-63"):
            network.hotspot_profile("short")
        with self.assertRaisesRegex(network.NetworkConfigError, "Interface"):
            network.hotspot_dhcp_unit("wlan0; reboot")

    def test_dhcp_and_valid_static_ethernet(self):
        self.assertEqual(network.validate_ethernet()["method"], "auto")
        value = network.validate_ethernet("192.168.40.10/24", "192.168.40.1", ["1.1.1.1"])
        self.assertEqual(value, {"method": "manual", "address": "192.168.40.10/24",
                                 "gateway": "192.168.40.1", "dns": ["1.1.1.1"]})

    def test_invalid_ip_subnet_gateway_and_dns_are_rejected(self):
        cases = [
            (("not-an-ip", None, []), "Invalid static"),
            (("192.168.1.0/24", None, []), "network or broadcast"),
            (("192.168.1.10/24", "192.168.2.1", []), "inside the Ethernet subnet"),
            (("192.168.1.10/24", None, ["bad-dns"]), "Invalid DNS"),
            ((None, "192.168.1.1", []), "require a static"),
        ]
        for args, message in cases:
            with self.subTest(args=args), self.assertRaisesRegex(network.NetworkConfigError, message):
                network.validate_ethernet(*args)

    def test_hotspot_ethernet_subnet_conflict_is_rejected(self):
        for address in ("10.77.0.20/24", "10.77.0.2/25", "10.77.0.1/32"):
            with self.subTest(address=address), self.assertRaisesRegex(network.NetworkConfigError, "conflicts"):
                network.validate_ethernet(address)


class EthernetRollbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name) / "rollback.json"
        self.runner = FakeRunner()
        self.patches = [
            patch.object(network, "ROLLBACK_STATE", self.state),
            patch.object(network, "INSTALLED_HELPER", Path("/usr/local/sbin/reallines-network")),
            patch.object(network, "require_root"),
            patch.object(network, "require_network_manager"),
            patch.object(network.secrets, "token_hex", return_value="demo1234"),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_activation_records_previous_access_and_arms_rollback_first(self):
        result = network.apply_ethernet(network.validate_ethernet(), "eth0", self.runner)
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(saved["previous_uuid"], "previous-uuid")
        self.assertEqual(result["candidate_uuid"], "candidate-uuid")
        scheduled = next(i for i, cmd in enumerate(self.runner.commands) if cmd[0] == "systemd-run")
        activated = next(i for i, cmd in enumerate(self.runner.commands)
                         if cmd[:3] == ["nmcli", "connection", "up"] and cmd[3] == "candidate-uuid")
        self.assertLess(scheduled, activated)
        self.assertIn("120s", self.runner.commands[scheduled])

    def test_rollback_deletes_candidate_and_restores_previous_connection(self):
        network.apply_ethernet(network.validate_ethernet(), "eth0", self.runner)
        self.runner.commands.clear()
        network.rollback_ethernet("demo1234", self.runner)
        self.assertIn(["nmcli", "connection", "delete", "candidate-uuid"], self.runner.commands)
        self.assertIn(["nmcli", "connection", "up", "previous-uuid", "ifname", "eth0"], self.runner.commands)
        self.assertFalse(self.state.exists())

    def test_confirm_keeps_candidate_and_disables_old_autoconnect(self):
        network.apply_ethernet(network.validate_ethernet("192.168.40.10/24"), "eth0", self.runner)
        self.runner.commands.clear()
        network.confirm_ethernet("demo1234", self.runner)
        self.assertIn(["nmcli", "connection", "modify", "candidate-uuid",
                       "connection.autoconnect", "yes", "connection.autoconnect-priority", "50"],
                      self.runner.commands)
        self.assertIn(["nmcli", "connection", "modify", "previous-uuid",
                       "connection.autoconnect", "no"], self.runner.commands)
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
