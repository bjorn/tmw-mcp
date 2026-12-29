import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tmw_mcp.bot import format_event, is_wakeup_event
from tmw_mcp.commands import execute_tool_command
from tmw_mcp.game import GameClient
from tmw_mcp.packets import CharInfo, SkillInfo, parse_packet
from tmw_mcp.skills import skill_name


def skill_list(*rows):
    # Include nonzero type, casting SP and range to catch offset mistakes.
    body = b''.join(struct.pack('<6H24xB', skill_id, 7, flags, level, 31, 4, can_raise)
                    for skill_id, level, flags, can_raise in rows)
    return struct.pack('<HH', 0x010f, len(body) + 4) + body


class SkillsTest(unittest.TestCase):
    def setUp(self):
        self.client = GameClient()
        self.sent = []
        self.client.map_conn = SimpleNamespace(send_packet=self.sent.append)
        resources = patch('tmw_mcp.skills.default_manager')
        self.addCleanup(resources.stop)
        self.resources = resources.start().return_value
        self.resources.open.return_value = (
            b'<skills><set><skill id="339" name="Focusing"/>'
            b'<skill id="352" name="Speed"/></set></skills>')

    def receive(self, data):
        code, = struct.unpack_from('<H', data)
        return self.client._handle_packet(parse_packet(code, data))

    def points(self, amount):
        self.receive(struct.pack('<HHI', 0x00b0, 12, amount))

    def test_snapshot_replaces_skills_and_separates_point_pools(self):
        c = self.client
        self.assertIn('Waiting', execute_tool_command(c, 'skills', {}))
        self.receive(struct.pack('<HHI', 0x00b0, 9, 41))
        self.points(2)
        event, _ = self.receive(skill_list((339, 1, 0, 0), (352, 3, 5, 1)))
        self.assertEqual(event, 'skills')
        self.assertEqual(c.skills[352], SkillInfo(352, 3, True, 5))
        with patch('tmw_mcp.commands.load_collision', return_value=None):
            state = execute_tool_command(c, 'state', {})
        self.assertIn('status_point: 41', state)
        self.assertIn('Unspent skill points: 2', state)
        self.assertIn('[339] Focusing level 1, cannot raise with points', state)
        self.assertIn('[352] Speed level 3 (focused), level 4 costs 3 points (insufficient', state)
        self.receive(skill_list((352, 2, 1, 1)))
        self.assertEqual(c.skills, {352: SkillInfo(352, 2, True, 1)})
        self.receive(skill_list())
        self.assertIn('No learned skills', execute_tool_command(c, 'skills', {}))
        self.assertEqual(self.sent, [])

    def test_malformed_snapshot_does_not_clear_skills(self):
        data = skill_list((352, 1, 5, 1))
        self.receive(data)
        for bad in (data[:-1], data + b'x', struct.pack('<HHB', 0x010f, 5, 0)):
            self.receive(bad)
            self.assertEqual(self.client.skills[352].level, 1)

    def test_names_resolve_when_the_overlay_is_ready(self):
        self.resources.ready.return_value = False
        self.assertEqual(skill_name(352), 'skill #352')
        self.resources.ready.return_value = True
        self.assertEqual(skill_name(352), 'Speed')
        self.assertEqual(skill_name(45), 'skill #45')
        self.resources.open.assert_called_once_with('skills.xml')

    def test_raise_waits_for_matching_ack_and_new_balance(self):
        c = self.client
        self.receive(skill_list((352, 8, 5, 1), (350, 2, 1, 1)))
        self.points(8)
        args = {'skill_id': 352, 'level': 9}
        self.assertIn('Requested Speed level 9', execute_tool_command(c, 'skill_up', args))
        request = c.last_skill_raise
        self.assertEqual(self.sent, [b'\x12\x01\x60\x01'])
        self.assertEqual((c.skills[352].level, c.player.skill_point), (8, 8))
        self.assertTrue(execute_tool_command(c, 'skill_up', args).startswith('Error'))
        self.receive(struct.pack('<5HB', 0x010e, 350, 3, 0, 0, 1))
        self.points(8)
        self.assertFalse(request.acknowledged)
        event = self.receive(struct.pack('<5HB', 0x010e, 352, 9, 31, 4, 0))
        self.assertTrue(is_wakeup_event(c, *event))
        self.assertIn('Speed reached level 9', format_event(c, *event))
        self.assertEqual(c.skills[352], SkillInfo(352, 9, False, 5))
        self.assertTrue(request.pending)
        self.receive(struct.pack('<HHI', 0x00b0, 9, 9))
        self.assertIsNone(request.points_left)
        self.points(0)
        self.assertFalse(request.pending)
        self.assertEqual(request.points_left, 0)
        self.assertEqual(c.player.skill_point, 0)
        self.points(20)
        self.assertEqual(request.points_left, 0)
        self.assertEqual(len(self.sent), 1)

    def test_reject_invalid_unaffordable_or_stale_increases(self):
        c = self.client
        self.points(2)
        args = {'skill_id': 352, 'level': 3}
        self.assertIn('Waiting', execute_tool_command(c, 'skill_up', args))
        self.receive(skill_list((339, 1, 0, 0), (352, 2, 5, 1), (350, 3, 1, 1)))
        for invalid in ({}, dict(args, extra=1), dict(args, level=4),
                        dict(args, level=2), dict(args, level=3.0),
                        dict(args, skill_id=True), dict(args, skill_id='352'),
                        dict(args, skill_id=45), dict(args, skill_id=339, level=2),
                        dict(args, skill_id=350, level=4)):
            with self.subTest(invalid=invalid):
                self.assertTrue(execute_tool_command(c, 'skill_up', invalid).startswith('Error'))
        self.assertEqual(self.sent, [])
        self.points(12)
        execute_tool_command(c, 'skill_up', args)
        self.receive(struct.pack('<5HB', 0x010e, 352, 3, 0, 0, 1))
        self.points(10)
        self.assertIn('next level', execute_tool_command(c, 'skill_up', args))
        self.assertEqual(len(self.sent), 1)

    def test_login_resets_previous_character_skills(self):
        c = self.client
        self.receive(skill_list((352, 2, 5, 1)))
        self.points(10)
        c.raise_skill(352, 3)
        c.characters = [CharInfo(skill_point=7)]
        server = SimpleNamespace(name='test', ip='localhost', port=6122, users=0)
        c.login = Mock(return_value=SimpleNamespace(servers=[server]))
        c.connect_char_server = Mock()
        c.select_character = Mock()
        c.connect_map_server = Mock()
        self.assertTrue(c.full_login('test', 'test'))
        self.assertIsNone(c.skills)
        self.assertIsNone(c.last_skill_raise)
        self.assertEqual(c.player.skill_point, 7)
