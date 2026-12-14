import unittest
from unittest.mock import Mock, patch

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
        self.assertFalse(any(item["name"] == "local-RDP" for item in ui.service_items))

    def test_own_machine_services_are_never_listed(self):
        ui = self.ui()
        ui.config["extra_proxies"] = [{"name": "auto", "service": "SSH"}]
        clients = [
            {"name": "local-RDP", "service": "RDP", "status": "online", "rdp_verified": True},
            {"name": "Local-SSH", "hostname": "LOCAL", "service": "SSH", "status": "online"},
            {"name": "wfh-files-local-share", "service": "FILE", "status": "online"},
            {"name": "remote-RDP", "hostname": "remote", "service": "RDP", "status": "online", "rdp_verified": True},
            {"name": "remote-SSH", "hostname": "remote", "service": "SSH", "status": "online"},
            {"name": "wfh-files-remote-share", "hostname": "remote", "service": "FILE", "status": "online"},
        ]
        ui.set_clients(clients, True, {"name": "local-RDP", "rdp_available": True, "remote_port": 63380}, True)
        self.assertEqual(sorted(item["name"] for item in ui.service_items),
                         ["remote-RDP", "remote-SSH", "wfh-files-remote-share"])

    def test_deleted_frps_placeholders_are_not_services(self):
        inventory = frp_ui.ClientInventory({"frps_dashboard": {"enabled": True}})
        inventory.dashboard_request = Mock(return_value=[])
        inventory.dashboard_clients = Mock(return_value=[
            {"name": "win-a-rdp", "status": "offline", "remote_port": None},
            {"name": "win-b-rdp", "status": "offline", "remote_port": None},
            {"name": "configured-RDP", "status": "offline", "remote_port": 63382},
        ])
        self.assertEqual(inventory.service_clients(), [])

    def test_remote_files_are_independent_of_disconnected_local_rdp(self):
        ui = self.ui()
        clients = [{"name": "wfh-files-remote-share", "hostname": "remote", "service": "FILE", "status": "online"}]
        ui.set_clients(clients, False, {}, False)
        share = next(item for item in ui.service_items if item["service"] == "FILE")
        self.assertEqual(share["status"], "online")

    def test_file_transports_collapse_and_relay_online_is_connected(self):
        inventory = frp_ui.ClientInventory({"frps_dashboard": {"enabled": True}})
        inventory.dashboard_clients = Mock(return_value=[{"name": "remote-RDP", "status": "offline", "remote_port": 63380}])
        inventory.dashboard_request = Mock(side_effect=[
            {"proxies": [{"name": "wfh-files-remote-share-stcp", "status": "online"}]},
            {"proxies": [{"name": "wfh-files-remote-share-xtcp", "status": "offline"}]},
        ])
        clients = inventory.service_clients()
        self.assertEqual(len(clients), 1)
        self.assertEqual(clients[0]["service"], "FILE")
        self.assertEqual(clients[0]["status"], "online")

    def test_online_frp_without_rdp_response_is_not_a_client(self):
        inventory = frp_ui.ClientInventory({'remote_server': {'public_ip': 'server.test'}})
        inventory.dashboard_clients = Mock(return_value=[
            {'name': 'win-a-rdp', 'service': 'RDP', 'status': 'online', 'remote_port': 63389},
            {'name': 'real-RDP', 'service': 'RDP', 'status': 'online', 'remote_port': 63380},
            {'name': 'real-SSH', 'service': 'SSH', 'status': 'online', 'remote_port': 6000},
        ])
        with patch('frp_ui.rdp_available', side_effect=lambda host, port: port == 63380), \
                patch('frp_ui.ssh_reachable', return_value=True):
            clients = inventory.service_clients()
        self.assertEqual([item['name'] for item in clients], ['real-RDP', 'real-SSH'])
        self.assertTrue(clients[0]['rdp_verified'])

    def test_registered_ssh_without_banner_is_marked_no_response(self):
        inventory = frp_ui.ClientInventory({'remote_server': {'public_ip': 'server.test'}})
        inventory.dashboard_clients = Mock(return_value=[
            {'name': 'up-SSH', 'service': 'SSH', 'status': 'online', 'remote_port': 6001},
            {'name': 'down-SSH', 'service': 'SSH', 'status': 'online', 'remote_port': 6000},
        ])
        with patch('frp_ui.ssh_reachable', side_effect=lambda host, port: port == 6001):
            clients = {item['name']: item for item in inventory.service_clients()}
        self.assertEqual(clients['up-SSH']['status'], 'online')
        self.assertEqual(clients['down-SSH']['status'], 'unreachable')

    def test_legacy_route_uses_real_host_label_and_keeps_actual_port(self):
        inventory = frp_ui.ClientInventory({'remote_server': {'public_ip': 'server.test'}})
        inventory.dashboard_clients = Mock(return_value=[
            {'name': 'win-a-rdp', 'hostname': 'Jupitor', 'service': 'RDP', 'status': 'online', 'remote_port': 63389},
        ])
        with patch('frp_ui.rdp_available', return_value=True):
            item = inventory.service_clients()[0]
            self.assertEqual(item['name'], 'win-a-rdp')
            self.assertEqual(item['label'], 'Jupitor-RDP')
            self.assertEqual(item['remote_port'], 63389)

    def test_canonical_tunnel_replaces_legacy_route_in_either_order(self):
        legacy = dict(name='win-a-rdp', hostname='Jupitor', service='RDP', status='online', rdp_verified=True, remote_port=63389)
        real = dict(legacy, name='Jupitor-RDP', remote_port=63382)
        for records in ([legacy, real], [real, legacy]):
            clients = frp_ui.unique_rdp_services(records)
            self.assertEqual(len(clients), 1)
            self.assertEqual(clients[0]['name'], 'Jupitor-RDP')
            self.assertEqual(clients[0]['remote_port'], 63382)

    def test_legacy_without_host_identity_is_not_an_entry(self):
        self.assertEqual(frp_ui.unique_rdp_services([
            dict(name='win-a-rdp', service='RDP', rdp_verified=True)]), [])

    def test_different_hosts_are_not_merged_and_verified_route_wins(self):
        clients = frp_ui.unique_rdp_services([
            dict(name='Jupitor-RDP', service='RDP', status='disconnected'),
            dict(name='win-a-rdp', hostname='JUPITOR', service='RDP', status='online', rdp_verified=True),
            dict(name='Terre-RDP', service='RDP', status='online', rdp_verified=True)])
        self.assertEqual([item['name'] for item in clients], ['win-a-rdp', 'Terre-RDP'])

    def test_extra_proxy_cannot_publish_primary_rdp_twice(self):
        config = {'local_client': {'local_port': 3389}, 'extra_proxies': [
            dict(name='win-a-rdp', service='RDP', local_port=3389),
            dict(name='other-RDP', service='RDP', local_port=3390, remote_port=63390)]}
        self.assertEqual([p['name'] for p in frp_ui.validated_extra_proxies(config)], ['other-RDP'])

    def test_configuration_alone_does_not_create_a_local_rdp_icon(self):
        ui = self.ui()
        ui.config['extra_proxies'] = [{'name': 'fake-rdp', 'service': 'RDP', 'local_port': 3390}]
        ui.set_clients([], False, {'rdp_available': False}, True)
        self.assertFalse(any(item['service'] == 'RDP' for item in ui.service_items))
        ui.set_clients([], False, {'rdp_available': True}, False)
        # The local RDP is known, but it is this machine: never a connection target.
        self.assertFalse(any(item['name'] == 'local-RDP' for item in ui.service_items))

    def test_lost_rdp_response_removes_previous_real_client(self):
        ui = self.ui()
        ui.set_clients([{'name': 'real-RDP', 'service': 'RDP', 'status': 'online', 'rdp_verified': True}], False, {}, False)
        self.assertTrue(any(item['name'] == 'real-RDP' for item in ui.service_items))
        ui.set_clients([], False, {}, False)
        self.assertFalse(any(item['service'] == 'RDP' for item in ui.service_items))


if __name__ == "__main__":
    unittest.main()
