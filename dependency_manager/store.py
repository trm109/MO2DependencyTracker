"""Persistence and graph queries for mod dependency metadata.

Every relation is stored in *both* directions, inside each mod's ``meta.ini``,
through MO2's per-mod plugin settings. In the file this looks like::

    [Plugins]
    Dependency%20Manager\\dependencies=Mod A|Mod B
    Dependency%20Manager\\dependents=Mod C

``|`` is the separator because it is not a legal character in a Windows folder
name, so it can never be part of a mod name.

Storing both directions means no reverse lookup is needed for the common
operations, and it also makes the data self-healing: when one side of an edge
is missing or points at a mod that was renamed, :meth:`DependencyStore.reconcile`
can rebuild it from the other side.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Iterable

import mobase
from .log import info as log_info

PLUGIN_NAME = "Dependency Manager"
KEY_DEPENDENCIES = "dependencies"
KEY_DEPENDENTS = "dependents"
SEPARATOR = "|"


def other_key(key: str) -> str:
    return KEY_DEPENDENTS if key == KEY_DEPENDENCIES else KEY_DEPENDENCIES


@dataclass(frozen=True)
class Relation:
    """A mod reached by a transitive query."""

    name: str
    root: str
    """The queried mod this relation leads back to."""
    via: str | None
    """For indirect relations, the mod one step closer to ``root``; ``None`` when direct."""
    depth: int
    """1 for a direct relation, 2 for a relation of a relation, and so on."""

    @property
    def direct(self) -> bool:
        return self.depth == 1


class DependencyStore:
    def __init__(self, organizer: mobase.IOrganizer):
        self._organizer = organizer
        self.dangling_seen = False
        """Set when a stored name did not match any mod; a reconcile pass should run."""

    # ------------------------------------------------------------------ mods

    def _mods(self) -> mobase.IModList:
        return self._organizer.modList()

    @staticmethod
    def is_eligible(mod: mobase.IModInterface | None) -> bool:
        """Only regular, managed mods take part in dependency relations."""
        if mod is None:
            return False
        return not (mod.isSeparator() or mod.isOverwrite() or mod.isBackup() or mod.isForeign())

    def is_eligible_name(self, name: str) -> bool:
        return self.is_eligible(self._mods().getMod(name))

    def eligible_mods_by_priority(self) -> list[str]:
        mods = self._mods()
        return [n for n in mods.allModsByProfilePriority() if self.is_eligible(mods.getMod(n))]

    def canonical_names(self) -> dict[str, str]:
        """Lower-cased name -> name as MO2 spells it, for every mod MO2 knows."""
        return {n.lower(): n for n in self._mods().allMods()}

    def is_active(self, name: str) -> bool:
        return bool(int(self._mods().state(name)) & int(mobase.ModState.ACTIVE))

    def priority(self, name: str) -> int:
        return self._mods().priority(name)

    def sorted_by_priority(self, names: Iterable[str]) -> list[str]:
        canon = self.canonical_names()

        def key(name: str):
            exists = name.lower() in canon
            return (0 if exists else 1, self.priority(name) if exists else 0, name.lower())

        return sorted(names, key=key)

    # --------------------------------------------------------------- storage

    @staticmethod
    def _read(mod: mobase.IModInterface, key: str) -> list[str]:
        value = mod.pluginSetting(PLUGIN_NAME, key, "")
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            parts = [str(v) for v in value]
        else:
            parts = str(value).split(SEPARATOR)
        seen: set[str] = set()
        result: list[str] = []
        for part in parts:
            part = part.strip()
            if part and part.lower() not in seen:
                seen.add(part.lower())
                result.append(part)
        return result

    @staticmethod
    def _write(mod: mobase.IModInterface, key: str, names: Iterable[str]) -> None:
        mod.setPluginSetting(PLUGIN_NAME, key, SEPARATOR.join(names))

    def direct(self, name: str, key: str) -> list[str]:
        """Stored names, exactly as written (may include mods that no longer exist)."""
        mod = self._mods().getMod(name)
        if mod is None:
            return []
        return self._read(mod, key)

    def resolved_direct(self, name: str, key: str, canon: dict[str, str] | None = None) -> list[str]:
        """Stored names that match an existing mod, spelled the way MO2 spells them."""
        if canon is None:
            canon = self.canonical_names()
        result: list[str] = []
        for stored in self.direct(name, key):
            actual = canon.get(stored.lower())
            if actual is None:
                self.dangling_seen = True
            elif actual.lower() != name.lower():
                result.append(actual)
        return result

    # --------------------------------------------------------------- queries

    def closure(self, roots: Iterable[str], key: str) -> dict[str, Relation]:
        """Every mod reachable from ``roots`` by following ``key`` edges.

        Keys of the result are lower-cased names; the roots themselves are
        never part of the result. Cycles are tolerated.
        """
        canon = self.canonical_names()
        result: dict[str, Relation] = {}
        visited: set[str] = set()
        queue: deque[tuple[str, str, int]] = deque()
        for root in roots:
            actual = canon.get(root.lower())
            if actual is None or actual.lower() in visited:
                continue
            visited.add(actual.lower())
            queue.append((actual, actual, 0))
        while queue:
            current, root, depth = queue.popleft()
            for nxt in self.resolved_direct(current, key, canon):
                lowered = nxt.lower()
                if lowered in visited:
                    continue
                visited.add(lowered)
                result[lowered] = Relation(nxt, root, current if depth >= 1 else None, depth + 1)
                queue.append((nxt, root, depth + 1))
        return result

    def dependents_of_missing(self, missing: Iterable[str]) -> dict[str, Relation]:
        """Transitive dependents of mods that no longer exist.

        A deleted mod's own meta.ini is gone, so its direct dependents are
        found through the ``dependencies`` lists of the remaining mods; from
        there the walk continues normally.
        """
        missing_l = {m.lower() for m in missing}
        canon = self.canonical_names()
        mods = self._mods()
        result: dict[str, Relation] = {}
        visited: set[str] = set(missing_l)
        queue: deque[tuple[str, str, int]] = deque()
        for name in mods.allMods():
            mod = mods.getMod(name)
            if not self.is_eligible(mod) or not mod.pluginSettings(PLUGIN_NAME):
                continue
            for stored in self._read(mod, KEY_DEPENDENCIES):
                if stored.lower() in missing_l and name.lower() not in visited:
                    visited.add(name.lower())
                    result[name.lower()] = Relation(name, stored, None, 1)
                    queue.append((name, stored, 1))
                    break
        while queue:
            current, root, depth = queue.popleft()
            for nxt in self.resolved_direct(current, KEY_DEPENDENTS, canon):
                lowered = nxt.lower()
                if lowered in visited:
                    continue
                visited.add(lowered)
                result[lowered] = Relation(nxt, root, current, depth + 1)
                queue.append((nxt, root, depth + 1))
        return result

    # ------------------------------------------------------------- mutations

    def set_direct(self, name: str, key: str, new_names: Iterable[str]) -> None:
        """Replace the direct ``key`` list of ``name`` and mirror the change on the other side."""
        mods = self._mods()
        mod = mods.getMod(name)
        if mod is None:
            return
        canon = self.canonical_names()
        new: dict[str, str] = {}
        for candidate in new_names:
            actual = canon.get(candidate.lower())
            if actual is not None and actual.lower() != name.lower() and self.is_eligible(mods.getMod(actual)):
                new[actual.lower()] = actual
        old = {n.lower(): n for n in self._read(mod, key)}

        self._write(mod, key, self.sorted_by_priority(new.values()))
        mirror = other_key(key)
        for lowered in new.keys() - old.keys():
            self._add_to(new[lowered], mirror, name)
        for lowered in old.keys() - new.keys():
            self._remove_from(old[lowered], mirror, name)

    def _add_to(self, target: str, key: str, name: str) -> None:
        mod = self._mods().getMod(target)
        if mod is None:
            return
        current = self._read(mod, key)
        if name.lower() in {c.lower() for c in current}:
            return
        current.append(name)
        self._write(mod, key, self.sorted_by_priority(current))

    def _remove_from(self, target: str, key: str, name: str) -> None:
        mod = self._mods().getMod(target)
        if mod is None:
            return
        current = self._read(mod, key)
        kept = [c for c in current if c.lower() != name.lower()]
        if len(kept) != len(current):
            self._write(mod, key, kept)

    def mods_with_data(self) -> list[str]:
        """Names of the mods that carry any dependency metadata."""
        mods = self._mods()
        result: list[str] = []
        for name in mods.allMods():
            mod = mods.getMod(name)
            if mod is not None and mod.pluginSettings(PLUGIN_NAME):
                result.append(name)
        return result

    def clear_all(self) -> int:
        """Empty both lists of every mod. Returns the number of mods touched.

        Values are written as empty strings rather than removed because
        ``setPluginSetting`` saves meta.ini immediately, whereas a removed key
        only reaches the file on MO2's next periodic save.
        """
        mods = self._mods()
        cleared = 0
        for name in self.mods_with_data():
            mod = mods.getMod(name)
            if mod is None:
                continue
            for key in (KEY_DEPENDENCIES, KEY_DEPENDENTS):
                self._write(mod, key, [])
            cleared += 1
        self.dangling_seen = False
        if cleared:
            log_info(f"[{PLUGIN_NAME}] cleared dependency metadata of {cleared} mod(s)")
        return cleared

    def purge(self, removed: Iterable[str]) -> int:
        """Forget ``removed`` everywhere. Returns the number of lists rewritten."""
        removed_l = {r.lower() for r in removed}
        if not removed_l:
            return 0
        mods = self._mods()
        rewritten = 0
        for name in mods.allMods():
            mod = mods.getMod(name)
            if mod is None or not mod.pluginSettings(PLUGIN_NAME):
                continue
            for key in (KEY_DEPENDENCIES, KEY_DEPENDENTS):
                current = self._read(mod, key)
                kept = [c for c in current if c.lower() not in removed_l]
                if len(kept) != len(current):
                    self._write(mod, key, kept)
                    rewritten += 1
        if rewritten:
            log_info(f"[{PLUGIN_NAME}] removed references to {sorted(removed_l)} from {rewritten} list(s)")
        return rewritten

    def reconcile(self) -> int:
        """Repair the stored graph. Returns the number of mods whose lists changed.

        * A reference to a mod that no longer exists is replaced by the mod
          that holds the matching reverse edge when exactly one such mod
          exists (this is what happens after a mod is renamed in MO2); when
          there is no unique candidate the reference is dropped.
        * Every remaining edge is made symmetric.
        """
        mods = self._mods()
        all_names = list(mods.allMods())
        if not all_names:
            return 0
        names = [n for n in all_names if self.is_eligible(mods.getMod(n))]
        lower = {n.lower(): n for n in names}

        deps: dict[str, list[str]] = {}
        dents: dict[str, list[str]] = {}
        for name in names:
            mod = mods.getMod(name)
            if mod.pluginSettings(PLUGIN_NAME):
                deps[name] = self._read(mod, KEY_DEPENDENCIES)
                dents[name] = self._read(mod, KEY_DEPENDENTS)
            else:
                deps[name] = []
                dents[name] = []

        # mods listing X as a dependent say "X depends on me"; mods listing X
        # as a dependency say "I depend on X". Both are keyed by X (lowered).
        says_x_depends_on: dict[str, set[str]] = {}
        says_depends_on_x: dict[str, set[str]] = {}
        for name in names:
            for x in dents[name]:
                says_x_depends_on.setdefault(x.lower(), set()).add(name.lower())
            for x in deps[name]:
                says_depends_on_x.setdefault(x.lower(), set()).add(name.lower())

        def repaired(owner: str, stored: list[str], candidates_for: dict[str, set[str]]) -> list[str]:
            kept: list[str] = []
            have = {s.lower() for s in stored if s.lower() in lower}
            for entry in stored:
                actual = lower.get(entry.lower())
                if actual is not None:
                    if actual.lower() != owner.lower():
                        kept.append(actual)
                    continue
                candidates = [c for c in candidates_for.get(owner.lower(), set()) if c not in have and c != owner.lower()]
                if len(candidates) == 1:
                    fixed = lower[candidates[0]]
                    have.add(candidates[0])
                    kept.append(fixed)
                    log_info(f"[{PLUGIN_NAME}] '{owner}': reference '{entry}' now points at renamed mod '{fixed}'")
                else:
                    log_info(f"[{PLUGIN_NAME}] '{owner}': dropped reference to missing mod '{entry}'")
            return kept

        new_deps = {n: repaired(n, deps[n], says_x_depends_on) for n in names}
        new_dents = {n: repaired(n, dents[n], says_depends_on_x) for n in names}

        for name in names:
            for dependency in list(new_deps[name]):
                if name.lower() not in {x.lower() for x in new_dents[dependency]}:
                    new_dents[dependency].append(name)
            for dependent in list(new_dents[name]):
                if name.lower() not in {x.lower() for x in new_deps[dependent]}:
                    new_deps[dependent].append(name)

        changed = 0
        for name in names:
            mod = mods.getMod(name)
            touched = False
            for key, before, after in (
                (KEY_DEPENDENCIES, deps[name], new_deps[name]),
                (KEY_DEPENDENTS, dents[name], new_dents[name]),
            ):
                # order is irrelevant; spelling is not (a repaired or re-cased name must be written)
                if set(before) != set(after) and (before or after):
                    self._write(mod, key, self.sorted_by_priority(after))
                    touched = True
            if touched:
                changed += 1
        self.dangling_seen = False
        if changed:
            log_info(f"[{PLUGIN_NAME}] reconciled dependency metadata of {changed} mod(s)")
        return changed
