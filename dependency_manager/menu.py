"""Adds entries to MO2's mod list context menu.

MO2 builds its context menu in C++ and runs it with ``QMenu::exec`` from the
view's ``customContextMenuRequested`` handler, so a plugin cannot simply
append actions before it opens. Instead this hook watches the view for the
context-menu event, and schedules a zero-delay timer. That timer fires inside
the menu's event loop, finds the open popup (its parent is the mod list
view), and appends the plugin's actions to it; QMenu resizes itself to fit.
"""

from __future__ import annotations

from typing import Callable

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QModelIndex, QObject, QPoint, QTimer
from PyQt6.QtWidgets import QApplication, QMenu, QTreeView

from .log import warning as log_warning
from .store import PLUGIN_NAME


class ContextMenuHook(QObject):
    def __init__(
        self,
        view: QTreeView,
        resolve_name: Callable[[QModelIndex], str | None],
        populate: Callable[[QMenu, str], None],
    ):
        super().__init__(view)
        self._view = view
        self._resolve_name = resolve_name
        self._populate = populate
        self._pending: QPoint | None = None
        view.viewport().installEventFilter(self)
        view.installEventFilter(self)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        try:
            if event.type() == QEvent.Type.ContextMenu and self._pending is None:
                self._pending = QPoint(event.globalPos())
                QTimer.singleShot(0, self._inject)
        except Exception as exc:
            self._pending = None
            log_warning(f"[{PLUGIN_NAME}] context menu hook failed: {exc!r}")
        return False

    def _inject(self) -> None:
        global_pos, self._pending = self._pending, None
        if global_pos is None:
            return
        try:
            menu = QApplication.activePopupWidget()
            if not isinstance(menu, QMenu):
                return
            parent = menu.parent()
            if parent is None or sip.unwrapinstance(parent) != sip.unwrapinstance(self._view):
                return
            index = self._view.indexAt(self._view.viewport().mapFromGlobal(global_pos))
            if not index.isValid():
                return
            name = self._resolve_name(index)
            if name:
                self._populate(menu, name)
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] could not extend the context menu: {exc!r}")
