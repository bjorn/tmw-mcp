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

    def test_item_lore_distinguishes_duplicate_names_from_exact_ids(self):
        client = GameClient()
        with patch.dict(items._meta_cache, {}, clear=True), patch.dict(items._name_cache, {}, clear=True), \
                patch.object(items, '_loaded', True):
            items._parse_xml(b'<items><item id="1" name="Powder" description="Fine dust."/>'
                             b'<item id="2" name="Powder"/>'
                             b'<item id="3" name="Plain Towel" description="Soft cloth."/></items>')
            for selector, expected in (('powder', 'Multiple items'),
                                       ('1', 'Description: Fine dust.'),
                                       ('2', 'Description: not provided'),
                                       (' plain towel ', 'Description: Soft cloth.'),
                                       ('4', 'No matching')):
                with self.subTest(selector=selector):
                    result = execute_tool_command(client, 'item_lore', {'item': selector})
                    self.assertIn(expected, result)

    def test_inventory_marks_only_explicitly_sell_protected_items(self):
        client = GameClient()
        with patch.dict(items._meta_cache, {}, clear=True), patch.dict(items._name_cache, {}), \
                patch.object(items, '_loaded', True):
            items._parse_xml(b'<items><item id="808" name="Towel" sellProtected="true"/>'
                             b'<item id="1" name="Plain" sellProtected="false"/>'
                             b'<item id="2" name="Other"/></items>')
            for idx, iid in enumerate((808, 1, 2, 999), 2):
                client.inventory[idx] = InventoryItem(index=idx, name_id=iid, amount=1)
            inventory = format_inventory(client)
            self.assertIn('Towel x1 [do not sell]', inventory)
            self.assertEqual(inventory.count('[do not sell]'), 1)
            self.assertEqual(items.item_name(808), 'Towel')

    def test_shop_sell_quote_uses_actual_price_not_base_price(self):
        packet = parse_packet(0x00c7, struct.pack('<HHHII', 0x00c7, 14, 27, 50, 55))
        self.assertEqual(packet.items, [{'index': 27, 'price': 55}])

    def test_inventory_totals_count_unequipped_copies_by_type(self):
        c = GameClient()
        for idx in range(30, 59):
            c.inventory[idx] = InventoryItem(idx, 610, amount=1, equipped=int(idx == 31))
        c.inventory[60] = InventoryItem(60, 611, amount=2)
        with patch('tmw_mcp.commands.item_name', return_value='Jeans Shorts'):
            text = format_inventory(c)
        self.assertIn('Jeans Shorts (item ID 610) across 29 slots, 28 unequipped', text)
        self.assertIn('[slot 31; item ID 610] Jeans Shorts x1 [EQUIPPED]', text)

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
