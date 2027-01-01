"""The MO2 plugin object: wires MO2 events to the store, the dialogs and the mod list view."""

from __future__ import annotations

from typing import Callable, Iterable

import mobase
from PyQt6.QtCore import QModelIndex, Qt, QTimer
from PyQt6.QtGui import QAction, QColor
from PyQt6.QtWidgets import QApplication, QMainWindow, QMenu, QMessageBox, QTreeView

from .dialogs import ModListDialog, ModRow
from .highlight import Highlighter, HighlightSettings
from .i18n import tr
from .log import info as log_info, warning as log_warning
from .menu import ContextMenuHook
from .nexus_import import parse_from_nexus
from .store import KEY_DEPENDENCIES, KEY_DEPENDENTS, PLUGIN_NAME, DependencyStore, Relation

# ModList::IndexRole in MO2: the ModInfo index of the row, valid for every proxy level.
MODLIST_INDEX_ROLE = int(Qt.ItemDataRole.UserRole) + 1

# Replaced by the release workflow with the version entered when a release is drafted.
PLUGIN_VERSION = "1.0.0"

DEFAULT_DEPENDENCIES_COLOR = "#4DFDD835"  # faded yellow
DEFAULT_DEPENDENTS_COLOR = "#4D8E24AA"  # faded purple
# The highlight is drawn over the finished row, so a fully opaque color would hide the text.
OVERLAY_ALPHA_FOR_OPAQUE_COLORS = 77
PROMPT_LIST_LIMIT = 25

# MO2 fires one "removed" notification per mod while deleting a multi-selection;
# waiting briefly lets the whole batch arrive before dependents are evaluated.
REMOVAL_SETTLE_MS = 250


class DependencyManagerPlugin(mobase.IPlugin):
    def __init__(self):
        super().__init__()
        self._organizer: mobase.IOrganizer | None = None
        self._store: DependencyStore | None = None
        self._main_window: QMainWindow | None = None
        self._view: QTreeView | None = None
        self._highlighter: Highlighter | None = None
        self._menu_hook: ContextMenuHook | None = None
        self._highlight_settings = HighlightSettings()

        self._was_active: dict[str, bool] = {}
        self._pending_disabled: set[str] = set()
        self._disabled_timer_armed = False
        self._pending_enabled: set[str] = set()
        self._enabled_timer_armed = False
        self._pending_removed: set[str] = set()
        self._removed_timer_armed = False
        self._own_removal_active = False
        self._own_removed: set[str] = set()
        self._suppress_state_events = False
        self._auto_accept_confirm = False
        self._reconcile_scheduled = False

    # ------------------------------------------------------------ IPlugin

    def init(self, organizer: mobase.IOrganizer) -> bool:
        self._organizer = organizer
        self._store = DependencyStore(organizer)
        organizer.onUserInterfaceInitialized(self._on_ui_initialized)
        organizer.onProfileChanged(self._on_profile_changed)
        organizer.onPluginSettingChanged(self._on_plugin_setting_changed)
        mods = organizer.modList()
        mods.onModStateChanged(self._on_mod_state_changed)
        mods.onModRemoved(self._on_mod_removed)
        mods.onModInstalled(self._on_mod_installed)
        return True

    def name(self) -> str:
        return PLUGIN_NAME

    def localizedName(self) -> str:
        return tr("Dependency Manager")

    def author(self) -> str:
        return "hakasapl"

    def description(self) -> str:
        return tr(
            "Records which mods depend on which in their meta.ini files, highlights those "
            "relations in the mod list, offers to enable the dependencies of a mod that is "
            "enabled, and offers to disable or delete dependent mods when a mod they rely on "
            "is disabled or deleted."
        )

    def version(self) -> mobase.VersionInfo:
        return mobase.VersionInfo(PLUGIN_VERSION)

    def settings(self) -> list[mobase.PluginSetting]:
        return [
            mobase.PluginSetting(
                "highlight_enabled",
                tr("Highlight the dependencies and dependents of the selected mod(s) in the mod list."),
                True,
            ),
            mobase.PluginSetting(
                "highlight_transitive",
                tr("Also highlight indirect relations (dependencies of dependencies, and so on)."),
                True,
            ),
            mobase.PluginSetting(
                "dependencies_color",
                tr("Color for mods the selected mod depends on (#RRGGBB or #AARRGGBB)."),
                DEFAULT_DEPENDENCIES_COLOR,
            ),
            mobase.PluginSetting(
                "dependents_color",
                tr("Color for mods that depend on the selected mod (#RRGGBB or #AARRGGBB)."),
                DEFAULT_DEPENDENTS_COLOR,
            ),
            mobase.PluginSetting(
                "prompt_on_enable",
                tr("When a mod is enabled, offer to enable the mods it depends on."),
                True,
            ),
            mobase.PluginSetting(
                "prompt_on_disable",
                tr("When a mod is disabled, offer to disable the mods that depend on it."),
                True,
            ),
            mobase.PluginSetting(
                "prompt_on_delete",
                tr("When a mod is deleted, offer to delete the mods that depend on it."),
                True,
            ),
            mobase.PluginSetting(
                "nexus_api_key",
                tr("Personal Nexus Mods API key, used to read requirements. Stored as plain text."),
                "",
            ),
        ]

    # ----------------------------------------------------------- settings

    def _setting(self, key: str):
        try:
            return self._organizer.pluginSetting(PLUGIN_NAME, key)
        except Exception:
            return None

    def _flag(self, key: str, default: bool = True) -> bool:
        value = self._setting(key)
        return default if value is None else bool(value)

    def _load_settings(self) -> None:
        def color(key: str, fallback: str) -> QColor:
            raw = self._setting(key)
            parsed = QColor(str(raw).strip()) if raw else QColor()
            if not parsed.isValid():
                parsed = QColor(fallback)
            if parsed.alpha() == 255:
                parsed.setAlpha(OVERLAY_ALPHA_FOR_OPAQUE_COLORS)
            return parsed

        self._highlight_settings = HighlightSettings(
            enabled=self._flag("highlight_enabled"),
            transitive=self._flag("highlight_transitive"),
            dependencies_color=color("dependencies_color", DEFAULT_DEPENDENCIES_COLOR),
            dependents_color=color("dependents_color", DEFAULT_DEPENDENTS_COLOR),
        )

    def _on_plugin_setting_changed(self, plugin_name: str, key: str, old, new) -> None:
        if plugin_name != PLUGIN_NAME:
            return
        try:
            self._load_settings()
            if self._highlighter is not None:
                self._highlighter.refresh()
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] failed to apply setting '{key}': {exc!r}")

    # ---------------------------------------------------------- UI set-up

    def _on_ui_initialized(self, main_window: QMainWindow) -> None:
        try:
            self._main_window = main_window
            self._load_settings()
            view = main_window.findChild(QTreeView, "modList")
            if view is None:
                log_warning(f"[{PLUGIN_NAME}] mod list view not found; context menu and highlighting are unavailable")
            else:
                self._view = view
                self._highlighter = Highlighter(
                    view, self._store, lambda: self._highlight_settings, self._mod_name_for_index
                )
                self._menu_hook = ContextMenuHook(view, self._mod_name_for_index, self._populate_menu)
            self._rebuild_active_cache()
            self._schedule_reconcile()
            log_info(f"[{PLUGIN_NAME}] initialized")
            self._maybe_start_selftest()
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] UI initialization failed: {exc!r}")

    def _maybe_start_selftest(self) -> None:
        """Developer aid: run the scripted self-test when DEPENDENCY_MANAGER_SELFTEST names an output folder."""
        import os

        out_dir = os.environ.get("DEPENDENCY_MANAGER_SELFTEST")
        if not out_dir or self._view is None:
            return
        from ._selftest import SelfTest

        self._selftest = SelfTest(self, out_dir)
        self._selftest.start()

    def _mod_name_for_index(self, index: QModelIndex) -> str | None:
        """Internal mod name for a mod list view index (any proxy level)."""
        try:
            mod_index = index.data(MODLIST_INDEX_ROLE)
            if isinstance(mod_index, int) and not isinstance(mod_index, bool):
                names = self._organizer.modList().allMods()
                if 0 <= mod_index < len(names):
                    return names[mod_index]
        except Exception:
            pass
        display = index.siblingAtColumn(0).data(Qt.ItemDataRole.DisplayRole)
        return display if isinstance(display, str) and display else None

    def _selected_targets(self, clicked: str) -> list[str]:
        """The mods a menu action acts on.

        Like MO2's own menu: every eligible mod in the current selection when
        the right-clicked mod is part of it, otherwise just the clicked mod.
        """
        store = self._store
        targets: dict[str, str] = {}
        selection = self._view.selectionModel() if self._view is not None else None
        if selection is not None:
            for index in selection.selectedRows(0):
                name = self._mod_name_for_index(index)
                if name and store.is_eligible_name(name):
                    targets.setdefault(name.lower(), name)
        if clicked.lower() not in targets:
            return [clicked]
        return store.sorted_by_priority(targets.values())

    def _populate_menu(self, menu: QMenu, name: str) -> None:
        if not self._store.is_eligible_name(name):
            return  # separators, overwrite, backups and unmanaged mods get no entry
        targets = self._selected_targets(name)
        if len(targets) == 1:
            title = tr("Manage Dependencies")
        else:
            title = tr("Manage Dependencies ({count} mods)").format(count=len(targets))
        submenu = QMenu(title, menu)

        def add(text: str, handler: Callable[[list[str]], None]) -> None:
            action = QAction(text, submenu)
            # Run after the context menu has fully closed.
            action.triggered.connect(lambda *_: QTimer.singleShot(0, lambda: self._run(handler, targets)))
            submenu.addAction(action)

        add(tr("Set Dependencies..."), self.set_dependencies)
        add(tr("Set Dependents..."), self.set_dependents)
        add(tr("Parse Dependencies from NxM..."), self.parse_nexus_dependencies)
        submenu.addSeparator()
        add(tr("Show Dependencies..."), self.show_dependencies)
        add(tr("Show Dependents..."), self.show_dependents)
        submenu.addSeparator()
        add(tr("Clear All Data..."), self.clear_all_data)
        menu.addSeparator()
        menu.addMenu(submenu)

    def _run(self, handler: Callable[[list[str]], None], names: list[str]) -> None:
        try:
            handler(names)
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] {handler.__name__} failed for {names!r}: {exc!r}")
            QMessageBox.warning(
                self._main_window, self.localizedName(), tr("The operation failed:\n{error}").format(error=exc)
            )

    # ------------------------------------------------------------ dialogs

    def set_dependencies(self, names: list[str]) -> None:
        self._edit_relations(names, KEY_DEPENDENCIES)

    def parse_nexus_dependencies(self, names: list[str]) -> None:
        api_key = str(self._setting("nexus_api_key") or "").strip()
        try:
            parse_from_nexus(self._organizer, self._store, self._main_window, names, api_key, PLUGIN_VERSION)
        finally:
            self._after_change()

    def set_dependents(self, names: list[str]) -> None:
        self._edit_relations(names, KEY_DEPENDENTS)

    def show_dependencies(self, names: list[str]) -> None:
        self._show_relations(names, KEY_DEPENDENCIES)

    def show_dependents(self, names: list[str]) -> None:
        self._show_relations(names, KEY_DEPENDENTS)

    def clear_all_data(self, _names: list[str]) -> None:
        """Remove the recorded dependencies and dependents of every mod, after confirmation."""
        count = len(self._store.mods_with_data())
        if count == 0:
            QMessageBox.information(
                self._main_window, self.localizedName(), tr("No dependency data is recorded for any mod.")
            )
            return
        mods = tr("1 mod") if count == 1 else tr("{count} mods").format(count=count)
        text = tr(
            "This removes the recorded dependencies and dependents of {mods}, from every mod's "
            "meta.ini, not only the mod you right-clicked.\n\n"
            "This cannot be undone. Clear all dependency data?"
        ).format(mods=mods)
        if not self._ask(text, default_yes=False):
            return
        self._store.clear_all()
        self._after_change()

    def _edit_relations(self, names: list[str], key: str) -> None:
        """Edit the direct ``key`` relations of one or several mods.

        With several mods only the relations they all share start checked.
        Checking a mod adds it to every selected mod and unchecking a
        pre-checked mod removes it from every selected mod; relations held by
        only some of the selected mods are left untouched.
        """
        store = self._store
        editing_dependencies = key == KEY_DEPENDENCIES
        selected = {n.lower() for n in names}
        per_mod = {n: {d.lower() for d in store.resolved_direct(n, key)} for n in names}
        common = set.intersection(*per_mod.values()) if per_mod else set()
        union = set.union(*per_mod.values()) if per_mod else set()
        # Anything on the opposite side of the graph, for any selected mod, would close a cycle.
        blocked = store.closure(names, KEY_DEPENDENTS if editing_dependencies else KEY_DEPENDENCIES)

        rows: list[ModRow] = []
        for other in store.eligible_mods_by_priority():
            lowered = other.lower()
            if lowered in selected:
                continue
            reason = ""
            if lowered in blocked and lowered not in common:
                relation = blocked[lowered]
                through = tr(' (through "{via}")').format(via=relation.via) if relation.via else ""
                if editing_dependencies:
                    reason = tr(
                        '"{other}" already depends on "{name}"{through}, so it cannot also be a dependency of it.'
                    ).format(other=other, name=relation.root, through=through)
                else:
                    reason = tr(
                        '"{name}" already depends on "{other}"{through}, so it cannot also be a dependent of it.'
                    ).format(other=other, name=relation.root, through=through)
            rows.append(
                ModRow(
                    other,
                    store.priority(other),
                    checked=lowered in common,
                    partial=lowered in union and lowered not in common,
                    blocked_reason=reason,
                )
            )

        count = len(names)
        if count == 1:
            name = names[0]
            if editing_dependencies:
                title = tr("Set Dependencies - {name}").format(name=name)
                heading = tr(
                    'Check every mod that "{name}" requires. '
                    'Greyed-out mods already depend on "{name}" and cannot be selected.'
                ).format(name=name)
            else:
                title = tr("Set Dependents - {name}").format(name=name)
                heading = tr(
                    'Check every mod that requires "{name}". '
                    'Greyed-out mods are already required by "{name}" and cannot be selected.'
                ).format(name=name)
        elif editing_dependencies:
            title = tr("Set Dependencies - {count} mods").format(count=count)
            heading = tr(
                "Editing the dependencies of {count} mods. A checked mod is required by all of them, a "
                "partially checked (square) mod by only some. Checking a mod adds it to all selected mods, "
                "unchecking removes it from all of them, and partial marks left alone keep things as they "
                "are. Greyed-out mods already depend on one of the selected mods and cannot be selected."
            ).format(count=count)
        else:
            title = tr("Set Dependents - {count} mods").format(count=count)
            heading = tr(
                "Editing the dependents of {count} mods. A checked mod requires all of them, a partially "
                "checked (square) mod only some. Checking a mod makes it depend on all selected mods, "
                "unchecking removes the relation to all of them, and partial marks left alone keep things as "
                "they are. Greyed-out mods are already required by one of the selected mods and cannot be "
                "selected."
            ).format(count=count)
        dialog = ModListDialog(self._main_window, title, heading, rows, checkable=True)
        if not dialog.exec():
            return

        states = dialog.check_states()
        added = {n.lower() for n, state in states.items() if state == Qt.CheckState.Checked}
        removed = {n.lower() for n, state in states.items() if state == Qt.CheckState.Unchecked}
        canon = store.canonical_names()
        for mod_name in names:
            # partially checked rows are in neither set, so those relations stay as they were
            wanted = (per_mod[mod_name] - removed) | added
            store.set_direct(mod_name, key, [canon.get(w, w) for w in wanted])
        self._after_change()

    def _show_relations(self, names: list[str], key: str) -> None:
        """List the transitive ``key`` relations of one mod, or the union over several mods."""
        relations = self._store.closure(names, key)
        showing_dependencies = key == KEY_DEPENDENCIES
        count = len(names)
        single = count == 1
        if not relations:
            if single and showing_dependencies:
                message = tr('"{name}" has no recorded dependencies.').format(name=names[0])
            elif single:
                message = tr('"{name}" has no recorded dependents.').format(name=names[0])
            elif showing_dependencies:
                message = tr("None of the {count} selected mods has recorded dependencies.").format(count=count)
            else:
                message = tr("None of the {count} selected mods has recorded dependents.").format(count=count)
            QMessageBox.information(self._main_window, self.localizedName(), message)
            self._after_change()
            return

        def note(rel: Relation) -> str:
            if not rel.direct:
                return tr("Via {via}").format(via=rel.via)
            return tr("Direct") if single else tr("Direct ({root})").format(root=rel.root)

        rows = [
            ModRow(rel.name, self._store.priority(rel.name), note=note(rel))
            for rel in self._by_priority(relations.values())
        ]
        if single:
            name = names[0]
            if showing_dependencies:
                title = tr("Dependencies - {name}").format(name=name)
                heading = tr('Mods that "{name}" depends on, directly or indirectly:').format(name=name)
            else:
                title = tr("Dependents - {name}").format(name=name)
                heading = tr('Mods that depend on "{name}", directly or indirectly:').format(name=name)
        elif showing_dependencies:
            title = tr("Dependencies - {count} mods").format(count=count)
            heading = tr("Mods that any of the {count} selected mods depend on, directly or indirectly:").format(
                count=count
            )
        else:
            title = tr("Dependents - {count} mods").format(count=count)
            heading = tr("Mods that depend on any of the {count} selected mods, directly or indirectly:").format(
                count=count
            )
        ModListDialog(self._main_window, title, heading, rows, checkable=False, note_header=tr("Relation")).exec()
        self._after_change()

    # ------------------------------------- enabling / disabling a mod

    def _on_mod_state_changed(self, states: dict[str, mobase.ModState]) -> None:
        try:
            newly_disabled: list[str] = []
            newly_enabled: list[str] = []
            for name, state in states.items():
                active = bool(int(state) & int(mobase.ModState.ACTIVE))
                was_active = self._was_active.get(name.lower(), True)
                self._was_active[name.lower()] = active
                if self._suppress_state_events or was_active == active:
                    continue  # the plugin's own change, or no change of the ACTIVE flag
                if active:
                    newly_enabled.append(name)
                else:
                    newly_disabled.append(name)
            if newly_disabled and self._flag("prompt_on_disable"):
                self._pending_disabled.update(newly_disabled)
                if not self._disabled_timer_armed:
                    self._disabled_timer_armed = True
                    QTimer.singleShot(0, self._process_disabled)
            if newly_enabled and self._flag("prompt_on_enable"):
                self._pending_enabled.update(newly_enabled)
                if not self._enabled_timer_armed:
                    self._enabled_timer_armed = True
                    QTimer.singleShot(0, self._process_enabled)
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] state change handling failed: {exc!r}")

    def _process_disabled(self) -> None:
        self._disabled_timer_armed = False
        pending, self._pending_disabled = self._pending_disabled, set()
        try:
            store = self._store
            canon = store.canonical_names()
            # A mod being deleted is disabled first; the removal handler deals with that case.
            roots = [canon[n.lower()] for n in pending if n.lower() in canon and not store.is_active(canon[n.lower()])]
            roots = [r for r in roots if r.lower() not in {p.lower() for p in self._pending_removed}]
            if not roots:
                return
            roots_l = {r.lower() for r in roots}
            dependents = [
                rel
                for rel in self._by_priority(store.closure(roots, KEY_DEPENDENTS).values())
                if rel.name.lower() not in roots_l and store.is_active(rel.name)
            ]
            if not dependents:
                return
            subject = self._quote_names(roots)
            text = tr(
                "The following mods depend on {subject} (directly or indirectly) and are still enabled:\n\n"
                "{list}\n\n"
                "Would you like to disable them also?"
            ).format(subject=subject, list=self._format_relations(dependents, single_root=len(roots) == 1))
            if not self._ask(text, default_yes=True):
                return
            names = [rel.name for rel in dependents]
            self._suppress_state_events = True
            try:
                self._organizer.modList().setActive(names, False)
            finally:
                self._suppress_state_events = False
            for n in names:
                self._was_active[n.lower()] = False
            log_info(f"[{PLUGIN_NAME}] disabled {len(names)} dependent mod(s) of {subject}")
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] disabling dependents failed: {exc!r}")
        finally:
            self._after_change()

    def _process_enabled(self) -> None:
        self._enabled_timer_armed = False
        pending, self._pending_enabled = self._pending_enabled, set()
        try:
            store = self._store
            canon = store.canonical_names()
            roots = [canon[n.lower()] for n in pending if n.lower() in canon and store.is_active(canon[n.lower()])]
            roots = store.sorted_by_priority(roots)
            if not roots:
                return
            roots_l = {r.lower() for r in roots}
            dependencies = [
                rel
                for rel in self._by_priority(store.closure(roots, KEY_DEPENDENCIES).values())
                if rel.name.lower() not in roots_l and not store.is_active(rel.name)
            ]
            if not dependencies:
                return
            subject = self._quote_names(roots)
            listing = self._format_relations(
                dependencies, single_root=len(roots) == 1, root_note=tr("  (required by {root})")
            )
            if len(roots) == 1:
                template = tr(
                    "{subject} depends on the following mods (directly or indirectly), which are disabled:\n\n"
                    "{list}\n\n"
                    "Would you like to enable them also?"
                )
            else:
                template = tr(
                    "{subject} depend on the following mods (directly or indirectly), which are disabled:\n\n"
                    "{list}\n\n"
                    "Would you like to enable them also?"
                )
            text = template.format(subject=subject, list=listing)
            if not self._ask(text, default_yes=True):
                return
            names = [rel.name for rel in dependencies]
            self._suppress_state_events = True
            try:
                self._organizer.modList().setActive(names, True)
            finally:
                self._suppress_state_events = False
            for n in names:
                self._was_active[n.lower()] = True
            log_info(f"[{PLUGIN_NAME}] enabled {len(names)} dependency mod(s) of {subject}")
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] enabling dependencies failed: {exc!r}")
        finally:
            self._after_change()

    # -------------------------------------------------- deleting a mod

    def _on_mod_removed(self, name: str) -> None:
        try:
            self._was_active.pop(name.lower(), None)
            if self._own_removal_active:
                self._own_removed.add(name)
                return
            self._pending_removed.add(name)
            if not self._removed_timer_armed:
                self._removed_timer_armed = True
                QTimer.singleShot(REMOVAL_SETTLE_MS, self._process_removed)
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] removal handling failed: {exc!r}")

    def _process_removed(self) -> None:
        self._removed_timer_armed = False
        pending, self._pending_removed = self._pending_removed, set()
        removed: set[str] = set()
        try:
            store = self._store
            canon = store.canonical_names()
            removed = {n for n in pending if n.lower() not in canon}
            if not removed:
                return
            dependents = self._by_priority(store.dependents_of_missing(removed).values())
            if dependents and self._flag("prompt_on_delete") and self._source_model() is not None:
                subject = self._quote_names(sorted(removed, key=str.lower))
                listing = self._format_relations(dependents, single_root=len(removed) == 1)
                if len(removed) == 1:
                    template = tr(
                        "{subject} has been deleted. "
                        "The following mods depend on it (directly or indirectly):\n\n"
                        "{list}\n\n"
                        "Would you like to delete them also?\n\n"
                        "If you answer No, their dependency on {subject} is removed and they are kept."
                    )
                else:
                    template = tr(
                        "{subject} have been deleted. "
                        "The following mods depend on them (directly or indirectly):\n\n"
                        "{list}\n\n"
                        "Would you like to delete them also?\n\n"
                        "If you answer No, their dependency on {subject} is removed and they are kept."
                    )
                text = template.format(subject=subject, list=listing)
                if self._ask(text, default_yes=False):
                    failed = self._delete_mods([rel.name for rel in dependents])
                    removed |= self._own_removed
                    if failed:
                        QMessageBox.warning(
                            self._main_window,
                            self.localizedName(),
                            tr("These mods could not be deleted:\n\n{list}").format(
                                list="\n".join(tr("    \u2022  {name}").format(name=n) for n in failed)
                            ),
                        )
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] handling of deleted mod(s) failed: {exc!r}")
        finally:
            try:
                if removed:
                    self._store.purge(removed)
            except Exception as exc:
                log_warning(f"[{PLUGIN_NAME}] purging references to deleted mods failed: {exc!r}")
            self._after_change()

    def _delete_mods(self, names: list[str]) -> list[str]:
        """Delete mods through MO2's own removal routine. Returns the names that failed."""
        failed: list[str] = []
        self._own_removal_active = True
        self._own_removed = set()
        self._suppress_state_events = True
        try:
            for name in names:
                if self._organizer.modList().getMod(name) is None:
                    continue  # already gone, e.g. removed together with an earlier one
                if not self._remove_mod_via_model(name):
                    failed.append(name)
        finally:
            self._own_removal_active = False
            self._suppress_state_events = False
        if self._own_removed:
            log_info(f"[{PLUGIN_NAME}] deleted dependent mod(s): {sorted(self._own_removed, key=str.lower)}")
        return failed

    def _source_model(self):
        """The underlying ModList model behind the view's proxy chain."""
        model = self._view.model() if self._view is not None else None
        while model is not None:
            source_getter = getattr(model, "sourceModel", None)
            if source_getter is None:
                break
            source = source_getter()
            if source is None:
                break
            model = source
        return model

    def _remove_mod_via_model(self, name: str) -> bool:
        """Remove one mod the way MO2 itself does it (``ModList::removeRows``).

        The public ``IModList.removeMod`` skips the model's row-removal
        signals and the profile bookkeeping, which leaves the mod list view
        inconsistent. Going through the model is the supported path; it shows
        MO2's own per-mod confirmation, which is accepted automatically since
        the user already agreed to the deletion.
        """
        model = self._source_model()
        if model is None:
            return False
        row = self._row_for_mod(model, name)
        if row < 0:
            return False
        self._auto_accept_confirm = True
        QTimer.singleShot(0, self._auto_accept_pending_confirm)
        try:
            model.removeRow(row)
        finally:
            self._auto_accept_confirm = False
        return self._organizer.modList().getMod(name) is None

    def _auto_accept_pending_confirm(self) -> None:
        if not self._auto_accept_confirm:
            return
        widget = QApplication.activeModalWidget()
        if isinstance(widget, QMessageBox):
            yes = widget.button(QMessageBox.StandardButton.Yes)
            if yes is not None:
                yes.click()

    def _row_for_mod(self, model, name: str) -> int:
        lowered = name.lower()
        row_count = model.rowCount()

        def matches(row: int) -> bool:
            display = model.index(row, 0).data(Qt.ItemDataRole.DisplayRole)
            return isinstance(display, str) and display.lower() == lowered

        names = list(self._organizer.modList().allMods())
        for row, candidate in enumerate(names):
            if candidate.lower() == lowered and row < row_count and matches(row):
                return row
        for row in range(row_count):
            if matches(row):
                return row
        return -1

    # ---------------------------------------------------------- bookkeeping

    def _on_mod_installed(self, mod: mobase.IModInterface) -> None:
        try:
            name = mod.name()
            self._was_active[name.lower()] = self._store.is_active(name)
        except Exception:
            pass

    def _on_profile_changed(self, old_profile, new_profile) -> None:
        self._pending_disabled.clear()
        self._pending_enabled.clear()
        QTimer.singleShot(0, self._rebuild_active_cache)

    def _rebuild_active_cache(self) -> None:
        try:
            mods = self._organizer.modList()
            self._was_active = {
                n.lower(): bool(int(mods.state(n)) & int(mobase.ModState.ACTIVE)) for n in mods.allMods()
            }
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] could not read mod states: {exc!r}")

    def _after_change(self) -> None:
        if self._highlighter is not None:
            self._highlighter.refresh()
        if self._store.dangling_seen:
            self._schedule_reconcile()

    def _schedule_reconcile(self) -> None:
        if self._reconcile_scheduled:
            return
        self._reconcile_scheduled = True
        QTimer.singleShot(500, self._reconcile)

    def _reconcile(self) -> None:
        self._reconcile_scheduled = False
        try:
            if self._store.reconcile() and self._highlighter is not None:
                self._highlighter.refresh()
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] reconcile failed: {exc!r}")

    # -------------------------------------------------------------- helpers

    def _by_priority(self, relations: Iterable[Relation]) -> list[Relation]:
        return sorted(relations, key=lambda rel: (self._store.priority(rel.name), rel.name.lower()))

    @staticmethod
    def _quote_names(names: Iterable[str]) -> str:
        quoted = [tr('"{name}"').format(name=n) for n in names]
        if len(quoted) <= 1:
            return "".join(quoted)
        return tr("{others} and {last}").format(others=tr(", ").join(quoted[:-1]), last=quoted[-1])

    @staticmethod
    def _format_relations(relations: list[Relation], single_root: bool, root_note: str | None = None) -> str:
        """One bullet per relation.

        With several roots, direct relations name theirs with ``root_note``
        (a template containing ``{root}``; defaults to "(depends on <root>)").
        """
        if root_note is None:
            root_note = tr("  (depends on {root})")
        lines: list[str] = []
        for rel in relations[:PROMPT_LIST_LIMIT]:
            suffix = ""
            if not rel.direct:
                suffix = tr("  (via {via})").format(via=rel.via)
            elif not single_root:
                suffix = root_note.format(root=rel.root)
            lines.append(tr("    \u2022  {name}{suffix}").format(name=rel.name, suffix=suffix))
        if len(relations) > PROMPT_LIST_LIMIT:
            lines.append(tr("    \u2026  and {count} more").format(count=len(relations) - PROMPT_LIST_LIMIT))
        return "\n".join(lines)

    def _ask(self, text: str, *, default_yes: bool) -> bool:
        box = QMessageBox(self._main_window)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(self.localizedName())
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.Yes if default_yes else QMessageBox.StandardButton.No)
        box.exec()
        return box.standardButton(box.clickedButton()) == QMessageBox.StandardButton.Yes
