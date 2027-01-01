"""Dialogs: a filterable, optionally checkable list of mods in priority order."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape

from PyQt6.QtCore import QModelIndex, QSortFilterProxyModel, Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QPalette, QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTreeView,
    QVBoxLayout,
    QWidget,
)


from .i18n import tr


@dataclass
class ModRow:
    name: str
    priority: int
    note: str = ""
    """Extra text shown in a trailing column (e.g. "Direct" / "Via X")."""
    checked: bool = False
    partial: bool = False
    """Shown as a partially-checked box: only some of the edited mods have this relation."""
    blocked_reason: str = ""
    """When set, the row cannot be checked and the text is shown as a tooltip."""
    mod_id: int = 0
    url: str = ""
    """Nexus ID and page, shown instead of the priority when the dialog has ``links=True``."""
    installed: bool = True
    """A mod that is not installed is listed but can never be checked."""


class _ModFilterProxy(QSortFilterProxyModel):
    """Matches every whitespace-separated token of the filter against the mod name."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tokens: list[str] = []
        self.checked_only = False

    def set_filter_text(self, text: str) -> None:
        self._tokens = [t for t in text.lower().split() if t]
        self.invalidateFilter()

    def set_checked_only(self, enabled: bool) -> None:
        self.checked_only = enabled
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:  # noqa: N802
        try:
            model = self.sourceModel()
            item = model.item(source_row, 0)
            if item is None:
                return False
            if self.checked_only and item.checkState() == Qt.CheckState.Unchecked:
                return False
            if not self._tokens:
                return True
            haystack = item.text().lower()
            return all(token in haystack for token in self._tokens)
        except Exception:
            return True


class ModListDialog(QDialog):
    """A searchable list of mods in priority order, with or without checkboxes.

    With ``checkable=True`` the dialog is an editor: it ends with OK/Cancel
    and :meth:`checked_names` returns the selection. Otherwise it is a plain
    viewer with a Close button.
    """

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        heading: str,
        rows: list[ModRow],
        *,
        checkable: bool,
        note_header: str = "",
        links: bool = False,
    ):
        super().__init__(parent)
        self._checkable = checkable
        self.setWindowTitle(title)
        self.setMinimumSize(560, 520)
        self.resize(640, 680)

        headers = [tr("Dependency Name"), tr("Nexus Mod ID"), tr("Installed?")] if links else [tr("Mod"), tr("Priority")]
        if note_header:
            headers.append(note_header)
        self._model = QStandardItemModel(0, len(headers), self)
        self._model.setHorizontalHeaderLabels(headers)

        for row in rows:
            name_item = QStandardItem(row.name)
            name_item.setEditable(False)
            if checkable:
                name_item.setCheckable(True)
                # Not user-tristate: a click on a partial box checks it, the next click unchecks it.
                if row.partial:
                    name_item.setCheckState(Qt.CheckState.PartiallyChecked)
                else:
                    name_item.setCheckState(Qt.CheckState.Checked if row.checked else Qt.CheckState.Unchecked)
                name_item.setData(row.installed, Qt.ItemDataRole.UserRole)
                if row.blocked_reason:
                    name_item.setEnabled(False)
                    name_item.setToolTip(row.blocked_reason)
            items = [name_item, QStandardItem(str(row.mod_id if links else row.priority))]
            if links:
                items.append(QStandardItem(tr("Yes") if row.installed else tr("No")))
            if note_header:
                items.append(QStandardItem(row.note))
            for item in items[1:]:
                item.setEditable(False)
                if checkable and row.blocked_reason:
                    item.setEnabled(False)
                    item.setToolTip(row.blocked_reason)
            items[1].setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if links:
                font = items[1].font()
                font.setUnderline(True)
                items[1].setFont(font)
                items[1].setForeground(self.palette().link())
                items[1].setData(row.url, Qt.ItemDataRole.UserRole)
                # Notes come from mod authors: escape them so a tooltip never renders their markup.
                items[1].setToolTip(escape(row.url))
                if note_header:
                    items[3].setToolTip(f"<p>{escape(row.note)}</p>")
                # A row blocked from being checked can still be looked up.
                items[1].setEnabled(True)
                grey = self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
                items[2].setForeground(grey if row.installed else QColor("#e53935"))
                # Stays enabled so that the red is not replaced by the disabled color.
                items[2].setEnabled(True)
            self._model.appendRow(items)

        self._proxy = _ModFilterProxy(self)
        self._proxy.setSourceModel(self._model)

        layout = QVBoxLayout(self)

        heading_label = QLabel(heading, self)
        heading_label.setWordWrap(True)
        layout.addWidget(heading_label)

        filter_row = QHBoxLayout()
        self._filter = QLineEdit(self)
        self._filter.setPlaceholderText(tr("Filter mods..."))
        self._filter.setClearButtonEnabled(True)
        self._filter.textChanged.connect(self._proxy.set_filter_text)
        filter_row.addWidget(self._filter, 1)
        if checkable:
            self._checked_only = QCheckBox(tr("Show selected only"), self)
            self._checked_only.toggled.connect(self._proxy.set_checked_only)
            filter_row.addWidget(self._checked_only)
        layout.addLayout(filter_row)

        self._view = QTreeView(self)
        self._view.setModel(self._proxy)
        self._view.setRootIsDecorated(False)
        self._view.setItemsExpandable(False)
        self._view.setUniformRowHeights(True)
        self._view.setAllColumnsShowFocus(True)
        self._view.setAlternatingRowColors(True)
        self._view.setSortingEnabled(False)
        self._view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self._view.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(headers)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        if links:
            if note_header:
                header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            self._view.clicked.connect(self._open_link)
        layout.addWidget(self._view, 1)

        self._summary = QLabel(self)
        layout.addWidget(self._summary)

        if checkable:
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)
            self._model.itemChanged.connect(lambda _item: self._update_summary())
        else:
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
            buttons.rejected.connect(self.reject)
            buttons.clicked.connect(lambda _button: self.reject())
        layout.addWidget(buttons)

        self._update_summary()
        self._filter.setFocus()

    def _open_link(self, index: QModelIndex) -> None:
        url = index.data(Qt.ItemDataRole.UserRole) if index.column() == 1 else None
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _update_summary(self) -> None:
        total = self._model.rowCount()
        if self._checkable:
            states = self.check_states()
            total = len(states)
            checked = sum(1 for state in states.values() if state == Qt.CheckState.Checked)
            partial = sum(1 for state in states.values() if state == Qt.CheckState.PartiallyChecked)
            if partial:
                self._summary.setText(
                    tr("{checked} of {total} mods selected, {partial} by only some of the edited mods").format(
                        checked=checked, total=total, partial=partial
                    )
                )
            else:
                self._summary.setText(tr("{checked} of {total} mods selected").format(checked=checked, total=total))
        elif total == 1:
            self._summary.setText(tr("1 mod"))
        else:
            self._summary.setText(tr("{total} mods").format(total=total))

    def checked_names(self) -> list[str]:
        return [name for name, state in self.check_states().items() if state == Qt.CheckState.Checked]

    def check_states(self) -> dict[str, Qt.CheckState]:
        """Current check state of every row, keyed by mod name."""
        states: dict[str, Qt.CheckState] = {}
        for row in range(self._model.rowCount()):
            item = self._model.item(row, 0)
            # A missing mod may share its name with an installed one, so it must not overwrite its state.
            if item is not None and item.data(Qt.ItemDataRole.UserRole) is not False:
                states[item.text()] = item.checkState()
        return states
