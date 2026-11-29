"""
Item name lookup from the resource overlay.

Reads ``items.xml`` (and any ``items/*.xml`` shards) from the
:class:`~tmw_mcp.resources.ResourceManager` zip overlay populated
from the update host on first login. ``TMW_CLIENT_DATA`` points the
overlay at a filesystem directory instead for local development. The
parser also pulls a few combat-relevant attributes (attack range,
type) so the client can reason about equipped weapons / ammo without
waiting for server status updates.
"""

import logging
import xml.etree.ElementTree as ET

from .resources import default_manager

log = logging.getLogger(__name__)

_name_cache: dict[int, str] = {}
_meta_cache: dict[int, dict] = {}
_loaded = False


def load_item_names():
    """Populate the item caches from the resource overlay if available.

    Safe to call repeatedly; subsequent calls are a no-op once at least
    one item has been registered. If the resource manager is not ready
    yet (no update host fetched, no override dir), this returns quietly
    and the next lookup will simply fall back to the synthetic name.

    The TMW client data ships per-item XML leaves under
    ``items/<category>/itemNNNN_X.xml`` reached via a chain of
    ``<include name="..."/>`` directives starting at ``items.xml``. We
    follow that chain here so every reachable item lands in the cache.
    """
    global _loaded
    if _loaded:
        return
    rm = default_manager()
    if not rm.ready():
        return

    _load_with_includes('items.xml')

    if _name_cache:
        _loaded = True


def _load_with_includes(path: str) -> None:
    """Resolve ``<include name="..."/>`` directives recursively from ``path``.

    Each visited XML file is also passed through :func:`_parse_xml` to
    pick up any inline ``<item>`` entries (leaves), so include hubs that
    happen to also carry items still work. Missing referenced files are
    logged at debug level and skipped -- the manifest is not perfectly
    consistent across overlays.
    """
    rm = default_manager()
    visited: set[str] = set()
    stack: list[str] = [path]
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        try:
            data = rm.open(current)
        except FileNotFoundError:
            log.debug('include not found: %s', current)
            continue
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            log.debug('parse error in %s', current)
            continue
        # Parse any inline <item> entries on this node.
        _parse_root(root)
        # Queue any <include> children.
        for inc in root.iter('include'):
            name = inc.get('name')
            if name and name not in visited:
                stack.append(name)


def _parse_xml(data: bytes) -> None:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return
    _parse_root(root)


def _parse_root(root: ET.Element) -> None:
    for item in root.iter('item'):
        item_id = item.get('id')
        name = item.get('name')
        if not (item_id and name):
            continue
        try:
            iid = int(item_id)
        except ValueError:
            continue
        _name_cache[iid] = name
        ar = item.get('attack-range')
        try:
            ar_int = int(ar) if ar is not None else None
        except ValueError:
            ar_int = None
        try:
            weight = int(item.get('weight', ''))
        except ValueError:
            weight = -1
        _meta_cache[iid] = {
            'name': name,
            'description': ' '.join(item.get('description', '').split())[:600],
            'attack_range': ar_int,
            'type': item.get('type') or None,
            'weight': weight if weight >= 0 else None,
            'sell_protected': item.get('sellProtected', '').strip().lower() in ('true', '1'),
        }


def item_name(item_id: int) -> str:
    """Get item name by ID, or ``item#ID`` if unknown."""
    load_item_names()
    return _name_cache.get(item_id, f'item#{item_id}')


def describe_item(selector: str) -> str:
    """Client facts only; flavor text is not a price, drop table or quest flag."""
    load_item_names()
    matches = [i for i, name in _name_cache.items() if str(i) == selector or
               name.casefold() == selector.casefold()]
    if len(matches) != 1:
        return ('Multiple items match; use an item ID.' if matches else
                'No matching item in available client data.')
    iid = matches[0]
    info = _meta_cache[iid]
    return (f'Client item data: {info["name"]} (ID {iid}){sale_warning(iid)}; '
            f'type: {info["type"] or "unknown"}; {stack_weight_text(iid, 1)}. '
            f'Description: {info["description"] or "not provided"}')


def item_weight(item_id: int) -> int | None:
    """Raw server weight units per item, as advertised by client data."""
    load_item_names()
    return _meta_cache.get(item_id, {}).get('weight')


def sale_warning(item_id: int) -> str:
    """Display hint from client data, not a server restriction or part of the name."""
    load_item_names()
    return ' [do not sell]' if _meta_cache.get(item_id, {}).get('sell_protected') else ''


def stack_weight_text(item_id: int, amount: int) -> str:
    unit = item_weight(item_id)
    if unit is None:
        return 'weight unknown'
    return f'weight {unit} each, {unit * amount} total'


def pickup_weight_text(item_id: int, amount: int, weight: int, maximum: int) -> str:
    unit = item_weight(item_id)
    if unit is None:
        return 'weight unknown'
    total = unit * amount
    text = f'weight {unit} each, {total} total'
    if maximum > 0:
        after = weight + total
        if after > maximum:
            text += '; too heavy to pick up'
        elif total and after * 2 >= maximum:
            text += f'; would carry {100 * after / maximum:.1f}% of capacity'
    return text


def load_text(weight: int, maximum: int) -> str:
    if maximum <= 0:
        return f'{weight}, capacity unknown'
    return f'{weight}/{maximum} ({100 * weight / maximum:.1f}%, {max(0, maximum - weight)} free)'


def item_attack_range(item_id: int) -> int | None:
    """Return the ``attack-range`` attribute for a weapon, or None."""
    load_item_names()
    info = _meta_cache.get(item_id)
    return info['attack_range'] if info else None


def item_type(item_id: int) -> str | None:
    """Return the ``type`` attribute (e.g. ``equip-2hand``, ``equip-ammo``)."""
    load_item_names()
    info = _meta_cache.get(item_id)
    return info['type'] if info else None


def is_ammo(item_id: int) -> bool:
    """True for ammo items (Arrow, Snowball, Sling Bullet, ...)."""
    return item_type(item_id) == 'equip-ammo'


def _reset_for_tests() -> None:
    """Drop the module-level caches. Used by tests; not part of the API."""
    global _loaded
    _name_cache.clear()
    _meta_cache.clear()
    _loaded = False
