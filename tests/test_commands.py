"""Tests for the transport-independent tool command catalog and dispatch.

Run with: .venv/bin/python -m unittest tests.test_commands
"""

from __future__ import annotations

import asyncio
import inspect
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from tmw_mcp.commands import TOOL_SPECS, execute_tool_command
from tmw_mcp import mcp_server
from tmw_mcp.game import GameClient
from tmw_mcp.maps import CollisionMap
from tmw_mcp.mcp_server import mcp
from tmw_mcp.packets import build_walk


class TestGeneratedTools(unittest.TestCase):
    """The MCP registry is generated from TOOL_SPECS and must mirror it."""

    def test_registered_tools_match_specs(self):
        tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
        self.assertEqual(set(tools), {s['name'] for s in TOOL_SPECS})
        for spec in TOOL_SPECS:
            with self.subTest(tool=spec['name']):
                tool = tools[spec['name']]
                self.assertEqual(tool.description, spec['description'])
                schema = tool.inputSchema
                props = schema.get('properties', {})
                spec_props = spec['parameters'].get('properties', {})
                self.assertEqual(set(props), set(spec_props))
                for pname, spec_prop in spec_props.items():
                    self.assertEqual(props[pname]['type'],
                                     spec_prop['type'],
                                     f'{spec["name"]}.{pname} type')
                    self.assertEqual(
                        props[pname].get('default', '<absent>'),
                        spec_prop.get('default', '<absent>'),
                        f'{spec["name"]}.{pname} default')
                self.assertEqual(
                    set(schema.get('required', [])),
                    set(spec['parameters'].get('required', [])))

    def test_every_command_dispatches(self):
        src = inspect.getsource(execute_tool_command)
        for spec in TOOL_SPECS:
            with self.subTest(command=spec['command']):
                self.assertIn(f"cmd == '{spec['command']}'", src)

    def test_disconnected_tool_returns_message(self):
        spec = next(s for s in TOOL_SPECS if s['name'] == 'state')
        fn = mcp_server._make_tool(spec)
        with patch.object(mcp_server, 'ensure_session'), \
                patch.object(mcp_server.state, 'client', None):
            self.assertEqual(fn(None), 'Game not connected')


class TestDispatchDefaults(unittest.TestCase):
    """Optional parameters must fall back to the MCP defaults."""

    def test_buy_defaults_count_to_one(self):
        client = MagicMock()
        execute_tool_command(client, 'buy', {'name_id': 5})
        client.buy_items.assert_called_once_with([(1, 5)])

    def test_sell_defaults_count_to_one(self):
        client = MagicMock()
        execute_tool_command(client, 'sell', {'index': 3})
        client.sell_items.assert_called_once_with([(3, 1)])


class TestNavigation(unittest.TestCase):
    def setUp(self):
        self.client = GameClient()
        self.client.player.map_name = 'test'
        self.client._walk_step = MagicMock()

    def run_command(self, cmap, cmd, **args):
        with patch('tmw_mcp.commands.load_collision', return_value=cmap), \
                patch('tmw_mcp.maps.load_collision', return_value=cmap):
            return execute_tool_command(self.client, cmd, args)

    def test_lists_only_exits_reachable_without_crossing_another_warp(self):
        cmap = CollisionMap('test', 9, 1, [[True] * 9],
                            [(2, 0, 2, 1), (7, 0, 1, 1)])
        result = self.run_command(cmap, 'reachable_exits')
        self.assertTrue(result.startswith('Reachable exits on test (nearest first):'))
        self.assertIn('(2, 0): 2 steps', result)
        self.assertNotIn('(3, 0)', result)
        self.assertNotIn('(7, 0)', result)
        self.assertTrue(self.run_command(cmap, 'go_to_exit', x=7, y=0)
                        .startswith('Error: no walkable route'))
        self.client._walk_step.assert_not_called()

    def test_lists_warp_labels_and_destinations_from_tmx(self):
        tmx = b'''<map width="5" height="2" tilewidth="32" tileheight="32">
          <properties><property name="name" value="Hurnscald Indoor"/></properties>
          <layer name="Collision"><data encoding="csv">
            0,0,0,0,0,0,0,0,0,0
          </data></layer>
          <objectgroup>
            <object type="warp" name="To Hurnscald" x="32" y="0">
              <properties>
                <property name="dest_map" value="009-1"/>
                <property name="dest_x" value="25"/>
                <property name="dest_y">36</property>
              </properties>
            </object>
            <object type="warp" name="To Woodland" x="0" y="32"/>
            <object type="warp" x="128" y="0">
              <properties>
                <property name="dest_map" value="018-1"/>
                <property name="dest_x" value="invalid"/>
                <property name="dest_y" value="97"/>
              </properties>
            </object>
          </objectgroup>
        </map>'''
        self.client.player.map_name = 'warp-metadata-test'
        with patch('tmw_mcp.maps.default_manager') as manager:
            manager.return_value.ready.return_value = True
            manager.return_value.open.return_value = tmx
            result = execute_tool_command(self.client, 'reachable_exits', {})
            state = execute_tool_command(self.client, 'state', {})
            minimap = execute_tool_command(self.client, 'map', {})
            status = self.client.status_summary()
        label = 'warp-metadata-test (Hurnscald Indoor)'
        self.assertTrue(result.startswith(f'Reachable exits on {label} (nearest first):'))
        self.assertIn(f'map: {label}\n', state)
        self.assertTrue(minimap.startswith(f'Map around (0,0) on {label}:\n'))
        self.assertIn(f'Map: {label} (0,0)', status)
        self.assertIn('(1, 0): 1 step; To Hurnscald; '
                      'destination map 009-1 at (25, 36)', result)
        self.assertIn('(0, 1): 1 step; To Woodland; destination map unknown', result)
        incomplete = next(line for line in result.splitlines() if '(4, 0)' in line)
        self.assertTrue(incomplete.endswith('destination map 018-1'))

    def test_exit_route_detours_around_other_warp(self):
        cmap = CollisionMap('test', 5, 2, [[True] * 5 for _ in range(2)],
                            [(2, 0, 1, 1), (4, 0, 1, 1)])
        planned = cmap.find_path(0, 0, 4, 0, avoid_warps=True)
        self.assertNotIn((2, 0), planned)
        self.assertIn('(4, 0)', self.run_command(cmap, 'reachable_exits'))
        self.assertTrue(self.run_command(cmap, 'go_to_exit', x=4, y=0)
                        .startswith('Walking to exit'))
        self.assertEqual(self.client._path_goal, (4, 0))
        self.assertEqual(self.client._path_queue[-1], (4, 0))

    def test_long_walk_preserves_destination_and_segments(self):
        cmap = CollisionMap('test', 65, 1, [[True] * 65])
        self.assertEqual(self.run_command(cmap, 'walk', x=64, y=0),
                         'Pathfinding walk to (64,0)')
        self.client._walk_step.assert_called_once_with(20, 0)
        self.assertEqual(self.client._path_queue, [(40, 0), (60, 0), (64, 0)])

    def test_diagonal_segment_is_sent_without_overshooting(self):
        client = GameClient()
        client.map_conn = MagicMock()
        client._walk_step(20, 20)
        client.map_conn.send_packet.assert_called_once_with(build_walk(20, 20))

    def test_unvalidated_destinations_do_not_start_walking(self):
        cmap = CollisionMap('test', 3, 1, [[True, False, True]])
        for grid, cmd, x in ((cmap, 'go_to_exit', 2),
                             (cmap, 'walk', 2),
                             (None, 'walk', 64)):
            self.assertTrue(self.run_command(grid, cmd, x=x, y=0)
                            .startswith('Error:'))
        self.client._walk_step.assert_not_called()


if __name__ == '__main__':
    unittest.main()
