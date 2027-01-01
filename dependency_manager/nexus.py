"""Minimal Nexus Mods API client for reading declared requirements.

No Qt or mobase imports, so it can be tested outside MO2 and run on a worker
thread. Two sources are combined: file-level dependencies (v3 REST, marked
experimental by Nexus) and mod-page requirements (v2 GraphQL).
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

BASE_URL = "https://api.nexusmods.com"
TIMEOUT_SECONDS = 20

PAGE_QUERY = """
query($uids: [ID!]!) {
  modsByUid(uids: $uids) {
    nodes {
      modRequirements(skipDisabledRequirements: SKIP) {
        nexusRequirements(count: 50) {
          totalCount
          nodes { gameId modId modName notes url externalRequirement }
        }
        dlcRequirements { gameExpansion { name } }
      }
    }
  }
}
"""

_MOD_URL = re.compile(r"nexusmods\.com/(?:games/)?([^/?#]+)/mods/(\d+)", re.IGNORECASE)


class NexusError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status

    @property
    def fatal(self) -> bool:
        """True when further requests would fail the same way (bad key, rate limit)."""
        return self.status in (401, 429)


@dataclass(frozen=True)
class Target:
    domain: str
    mod_id: int
    name: str
    file_ids: frozenset[int] = frozenset()
    """Game-scoped ids of the file versions that satisfy a file-level requirement."""
    notes: str = ""
    """The mod author's note on a mod page requirement."""


@dataclass
class Requirements:
    groups: list[list[Target]] = field(default_factory=list)
    """Each group is one requirement; its members are alternatives (OR)."""
    notes: list[str] = field(default_factory=list)


class NexusClient:
    def __init__(self, api_key: str, app_version: str, opener=urllib.request.urlopen):
        self._headers = {
            "apikey": api_key,
            "Application-Name": "MO2DependencyTracker",
            "Application-Version": app_version,
            "User-Agent": f"MO2DependencyTracker/{app_version}",
            "Accept": "application/json",
        }
        self._open = opener

    def _request(self, path: str, body: dict | None = None) -> dict:
        headers = dict(self._headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(BASE_URL + path, data=data, headers=headers)
        try:
            with self._open(request, timeout=TIMEOUT_SECONDS) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise NexusError(f"HTTP {exc.code} {exc.reason}", exc.code) from exc
        except (OSError, ValueError) as exc:
            raise NexusError(str(exc)) from exc

    def requirements(self, domain: str, mod_id: int, file_ids: list[int]) -> Requirements:
        """Declared requirements of one mod page and of the given installed files."""
        result = Requirements()
        quoted = urllib.parse.quote(domain, safe="")
        mod = self._request(f"/v3/games/{quoted}/mods/{int(mod_id)}")["data"]

        files_ok = bool(file_ids)
        for file_id in file_ids:
            try:
                self._file_requirements(quoted, file_id, result)
            except NexusError as exc:
                if exc.fatal:
                    raise
                files_ok = False
                result.notes.append(f"File-level requirements of file {file_id} could not be read: {exc}")
        if not file_ids:
            result.notes.append("No Nexus file ID recorded; only mod page requirements were checked.")

        self._page_requirements(domain, mod, files_ok, result)
        return result

    def _file_requirements(self, domain: str, file_id: int, result: Requirements) -> None:
        version = self._request(f"/v3/games/{domain}/mod-file-versions/{int(file_id)}")["data"]
        version_id = urllib.parse.quote(str(version["id"]), safe="")
        response = self._request(f"/v3/mod-file-versions/{version_id}/dependencies/ranges/materialized")
        response = response.get("data", response)
        for definition in response["dependencies"]:
            group: dict[tuple[str, int], tuple[str, set[int]]] = {}
            for candidate in definition["candidate_mod_files"]:
                mod = candidate["mod"]
                key = (mod["game"]["domain_name"].lower(), int(mod["game_scoped_id"]))
                ids = group.setdefault(key, (mod["name"], set()))[1]
                ids.update(int(v["game_scoped_id"]) for v in candidate["candidate_versions"])
            if group:
                result.groups.append([Target(d, m, name, frozenset(ids)) for (d, m), (name, ids) in group.items()])
            else:
                result.notes.append("A file requirement has no version that is currently available.")

    def _page_requirements(self, domain: str, mod: dict, skip_superseded: bool, result: Requirements) -> None:
        response = self._request(
            "/v2/graphql",
            {
                "query": PAGE_QUERY.replace("SKIP", "true" if skip_superseded else "false"),
                "variables": {"uids": [str(mod["id"])]},
            },
        )
        if response.get("errors"):
            raise NexusError("GraphQL: " + "; ".join(str(e.get("message")) for e in response["errors"]))
        nodes = response["data"]["modsByUid"]["nodes"]
        if not nodes:
            return
        requirements = nodes[0].get("modRequirements") or {}
        page = requirements.get("nexusRequirements") or {}
        entries = page.get("nodes") or []
        for entry in entries:
            if entry.get("externalRequirement"):
                result.notes.append(f"External requirement: {entry.get('modName')} {entry.get('url') or ''}".strip())
                continue
            match = _MOD_URL.search(entry.get("url") or "")
            if match:
                target_domain = match.group(1)
            elif str(entry.get("gameId")) == str(mod.get("game_id")):
                target_domain = domain
            else:
                result.notes.append(f"Requirement for another game: {entry.get('modName')}")
                continue
            note = " ".join((entry.get("notes") or "").split())
            target = Target(target_domain.lower(), int(entry["modId"]), entry.get("modName") or "", notes=note)
            result.groups.append([target])
        if (page.get("totalCount") or 0) > len(entries):
            result.notes.append("The mod page lists more requirements than were fetched.")
        for dlc in requirements.get("dlcRequirements") or []:
            result.notes.append(f"DLC requirement: {(dlc.get('gameExpansion') or {}).get('name')}")


@dataclass
class Match:
    preselect: bool
    reason: str
    domain: str
    mod_id: int
    notes: str = ""

    @property
    def url(self) -> str:
        return f"https://www.nexusmods.com/{urllib.parse.quote(self.domain, safe='')}/mods/{self.mod_id}"


@dataclass(frozen=True)
class Installed:
    name: str
    domain: str
    mod_id: int
    file_ids: frozenset[int]


def match_requirements(source: str, groups: list[list[Target]], installed: list[Installed]):
    """Map requirements onto installed mods.

    Returns ``(found, missing)``. ``found`` maps an MO2 mod name to
    a :class:`Match`; only unambiguous matches are preselected. ``missing``
    lists the required mod pages that are not installed, as ``(name, Match)``.
    """
    found: dict[str, Match] = {}
    missing: dict[tuple[str, int], tuple[str, Match]] = {}
    pages = {(mod.domain.lower(), mod.mod_id) for mod in installed}

    def add_missing(target: Target, reason: str) -> None:
        key = (target.domain, target.mod_id)
        if key not in missing:
            missing[key] = (target.name, Match(False, reason, target.domain, target.mod_id, target.notes))
        elif target.notes:
            missing[key][1].notes = target.notes

    def add(name: str, preselect: bool, reason: str, target: Target) -> None:
        if name == source:
            return
        old = found.get(name)
        notes = target.notes or (old.notes if old else "")
        if old is None or (preselect and not old.preselect):
            found[name] = Match(preselect, reason, target.domain, target.mod_id, notes)
        else:
            old.notes = notes

    for group in groups:
        exact: list[tuple[str, Target]] = []
        page_only: list[tuple[str, Target]] = []
        for target in group:
            for mod in installed:
                if (mod.domain.lower(), mod.mod_id) != (target.domain, target.mod_id):
                    continue
                if not target.file_ids or mod.file_ids & target.file_ids:
                    exact.append((mod.name, target))
                else:
                    page_only.append((mod.name, target))
        if any(name == source for name, _ in exact):
            continue  # satisfied by the mod itself
        exact = list(dict(exact).items())
        if exact:
            for name, target in exact:
                add(name, len(exact) == 1, "Required" if len(exact) == 1 else "One of several alternatives", target)
        elif page_only:
            for name, target in page_only:
                add(name, False, "Same mod page, but a different file or version is required", target)
        for target in group:
            if (target.domain, target.mod_id) not in pages:
                add_missing(target, "Required" if len(group) == 1 else "One of several alternatives")
    return found, list(missing.values())
