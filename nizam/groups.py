"""Groups of agents: an ordered list of {"name", "agents": [roots], "rest"?}.

An agent is in at most one group. Agents in none belong to the group marked "rest", or to an
implied last group called Other when no group is.
"""
from __future__ import annotations

OTHER = "Other"


def clean(groups) -> list[dict]:
    out, seen, taken, rest = [], set(), set(), False
    for g in groups if isinstance(groups, list) else []:
        name = " ".join(str(g.get("name") or "").split())[:40] if isinstance(g, dict) else ""
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        roots = [r for r in g.get("agents") or [] if isinstance(r, str) and r not in taken]
        taken.update(roots)
        entry = {"name": name, "agents": roots}
        if g.get("rest") and not rest:
            entry["rest"] = rest = True
        out.append(entry)
    return out


def _find(groups: list[dict], name: str) -> dict | None:
    return next((g for g in groups if g["name"].lower() == name.strip().lower()), None)


def names(groups: list[dict]) -> list[str]:
    """Every group an agent can land in, in order."""
    out = [g["name"] for g in groups]
    return out + [OTHER] if groups and not any(g.get("rest") for g in groups) else out


def group_of(groups: list[dict], root: str) -> str | None:
    if not groups:
        return None
    for g in groups:
        if root in g["agents"]:
            return g["name"]
    return next((g["name"] for g in groups if g.get("rest")), OTHER)


def assign(groups: list[dict], name: str, roots: list[str]) -> list[dict]:
    """Puts the agents in the group, making it when it is new."""
    groups = [{**g, "agents": [r for r in g["agents"] if r not in roots]} for g in groups]
    target = _find(groups, name)
    if target is None:
        target = {"name": name, "agents": []}
        groups.append(target)
    target["agents"] = target["agents"] + [r for r in roots if r not in target["agents"]]
    return clean(groups)


def unassign(groups: list[dict], roots: list[str]) -> list[dict]:
    return [{**g, "agents": [r for r in g["agents"] if r not in roots]} for g in groups]


def reorder(groups: list[dict], order: list[str]) -> list[dict]:
    """Named groups first, in the order given; the others keep theirs after them."""
    first = [g for g in (_find(groups, n) for n in order) if g]
    return clean(first + [g for g in groups if g not in first])


def rename(groups: list[dict], old: str, new: str) -> list[dict]:
    return clean([{**g, "name": new} if g is _find(groups, old) else g for g in groups])


def remove(groups: list[dict], name: str) -> list[dict]:
    return [g for g in groups if g is not _find(groups, name)]


def set_rest(groups: list[dict], name: str) -> list[dict]:
    target = _find(groups, name)
    return [{**{k: v for k, v in g.items() if k != "rest"}, **({"rest": True} if g is target else {})}
            for g in groups]
