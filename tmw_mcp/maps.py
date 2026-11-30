"""
TMX map collision parser.

Reads TMX (Tiled) map files from the ResourceManager (zip overlay
populated from the update host), or, if ``TMW_CLIENT_DATA`` is set,
from that directory. Extracts the collision layer to determine
walkable tiles and the object layer for warp rectangles.
"""

import heapq
import math
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass

from .monsters import is_warp_being
from .resources import default_manager


@dataclass(frozen=True)
class WarpDestination:
    name: str = ''
    map_id: str = ''
    arrival: tuple[int, int] | None = None


@dataclass(frozen=True)
class ReachableExit:
    x: int
    y: int
    steps: int
    destination: WarpDestination = WarpDestination()


class CollisionMap:
    """Parsed collision data for a single map."""

    def __init__(self, name: str, width: int, height: int, data: list[list[bool]],
                 warps: list[tuple[int, int, int, int]] | None = None,
                 *, warp_destinations: list[WarpDestination] | None = None):
        self.name = name
        self.title = ''
        self.width = width
        self.height = height
        # data[y][x] = True means walkable
        self.data = data
        # warps: list of (tile_x, tile_y, tile_w, tile_h) rectangles
        self.warps = warps or []
        self.warp_destinations = warp_destinations or [
            WarpDestination() for _ in self.warps]

    def is_walkable(self, x: int, y: int) -> bool:
        if 0 <= x < self.width and 0 <= y < self.height:
            return self.data[y][x]
        return False

    def is_warp(self, x: int, y: int) -> bool:
        """Check if tile (x, y) is inside a warp zone."""
        for wx, wy, ww, wh in self.warps:
            if wx <= x < wx + ww and wy <= y < wy + wh:
                return True
        return False

    def render_around(self, px: int, py: int, radius: int = 10,
                      beings: dict = None, items: dict = None) -> str:
        """Render a text view of the map around position (px, py).

        Legend: . = walkable, # = wall, @ = player, W = warp, $ = item
        """
        lines = []
        for y in range(py - radius, py + radius + 1):
            row = []
            for x in range(px - radius, px + radius + 1):
                if x == px and y == py:
                    row.append('@')
                elif beings and any(b.x == x and b.y == y for b in beings.values()):
                    # Find the being at this position
                    for b in beings.values():
                        if b.x == x and b.y == y:
                            if is_warp_being(b):
                                row.append('W')
                            elif b.max_hp > 0 and b.name:
                                row.append('M')  # Monster with name
                            elif b.max_hp > 0:
                                row.append('m')  # Monster unnamed
                            else:
                                row.append('N')  # NPC
                            break
                elif items and any(i.x == x and i.y == y for i in items.values()):
                    row.append('$')
                elif not self.is_walkable(x, y):
                    row.append('#')
                else:
                    row.append('.')
            lines.append(''.join(row))
        return '\n'.join(lines)


    def _neighbors(self, x, y):
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1),
                       (-1, -1), (-1, 1), (1, -1), (1, 1)):
            nx, ny = x + dx, y + dy
            if not self.is_walkable(nx, ny):
                continue
            if dx and dy and not (self.is_walkable(nx, y)
                                  and self.is_walkable(x, ny)):
                continue
            yield nx, ny

    def reachable_exits(self, x: int, y: int) -> list[ReachableExit]:
        """Find the nearest reachable entrance tile and metadata for each warp."""
        if not self.is_walkable(x, y) or not self.warps:
            return []
        exits_by_tile = {}
        for i, (wx, wy, width, height) in enumerate(self.warps):
            for tx in range(max(0, wx), min(self.width, wx + width)):
                for ty in range(max(0, wy), min(self.height, wy + height)):
                    if self.is_walkable(tx, ty):
                        exits_by_tile.setdefault((tx, ty), []).append(i)
        remaining = set(range(len(self.warps)))
        seen = {(x, y)}
        frontier = deque([(x, y, 0)])
        exits = []
        while frontier and remaining:
            cx, cy, steps = frontier.popleft()
            warps = exits_by_tile.get((cx, cy), ())
            if warps and steps:
                for i in warps:
                    if i in remaining:
                        exits.append(ReachableExit(
                            cx, cy, steps, self.warp_destinations[i]))
                        remaining.remove(i)
                continue  # Stepping onto a warp ends this route.
            for tile in self._neighbors(cx, cy):
                if tile not in seen:
                    seen.add(tile)
                    frontier.append((*tile, steps + 1))
        return exits

    def find_path(self, sx: int, sy: int, gx: int, gy: int,
                  max_nodes: int = 50000, *,
                  avoid_warps: bool = False) -> list[tuple[int, int]] | None:
        """A* pathfinding from (sx,sy) to (gx,gy). Returns list of (x,y) or None."""
        if not self.is_walkable(gx, gy) or not self.is_walkable(sx, sy):
            return None
        if sx == gx and sy == gy:
            return [(sx, sy)]

        SQRT2 = math.sqrt(2)
        # Chebyshev-style heuristic for 8-dir movement
        def h(x, y):
            dx, dy = abs(x - gx), abs(y - gy)
            return max(dx, dy) + (SQRT2 - 1) * min(dx, dy)

        # (f, counter, x, y)
        counter = 0
        open_heap = [(h(sx, sy), counter, sx, sy)]
        g_score = {(sx, sy): 0.0}
        came_from = {}
        visited = 0

        while open_heap:
            f, _, cx, cy = heapq.heappop(open_heap)
            if cx == gx and cy == gy:
                # Reconstruct path
                path = [(gx, gy)]
                while (cx, cy) in came_from:
                    cx, cy = came_from[(cx, cy)]
                    path.append((cx, cy))
                path.reverse()
                return path

            cur_g = g_score.get((cx, cy))
            if cur_g is None or f - h(cx, cy) > cur_g + 1e-6:
                continue  # stale entry

            visited += 1
            if visited > max_nodes:
                return None

            for nx, ny in self._neighbors(cx, cy):
                if avoid_warps and (nx, ny) != (gx, gy) and self.is_warp(nx, ny):
                    continue
                cost = SQRT2 if nx != cx and ny != cy else 1.0
                ng = cur_g + cost
                if ng < g_score.get((nx, ny), float('inf')):
                    g_score[(nx, ny)] = ng
                    counter += 1
                    heapq.heappush(open_heap, (ng + h(nx, ny), counter, nx, ny))
                    came_from[(nx, ny)] = (cx, cy)

        return None


# Cache of loaded collision maps
_cache: dict[str, CollisionMap] = {}


def map_label(map_name: str, cmap: CollisionMap | None) -> str:
    """Show the map ID alongside the client-data title when available."""
    return f'{map_name} ({cmap.title})' if cmap and cmap.title else map_name


def load_collision(map_name: str) -> CollisionMap | None:
    """Load collision data for a map.

    map_name should be like '029-1' (without .tmx extension). Returns
    None if the resource overlay is empty (no update host fetched yet,
    no override dir) or the map is missing.
    """
    if map_name in _cache:
        return _cache[map_name]

    rm = default_manager()
    if not rm.ready():
        return None
    try:
        data = rm.open(f'maps/{map_name}.tmx')
    except FileNotFoundError:
        return None

    root = ET.fromstring(data)

    map_width = int(root.get('width', 0))
    map_height = int(root.get('height', 0))

    # Find the Collision layer
    collision_data = None
    for layer in root.findall('layer'):
        if layer.get('name', '').lower() == 'collision':
            data_elem = layer.find('data')
            if data_elem is not None and data_elem.get('encoding') == 'csv':
                csv_text = data_elem.text.strip()
                rows = []
                values = [int(v.strip()) for v in csv_text.split(',') if v.strip()]
                # Convert flat list to 2D grid
                for y in range(map_height):
                    row = []
                    for x in range(map_width):
                        idx = y * map_width + x
                        if idx < len(values):
                            # GID 0 = no tile = walkable
                            # GID 1 = collision tile 1 (walkable marker in some maps)
                            # GID 2 = collision tile 2 (wall)
                            # Treat 0 and 1 as walkable, 2 as wall
                            row.append(values[idx] != 2)
                        else:
                            row.append(False)
                    rows.append(row)
                collision_data = rows
            break

    if collision_data is None:
        return None

    # Parse warp zones from object layers
    tile_w = int(root.get('tilewidth', 32))
    tile_h = int(root.get('tileheight', 32))
    warps = []
    destinations = []
    for objgroup in root.findall('objectgroup'):
        for obj in objgroup.findall('object'):
            if obj.get('type', '').lower() == 'warp':
                px = int(float(obj.get('x', 0)))
                py = int(float(obj.get('y', 0)))
                pw = int(float(obj.get('width', tile_w)))
                ph = int(float(obj.get('height', tile_h)))
                # Convert pixel coords to tile coords
                warps.append((px // tile_w, py // tile_h,
                              max(1, pw // tile_w), max(1, ph // tile_h)))
                properties = {p.get('name'): p.get('value', p.text or '').strip()
                              for p in obj.findall('properties/property')}
                try:
                    arrival = (int(properties['dest_x']),
                               int(properties['dest_y']))
                except (KeyError, ValueError):
                    arrival = None
                destinations.append(WarpDestination(
                    name=obj.get('name', '').strip(),
                    map_id=properties.get('dest_map', ''),
                    arrival=arrival))

    cmap = CollisionMap(map_name, map_width, map_height, collision_data, warps,
                        warp_destinations=destinations)
    title = root.find("./properties/property[@name='name']")
    if title is not None:
        cmap.title = ' '.join((title.get('value') or title.text or '').split())[:120]
    _cache[map_name] = cmap
    return cmap


def _reset_for_tests() -> None:
    """Drop the collision cache. Used by tests; not part of the API."""
    _cache.clear()
