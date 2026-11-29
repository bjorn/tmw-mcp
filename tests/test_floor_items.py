"""Regression tests for floor item state tracking."""

from __future__ import annotations

import os
import struct
import sys
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from tmw_mcp import items
from tmw_mcp.commands import execute_tool_command, format_game_state, format_inventory
from tmw_mcp.game import FloorItem, GameClient
from tmw_mcp.packets import InventoryItem, ItemRemove, parse_packet


class FloorItemTest(unittest.TestCase):

    def test_shop_sell_quote_uses_actual_price_not_base_price(self):
        packet = parse_packet(0x00c7, struct.pack('<HHHII', 0x00c7, 14, 27, 50, 55))
        self.assertEqual(packet.items, [{'index': 27, 'price': 55}])

    def test_weight_preview_and_whole_stack_pickup(self):
        c = GameClient()
        c.player.weight, c.player.max_weight = 16842, 23400
        c.floor_items[2] = FloorItem(block_id=2, name_id=727, amount=2)
        c.inventory[27] = InventoryItem(index=27, name_id=727, amount=2)
        with patch.dict(items._meta_cache, {}, clear=True), patch.dict(items._name_cache, {}), \
                patch.object(items, '_loaded', True), patch.object(c, 'queue_pickup') as queue:
            items._parse_xml(b'<items><item id="727" name="Iten" weight="8000"/>'
                             b'<item id="728" name="Air" weight="0"/>'
                             b'<item id="729" name="Unknown" weight="-1"/></items>')
            self.assertEqual(items.item_weight(728), 0)
            self.assertIsNone(items.item_weight(729))
            self.assertIsNone(items.item_weight(730))
            self.assertIn('8000 each, 16000 total', format_inventory(c))
            self.assertIn('6558 free', format_game_state(c))
            self.assertIn('too heavy to pick up', format_game_state(c))
            result = execute_tool_command(c, 'pickup', {'item_id': 2})
            self.assertIn('only 6558 capacity remaining', result)
            queue.assert_not_called()
            c.player.weight = 7400
            execute_tool_command(c, 'pickup', {'item_id': 2})
            queue.assert_called_once_with(2)

    def test_item_remove_packet_clears_floor_item(self):
        client = GameClient()

        # 0x009e: block_id, name_id, identify flag, x, y, subx, suby, amount.
        dropped = parse_packet(
            0x009e,
            struct.pack('<HIHBHHBBH', 0x009e, 2, 753, 1, 36, 32, 0, 0, 1),
        )
        client._handle_packet(dropped)
        self.assertIn(2, client.floor_items)

        removed = parse_packet(0x00a1, struct.pack('<HI', 0x00a1, 2))
        self.assertIsInstance(removed, ItemRemove)
        client._handle_packet(removed)

        self.assertNotIn(2, client.floor_items)


if __name__ == '__main__':
    unittest.main()
