"""Wrapping layout: items flow left-to-right and wrap onto new rows.

Used for toolbars so every control stays reachable at any window width instead
of forcing the page to scroll horizontally. Presentation only.
"""
from __future__ import annotations

from PySide6.QtCore import QMargins, QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QFrame, QLayout, QLayoutItem, QWidget


class FlowLayout(QLayout):
    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802 - Qt override
        self._items.append(item)
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 - Qt override
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802 - Qt override
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self.invalidate()
            return item
        return None

    def spacing(self) -> int:
        return self._spacing

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802 - Qt override
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt override
        # Deliberately False: height-for-width would propagate to the page and
        # make a scroll area size it from child size hints. The owning
        # FlowFrame sizes itself from :meth:`height_for_width` instead.
        return False

    def height_for_width(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - Qt override
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt override
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m: QMargins = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        # Pass 1: break the visible items into rows.
        rows: list[list[QLayoutItem]] = [[]]
        x = area.x()
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            width = item.sizeHint().width()
            if rows[-1] and x + width > area.right() + 1:
                rows.append([])
                x = area.x()
            rows[-1].append(item)
            x += width + self._spacing
        # Pass 2: place each row; an item whose widget has the ``flowFill`` property takes the
        # width left over in its row (e.g. a search field beside content-sized selectors).
        y = area.y()
        for row in rows:
            if not row:
                continue
            line_h = max(item.sizeHint().height() for item in row)
            used = sum(item.sizeHint().width() for item in row) + self._spacing * (len(row) - 1)
            spare = max(0, area.width() - used)
            x = area.x()
            for item in row:
                hint = item.sizeHint()
                width = hint.width()
                widget = item.widget()
                if spare and widget is not None and widget.property("flowFill"):
                    width += spare
                    spare = 0
                if not test_only:
                    item.setGeometry(QRect(QPoint(x, y), QSize(width, hint.height())))
                x += width + self._spacing
            y += line_h + self._spacing
        return y - self._spacing - rect.y() + m.bottom() if rows[0] else m.top() + m.bottom()


class FlowFrame(QFrame):
    """Frame that wraps its children and grows/shrinks to the rows it needs."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self.flow = FlowLayout(self, spacing)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        needed = self.flow.height_for_width(self.width())
        if needed != self.minimumHeight():
            self.setMinimumHeight(needed)
            self.setMaximumHeight(needed)
