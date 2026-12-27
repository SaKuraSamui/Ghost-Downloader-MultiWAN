from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from .models import OPTION_KEY
from .option_card import MultiWanHeaderButton

if TYPE_CHECKING:
    from .config import MultiWanConfig


@dataclass
class _AttachedDialogEntry:
    dialog: QWidget
    optionGroup: Any
    headerLayout: Any
    headerButton: MultiWanHeaderButton
    origOptions: Any
    origReset: Any
    targetSwitch: Any = None
    targetSlot: Any = None


class DraftWindowHook(QObject):
    """Non-intrusive QApplication event filter adding MultiWanHeaderButton to TaskDraftDialog."""

    ATTACHED_PROPERTY = "_multiWanAttached"

    def __init__(self, config: MultiWanConfig, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._installed = False
        self._attachedEntries: list[_AttachedDialogEntry] = []

    def install(self) -> None:
        if self._installed:
            return
        app = QApplication.instance()
        if app is None:
            return
        app.installEventFilter(self)
        self._installed = True
        self._scanExistingWidgets()

    def uninstall(self) -> None:
        if not self._installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

        entries = list(self._attachedEntries)
        self._attachedEntries.clear()
        for entry in entries:
            self._detachEntry(entry)

        self._installed = False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget):
            self._inspectWidget(obj)
        return super().eventFilter(obj, event)

    def _scanExistingWidgets(self) -> None:
        app = QApplication.instance()
        if app is None:
            return
        for widget in app.topLevelWidgets():
            self._inspectWidget(widget)

    def _inspectWidget(self, widget: QWidget) -> None:
        clsName = widget.__class__.__name__
        if clsName == "TaskDraftDialog":
            self._attachDraftDialog(widget)
        elif clsName == "StandaloneWrapper":
            inner = getattr(widget, "_dialog", None)
            if isinstance(inner, QWidget) and inner.__class__.__name__ == "TaskDraftDialog":
                self._attachDraftDialog(inner)

    def _findEntry(self, dialog: QWidget) -> _AttachedDialogEntry | None:
        for entry in self._attachedEntries:
            if entry.dialog is dialog:
                return entry
        return None

    def _attachDraftDialog(self, dialog: QWidget) -> None:
        if dialog.property(self.ATTACHED_PROPERTY):
            existing = self._findEntry(dialog)
            if existing is not None:
                self._syncTargetVisibility(existing)
                QTimer.singleShot(0, lambda e=existing: self._syncTargetVisibility(e))
            return

        optionGroup = getattr(dialog, "optionGroup", None)
        headerLayout = getattr(dialog, "headerLayout", None)
        if optionGroup is None or headerLayout is None:
            return
        if not hasattr(optionGroup, "options") or not hasattr(optionGroup, "reset"):
            return

        dialog.setProperty(self.ATTACHED_PROPERTY, True)
        headerButton = MultiWanHeaderButton(self._config, dialog)

        batchButton = getattr(dialog, "batchButton", None)
        insertIndex = headerLayout.indexOf(batchButton) if batchButton is not None else -1
        if insertIndex >= 0:
            headerLayout.insertWidget(insertIndex, headerButton)
        else:
            headerLayout.addWidget(headerButton)

        origOptions = optionGroup.options
        origReset = optionGroup.reset

        def wrappedOptions() -> dict[str, Any]:
            result = dict(origOptions())
            try:
                if not headerButton.isHidden():
                    result[OPTION_KEY] = headerButton.routePlan().toDict()
            except RuntimeError:
                pass
            return result

        def wrappedReset() -> None:
            origReset()
            try:
                headerButton.reset()
            except RuntimeError:
                pass

        optionGroup.options = wrappedOptions
        optionGroup.reset = wrappedReset

        entry = _AttachedDialogEntry(
            dialog=dialog,
            optionGroup=optionGroup,
            headerLayout=headerLayout,
            headerButton=headerButton,
            origOptions=origOptions,
            origReset=origReset,
        )
        self._attachedEntries.append(entry)
        headerButton.destroyed.connect(lambda *_args, e=entry: self._onButtonDestroyed(e))

        self._syncTargetVisibility(entry)
        QTimer.singleShot(0, lambda e=entry: self._syncTargetVisibility(e))

    def _detectTargetSwitch(self, dialog: QWidget) -> Any:
        controller = getattr(dialog, "_fnosDraftController", None)
        if controller is not None:
            targetSwitch = getattr(controller, "targetSwitch", None)
            if targetSwitch is not None:
                return targetSwitch

        headerLayout = getattr(dialog, "headerLayout", None)
        if headerLayout is not None:
            for idx in range(headerLayout.count()):
                item = headerLayout.itemAt(idx)
                widget = item.widget() if item is not None else None
                if widget is None:
                    continue
                clsName = widget.__class__.__name__
                if ("Segmented" in clsName or "Pivot" in clsName) and hasattr(
                    widget, "currentItemChanged"
                ):
                    return widget
        return None

    def _isNasModeActive(self, dialog: QWidget, targetSwitch: Any) -> bool:
        if targetSwitch is not None:
            routeKeyFn = getattr(targetSwitch, "currentRouteKey", None)
            if callable(routeKeyFn):
                try:
                    routeKey = str(routeKeyFn() or "").strip().lower()
                    if routeKey:
                        return routeKey == "nas"
                except RuntimeError:
                    pass
        controller = getattr(dialog, "_fnosDraftController", None)
        if controller is not None:
            mode = str(getattr(controller, "_mode", "") or "").strip().lower()
            if mode:
                return mode == "nas"
        return False

    def _bindTargetSwitch(self, entry: _AttachedDialogEntry) -> None:
        if entry.targetSwitch is not None:
            return
        targetSwitch = self._detectTargetSwitch(entry.dialog)
        if targetSwitch is None or not hasattr(targetSwitch, "currentItemChanged"):
            return

        def onRouteChanged(routeKey: str, e: _AttachedDialogEntry = entry) -> None:
            self._applyVisibility(e, str(routeKey or "").strip().lower() == "nas")

        targetSwitch.currentItemChanged.connect(onRouteChanged)
        entry.targetSwitch = targetSwitch
        entry.targetSlot = onRouteChanged

    def _syncTargetVisibility(self, entry: _AttachedDialogEntry) -> None:
        if entry not in self._attachedEntries:
            return
        try:
            self._bindTargetSwitch(entry)
            isNas = self._isNasModeActive(entry.dialog, entry.targetSwitch)
            self._applyVisibility(entry, isNas)
        except RuntimeError:
            pass

    def _applyVisibility(self, entry: _AttachedDialogEntry, isNas: bool) -> None:
        if entry not in self._attachedEntries:
            return
        try:
            entry.headerButton.setVisible(not isNas)
        except RuntimeError:
            pass

    def _onButtonDestroyed(self, entry: _AttachedDialogEntry) -> None:
        if entry in self._attachedEntries:
            self._attachedEntries.remove(entry)

    def _detachEntry(self, entry: _AttachedDialogEntry) -> None:
        if entry.targetSwitch is not None and entry.targetSlot is not None:
            try:
                entry.targetSwitch.currentItemChanged.disconnect(entry.targetSlot)
            except (RuntimeError, TypeError):
                pass
            entry.targetSwitch = None
            entry.targetSlot = None

        try:
            entry.optionGroup.options = entry.origOptions
            entry.optionGroup.reset = entry.origReset
        except RuntimeError:
            pass

        try:
            entry.headerLayout.removeWidget(entry.headerButton)
        except RuntimeError:
            pass

        try:
            entry.headerButton.hide()
            entry.headerButton.setParent(None)
            entry.headerButton.deleteLater()
        except RuntimeError:
            pass

        try:
            entry.dialog.setProperty(self.ATTACHED_PROPERTY, False)
        except RuntimeError:
            pass
