"""Row highlighting of the dependencies / dependents of the selected mods.

MO2's mod list paints row backgrounds through the view's default item
delegate (the per-column icon delegates call back into it), so wrapping that
one delegate is enough to tint whole rows. The wrapper lets MO2's own delegate
paint first and then lays a translucent tint over the cell: painting *before*
does not survive on alternating rows, whose background the style repaints
after the delegate has run. Everything else (separator colors, conflict
markers, text, editing, tooltips) behaves as before.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QModelIndex, QObject, QRect, Qt
from PyQt6.QtGui import QColor, QHelpEvent, QPainter
from PyQt6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeView,
)

from .log import warning as log_warning
from .store import KEY_DEPENDENCIES, KEY_DEPENDENTS, PLUGIN_NAME, DependencyStore, Relation


@dataclass
class HighlightSettings:
    enabled: bool = True
    transitive: bool = True
    dependencies_color: QColor = field(default_factory=lambda: QColor("#66388E3C"))
    dependents_color: QColor = field(default_factory=lambda: QColor("#66F57C00"))


class HighlightDelegate(QStyledItemDelegate):
    """Lets MO2's original delegate paint, then overlays the dependency highlight."""

    def __init__(self, inner: QAbstractItemDelegate, highlighter: "Highlighter", view: QTreeView):
        super().__init__(view)
        self._inner = inner
        self._highlighter = highlighter
        self._view = view

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        self._inner.paint(painter, option, index)
        try:
            color = self._highlighter.color_for(index)
            if color is not None:
                rect = QRect(option.rect)
                # MO2 removes the indentation of mods nested under collapsible
                # separators; cover that strip too so the row reads as one band.
                if index.column() == 0 and index.parent().isValid() and not index.model().hasChildren(index):
                    rect.adjust(-self._view.indentation(), 0, 0, 0)
                painter.fillRect(rect, color)
        except Exception as exc:  # never let a paint error take MO2 down
            log_warning(f"[{PLUGIN_NAME}] highlight paint failed: {exc!r}")

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex):  # noqa: N802
        return self._inner.sizeHint(option, index)

    def helpEvent(  # noqa: N802
        self, event: QHelpEvent, view: QAbstractItemView, option: QStyleOptionViewItem, index: QModelIndex
    ) -> bool:
        return self._inner.helpEvent(event, view, option, index)


class Highlighter(QObject):
    """Tracks the mod list selection and tells the delegate which rows to tint."""

    def __init__(
        self,
        view: QTreeView,
        store: DependencyStore,
        settings: Callable[[], HighlightSettings],
        resolve_name: Callable[[QModelIndex], str | None],
    ):
        super().__init__(view)
        self._view = view
        self._store = store
        self._settings = settings
        self._resolve_name = resolve_name
        self._deps: dict[str, Relation] = {}
        self._dependents: dict[str, Relation] = {}
        self._selection_ptr: int | None = None

        self._inner = view.itemDelegate()
        self._delegate = HighlightDelegate(self._inner, self, view)
        view.setItemDelegate(self._delegate)
        view.viewport().installEventFilter(self)
        self._hook_selection_model()

    # -------------------------------------------------------------- hooks

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        # The selection model is replaced whenever the view gets a new model;
        # re-hooking on paint is cheap and keeps the highlight working.
        try:
            if event.type() == QEvent.Type.Paint:
                self._hook_selection_model()
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] highlight hook failed: {exc!r}")
        return False

    def _hook_selection_model(self) -> None:
        selection = self._view.selectionModel()
        if selection is None:
            return
        pointer = sip.unwrapinstance(selection)
        if pointer == self._selection_ptr:
            return
        self._selection_ptr = pointer
        selection.selectionChanged.connect(self._on_selection_changed)
        self.refresh()

    def _on_selection_changed(self, *_args) -> None:
        self.refresh()

    # ------------------------------------------------------------ queries

    def refresh(self) -> None:
        """Recompute the highlighted rows from the current selection and repaint."""
        try:
            self._recompute()
        except Exception as exc:
            log_warning(f"[{PLUGIN_NAME}] highlight update failed: {exc!r}")
            self._deps, self._dependents = {}, {}
        self._view.viewport().update()

    def _recompute(self) -> None:
        settings = self._settings()
        deps: dict[str, Relation] = {}
        dependents: dict[str, Relation] = {}
        if settings.enabled:
            names: list[str] = []
            selection = self._view.selectionModel()
            if selection is not None:
                for index in selection.selectedRows(0):
                    name = self._resolve_name(index)
                    if name and self._store.is_eligible_name(name):
                        names.append(name)
            if names:
                if settings.transitive:
                    deps = self._store.closure(names, KEY_DEPENDENCIES)
                    dependents = self._store.closure(names, KEY_DEPENDENTS)
                else:
                    for name in names:
                        for dep in self._store.resolved_direct(name, KEY_DEPENDENCIES):
                            deps.setdefault(dep.lower(), Relation(dep, name, None, 1))
                        for dependent in self._store.resolved_direct(name, KEY_DEPENDENTS):
                            dependents.setdefault(dependent.lower(), Relation(dependent, name, None, 1))
                selected = {n.lower() for n in names}
                deps = {k: v for k, v in deps.items() if k not in selected}
                dependents = {k: v for k, v in dependents.items() if k not in selected}
        self._deps, self._dependents = deps, dependents

    def color_for(self, index: QModelIndex) -> QColor | None:
        if not self._deps and not self._dependents:
            return None
        name = index.siblingAtColumn(0).data(Qt.ItemDataRole.DisplayRole)
        if not isinstance(name, str):
            return None
        lowered = name.lower()
        if lowered in self._deps:
            return self._settings().dependencies_color
        if lowered in self._dependents:
            return self._settings().dependents_color
        return None
