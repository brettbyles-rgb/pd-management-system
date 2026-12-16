"""ID-keyed family baselines and leaf exceptions (internal tiers 0/1/2)."""
from __future__ import annotations

from functools import lru_cache


def automatic_match(left, right):
    """An identical unit or a shared named sub-family has an intrinsic relationship."""
    family, subfamily, _ = left
    return bool(family and family == right[0] and
                (left == right or (subfamily and subfamily == right[1])))


class AdjacencyResolver:
    def __init__(self, nodes, tiers):
        self.nodes = {str(k): dict(v) for k, v in nodes.items()}
        if "1014010000" in self.nodes:
            self.nodes["1014010000"]["parent_code"] = "1014000000"
        self.tiers = tiers
        self.children = {}
        for code, node in self.nodes.items():
            parent = str(node.get("parent_code") or "")
            if parent and parent != code:
                self.children.setdefault(parent, []).append(code)

    def path(self, code):
        result = [None, None, None]
        seen = set()
        while code and code not in seen:
            seen.add(code)
            node = self.nodes.get(code)
            if not node:
                break
            level = node["level"].lower()
            index = {"job family": 0, "sub-family": 1, "specialisation": 2}.get(level)
            if index is not None:
                result[index] = code
            code = str(node.get("parent_code") or "")
        return tuple(result)

    @lru_cache(maxsize=None)
    def leaves(self, code):
        pending, seen, leaves = [code], set(), set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            children = self.children.get(current, [])
            if children:
                pending.extend(children)
            else:
                leaves.add(current)
        return frozenset(leaves)

    @lru_cache(maxsize=None)
    def tier(self, unit_a, unit_b):
        family_a, *_ = self.path(unit_a)
        family_b, *_ = self.path(unit_b)
        if not family_a or not family_b:
            return 2
        baseline = 2 if family_a == family_b else self.tiers.get((family_a, family_b), 2)
        # Lower internal tier means stronger adjacency. Explicit distant entries
        # are respected; absent leaf cells inherit the baseline.
        return min((self.tiers.get((a, b), baseline)
                    for a in self.leaves(unit_a) for b in self.leaves(unit_b)), default=baseline)
