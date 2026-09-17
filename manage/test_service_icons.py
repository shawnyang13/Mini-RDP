import unittest
from unittest.mock import Mock

import frp_ui


class ServiceIconStateTests(unittest.TestCase):
    def ui(self):
        ui = frp_ui.FrpUi.__new__(frp_ui.FrpUi)
        ui.client_list = Mock()
        ui.local_hostname = "local"
        ui.local_proxy_names = {"local-RDP"}
        ui.local_display_name = "local-RDP"
        ui.config = {"files": {"shares": [{"name": "local-share"}]}}
        return ui

    def test_disappearing_remote_service_is_removed(self):
        ui = self.ui()
        ui.set_clients([{"name": "remote-SSH", "service": "SSH", "status": "online"}], False, {}, False)
        ui.set_clients([], False, {}, False)
        self.assertFalse(any(item["name"] == "remote-SSH" for item in ui.service_items))
        self.assertTrue(any(item["name"] == "local-RDP" for item in ui.service_items))

    def test_deleted_frps_placeholders_are_not_services(self):
        inventory = frp_ui.ClientInventory({"frps_dashboard": {"enabled": True}})
        inventory.dashboard_request = Mock(return_value=[])
        inventory.dashboard_clients = Mock(return_value=[
            {"name": "win-a-rdp", "status": "offline", "remote_port": None},
            {"name": "win-b-rdp", "status": "offline", "remote_port": None},
            {"name": "configured-RDP", "status": "offline", "remote_port": 63382},
        ])
        self.assertEqual([item["name"] for item in inventory.service_clients()], ["configured-RDP"])

    def test_files_are_independent_of_disconnected_rdp_and_respect_switch(self):
        ui = self.ui()
        clients = [{"name": "wfh-files-local-share", "service": "FILE", "status": "online"}]
        ui.set_clients(clients, False, {}, False)
        share = next(item for item in ui.service_items if item["service"] == "FILE")
        self.assertEqual(share["status"], "online")
        ui.config["files"]["auto_start"] = False
        ui.set_clients(clients, False, {}, False)
        share = next(item for item in ui.service_items if item["service"] == "FILE")
        self.assertEqual(share["status"], "disconnected")

    def test_file_transports_collapse_and_relay_online_is_connected(self):
        inventory = frp_ui.ClientInventory({"frps_dashboard": {"enabled": True}})
        inventory.dashboard_clients = Mock(return_value=[{"name": "remote-RDP", "status": "offline", "remote_port": 63380}])
        inventory.dashboard_request = Mock(side_effect=[
            {"proxies": [{"name": "wfh-files-remote-share-stcp", "status": "online"}]},
            {"proxies": [{"name": "wfh-files-remote-share-xtcp", "status": "offline"}]},
        ])
        clients = inventory.service_clients()
        self.assertEqual(len(clients), 2)
        self.assertEqual(clients[0]["status"], "offline")
        self.assertEqual(clients[1]["service"], "FILE")
        self.assertEqual(clients[1]["status"], "online")


if __name__ == "__main__":
    unittest.main()
