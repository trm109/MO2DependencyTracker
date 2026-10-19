"""Scripted in-MO2 self-test (developer aid).

Runs only when the environment variable ``DEPENDENCY_MANAGER_SELFTEST`` holds
an output folder when MO2 starts. It creates throwaway mods named
``ZZ DepTest *``, drives every feature of the plugin through the real MO2 UI,
writes ``selftest.log`` (PASS/FAIL lines) and screenshots into that folder,
deletes the test mods again (they end up in the Recycle Bin) and closes MO2.
"""

from __future__ import annotations

import re
import traceback
from pathlib import Path
from typing import Callable

import mobase
from PyQt6.QtCore import QItemSelectionModel, QModelIndex, Qt, QTimer
from PyQt6.QtGui import QColor, QContextMenuEvent
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QWidget

from .dialogs import ModListDialog
from .log import info as log_info
from .store import KEY_DEPENDENCIES, KEY_DEPENDENTS, PLUGIN_NAME

PREFIX = "ZZ DepTest "
A, B, C, D, E, E2, F, G = (PREFIX + s for s in ("A", "B", "C", "D", "E", "E2", "F", "G"))


class SelfTest:
    def __init__(self, plugin, out_dir: str):
        self.plugin = plugin
        self.org = plugin._organizer
        self.store = plugin._store
        self.view = plugin._view
        self.out = Path(out_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        self.log_path = self.out / "selftest.log"
        self.log_path.write_text("", encoding="utf-8")
        self.failures = 0
        self.steps: list[tuple[Callable[[], None], int]] = [
            (self.cleanup_leftovers, 3000),
            (self.create_mods, 3000),
            (self.enable_mods, 1500),
            (self.set_relations, 200),
            (self.context_menu_on_mod, 300),
            (self.context_menu_on_separator, 300),
            (self.context_menu_multi_select, 300),
            (self.highlight_select_a, 600),
            (self.highlight_check, 300),
            (self.dialog_set_dependencies_view, 300),
            (self.dialog_set_dependencies_blocked, 300),
            (self.dialog_set_dependents_accept, 300),
            (self.bulk_set_dependencies_add, 300),
            (self.bulk_set_dependencies_partial, 300),
            (self.bulk_set_dependencies_remove, 300),
            (self.bulk_show_dependents, 300),
            (self.dialog_show_dependents, 300),
            (self.dialog_show_dependencies_empty, 300),
            (self.disable_prompt_yes, 1500),
            (self.disable_prompt_verify, 1500),
            (self.disable_prompt_suppressed, 1500),
            (self.enable_prompt_setup, 700),
            (self.enable_prompt_yes, 1500),
            (self.enable_prompt_verify, 1500),
            (self.enable_prompt_suppressed, 1500),
            (self.delete_prompt_no, 1200),
            (self.delete_prompt_no_verify, 300),
            (self.delete_prompt_yes, 1200),
            (self.delete_prompt_yes_verify, 300),
            (self.reconcile_create, 3000),
            (self.reconcile_rename, 1500),
            (self.clear_all_prompt_no, 300),
            (self.cleanup, 1500),
            (self.cleanup_verify, 300),
        ]

    # ------------------------------------------------------------ plumbing

    def log(self, message: str) -> None:
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(message + "\n")
        log_info(f"[{PLUGIN_NAME} selftest] {message}")

    def check(self, condition: bool, label: str) -> bool:
        if not condition:
            self.failures += 1
        self.log(("PASS " if condition else "FAIL ") + label)
        return bool(condition)

    def shot(self, widget: QWidget | None, name: str) -> None:
        if widget is None:
            self.log(f"WARN no widget to capture for {name}")
            return
        widget.grab().save(str(self.out / f"{name}.png"))

    def start(self) -> None:
        self.log("self-test starting")
        QTimer.singleShot(2500, lambda: self._run_step(0))

    def _run_step(self, i: int) -> None:
        if i >= len(self.steps):
            self.finish()
            return
        step, delay_after = self.steps[i]
        try:
            self.log(f"--- {step.__name__}")
            step()
        except Exception:
            self.failures += 1
            self.log(f"FAIL exception in {step.__name__}:\n{traceback.format_exc()}")
        QTimer.singleShot(delay_after, lambda: self._run_step(i + 1))

    def finish(self) -> None:
        self.log(f"DONE failures={self.failures}")
        QTimer.singleShot(800, self.plugin._main_window.close)

    # ------------------------------------------------------------- helpers

    def mods(self) -> mobase.IModList:
        return self.org.modList()

    def view_index(self, name: str) -> QModelIndex | None:
        model = self.view.model()

        def walk(parent: QModelIndex) -> QModelIndex | None:
            for row in range(model.rowCount(parent)):
                index = model.index(row, 0, parent)
                if self.plugin._mod_name_for_index(index) == name:
                    return index
                if model.hasChildren(index):
                    found = walk(index)
                    if found is not None:
                        return found
            return None

        return walk(QModelIndex())

    def open_context_menu(self, index: QModelIndex, inspector: Callable[[QMenu], None], name: str) -> None:
        self.view.scrollTo(index)
        rect = self.view.visualRect(index)
        pos = rect.center()
        global_pos = self.view.viewport().mapToGlobal(pos)

        def inspect() -> None:
            menu = QApplication.activePopupWidget()
            try:
                if not self.check(isinstance(menu, QMenu), f"{name}: context menu is open"):
                    return
                try:
                    inspector(menu)
                except Exception:
                    self.failures += 1
                    self.log(f"FAIL exception inspecting {name}:\n{traceback.format_exc()}")
                self.shot(menu, name)
            finally:
                if isinstance(menu, QMenu):
                    menu.close()

        QTimer.singleShot(600, inspect)
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, global_pos)
        QApplication.sendEvent(self.view.viewport(), event)

    @staticmethod
    def manage_action(menu: QMenu):
        for action in menu.actions():
            if action.text().replace("&", "").startswith("Manage Dependencies"):
                return action
        return None

    def expect_modal(self, kind, inspector: Callable, name: str, delay: int = 700) -> None:
        def inspect() -> None:
            widget = QApplication.activeModalWidget()
            if not self.check(isinstance(widget, kind), f"{name}: modal is a {kind.__name__} (got {type(widget).__name__})"):
                if isinstance(widget, QMessageBox):
                    self.log("  text was: " + widget.text())
                    widget.reject()
                elif widget is not None:
                    widget.close()
                return
            self.shot(widget, name)
            try:
                inspector(widget)
            except Exception:
                self.failures += 1
                self.log(f"FAIL exception inspecting {name}:\n{traceback.format_exc()}")
            finally:
                if widget.isVisible():
                    self.log(f"WARN {name} was still open after inspection; closing it")
                    widget.reject()

        QTimer.singleShot(delay, inspect)

    def meta_ini(self, name: str) -> str:
        mod = self.mods().getMod(name)
        return (Path(mod.absolutePath()) / "meta.ini").read_text(encoding="utf-8", errors="replace")

    def references_to(self, needle: str) -> list[str]:
        found = []
        for name in self.mods().allMods():
            mod = self.mods().getMod(name)
            if mod is None:
                continue
            for key in (KEY_DEPENDENCIES, KEY_DEPENDENTS):
                for stored in self.store.direct(name, key):
                    if needle.lower() in stored.lower():
                        found.append(f"{name}:{key}={stored}")
        return found

    def delete_as_user(self, name: str) -> bool:
        """Delete a mod the way the user would (MO2's own routine, confirm accepted)."""
        return self.plugin._remove_mod_via_model(name)

    # --------------------------------------------------------------- steps

    def create_mods(self) -> None:
        for name in (A, B, C, D, G):
            if self.mods().getMod(name) is None:
                created = self.org.createMod(mobase.GuessedString(name))
                self.check(created is not None, f"created {name}")
        self.org.refresh()

    def enable_mods(self) -> None:
        self.check(all(self.mods().getMod(n) is not None for n in (A, B, C, D)), "test mods present after refresh")
        self.check(all(self.view_index(n) is not None for n in (A, B, C, D)), "test mods visible in the mod list view")
        self.mods().setActive([A, B, C, D], True)

    def set_relations(self) -> None:
        self.check(all(self.store.is_active(n) for n in (A, B, C, D)), "test mods enabled")
        self.store.set_direct(B, KEY_DEPENDENCIES, [A])
        self.store.set_direct(C, KEY_DEPENDENCIES, [B])
        self.store.set_direct(D, KEY_DEPENDENCIES, [A])
        self.check(self.store.direct(A, KEY_DEPENDENTS) == [B, D], f"A.dependents mirrored: {self.store.direct(A, KEY_DEPENDENTS)}")
        self.check(self.store.direct(B, KEY_DEPENDENTS) == [C], "B.dependents mirrored")
        dents = self.store.closure([A], KEY_DEPENDENTS)
        self.check(set(dents) == {B.lower(), C.lower(), D.lower()}, f"closure dependents(A) = {sorted(dents)}")
        self.check(dents[C.lower()].via == B and dents[C.lower()].depth == 2, "C is indirect via B")
        ini_a = self.meta_ini(A)
        ini_b = self.meta_ini(B)
        self.check(
            re.search(r"^Dependency%20Manager\\dependents=.*ZZ DepTest B\|ZZ DepTest D", ini_a, re.M) is not None,
            "meta.ini of A lists both dependents",
        )
        self.check(
            re.search(r"^Dependency%20Manager\\dependencies=.*ZZ DepTest A", ini_b, re.M) is not None,
            "meta.ini of B lists dependency A",
        )
        self.log("A meta.ini [Plugins] section:\n" + ini_a[ini_a.find("[Plugins]"):].strip())

    def context_menu_on_mod(self) -> None:
        index = self.view_index(A)
        if not self.check(index is not None, "found view index of A"):
            return

        def inspect(menu: QMenu) -> None:
            action = self.manage_action(menu)
            if not self.check(action is not None and action.menu() is not None, "'Manage Dependencies' submenu present on a mod"):
                self.log("  actions: " + ", ".join(a.text() for a in menu.actions()))
                return
            texts = [a.text() for a in action.menu().actions() if not a.isSeparator()]
            self.check(
                texts == ["Set Dependencies...", "Set Dependents...", "Show Dependencies...", "Show Dependents...", "Clear All Data..."],
                f"submenu entries: {texts}",
            )

        self.open_context_menu(index, inspect, "context_menu_mod")

    def context_menu_on_separator(self) -> None:
        separator = next((n for n in self.mods().allMods() if self.mods().getMod(n) and self.mods().getMod(n).isSeparator()), None)
        if separator is None:
            self.log("SKIP no separator in this instance")
            return
        index = self.view_index(separator)
        if not self.check(index is not None, f"found view index of separator '{separator}'"):
            return

        def inspect(menu: QMenu) -> None:
            self.check(self.manage_action(menu) is None, "no 'Manage Dependencies' entry on a separator")

        self.open_context_menu(index, inspect, "context_menu_separator")

    def highlight_select_a(self) -> None:
        index = self.view_index(A)
        self.view.scrollTo(index)
        self.view.setCurrentIndex(index)
        self.view.selectionModel().select(
            index, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        )

    def highlight_check(self) -> None:
        highlighter = self.plugin._highlighter
        settings = self.plugin._highlight_settings

        def argb(color: QColor | None) -> str | None:
            return None if color is None else color.name(QColor.NameFormat.HexArgb)

        self.check(argb(highlighter.color_for(self.view_index(A))) is None, "selected mod itself is not tinted")
        for name in (B, C, D):
            self.check(
                argb(highlighter.color_for(self.view_index(name))) == argb(settings.dependents_color),
                f"{name} tinted with dependents color",
            )
        self.shot(self.view.viewport(), "highlight_A_selected")

        index_c = self.view_index(C)
        self.view.setCurrentIndex(index_c)
        self.view.selectionModel().select(
            index_c, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        )
        for name in (A, B):
            self.check(
                argb(highlighter.color_for(self.view_index(name))) == argb(settings.dependencies_color),
                f"{name} tinted with dependencies color when C is selected",
            )
        self.check(highlighter.color_for(self.view_index(D)) is None, "unrelated D not tinted when C is selected")
        self.shot(self.view.viewport(), "highlight_C_selected")
        image = self.view.viewport().grab().toImage()

        def rendered(name: str) -> str:
            # the grab is in device pixels; visualRect is in logical pixels
            scale = image.devicePixelRatio()
            rect = self.view.visualRect(self.view_index(name))
            x = int(min(600, rect.right() - 2) * scale)
            y = int(rect.center().y() * scale)
            return image.pixelColor(x, y).name()

        self.check(
            rendered(A) == rendered(B) and rendered(A) != rendered(D),
            f"rendered row colors with C selected: A={rendered(A)} B={rendered(B)} D={rendered(D)}",
        )

        self.org.setPluginSetting(PLUGIN_NAME, "highlight_enabled", False)
        self.check(highlighter.color_for(self.view_index(A)) is None, "highlight off after disabling the setting")
        self.org.setPluginSetting(PLUGIN_NAME, "highlight_transitive", False)
        self.org.setPluginSetting(PLUGIN_NAME, "highlight_enabled", True)
        self.check(
            argb(highlighter.color_for(self.view_index(B))) == argb(settings.dependencies_color)
            and highlighter.color_for(self.view_index(A)) is None,
            "non-transitive mode tints only direct dependency B",
        )
        self.org.setPluginSetting(PLUGIN_NAME, "highlight_transitive", True)

    def dialog_set_dependencies_view(self) -> None:
        def inspect(dialog: ModListDialog) -> None:
            self.check(dialog.checked_names() == [B], f"C's dependencies dialog pre-checks B: {dialog.checked_names()}")
            self.check(dialog._model.rowCount() == len(self.store.eligible_mods_by_priority()) - 1, "dialog lists all other eligible mods")
            names = [dialog._model.item(r, 0).text() for r in range(dialog._model.rowCount())]
            self.check(names == [n for n in self.store.eligible_mods_by_priority() if n != C], "dialog rows are in priority order")
            dialog._filter.setText("deptest")
            self.check(dialog._proxy.rowCount() == 3, f"filter narrows to the 3 other test mods ({dialog._proxy.rowCount()})")
            self.shot(dialog, "dialog_set_dependencies_filtered")
            dialog.reject()

        self.expect_modal(ModListDialog, inspect, "dialog_set_dependencies_C")
        self.plugin.set_dependencies([C])

    def dialog_set_dependencies_blocked(self) -> None:
        def inspect(dialog: ModListDialog) -> None:
            states = {}
            for row in range(dialog._model.rowCount()):
                item = dialog._model.item(row, 0)
                if item.text().startswith(PREFIX):
                    states[item.text()] = (item.isEnabled(), item.toolTip())
            self.check(
                all(not states[n][0] and states[n][1] for n in (B, C, D)),
                f"B, C, D greyed out as they already depend on A: {states}",
            )
            dialog._filter.setText("deptest")
            self.shot(dialog, "dialog_set_dependencies_A_blocked")
            dialog.reject()

        self.expect_modal(ModListDialog, inspect, "dialog_set_dependencies_A")
        self.plugin.set_dependencies([A])

    def dialog_set_dependents_accept(self) -> None:
        def inspect(dialog: ModListDialog) -> None:
            self.check(dialog.checked_names() == [B, D], f"A's dependents dialog pre-checks B and D: {dialog.checked_names()}")
            for row in range(dialog._model.rowCount()):
                item = dialog._model.item(row, 0)
                if item.text() == D:
                    item.setCheckState(Qt.CheckState.Unchecked)
            dialog.accept()

        self.expect_modal(ModListDialog, inspect, "dialog_set_dependents_A")
        self.plugin.set_dependents([A])
        self.check(self.store.direct(D, KEY_DEPENDENCIES) == [], "unchecking D in A's dependents cleared D.dependencies")
        self.check(self.store.direct(A, KEY_DEPENDENTS) == [B], "A.dependents now only B")
        self.store.set_direct(D, KEY_DEPENDENCIES, [A])
        self.check(self.store.direct(A, KEY_DEPENDENTS) == [B, D], "restored D -> A")

    def dialog_show_dependents(self) -> None:
        def inspect(dialog: ModListDialog) -> None:
            rows = [
                (dialog._model.item(r, 0).text(), dialog._model.item(r, 2).text()) for r in range(dialog._model.rowCount())
            ]
            self.check(rows == [(B, "Direct"), (C, f"Via {B}"), (D, "Direct")], f"show dependents rows: {rows}")
            self.check(not dialog._checkable, "show dialog has no checkboxes")
            dialog.reject()

        self.expect_modal(ModListDialog, inspect, "dialog_show_dependents_A")
        self.plugin.show_dependents([A])

    def dialog_show_dependencies_empty(self) -> None:
        def inspect(box: QMessageBox) -> None:
            self.check("no recorded dependencies" in box.text(), f"empty show dialog message: {box.text()}")
            box.button(QMessageBox.StandardButton.Ok).click()

        self.expect_modal(QMessageBox, inspect, "dialog_show_dependencies_A_empty")
        self.plugin.show_dependencies([A])

    def disable_prompt_yes(self) -> None:
        def inspect(box: QMessageBox) -> None:
            text = box.text()
            self.check(
                f'depend on "{A}"' in text and B in text and f"{C}  (via {B})" in text and D in text,
                f"disable prompt lists B, C (via B), D:\n{text}",
            )
            box.button(QMessageBox.StandardButton.Yes).click()

        self.expect_modal(QMessageBox, inspect, "prompt_disable_A", delay=900)
        self.mods().setActive(A, False)

    def disable_prompt_verify(self) -> None:
        self.check(all(not self.store.is_active(n) for n in (B, C, D)), "B, C, D disabled after answering Yes")
        self.mods().setActive([A, B, C, D], True)

    def disable_prompt_suppressed(self) -> None:
        self.org.setPluginSetting(PLUGIN_NAME, "prompt_on_disable", False)

        def inspect() -> None:
            widget = QApplication.activeModalWidget()
            self.check(widget is None, "no prompt when prompt_on_disable is off")
            if widget is not None:
                widget.reject()
            self.org.setPluginSetting(PLUGIN_NAME, "prompt_on_disable", True)
            self.mods().setActive([A, B, C, D], True)

        QTimer.singleShot(700, inspect)
        self.mods().setActive(A, False)

    def quiet_set_active(self, names: list[str], active: bool) -> None:
        """Change mod states the way the plugin does for its own changes: no prompt, cache still updated."""
        self.plugin._suppress_state_events = True
        try:
            self.mods().setActive(names, active)
        finally:
            self.plugin._suppress_state_events = False

    def enable_prompt_setup(self) -> None:
        self.quiet_set_active([A, B, C, D], False)
        self.check(all(not self.store.is_active(n) for n in (A, B, C, D)), "A, B, C, D disabled without a prompt")

    def enable_prompt_yes(self) -> None:
        def inspect(box: QMessageBox) -> None:
            text = box.text()
            self.check(
                f'"{C}" depends on' in text and B in text and f"{A}  (via {B})" in text and D not in text,
                f"enable prompt lists B, A (via B) and not D:\n{text}",
            )
            box.button(QMessageBox.StandardButton.Yes).click()

        self.expect_modal(QMessageBox, inspect, "prompt_enable_C", delay=900)
        self.mods().setActive(C, True)

    def enable_prompt_verify(self) -> None:
        self.check(all(self.store.is_active(n) for n in (A, B, C)), "A and B enabled after answering Yes")
        self.check(not self.store.is_active(D), "unrelated D left disabled")
        self.check(QApplication.activeModalWidget() is None, "no stray dialogs left open")
        self.mods().setActive([A, B, C, D], True)

    def enable_prompt_suppressed(self) -> None:
        self.org.setPluginSetting(PLUGIN_NAME, "prompt_on_enable", False)
        self.quiet_set_active([A, B, C], False)

        def inspect() -> None:
            widget = QApplication.activeModalWidget()
            self.check(widget is None, "no prompt when prompt_on_enable is off")
            if widget is not None:
                widget.reject()
            self.check(
                self.store.is_active(C) and not self.store.is_active(A) and not self.store.is_active(B),
                "only C enabled; its dependencies were left alone",
            )
            self.org.setPluginSetting(PLUGIN_NAME, "prompt_on_enable", True)
            self.mods().setActive([A, B, C, D], True)

        QTimer.singleShot(700, inspect)
        self.mods().setActive(C, True)

    def delete_prompt_no(self) -> None:
        def inspect(box: QMessageBox) -> None:
            text = box.text()
            self.check(
                "has been deleted" in text and B in text and f"{C}  (via {B})" in text and D in text,
                f"delete prompt lists B, C (via B), D:\n{text}",
            )
            box.button(QMessageBox.StandardButton.No).click()

        self.expect_modal(QMessageBox, inspect, "prompt_delete_A", delay=900)
        self.check(self.delete_as_user(A), "A deleted through MO2's removal routine")

    def delete_prompt_no_verify(self) -> None:
        self.check(self.mods().getMod(A) is None, "A is gone")
        self.check(all(self.mods().getMod(n) is not None for n in (B, C, D)), "B, C, D kept after answering No")
        self.check(self.store.direct(B, KEY_DEPENDENCIES) == [] and self.store.direct(D, KEY_DEPENDENCIES) == [], "dependency on deleted A cleared from B and D")
        self.check(self.store.direct(C, KEY_DEPENDENCIES) == [B] and self.store.direct(B, KEY_DEPENDENTS) == [C], "unrelated edge C -> B kept")
        self.check(self.references_to(A) == [], f"no stale references to A: {self.references_to(A)}")

    def delete_prompt_yes(self) -> None:
        def inspect(box: QMessageBox) -> None:
            text = box.text()
            self.check(C in text and D not in text, f"delete prompt for B lists only C:\n{text}")
            box.button(QMessageBox.StandardButton.Yes).click()

        self.expect_modal(QMessageBox, inspect, "prompt_delete_B", delay=900)
        self.check(self.delete_as_user(B), "B deleted through MO2's removal routine")

    def delete_prompt_yes_verify(self) -> None:
        self.check(self.mods().getMod(B) is None and self.mods().getMod(C) is None, "B and its dependent C are gone")
        self.check(self.mods().getMod(D) is not None, "D kept")
        self.check(self.references_to(B) == [] and self.references_to(C) == [], "no stale references to B or C")
        self.check(QApplication.activeModalWidget() is None, "no stray dialogs left open")

    def reconcile_create(self) -> None:
        for name in (E, F):
            if self.mods().getMod(name) is None:
                self.check(self.org.createMod(mobase.GuessedString(name)) is not None, f"created {name}")
        # createMod does not update MO2's indices; a refresh is required before using the mods
        self.org.refresh()

    def reconcile_rename(self) -> None:
        self.check(all(self.mods().getMod(n) is not None for n in (E, F)), "E and F present after refresh")
        self.store.set_direct(F, KEY_DEPENDENCIES, [E])
        renamed = self.mods().renameMod(self.mods().getMod(E), E2)
        self.check(renamed is not None and self.mods().getMod(E2) is not None, "renamed E to E2")
        self.check(self.store.direct(F, KEY_DEPENDENCIES) == [E], "F still refers to the old name before reconcile")
        self.check(self.store.resolved_direct(F, KEY_DEPENDENCIES) == [] and self.store.dangling_seen, "stale reference detected as dangling")
        self.store.reconcile()
        self.check(self.store.direct(F, KEY_DEPENDENCIES) == [E2], f"reconcile repaired F's reference: {self.store.direct(F, KEY_DEPENDENCIES)}")
        self.check(self.store.direct(E2, KEY_DEPENDENTS) == [F], "E2 keeps its dependents list")

    def cleanup_leftovers(self) -> None:
        leftovers = [n for n in self.mods().allMods() if n.startswith(PREFIX)]
        if not leftovers:
            self.log("no leftovers from earlier runs")
            return
        self.org.setPluginSetting(PLUGIN_NAME, "prompt_on_delete", False)
        try:
            for name in leftovers:
                self.check(self.delete_as_user(name), f"removed leftover {name}")
        finally:
            self.org.setPluginSetting(PLUGIN_NAME, "prompt_on_delete", True)
        self.org.refresh()

    def clear_all_prompt_no(self) -> None:
        def inspect(box: QMessageBox) -> None:
            text = box.text()
            self.check(
                "Clear all dependency data?" in text and "every mod" in text,
                f"clear-all prompt names the scope:\n{text}",
            )
            box.button(QMessageBox.StandardButton.No).click()

        self.expect_modal(QMessageBox, inspect, "prompt_clear_all")
        self.plugin.clear_all_data([E2])
        self.check(self.store.direct(F, KEY_DEPENDENCIES) == [E2], "data intact after answering No to clear-all")

    def context_menu_multi_select(self) -> None:
        index_a, index_b = self.view_index(A), self.view_index(B)
        if not self.check(index_a is not None and index_b is not None, "found view indexes of A and B"):
            return
        selection = self.view.selectionModel()
        self.view.setCurrentIndex(index_a)
        selection.select(index_a, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
        selection.select(index_b, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)

        def inspect(menu: QMenu) -> None:
            action = self.manage_action(menu)
            if self.check(action is not None, "submenu present with two mods selected"):
                self.check(
                    action.text().replace("&", "") == "Manage Dependencies (2 mods)",
                    f"submenu title names the selection size: {action.text()}",
                )

        self.open_context_menu(index_a, inspect, "context_menu_multi_select")

    def _dialog_items(self, dialog: ModListDialog) -> dict:
        return {
            dialog._model.item(r, 0).text(): dialog._model.item(r, 0)
            for r in range(dialog._model.rowCount())
            if dialog._model.item(r, 0).text().startswith(PREFIX)
        }

    def bulk_set_dependencies_add(self) -> None:
        # B and D both depend on A; C depends on B (so it is blocked); G is free.
        def inspect(dialog: ModListDialog) -> None:
            self.check(dialog.checked_names() == [A], f"bulk dialog pre-checks only the shared dependency A: {dialog.checked_names()}")
            items = self._dialog_items(dialog)
            self.check(
                not items[C].isEnabled() and items[G].isEnabled() and B not in items and D not in items,
                f"C blocked, G selectable, selected mods hidden: {sorted(items)}",
            )
            self.check(B in items[C].toolTip(), f"blocked reason names the selected mod it depends on: {items[C].toolTip()}")
            items[G].setCheckState(Qt.CheckState.Checked)
            dialog._filter.setText("deptest")
            self.shot(dialog, "dialog_bulk_set_dependencies")
            dialog.accept()

        self.expect_modal(ModListDialog, inspect, "dialog_bulk_set_dependencies_BD")
        self.plugin.set_dependencies([B, D])
        self.check(
            self.store.direct(B, KEY_DEPENDENCIES) == [A, G] and self.store.direct(D, KEY_DEPENDENCIES) == [A, G],
            f"G added to both B and D: {self.store.direct(B, KEY_DEPENDENCIES)} / {self.store.direct(D, KEY_DEPENDENCIES)}",
        )
        self.check(self.store.direct(G, KEY_DEPENDENTS) == [B, D], f"G.dependents mirrored: {self.store.direct(G, KEY_DEPENDENTS)}")

    def bulk_set_dependencies_partial(self) -> None:
        # C depends on B only, D on A and G: nothing in common, so A, B and G show as partial.
        def inspect(dialog: ModListDialog) -> None:
            self.check(dialog.checked_names() == [], f"no shared dependency pre-checked: {dialog.checked_names()}")
            items = self._dialog_items(dialog)
            self.check(
                all(items[n].checkState() == Qt.CheckState.PartiallyChecked for n in (A, B, G)),
                f"relations held by only some selected mods show as partially checked: {[items[n].checkState() for n in (A, B, G)]}",
            )
            dialog._filter.setText("deptest")
            self.shot(dialog, "dialog_bulk_set_dependencies_partial")
            dialog.accept()

        self.expect_modal(ModListDialog, inspect, "dialog_bulk_set_dependencies_CD")
        self.plugin.set_dependencies([C, D])
        self.check(
            self.store.direct(C, KEY_DEPENDENCIES) == [B] and self.store.direct(D, KEY_DEPENDENCIES) == [A, G],
            "partial marks left alone keep every relation as it was",
        )

        # clicking a partial box checks it fully: B becomes a dependency of D as well
        def inspect_click(dialog: ModListDialog) -> None:
            self._dialog_items(dialog)[B].setCheckState(Qt.CheckState.Checked)
            dialog.accept()

        self.expect_modal(ModListDialog, inspect_click, "dialog_bulk_set_dependencies_CD_click")
        self.plugin.set_dependencies([C, D])
        self.check(
            self.store.direct(D, KEY_DEPENDENCIES) == [A, B, G] and self.store.direct(C, KEY_DEPENDENCIES) == [B],
            f"checking a partial box adds the mod to the selected mods that lacked it: {self.store.direct(D, KEY_DEPENDENCIES)}",
        )
        self.store.set_direct(D, KEY_DEPENDENCIES, [A, G])

    def bulk_set_dependencies_remove(self) -> None:
        def inspect(dialog: ModListDialog) -> None:
            self.check(dialog.checked_names() == [A, G], f"shared dependencies A and G pre-checked: {dialog.checked_names()}")
            self._dialog_items(dialog)[G].setCheckState(Qt.CheckState.Unchecked)
            dialog.accept()

        self.expect_modal(ModListDialog, inspect, "dialog_bulk_set_dependencies_BD_remove")
        self.plugin.set_dependencies([B, D])
        self.check(
            self.store.direct(B, KEY_DEPENDENCIES) == [A]
            and self.store.direct(D, KEY_DEPENDENCIES) == [A]
            and self.store.direct(G, KEY_DEPENDENTS) == [],
            "unchecking a shared dependency removes it from every selected mod",
        )

    def bulk_show_dependents(self) -> None:
        def inspect(dialog: ModListDialog) -> None:
            rows = [(dialog._model.item(r, 0).text(), dialog._model.item(r, 2).text()) for r in range(dialog._model.rowCount())]
            self.check(
                rows == [(B, f"Direct ({A})"), (C, f"Via {B}"), (D, f"Direct ({A})")],
                f"bulk show lists the union with roots named: {rows}",
            )
            dialog.reject()

        self.expect_modal(ModListDialog, inspect, "dialog_bulk_show_dependents_AG")
        self.plugin.show_dependents([A, G])

    def cleanup(self) -> None:
        self.org.setPluginSetting(PLUGIN_NAME, "prompt_on_delete", False)
        for name in (F, E2, E, G, D, C, B, A):
            if self.mods().getMod(name) is not None:
                self.check(self.delete_as_user(name), f"cleanup deleted {name}")

    def cleanup_verify(self) -> None:
        self.org.setPluginSetting(PLUGIN_NAME, "prompt_on_delete", True)
        leftovers = [n for n in self.mods().allMods() if n.startswith(PREFIX)]
        self.check(leftovers == [], f"no test mods left: {leftovers}")
        self.check(self.references_to(PREFIX) == [], f"no references to test mods left: {self.references_to(PREFIX)}")
        self.check(QApplication.activeModalWidget() is None, "no stray dialogs left open")
