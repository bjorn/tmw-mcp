import struct
import unittest
from types import SimpleNamespace

from tmw_mcp.bot import format_event, is_wakeup_event
from tmw_mcp.commands import execute_tool_command
from tmw_mcp.game import GameClient
from tmw_mcp.packets import InventoryItem, parse_packet


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.client = GameClient()
        self.sent = []
        self.client.map_conn = SimpleNamespace(send_packet=self.sent.append)
        self.client.inventory[2] = InventoryItem(index=2, name_id=501, amount=5)

    def receive(self, code, fmt='', *args):
        data = struct.pack('<H' + fmt, code, *args)
        return self.client._handle_packet(parse_packet(code, data))[0]

    def test_separate_slots_deltas_and_empty_reopen(self):
        c = self.client
        self.receive(0x01f0, 'HHHBBH10x', 22, 2, 501, 3, 0, 7)
        self.receive(0x00a6, 'HHHBBHH10x', 24, 1, 600, 4, 0, 2, 0)
        self.assertEqual(self.receive(0x00f2, 'HH', 2, 500), 'storage_open')
        self.assertEqual(c.storage[1].amount, 1)
        self.assertEqual(c.inventory[2].amount, 5)
        self.assertIn('x7', execute_tool_command(c, 'storage', {}))
        execute_tool_command(c, 'deposit', {'index': 2, 'amount': 3})
        self.assertEqual(c.storage[2].amount, 7)
        self.receive(0x00f4, 'HIH11x', 2, 3, 501)
        self.assertEqual(c.storage[2].amount, 10)
        execute_tool_command(c, 'withdraw', {'index': 1, 'amount': 1})
        self.assertEqual(self.sent, [struct.pack('<HHI', 0xf3, 2, 3),
                                     struct.pack('<HHI', 0xf5, 1, 1)])
        self.assertEqual(self.receive(0x00f2, 'HH', 1, 500), 'storage_status')
        self.receive(0x00f6, 'HI', 1, 1)
        self.assertNotIn(1, c.storage)
        self.receive(0x00f6, 'HI', 2, 4)
        self.assertEqual(c.storage[2].amount, 6)
        self.receive(0x00f8)
        self.assertIsNone(c.storage_status)
        self.receive(0x00f2, 'HH', 0, 500)
        self.assertFalse(c.storage)

    def test_invalid_requests_never_reach_server(self):
        c = self.client
        with self.assertRaises(ValueError):
            c.transfer_storage(2, 1, withdraw=False)
        self.receive(0x00f2, 'HH', 0, 500)
        for amount in (0, -1, 6, True, 'all'):
            with self.assertRaises(ValueError):
                c.transfer_storage(2, amount, withdraw=False)
        c.inventory[2].equipped = 1
        for withdraw in (False, True):
            with self.assertRaises(ValueError):
                c.transfer_storage(2, 1, withdraw=withdraw)
        self.assertFalse(self.sent)

    def test_banker_keeps_dialog_but_chest_releases_it(self):
        c = self.client
        c.click_npc(123)
        self.receive(0x00b4, 'HI6s', 14, 123, b'Banker')
        self.receive(0x00f2, 'HH', 0, 500)
        event, data = c._handle_packet(parse_packet(0xf4, struct.pack('<HHIH11x', 0xf4, 1, 2, 501)))
        self.assertTrue(is_wakeup_event(c, event, data))
        self.assertIn('Added 2', format_event(c, event, data))
        self.receive(0x00f8)
        self.assertEqual(c.npc_id, 123)
        self.assertTrue(c.npc_dialog_open)
        self.receive(0x00b5, 'I', 123)
        self.assertTrue(c.npc_waiting_next)
        c.click_npc(456)
        self.receive(0x00f2, 'HH', 0, 500)
        self.receive(0x00f8)
        self.assertFalse(c.npc_dialog_open)

    def test_close2_command_only_applies_to_existing_dialog(self):
        c = self.client
        c.click_npc(123)
        data = struct.pack('<HIH8x', 0x212, 123, 5)
        close = parse_packet(0x212, data)
        self.assertEqual(c._handle_packet(close)[0], 'npc_close')
        c.npc_close_response()
        self.receive(0xf2, 'HH', 0, 500)
        self.receive(0xf8)
        self.assertIsNone(c._handle_packet(close))
        self.assertFalse(c.npc_waiting_close)
