"""Place equipment on a drawing and run the pipes, so nobody has to work out pixels."""

from __future__ import annotations

import heapq
from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Set, Tuple

GRID = 10
STEP = {"right": (1, 0), "left": (-1, 0), "down": (0, 1), "up": (0, -1)}
OPPOSITE = {"right": "left", "left": "right", "down": "up", "up": "down"}
BEND, CROSS, SHARE = 5, 7, 14
Rect = Tuple[float, float, float, float]     # x, y, width, height
End = Tuple[int, int, str]                   # x, y and the direction the port faces


def snap(v: float) -> int:
    return int(round(v / GRID)) * GRID


def assign_cells(ids: Sequence[str], links: Sequence[Tuple[str, str]],
                 fixed: Dict[str, Tuple[float, float]]) -> Dict[str, Tuple[float, float]]:
    """A (column, row) for each item: columns follow the flow, rows keep connected items level."""
    after: Dict[str, List[str]] = defaultdict(list)
    before: Dict[str, List[str]] = defaultdict(list)
    state: Dict[str, int] = {}

    def visit(root: str) -> None:       # depth first, leaving out links that would close a loop
        stack = [(root, iter(raw[root]))]
        state[root] = 1
        while stack:
            node, todo = stack[-1]
            for n in todo:
                if state.get(n) == 1:
                    continue
                after[node].append(n)
                before[n].append(node)
                if n not in state:
                    state[n] = 1
                    stack.append((n, iter(raw[n])))
                    break
            else:
                state[node] = 2
                stack.pop()

    raw: Dict[str, List[str]] = defaultdict(list)
    for a, b in links:
        if a != b and b not in raw[a]:
            raw[a].append(b)
    starts = [i for i in ids if not any(i == b for _, b in links)]
    for i in list(starts) + list(ids):
        if i not in state:
            visit(i)

    column: Dict[str, int] = {}
    waiting = {i: len(before[i]) for i in ids}
    ready = [i for i in ids if not waiting[i]]
    order: List[str] = []
    while ready:
        i = ready.pop(0)
        order.append(i)
        column[i] = max((column[b] + 1 for b in before[i]), default=0)
        for n in after[i]:
            waiting[n] -= 1
            if not waiting[n]:
                ready.append(n)
    # Pull sources up against what they feed, so a side stream joins next to its user.
    for i in reversed(order):
        if not before[i] and after[i]:
            column[i] = max(0, min(column[n] for n in after[i]) - 1)

    cells: Dict[str, Tuple[float, float]] = {}
    for c in range(max(column.values(), default=0) + 1):
        here = [i for i in order if column[i] == c]

        def wish(i: str) -> float:
            rows = [cells[b][1] for b in before[i] if b in cells]
            return sum(rows) / len(rows) if rows else float(ids.index(i)) if c == 0 else 1e6 + ids.index(i)

        here.sort(key=wish)
        known = [wish(i) for i in here if wish(i) < 1e6]
        middle = sum(known) / len(known) if known and c else (len(here) - 1) / 2
        for k, i in enumerate(here):
            cells[i] = (c, middle - (len(here) - 1) / 2 + k)
    # Sources that feed a single item look best level with it when that spot is free.
    for i in order:
        if not before[i] and len(after[i]) == 1:
            spot = (cells[i][0], cells[after[i][0]][1])
            if all(abs(o[1] - spot[1]) >= 1 or o[0] != spot[0] for k, o in cells.items() if k != i):
                cells[i] = spot
    cells.update(fixed)
    low = min((r for _, r in cells.values()), default=0)
    return {i: (c, r - low) for i, (c, r) in cells.items()}


def related(a: Tuple[str, str], b: Tuple[str, str]) -> bool:
    """Lines that leave the same place, or arrive at the same place, may run as one."""
    return a[0] == b[0] or a[1] == b[1]


def place_beside(cells: Dict[str, Tuple[float, float]], ids: Sequence[str],
                 links: Sequence[Tuple[str, str]]) -> Dict[str, Tuple[float, float]]:
    """Add side streams around a main line that already has its place."""
    cells = dict(cells)
    todo = [i for i in ids if i not in cells]
    while todo:
        for i in todo:
            down = next((b for a, b in links if a == i and b in cells), None)
            up = next((a for a, b in links if b == i and a in cells), None)
            if down or up:
                break
        else:       # nothing left touches the main line, so start a new row under it
            low = max((r for _, r in cells.values()), default=-1) + 1
            cells.update({k: (c, r + low) for k, (c, r) in assign_cells(todo, [x for x in links if x[0] in todo and x[1] in todo], {}).items()})
            break
        column, row = cells[down or up]     # type: ignore[index]
        column = column - 1 if down else column + 1
        if column < 0:
            cells = {k: (c + 1, r) for k, (c, r) in cells.items()}
            column = 0
        for step in (0, 1, -1, 2, -2, 3, -3, 4, 5, 6, 7, 8, 9, *range(10, 130)):
            if all(c != column or abs(r - row - step) >= 1 for c, r in cells.values()):
                cells[i] = (column, row + step)
                break
        todo.remove(i)
    least = min((r for _, r in cells.values()), default=0)
    return {k: (c, r - least) for k, (c, r) in cells.items()}


class Router:
    """Right angled pipe runs that stay off equipment and text."""

    def __init__(self, width: int, height: int, blocks: Sequence[Rect]):
        self.w, self.h = width // GRID + 1, height // GRID + 1
        self.solid: Set[Tuple[int, int]] = set()
        self.near: Set[Tuple[int, int]] = set()
        for x, y, w, h in blocks:
            for gx in range(int(x // GRID) - 1, int((x + w) // GRID) + 2):
                for gy in range(int(y // GRID) - 1, int((y + h) // GRID) + 2):
                    px, py = gx * GRID, gy * GRID
                    if x <= px <= x + w and y <= py <= y + h:
                        self.solid.add((gx, gy))
                    elif x - GRID < px < x + w + GRID and y - GRID < py < y + h + GRID:
                        self.near.add((gx, gy))
        self.used: Dict[Tuple[int, int], List[Tuple[bool, Tuple[str, str]]]] = defaultdict(list)  # (horizontal, (from, to))

    def route(self, starts: Sequence[End], ends: Sequence[End], name: Tuple[str, str]
              ) -> Optional[Tuple[List[Tuple[int, int]], List[Tuple[int, int, bool]]]]:
        """Corner points from one of the starts to one of the ends, and the places it crosses other lines."""
        for margin in (True, False):
            points = self._search(starts, ends, name, margin)
            if points:
                break
        else:
            return None
        cells = [(x // GRID, y // GRID) for x, y in points]
        track: List[Tuple[Tuple[int, int], bool]] = []
        for (ax, ay), (bx, by) in zip(cells, cells[1:]):
            dx, dy = (bx > ax) - (bx < ax), (by > ay) - (by < ay)
            while (ax, ay) != (bx, by):
                track.append(((ax, ay), dx != 0))
                ax, ay = ax + dx, ay + dy
            track.append(((bx, by), dx != 0))
        crossings = [(c[0] * GRID, c[1] * GRID, flat) for c, flat in track
                     if any(f != flat and not related(o, name) for f, o in self.used.get(c, ()))]
        for c, flat in track:
            self.used[c].append((flat, name))
        return points, crossings

    def _search(self, starts, ends, name, margin) -> Optional[List[Tuple[int, int]]]:
        goal: Dict[Tuple[int, int, str], End] = {}
        opened: Set[Tuple[int, int]] = set()
        for x, y, side in ends:
            dx, dy = STEP[side]
            cell = (x // GRID + dx * 2, y // GRID + dy * 2)
            goal[(cell[0], cell[1], OPPOSITE[side])] = (x, y, side)
            opened |= {cell, (x // GRID + dx, y // GRID + dy)}
        queue: List[Tuple[float, int, Tuple[int, int, str]]] = []
        cost: Dict[Tuple[int, int, str], float] = {}
        came: Dict[Tuple[int, int, str], Optional[Tuple[int, int, str]]] = {}
        origin: Dict[Tuple[int, int, str], End] = {}
        for x, y, side in starts:
            dx, dy = STEP[side]
            s = (x // GRID + dx * 2, y // GRID + dy * 2, side)
            cost[s], came[s], origin[s] = 0, None, (x, y, side)
            opened.add(s[:2])
            heapq.heappush(queue, (0, len(queue), s))
        targets = [g[:2] for g in goal]
        blocked = self.solid | (self.near if margin else set())
        n = len(queue)
        done: Set[Tuple[int, int, str]] = set()
        while queue:
            _, _, here = heapq.heappop(queue)
            if here in done:
                continue
            done.add(here)
            if here in goal:
                return self._trace(here, goal[here], came, origin)
            x, y, side = here
            for turn, (dx, dy) in STEP.items():
                if turn == OPPOSITE[side]:
                    continue
                cell = (x + dx, y + dy)
                if not (0 <= cell[0] < self.w and 0 <= cell[1] < self.h) or (cell in blocked and cell not in opened):
                    continue
                extra = 0.0
                for flat, other in self.used.get(cell, ()):
                    if not related(other, name):
                        extra += SHARE if flat == (dx != 0) else CROSS
                new = cost[here] + 1 + (BEND if turn != side else 0) + extra
                key = (cell[0], cell[1], turn)
                if new < cost.get(key, 1e18):
                    cost[key], came[key] = new, here
                    guess = min(abs(cell[0] - a) + abs(cell[1] - b) for a, b in targets)
                    n += 1
                    heapq.heappush(queue, (new + guess, n, key))
        return None

    @staticmethod
    def _trace(here, end: End, came, origin) -> List[Tuple[int, int]]:
        cells = [(end[0], end[1])]
        while here is not None:
            cells.append((here[0] * GRID, here[1] * GRID))
            last, here = here, came[here]
        cells.append(origin[last][:2])
        cells.reverse()
        out = [cells[0]]
        for i in range(1, len(cells) - 1):
            (ax, ay), (bx, by), (cx, cy) = out[-1], cells[i], cells[i + 1]
            if (ax == bx == cx) or (ay == by == cy):
                continue
            out.append((bx, by))
        return out + [cells[-1]]
