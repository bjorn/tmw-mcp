"""Tests for follow-mode state machine and dashboard wiring.

These tests do not talk to a real game server. They construct a fake
GameClient, drive ``bot._tick_follow`` directly, and verify the
state transitions (idle / following / waiting / warping / gave up) plus
the dashboard ``follow`` snapshot section.

Run with: .venv/bin/python -m unittest tests.test_follow
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from unittest import mock

# Allow running from anywhere: put the repo root on sys.path so
# ``import tmw_mcp`` resolves to the in-tree package.
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from tmw_mcp import bot
from tmw_mcp.dashboard import build_snapshot
from tmw_mcp.game import Being, GameClient
from tmw_mcp.maps import CollisionMap
from tmw_mcp.packets import (BeingMove, BeingNameResponse, BeingRemove, ChangeMap,
                             PlayerStop, WalkResponse, build_name_request, build_walk)


def _fresh_client(map_name: str = '008-1', px: int = 50, py: int = 50) -> GameClient:
    """A GameClient instance with just enough state to drive follow logic."""
    c = GameClient()
    c.account_id = 1
    c.player.account_id = 1
    c.player.char_name = 'Claudius'
    c.player.map_name = map_name
    c.player.x = px
    c.player.y = py
    # Make walk_to a no-op recorder so we can assert chase calls.
    c._walks: list[tuple[int, int]] = []  # type: ignore[attr-defined]
    c.walk_to = lambda x, y: c._walks.append((x, y))  # type: ignore[assignment]
    # _snap_walk_position is called from run_auto_behaviors but not from
    # _tick_follow directly. Keep it harmless.
    return c


def _add_being(client: GameClient, block_id: int, name: str,
               x: int, y: int) -> Being:
    b = Being(block_id=block_id, name=name, x=x, y=y, level=10)
    client.beings[block_id] = b
    return b


class StartFollowTest(unittest.TestCase):

    def test_resolves_visible_target_by_name(self):
        c = _fresh_client()
        _add_being(c, 2291295, 'Aurelien', 52, 50)
        msg = bot.start_follow(c, 'Aurelien')
        self.assertIn('Aurelien', msg)
        self.assertEqual(c._follow_target_name, 'Aurelien')
        self.assertEqual(c._follow_target_id, 2291295)
        self.assertEqual(c._follow_state, 'following')
        # Legacy alias still tracks the id for the dashboard's auto.* field.
        self.assertEqual(c._follow_target, 2291295)

    def test_resolves_by_numeric_id(self):
        c = _fresh_client()
        _add_being(c, 2291295, 'Aurelien', 52, 50)
        msg = bot.start_follow(c, '2291295')
        self.assertEqual(c._follow_target_name, 'Aurelien')
        self.assertEqual(c._follow_target_id, 2291295)
        self.assertEqual(c._follow_state, 'following')
        self.assertIn('Aurelien', msg)

    def test_target_not_visible_yet_waits(self):
        c = _fresh_client()
        msg = bot.start_follow(c, 'Aurelien')
        self.assertEqual(c._follow_target_name, 'Aurelien')
        self.assertEqual(c._follow_target_id, 0)
        self.assertEqual(c._follow_state, 'waiting')
        self.assertIn('waiting', msg.lower())

    def test_stop_follow_clears_state(self):
        c = _fresh_client()
        _add_being(c, 2291295, 'Aurelien', 52, 50)
        bot.start_follow(c, 'Aurelien')
        bot.stop_follow(c)
        self.assertEqual(c._follow_target_name, '')
        self.assertEqual(c._follow_target_id, 0)
        self.assertEqual(c._follow_state, 'idle')
        self.assertEqual(c._follow_target, 0)


class TickFollowTest(unittest.TestCase):

    def test_reappear_with_same_id_stays_followed(self):
        c = _fresh_client(px=50, py=50)
        target = _add_being(c, 2291295, 'Aurelien', 52, 50)
        bot.start_follow(c, 'Aurelien')
        self.assertEqual(c._follow_state, 'following')

        # Target vanishes (not on a warp tile).
        del c.beings[2291295]
        bot._tick_follow(c, tick_count=0)
        self.assertEqual(c._follow_state, 'waiting')
        self.assertEqual(c._follow_target_id, 0)

        # Target reappears with the same id; we lock back on.
        c.beings[2291295] = target
        bot._tick_follow(c, tick_count=8)
        self.assertEqual(c._follow_state, 'following')
        self.assertEqual(c._follow_target_id, 2291295)
        self.assertEqual(c._follow_target, 2291295)

    def test_timeout_clears_follow(self):
        c = _fresh_client()
        _add_being(c, 2291295, 'Aurelien', 52, 50)
        bot.start_follow(c, 'Aurelien')
        # Target vanishes (not on a warp tile; just out of sight).
        del c.beings[2291295]
        # Backdate last_seen so the next tick exceeds the timeout.
        c._follow_last_seen_at = time.time() - (c._follow_timeout + 1.0)
        with mock.patch.object(bot, 'write_log'):
            bot._tick_follow(c, tick_count=0)
        self.assertEqual(c._follow_state, 'idle')
        self.assertEqual(c._follow_target_name, '')

    def test_chase_walks_toward_visible_target(self):
        c = _fresh_client('test', 40, 40)
        _add_being(c, 2291295, 'Aurelien', 60, 60)
        bot.start_follow(c, 'Aurelien')
        cmap = CollisionMap('test', 64, 64, [[True] * 64 for _ in range(64)])
        with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap):
            bot._tick_follow(c, tick_count=1)
        self.assertEqual(c._walks, [(59, 59)])

    def test_warp_tile_triggers_warping_state(self):
        """When the target vanishes from a warp tile, we walk onto it."""
        c = _fresh_client(map_name='009-1', px=22, py=36)
        _add_being(c, 2291295, 'Aurelien', 24, 36)
        bot.start_follow(c, 'Aurelien')
        self.assertEqual(c._follow_state, 'following')

        cmap = CollisionMap('009-1', 25, 37, [[True] * 25 for _ in range(37)],
                            [(24, 36, 1, 1)])
        del c.beings[2291295]
        with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap):
            bot._tick_follow(c, tick_count=0)

        self.assertEqual(c._follow_state, 'warping')
        # We should have walked onto the warp tile.
        self.assertIn((24, 36), c._walks)

    def test_move_and_remove_in_one_read_keep_the_warp_tile(self):
        for reason in (0, 3):
            with self.subTest(reason=reason):
                c = _fresh_client('test', 1, 0)
                _add_being(c, 42, 'Aurelien', 2, 0)
                bot.start_follow(c, 'Aurelien')
                cmap = CollisionMap('test', 6, 1, [[True] * 6], [(5, 0, 1, 1)])
                c._handle_packet(BeingMove(42, x0=2, x1=5))
                c._handle_packet(BeingRemove(42, reason))
                with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap):
                    bot._tick_follow(c, 3)
                    bot._tick_follow(c, 4)
                self.assertEqual(c._walks, [(5, 0)])
                self.assertEqual(c._follow_state, 'warping')

    def test_death_or_logout_on_a_portal_does_not_trigger_a_warp(self):
        for reason in (1, 2):
            with self.subTest(reason=reason):
                c = _fresh_client('test', 1, 0)
                _add_being(c, 42, 'Aurelien', 5, 0)
                bot.start_follow(c, 'Aurelien')
                c._handle_packet(BeingRemove(42, reason))
                cmap = CollisionMap('test', 6, 1, [[True] * 6], [(5, 0, 1, 1)])
                with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap):
                    bot._tick_follow(c, 1)
                self.assertFalse(c._walks)
                self.assertEqual(c._follow_state, 'waiting')

    def test_follow_does_not_cross_an_unrelated_warp_to_reach_the_leader(self):
        c = _fresh_client('test', 1, 0)
        _add_being(c, 42, 'Aurelien', 5, 0)
        bot.start_follow(c, 'Aurelien')
        cmap = CollisionMap('test', 6, 1, [[True] * 6], [(3, 0, 1, 1)])
        with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap):
            bot._tick_follow(c, 1)
        self.assertFalse(c._walks)

    def test_follow_picks_walkable_approach_around_a_corner(self):
        c = _fresh_client('test', 0, 0)
        _add_being(c, 42, 'Aurelien', 5, 0)
        bot.start_follow(c, 'Aurelien')
        # The tile immediately west of the target is blocked.
        cmap = CollisionMap('test', 6, 2, [[True] * 4 + [False, True], [True] * 6])
        with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap):
            bot._tick_follow(c, 0)
        self.assertEqual(c._walks, [(5, 1)])

    def test_follow_avoids_a_diagonal_shortcut_through_another_portal(self):
        for vanished in (False, True):
            with self.subTest(vanished=vanished):
                c = _fresh_client('test', 0, 0)
                _add_being(c, 42, 'Aurelien', 7, 4)
                bot.start_follow(c, 'Aurelien')
                if vanished:
                    c._handle_packet(BeingRemove(42, reason=0))
                cmap = CollisionMap('test', 8, 5, [[True] * 8 for _ in range(5)],
                                    [(1, 1, 1, 1), (7, 4, 1, 1)])
                with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap), \
                        mock.patch('time.monotonic', return_value=100) as clock:
                    bot._tick_follow(c, 1)
                    # A diagonal from the origin would hit (1, 1).
                    self.assertEqual(c._walks, [(3, 0)])
                    c.player.x = 3
                    clock.return_value += 1
                    bot._tick_follow(c, 2)
                    self.assertEqual(c._walks[-1], (7, 4) if vanished else (6, 3))

    def test_chase_starts_immediately_and_does_not_resend_an_active_walk(self):
        c = _fresh_client('test', 0, 0)
        del c.walk_to  # Exercise real walk packets and acknowledgements.
        c.map_conn = mock.Mock()
        c.player.speed = 150
        leader = _add_being(c, 42, 'Aurelien', 12, 0)
        bot.start_follow(c, 'Aurelien')
        with mock.patch('tmw_mcp.maps.load_collision', return_value=None), \
                mock.patch('time.time', return_value=100) as now, \
                mock.patch('time.monotonic', return_value=100) as clock:
            bot._tick_follow(c, 1)
            c.map_conn.send_packet.assert_called_once_with(build_walk(11, 0))
            c._handle_packet(WalkResponse(x1=11))
            now.return_value = clock.return_value = 100.5
            bot._tick_follow(c, 8)
            self.assertEqual(c.map_conn.send_packet.call_count, 1)
            leader.x = 14
            bot._tick_follow(c, 9)
            c.map_conn.send_packet.assert_called_with(build_walk(13, 0))
            leader.x = 16
            bot._tick_follow(c, 16)
            self.assertEqual(c.map_conn.send_packet.call_count, 2)
            now.return_value = clock.return_value = 101
            bot._tick_follow(c, 17)
            self.assertEqual(c.map_conn.send_packet.call_count, 2)
            now.return_value = clock.return_value = 102.1
            bot._tick_follow(c, 18)
            c.map_conn.send_packet.assert_called_with(build_walk(15, 0))

    def test_follow_uses_the_server_position_on_retarget_and_stop(self):
        c = _fresh_client('test', 0, 0)
        del c.walk_to
        c.map_conn = mock.Mock()
        leader = _add_being(c, 42, 'Aurelien', 8, 0)
        bot.start_follow(c, 'Aurelien')
        with mock.patch('tmw_mcp.maps.load_collision', return_value=None), \
                mock.patch('time.time', return_value=100) as now, \
                mock.patch('time.monotonic', return_value=100) as clock:
            bot._tick_follow(c, 1)
            c._handle_packet(WalkResponse(x1=7))
            leader.x = 10
            now.return_value = clock.return_value = 100.6
            bot._tick_follow(c, 2)
            c._handle_packet(WalkResponse(x0=4, x1=9))
            # Only five tiles remain. A stop supersedes even that estimate.
            self.assertAlmostEqual(c._walk_arrival, 100.6 + 5 * .15)
            c._handle_packet(PlayerStop(c.account_id, 5, 0))
            now.return_value = clock.return_value = 102
            c._snap_walk_position()
            self.assertEqual(c.player.x, 5)
            bot._tick_follow(c, 3)
            self.assertEqual(c.map_conn.send_packet.call_count, 3)

    def test_warp_walk_retries_only_after_a_missing_ack(self):
        c = _fresh_client('test', 0, 0)
        del c.walk_to
        c.map_conn = mock.Mock()
        _add_being(c, 42, 'Aurelien', 5, 0)
        cmap = CollisionMap('test', 6, 1, [[True] * 6], [(5, 0, 1, 1)])
        with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap), \
                mock.patch('time.time', return_value=100) as now, \
                mock.patch('time.monotonic', side_effect=time.time):
            bot.start_follow(c, 'Aurelien')
            c._handle_packet(BeingRemove(42, reason=0))
            bot._tick_follow(c, 1)
            now.return_value += 1
            bot._tick_follow(c, 2)
            c.map_conn.send_packet.assert_called_once_with(build_walk(5, 0))
            now.return_value += 1
            bot._tick_follow(c, 3)
            self.assertEqual(c.map_conn.send_packet.call_count, 2)
            c._handle_packet(WalkResponse(x1=5))
            now.return_value += 2
            bot._tick_follow(c, 4)
            self.assertEqual(c.map_conn.send_packet.call_count, 2)

    def test_unreadable_map_still_allows_following_but_no_guessed_warp(self):
        c = _fresh_client('test', 2, 1)
        _add_being(c, 42, 'Aurelien', 7, 1)
        bot.start_follow(c, 'Aurelien')
        with mock.patch('tmw_mcp.maps.load_collision', side_effect=OSError):
            bot._tick_follow(c, 1)
            c._handle_packet(BeingRemove(42, reason=0))
            bot._tick_follow(c, 2)
        self.assertEqual(c._walks, [(6, 1)])
        self.assertEqual(c._follow_state, 'waiting')


class MapChangeTest(unittest.TestCase):

    def test_name_and_next_warp_can_arrive_together_after_landing(self):
        c = _fresh_client()
        c.map_conn = mock.Mock()
        bot.start_follow(c, 'Aurelien')
        c._handle_packet(ChangeMap('other', 0, 0))
        c._handle_packet(BeingMove(42, x1=3))
        c._handle_packet(BeingNameResponse(42, 'Aurelien'))
        c._handle_packet(BeingRemove(42, reason=0))
        cmap = CollisionMap('other', 4, 1, [[True] * 4], [(3, 0, 1, 1)])
        with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap):
            bot._tick_follow(c, 1)
        self.assertEqual(c._walks, [(3, 0)])

    def test_leader_first_seen_moving_is_resolved_without_a_periodic_scan(self):
        c = _fresh_client()
        c.map_conn = mock.Mock()
        bot.start_follow(c, 'Aurelien')
        c._handle_packet(ChangeMap('other', 0, 0))
        c.map_conn.send_packet.reset_mock()
        c._handle_packet(BeingMove(88, species=1002, x1=2))
        c._handle_packet(BeingMove(42, x1=5))
        c._handle_packet(BeingMove(42, x1=6))
        c.map_conn.send_packet.assert_called_once_with(build_name_request(42))
        c._handle_packet(BeingNameResponse(42, 'Aurelien'))
        bot._tick_follow(c, 3)
        self.assertEqual(c._walks, [(5, 0)])

    def test_same_map_warp_drops_old_exit_and_reacquires_on_first_tick(self):
        c = _fresh_client('test', 2, 1)
        c.map_conn = mock.Mock()
        _add_being(c, 42, 'Aurelien', 3, 1)
        bot.start_follow(c, 'Aurelien')
        cmap = CollisionMap('test', 20, 2, [[True] * 20 for _ in range(2)], [(3, 1, 1, 1)])
        with mock.patch('tmw_mcp.maps.load_collision', return_value=cmap):
            c._handle_packet(ChangeMap('test', 12, 1))
            bot._tick_follow(c, 3)
            self.assertEqual(c._follow_state, 'waiting')
            self.assertIsNone(c._follow_last_seen_pos)
            self.assertFalse(c._walks)
            _add_being(c, 55, 'Aurelien', 17, 1)
            bot._tick_follow(c, 4)
            self.assertEqual(c._walks, [(16, 1)])
            self.assertEqual(c._follow_target_id, 55)

    def test_map_change_resets_then_resumes_when_target_reappears(self):
        c = _fresh_client(map_name='009-1', px=22, py=36)
        _add_being(c, 2291295, 'Aurelien', 24, 36)
        bot.start_follow(c, 'Aurelien')

        # Simulate a map change: beings cleared, player on new map.
        c.beings.clear()
        c.player.map_name = '008-1'
        c.player.x = 25
        c.player.y = 62

        bot._tick_follow(c, tick_count=0)
        # Map mismatch resets caches and drops to 'waiting'.
        self.assertEqual(c._follow_state, 'waiting')
        self.assertEqual(c._follow_last_seen_map, '008-1')

        # Target appears on the new map (possibly with a fresh block_id).
        _add_being(c, 9999999, 'Aurelien', 26, 62)
        bot._tick_follow(c, tick_count=8)
        self.assertEqual(c._follow_state, 'following')
        self.assertEqual(c._follow_target_id, 9999999)


class SnapshotTest(unittest.TestCase):

    def test_no_follow_section_when_idle(self):
        c = _fresh_client()
        snap = build_snapshot(c, None)
        self.assertNotIn('follow', snap)

    def test_follow_section_populated_when_active(self):
        c = _fresh_client(px=40, py=40)
        _add_being(c, 2291295, 'Aurelien', 60, 60)
        bot.start_follow(c, 'Aurelien')
        snap = build_snapshot(c, None)
        self.assertIn('follow', snap)
        f = snap['follow']
        self.assertTrue(f['active'])
        self.assertEqual(f['target_name'], 'Aurelien')
        self.assertEqual(f['target_id'], 2291295)
        self.assertTrue(f['target_visible'])
        self.assertEqual(f['state'], 'following')
        self.assertEqual(f['target_pos'], [60, 60])
        self.assertIn('last_seen_pos', f)

    def test_follow_section_when_waiting(self):
        c = _fresh_client()
        bot.start_follow(c, 'Aurelien')
        snap = build_snapshot(c, None)
        f = snap.get('follow')
        self.assertIsNotNone(f)
        self.assertTrue(f['active'])
        self.assertFalse(f['target_visible'])
        self.assertEqual(f['state'], 'waiting')
        # No target_pos when target is not visible.
        self.assertNotIn('target_pos', f)


if __name__ == '__main__':
    unittest.main()
