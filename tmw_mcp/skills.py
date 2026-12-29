"""Display learned skills using the same client data as the game."""

import xml.etree.ElementTree as ET
from functools import lru_cache

from .game import GameClient
from .resources import ResourceManager, default_manager


@lru_cache(maxsize=1)
def _names(resources: ResourceManager) -> dict[int, str]:
    try:
        root = ET.fromstring(resources.open('skills.xml'))
    except (OSError, ET.ParseError):
        return {}
    names = {}
    for skill in root.iter('skill'):
        skill_id = skill.get('id', '')
        name = skill.get('name', '').strip()
        if skill_id.isdecimal() and name:
            names[int(skill_id)] = name
    return names


def skill_name(skill_id: int) -> str:
    resources = default_manager()
    names = _names(resources) if resources.ready() else {}
    return names.get(skill_id, f'skill #{skill_id}')


def format_skills(client: GameClient) -> str:
    points = client.player.skill_point
    lines = [f'Unspent skill points: {points}.']
    if client.last_skill_raise and client.last_skill_raise.pending:
        lines.append('Waiting for confirmation of a skill increase.')
    if client.skills is None:
        lines.append('Waiting for the learned skill list.')
    elif not client.skills:
        lines.append('No learned skills.')
    else:
        lines.append('Learned skills by ID:')
        for skill in client.skills.values():
            focus = ' (focused)' if skill.flags & 0x04 else ''
            if skill.can_raise:
                unit = 'point' if skill.cost == 1 else 'points'
                detail = f'level {skill.level + 1} costs {skill.cost} {unit}'
                if points < skill.cost:
                    detail += ' (insufficient points)'
            else:
                detail = 'cannot raise with points'
            lines.append(f'[{skill.skill_id}] {skill_name(skill.skill_id)} '
                         f'level {skill.level}{focus}, {detail}')
    return '\n'.join(lines)
