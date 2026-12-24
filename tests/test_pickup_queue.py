"""Exercise automatic loot collection without a game connection."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tmw_mcp.bot import run_auto_behaviors
from tmw_mcp.commands import execute_tool_command
from tmw_mcp.game import FloorItem, GameClient
from tmw_mcp.maps import CollisionMap
from tmw_mcp.packets import (ChangeMap, ItemDropped, ItemRemove, WalkResponse,
                             build_item_pickup, build_walk)


class PickupQueueTest(unittest.TestCase):
    def setUp(self):
        self.client = GameClient()
        self.packets = []
        self.client.map_conn = SimpleNamespace(send_packet=self.packets.append)
        self.client.player.map_name = 'test'
        self.now = 10.0
        clock = patch('tmw_mcp.game.time.monotonic', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def drop(self, block_id, x=1):
        self.client.floor_items[block_id] = FloorItem(block_id, 610, 1, x, 0)

    def test_hunt_paces_dense_pile_without_catch_up_bursts(self):
        c = self.client
        c._hunt_type = 'Bat'
        for i in range(1, 51):
            self.drop(i)
        for tick in range(20):
            run_auto_behaviors(c, tick)
            c._advance_path()
        self.assertEqual(self.packets, [build_item_pickup(1)])
        self.now += 0.39
        c._advance_path()
        self.assertEqual(len(self.packets), 1)
        self.now += 5
        c._advance_path()
        c._advance_path()
        self.assertEqual(self.packets, [build_item_pickup(1), build_item_pickup(2)])
        for _ in range(48):
            self.now += 0.5
            c._advance_path()
        self.assertEqual(self.packets, [build_item_pickup(i) for i in range(1, 51)])
        self.assertFalse(c._pickup_queue)

    def test_repeated_auto_pickups_give_the_server_time_to_remove_a_drop(self):
        c = self.client
        c._hunt_type = 'Bat'
        self.drop(1)
        run_auto_behaviors(c, 0)
        c._advance_path()
        self.now += 0.6
        self.drop(2)
        run_auto_behaviors(c, 4)
        c._advance_path()
        self.assertEqual(self.packets, [build_item_pickup(1), build_item_pickup(2)])
        c._handle_packet(ItemRemove(1))
        c._handle_packet(ItemDropped(1, 1201, 1, 1, 0))
        self.now += 0.6
        run_auto_behaviors(c, 8)
        c._advance_path()
        self.assertEqual(self.packets[-1], build_item_pickup(1))

    @patch('tmw_mcp.maps.load_collision', return_value=None)
    def test_walk_arrival_and_adjacent_items_share_one_timer(self, _):
        c = self.client
        done = []
        for i in (1, 2):
            self.drop(i, 4)
            c.queue_pickup(i, done.append)
        c._advance_path()
        self.assertEqual(self.packets, [build_walk(4, 0)])
        c.queue_pickup(1, done.append)
        c._handle_packet(WalkResponse(x1=4))
        c._walk_arrival = 0
        c._advance_path()
        c._advance_path()
        self.assertEqual(self.packets[1:], [build_item_pickup(1)])
        self.now += 0.5
        c._advance_path()
        self.assertEqual(self.packets[1:], [build_item_pickup(1), build_item_pickup(2)])
        self.assertEqual(done, [1, 2])

    @patch('tmw_mcp.maps.load_collision', return_value=None)
    def test_disappearing_and_reused_ids_are_skipped_even_during_a_walk(self, _):
        c = self.client
        for i in (1, 2, 3):
            self.drop(i, 4)
            c.queue_pickup(i)
        c._advance_path()
        c._handle_packet(ItemRemove(1))
        c._handle_packet(ItemRemove(2))
        c._handle_packet(ItemDropped(1, 1201, 1, 4, 0))
        c._handle_packet(ItemDropped(2, 1201, 1, 4, 0))
        c._handle_packet(WalkResponse(x1=4))
        c._walk_arrival = 0
        for _ in range(4):
            self.now += 1
            c._advance_path()
        self.assertEqual(self.packets, [build_walk(4, 0), build_item_pickup(3)])

    def test_map_change_and_stop_hunting_discard_pending_pickups(self):
        c = self.client
        c._hunt_type = 'Bat'
        for i in (1, 2, 3):
            self.drop(i)
        run_auto_behaviors(c, 0)
        c._advance_path()
        execute_tool_command(c, 'stopattack', {})
        self.now += 1
        c._advance_path()
        self.assertEqual(self.packets, [build_item_pickup(1)])
        c.queue_pickup(2)
        c._handle_packet(ChangeMap('other', 1, 0))
        self.drop(2)
        self.now += 1
        c._advance_path()
        self.assertFalse(c._pickup_queue)
        self.assertNotIn(build_item_pickup(2), self.packets)

    def test_callback_can_cancel_the_remaining_drops(self):
        c = self.client
        for i in (1, 2, 3):
            self.drop(i)
            c.queue_pickup(i, lambda _: c.cancel_pickups())
        c._handle_packet(ItemRemove(1))
        c._handle_packet(ItemRemove(2))
        c._advance_path()
        self.assertFalse(self.packets)
        self.assertFalse(c._pickup_queue)

    def test_unreachable_drop_does_not_block_the_next_item(self):
        c = self.client
        done = []
        self.drop(1, 2)
        self.drop(2, 3)
        c.queue_pickup(1, done.append)
        c.queue_pickup(2, done.append)
        with patch('tmw_mcp.maps.load_collision', return_value=CollisionMap(
                'test', 3, 1, [[True, True, False]])):
            c._advance_path()
        self.assertEqual(done, [1])
        self.assertFalse(self.packets)
        c.player.x = 2
        c._advance_path()
        self.assertEqual(done, [1, 2])
        self.assertEqual(self.packets, [build_item_pickup(2)])

    @patch('tmw_mcp.maps.load_collision', return_value=None)
    def test_cancel_during_pickup_walk_does_not_cancel_later_walks(self, _):
        c = self.client
        self.drop(1, 3)
        c.queue_pickup(1)
        c._advance_path()
        c.cancel_pickups()
        self.assertIsNone(c._path_goal)
        self.assertFalse(c._pickup_queue)
        c.walk_path(4, 0)
        c.cancel_pickups()
        self.assertEqual(c._path_goal, (4, 0))
        self.assertEqual(self.packets, [build_walk(3, 0), build_walk(4, 0)])
