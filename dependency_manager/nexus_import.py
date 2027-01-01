"""The "Parse Dependencies from NxM" action: collect, fetch, review, record."""

from __future__ import annotations

import threading

from PyQt6.QtCore import QEventLoop, QSettings, Qt, QTimer
from PyQt6.QtWidgets import QMessageBox, QProgressDialog

from .dialogs import ModListDialog, ModRow
from .i18n import tr
from .log import warning as log_warning
from .nexus import Installed, NexusClient, NexusError, match_requirements
from .store import KEY_DEPENDENCIES, KEY_DEPENDENTS, PLUGIN_NAME


def _installed_file_ids(mod, mod_id: int) -> frozenset[int]:
    """File ids MO2 recorded in meta.ini under [installedFiles]."""
    meta = QSettings(mod.absolutePath() + "/meta.ini", QSettings.Format.IniFormat)
    ids: set[int] = set()
    for i in range(meta.beginReadArray("installedFiles")):
        meta.setArrayIndex(i)
        try:
            file_id = int(meta.value("fileid", 0))
            if file_id > 0 and int(meta.value("modid", 0)) == mod_id:
                ids.add(file_id)
        except (TypeError, ValueError):
            pass
    meta.endArray()
    return frozenset(ids)


def _installed_mods(organizer, store) -> list[Installed]:
    domains: dict[str, str] = {}
    result: list[Installed] = []
    for name in store.eligible_mods_by_priority():
        mod = organizer.modList().getMod(name)
        mod_id = mod.nexusId()
        if mod_id <= 0:
            continue
        game_name = mod.gameName()
        if game_name not in domains:
            game = organizer.getGame(game_name) or organizer.managedGame()
            domains[game_name] = game.gameNexusName()
        result.append(Installed(name, domains[game_name], mod_id, _installed_file_ids(mod, mod_id)))
    return result


def _fetch(parent, client: NexusClient, sources: list[Installed]):
    """Fetch on a worker thread so MO2 stays responsive. Returns None if cancelled."""
    results: dict[str, object] = {}
    cancelled = threading.Event()
    done = [0]

    def work() -> None:
        for source in sources:
            if cancelled.is_set():
                return
            try:
                results[source.name] = client.requirements(source.domain, source.mod_id, sorted(source.file_ids))
            except Exception as exc:  # reported per mod
                results[source.name] = exc
                if isinstance(exc, NexusError) and exc.fatal:
                    return
            done[0] += 1

    progress = QProgressDialog(tr("Reading requirements from Nexus Mods..."), tr("Cancel"), 0, len(sources), parent)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(0)
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    thread = threading.Thread(target=work, daemon=True)
    loop = QEventLoop()
    timer = QTimer()

    def poll() -> None:
        if progress.wasCanceled():
            cancelled.set()
            loop.quit()
        elif not thread.is_alive():
            loop.quit()
        else:
            progress.setValue(done[0])

    timer.timeout.connect(poll)
    progress.show()
    thread.start()
    timer.start(100)
    loop.exec()
    timer.stop()
    progress.close()
    return None if cancelled.is_set() else results


def parse_from_nexus(organizer, store, parent, names: list[str], api_key: str, version: str) -> None:
    title = tr("Parse Dependencies from NxM")
    if not api_key:
        QMessageBox.information(
            parent,
            title,
            tr(
                "Enter your personal Nexus Mods API key first: Settings > Plugins > Dependency Manager > "
                "nexus_api_key."
            ),
        )
        return

    installed = _installed_mods(organizer, store)
    by_name = {m.name: m for m in installed}
    sources = [by_name[n] for n in names if n in by_name]
    report = [tr("{name}: no Nexus mod ID, skipped.").format(name=n) for n in names if n not in by_name]

    results = _fetch(parent, NexusClient(api_key, version), sources) if sources else {}
    if results is None:
        return

    added = 0
    for source in sources:
        name = source.name
        result = results.get(name)
        if result is None:
            report.append(tr("{name}: not checked.").format(name=name))
            continue
        if isinstance(result, Exception):
            log_warning(f"[{PLUGIN_NAME}] Nexus lookup failed for {name!r}: {result!r}")
            report.append(tr("{name}: lookup failed: {error}").format(name=name, error=result))
            continue

        found, missing = match_requirements(name, result.groups, installed)
        report += [f"{name}: {note}" for note in result.notes]
        existing = {d.lower() for d in store.resolved_direct(name, KEY_DEPENDENCIES)}
        blocked = store.closure([name], KEY_DEPENDENTS)
        rows = [
            ModRow(
                other,
                store.priority(other),
                note=f"{match.reason}: {match.notes}" if match.notes else match.reason,
                mod_id=match.mod_id,
                url=match.url,
                checked=match.preselect and other.lower() not in blocked,
                blocked_reason=tr("Would create a dependency cycle.") if other.lower() in blocked else "",
            )
            for other, match in found.items()
            if other.lower() not in existing
        ]
        rows += [
            ModRow(
                mod_name,
                0,
                note=f"{match.reason}: {match.notes}" if match.notes else match.reason,
                mod_id=match.mod_id,
                url=match.url,
                installed=False,
                blocked_reason=tr("Not installed. Install it, then parse again to record it."),
            )
            for mod_name, match in missing
        ]
        if not rows:
            report.append(tr("{name}: nothing new to add.").format(name=name))
            continue

        dialog = ModListDialog(
            parent,
            tr("Dependencies found - {name}").format(name=name),
            tr('Check the mods to record as dependencies of "{name}".').format(name=name),
            rows,
            checkable=True,
            note_header=tr("Notes / Reason"),
            links=True,
        )
        if not dialog.exec():
            continue
        # Added one at a time so that two picks can never close a cycle together.
        current = store.resolved_direct(name, KEY_DEPENDENCIES)
        for dependency in dialog.checked_names():
            if dependency.lower() in store.closure([name], KEY_DEPENDENTS):
                continue
            current.append(dependency)
            store.set_direct(name, KEY_DEPENDENCIES, current)
            added += 1

    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(tr("Dependencies added: {count}").format(count=added))
    if report:
        box.setDetailedText("\n".join(report))
    box.exec()
