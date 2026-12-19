"""Rebuild project identities from current pair decisions, without inferring missing links."""

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json


IDENTITY = {"same", "renamed"}
PART = {"left_part_of_right", "right_part_of_left"}


def _hold(row, reason):
    row.update(proposedRelation=row["relation"], relation="hold", reason=reason)


def _components(adjacency, starts):
    seen = set()
    for start in starts:
        if start in seen:
            continue
        members = []
        stack = [start]
        while stack:
            node = stack.pop()
            if node not in seen:
                seen.add(node)
                members.append(node)
                stack.extend(adjacency.get(node, ()))
        yield sorted(members)


def _cycles(parents):
    # Kosaraju's two iterative passes find cycles even when one member has
    # multiple parents. A branch leading into a cycle stays outside it.
    reverse = defaultdict(set)
    seen, order = set(), []
    for start in parents:
        stack = [(start, False)]
        while stack:
            node, finished = stack.pop()
            if finished:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                for parent in parents.get(node, ()):
                    reverse[parent].add(node)
                    stack.append((parent, False))
    return {node: group[0] for group in _components(reverse, reversed(order)) if len(group) > 1 for node in group}


def resolve_graph(decisions: list[dict]) -> tuple[list[dict], list[dict]]:
    """Resolve unique, ordered record pairs. A hold preserves the original proposal."""
    rows = sorted(deepcopy(decisions), key=lambda row: (row["left"], row["right"]))
    keys = [(r["left"], r["right"]) for r in rows]
    if (len(set(keys)) != len(keys) or any(a >= b for a, b in keys)
            or any(r["relation"] not in IDENTITY | PART | {"related", "distinct", "hold"} for r in rows)):
        raise ValueError("Ambiguous or invalid pair")
    adjacent, children, edges = defaultdict(set), set(), []
    for row in rows:
        a, b = row["left"], row["right"]
        if row["relation"] == "right_part_of_left":
            a, b = b, a
        edges.append((a, b, row))
        if row["relation"] in IDENTITY:
            adjacent[a].add(b)
            adjacent[b].add(a)
        elif row["relation"] in PART:
            children.add(a)

    # A pending third registration must not undo two explicitly linked
    # official rows. Drop speculative attachments to a partial component first.
    trusted = {r["left"] for r in rows if r.get("mode") == "rule" and r["relation"] in IDENTITY}
    if trusted:
        incomplete = {node for group in _components(adjacent, adjacent)
                      if trusted.intersection(group) and any(len(adjacent[k]) != len(group) - 1 for k in group)
                      for node in group}
        for a, b, row in edges:
            if a in incomplete and row.get("mode") == "ai" and row["relation"] in IDENTITY:
                adjacent[a].remove(b)
                adjacent[b].remove(a)
                _hold(row, "incomplete_identity")
        adjacent = {key: group for key, group in adjacent.items() if group}

    # A chain cannot establish identity. Picking a maximal subset would depend
    # on an arbitrary tie-break, so defer the whole disputed component.
    owner, rejected, candidates = {}, {}, []
    for members in _components(adjacent, adjacent):
        if any(len(adjacent[key]) != len(members) - 1 for key in members):
            rejected.update(dict.fromkeys(members, "incomplete_identity"))
        elif len(children.intersection(members)) > 1:
            # Two separately scoped parts could be siblings, even under one parent.
            rejected.update(dict.fromkeys(members, "separate_parts"))
        else:
            owner.update(dict.fromkeys(members, members[0]))
            candidates.append(members)

    projected = defaultdict(set)
    for a, b, row in edges:
        if row["relation"] in PART:
            projected[owner.get(a, a)].add(owner.get(b, b))
    cyclic = _cycles(projected)
    # A cycle can invalidate an alias of a parent. Compare the remaining
    # relationships again with that alias split back into separate records.
    final = {key: root for key, root in owner.items() if root not in cyclic}
    parents, relations = defaultdict(set), defaultdict(set)
    for a, b, row in edges:
        relation = row["relation"]
        if relation in IDENTITY or relation == "hold":
            continue
        left, right = final.get(a, a), final.get(b, b)
        if relation in PART:
            parents[left].add(right)
            relation = "part"
        relations[frozenset((left, right))].add(relation)

    for a, b, row in edges:
        relation = row["relation"]
        left, right = owner.get(a, a), owner.get(b, b)
        if relation in IDENTITY:
            if left in rejected:
                _hold(row, rejected[left])
            elif left in cyclic:
                _hold(row, "part_cycle")
        elif relation in PART and left in cyclic and cyclic[left] == cyclic.get(right):
            _hold(row, "part_cycle")
        elif relation in PART or relation == "related":
            left, right = final.get(a, a), final.get(b, b)
            if len(relations[frozenset((left, right))]) > 1:
                _hold(row, "conflicting_relations")
            elif relation in PART and len(parents[left]) > 1:
                _hold(row, "multiple_parents")

    groups = []
    for members in candidates:
        if members[0] not in cyclic:
            encoded = json.dumps(members, ensure_ascii=False, separators=(",", ":")).encode()
            groups.append({"id": "project-" + sha256(encoded).hexdigest()[:24], "members": members})
    return rows, sorted(groups, key=lambda group: group["members"])
