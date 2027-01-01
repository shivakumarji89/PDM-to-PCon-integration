"""Front module selector for MK Product Workbench.

The page follows the approved reference design: a header with resource status,
five module launchers orbiting a central character illustration, and a status
strip. The orbit is drawn in a fixed design
space and scaled uniformly, so the launchers keep their relative positions at
any window size.
"""
from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal, QSettings, QObject, QRunnable, QThreadPool
from PySide6.QtGui import (
    QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF,
    QRadialGradient, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton, QFileDialog, QHBoxLayout, QLabel, QPushButton, QMenu, QSizePolicy,
    QVBoxLayout, QWidget,
)

from core.modules import WorkbenchModule, module_title
from ui import theme
from ui.components.dropdown import CONTROL_HEIGHT

_GREEN = "#6DAE1F"
_GREEN_LIGHT = "#8CC63F"
_RED = "#E8341C"
_RED_LIGHT = "#F0553A"
_INK = "#1B2433"
_MUTED = "#5E6B7D"
_FONT_FAMILY = "Segoe UI"


class _RepositoryScanSignals(QObject):
    finished = Signal(int, object)


# QRunnable is not a QObject, and a home page can be released while its
# background scan is still running. Keep workers alive independently of the
# page until their completion signal has been delivered.
_REPOSITORY_SCAN_WORKERS: dict[int, "_RepositoryStatusWorker"] = {}


def _release_repository_scan_worker(generation: int, _results: object) -> None:
    _REPOSITORY_SCAN_WORKERS.pop(generation, None)


class _RepositoryStatusWorker(QRunnable):
    """Perform filesystem validation and Metatype discovery away from the GUI thread."""

    def __init__(self, generation: int, workspaces: dict, metatype_roots: dict) -> None:
        super().__init__()
        # Keep the QRunnable alive until its queued finished signal is handled.
        # With autoDelete enabled, Qt can destroy the runnable (and its Python-owned
        # signal object) as soon as run() returns, before the GUI thread processes
        # the queued signal. The home page retains this worker in
        # _repository_scan_workers and releases it in the completion callback.
        self.setAutoDelete(False)
        self.generation = generation
        self.workspaces = dict(workspaces)
        self.metatype_roots = dict(metatype_roots)
        self.signals = _RepositoryScanSignals()

    def run(self) -> None:
        from core.repository_workspace import check_location
        from models.metatype_scan import ScanStatus
        from services.metatype.repository_scanner import MetatypeRepositoryScanner

        scanner = MetatypeRepositoryScanner()
        results = {}
        for label in ("HM", "Knoll"):
            try:
                status = check_location(self.workspaces.get(label, ""))
                detail = ""
                if status.connected:
                    root = self.metatype_roots.get(label, "")
                    try:
                        result = scanner.scan(root) if root else None
                        if result is not None and result.status is not ScanStatus.FAILED:
                            detail = f"({result.summary.built}/{result.summary.series_count})"
                        else:
                            detail = "(—/—)"
                    except Exception as exc:
                        detail = "(—/—)"
                        results[label] = (True, status.path, status.detail, detail, str(exc))
                        continue
                results[label] = (status.connected, status.path, status.detail, detail, "")
            except Exception as exc:
                results[label] = (False, self.workspaces.get(label, ""), str(exc), "(—/—)", str(exc))
        self.signals.finished.emit(self.generation, results)

# Numbering and clockwise placement follow the approved five-module sequence.
_PRIMARY_MODULES = (
    (WorkbenchModule.MAINTENANCE, "01", "database", _RED, "Product Development &\nConfiguration"),
    (WorkbenchModule.METATYPE, "02", "layers", _GREEN, "Series, Articles and\nMeta Properties"),
    (WorkbenchModule.QA_VALIDATION, "03", "check", _RED, "OBX Validation\nData Quality Checks"),
    (WorkbenchModule.OAP_STUDIO, "04", "nodes", _GREEN, "Generate OAP from OCD\nand Metatype Articles"),
    (WorkbenchModule.BULK_UPDATE, "05", "cube", _RED, "Mass Updates and\nData Operations"),
)

# Design space of the orbit stage (reference image coordinates, y offset 85).
_DESIGN_W, _DESIGN_H, _DESIGN_Y0 = 1536.0, 790.0, 85.0
_TILE_RECTS = {
    WorkbenchModule.MAINTENANCE: (217, 494, 298, 186),
    WorkbenchModule.METATYPE: (217, 183, 301, 220),
    WorkbenchModule.QA_VALIDATION: (626, 100, 285, 196),
    WorkbenchModule.OAP_STUDIO: (1019, 183, 301, 220),
    WorkbenchModule.BULK_UPDATE: (1019, 457, 301, 223),
}
_RING_CENTER = (768.0, 470.0)
_RING_RADIUS = 268.0
_RING_DOTS = (  # (x, y, colour, radius) on/near the ring
    (560, 292, _RED, 8), (976, 292, _RED, 8), (505, 473, _RED, 8),
    (1030, 473, _RED, 8), (546, 582, _GREEN, 7), (989, 582, _GREEN, 7),
    (538, 283, "#D9822B", 4),
)


def _font(px: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont(_FONT_FAMILY)
    font.setPixelSize(max(9, int(round(px))))
    font.setWeight(weight)
    return font


def _gear_path(cx: float, cy: float, radius: float, teeth: int = 8) -> QPainterPath:
    outer, inner = radius, radius * 0.80
    points = QPolygonF()
    step = 2 * math.pi / teeth
    for i in range(teeth):
        a = i * step
        for frac, r in ((0.0, inner), (0.18, outer), (0.50, outer), (0.68, inner)):
            ang = a + frac * step
            points.append(QPointF(cx + r * math.cos(ang), cy + r * math.sin(ang)))
    path = QPainterPath()
    path.addPolygon(points)
    path.closeSubpath()
    hole = QPainterPath()
    hole.addEllipse(QPointF(cx, cy), radius * 0.38, radius * 0.38)
    return path.subtracted(hole)


def draw_icon(p: QPainter, kind: str, rect: QRectF, color: QColor | str) -> None:
    """Draw a designed line/solid icon fitted into ``rect`` (square-ish)."""
    color = QColor(color)
    side = min(rect.width(), rect.height())
    r = QRectF(rect.center().x() - side / 2, rect.center().y() - side / 2, side, side)
    x, y, w = r.x(), r.y(), r.width()
    lw = max(1.4, w * 0.11)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "code":
        p.drawPolyline(QPolygonF([QPointF(x + .30 * w, y + .20 * w), QPointF(x + .02 * w, y + .50 * w), QPointF(x + .30 * w, y + .80 * w)]))
        p.drawPolyline(QPolygonF([QPointF(x + .70 * w, y + .20 * w), QPointF(x + .98 * w, y + .50 * w), QPointF(x + .70 * w, y + .80 * w)]))
        p.drawLine(QPointF(x + .57 * w, y + .12 * w), QPointF(x + .43 * w, y + .88 * w))
    elif kind == "database":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        ew, eh = .76 * w, .24 * w
        left = x + (w - ew) / 2
        body = QPainterPath()
        body.moveTo(left, y + .17 * w)
        body.lineTo(left, y + .83 * w)
        body.arcTo(QRectF(left, y + .83 * w - eh / 2, ew, eh), 180, 180)
        body.lineTo(left + ew, y + .17 * w)
        body.arcTo(QRectF(left, y + .17 * w - eh / 2, ew, eh), 0, -180)
        body.closeSubpath()
        body.addEllipse(QRectF(left, y + .05 * w, ew, eh))
        p.drawPath(body)
        p.setPen(QPen(QColor("#FFFFFF"), lw * .55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for frac in (.40, .62):
            p.drawArc(QRectF(left, y + frac * w - eh / 2 + .02 * w, ew, eh), 180 * 16, 180 * 16)
    elif kind == "layers":
        def diamond(cy_frac: float) -> QPolygonF:
            return QPolygonF([QPointF(x + .5 * w, y + (cy_frac - .20) * w), QPointF(x + .98 * w, y + cy_frac * w),
                              QPointF(x + .5 * w, y + (cy_frac + .20) * w), QPointF(x + .02 * w, y + cy_frac * w)])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPolygon(diamond(.28))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(color, lw * 1.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        for frac in (.52, .76):
            p.drawPolyline(QPolygonF([QPointF(x + .06 * w, y + frac * w), QPointF(x + .5 * w, y + (frac + .20) * w),
                                      QPointF(x + .94 * w, y + frac * w)]))
    elif kind == "nodes":
        nodes = (QPointF(x + .50 * w, y + .17 * w), QPointF(x + .13 * w, y + .80 * w), QPointF(x + .87 * w, y + .80 * w))
        p.setPen(QPen(color, lw * .9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPolygon(QPolygonF(list(nodes)))
        p.setBrush(QColor("#FFFFFF"))
        p.setPen(QPen(color, lw * 1.15))
        for node in nodes:
            p.drawEllipse(node, .115 * w, .115 * w)
    elif kind == "check":
        p.setPen(QPen(color, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawEllipse(r.adjusted(lw / 2, lw / 2, -lw / 2, -lw / 2))
        p.setPen(QPen(color, lw * 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline(QPolygonF([QPointF(x + .28 * w, y + .52 * w), QPointF(x + .44 * w, y + .67 * w), QPointF(x + .73 * w, y + .35 * w)]))
    elif kind == "cube":
        top, tr, br, bot, bl, tl, mid = (QPointF(x + .5 * w, y + .06 * w), QPointF(x + .92 * w, y + .28 * w),
                                         QPointF(x + .92 * w, y + .72 * w), QPointF(x + .5 * w, y + .94 * w),
                                         QPointF(x + .08 * w, y + .72 * w), QPointF(x + .08 * w, y + .28 * w),
                                         QPointF(x + .5 * w, y + .50 * w))
        p.drawPolygon(QPolygonF([top, tr, br, bot, bl, tl]))
        p.drawPolyline(QPolygonF([tl, mid, tr]))
        p.drawLine(mid, bot)
    elif kind == "gear":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPath(_gear_path(x + w / 2, y + w / 2, w * .5))
    elif kind == "folder":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        path = QPainterPath()
        path.addRoundedRect(QRectF(x + .04 * w, y + .22 * w, .92 * w, .66 * w), .08 * w, .08 * w)
        tab = QPainterPath()
        tab.addRoundedRect(QRectF(x + .04 * w, y + .10 * w, .40 * w, .22 * w), .06 * w, .06 * w)
        p.drawPath(path.united(tab))
    elif kind == "doc":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(x + .16 * w, y + .04 * w, .68 * w, .92 * w), .10 * w, .10 * w)
        p.setPen(QPen(QColor("#FFFFFF"), lw * .6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for frac in (.32, .50, .68):
            p.drawLine(QPointF(x + .30 * w, y + frac * w), QPointF(x + .70 * w, y + frac * w))
    p.restore()


class _IconWidget(QWidget):
    def __init__(self, kind: str, color: str, size: int = 34, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind, self._color = kind, color
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        draw_icon(p, self._kind, QRectF(self.rect()).adjusted(3, 3, -3, -3), self._color)


class _ElidedLabel(QLabel):
    """Label that shrinks (eliding with "…") instead of widening its layout."""

    _MIN_WIDTH = 48

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        hint = super().sizeHint()
        return QSize(min(self._MIN_WIDTH, hint.width()), hint.height())

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self.palette().color(self.foregroundRole()))
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)


class _StatusItem(QWidget):
    """Icon + status dot + label + value, used in the header and the footer."""

    clicked = Signal(str)
    _GOOD = {"connected", "available", "loaded", "ready", "linked"}

    def __init__(self, icon: str, label: str, value: str, *, icon_color: str = "#4A5565",
                 icon_size: int = 34, font_size: int = 12, show_value: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = "ready"
        self._font_size = font_size
        self._show_value = show_value
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6 if icon_size < 24 else 8)
        icon_widget = _IconWidget(icon, icon_color, icon_size)
        icon_widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(icon_widget)
        self._dot = QLabel()
        dot_size = 7 if icon_size < 24 else 10
        self._dot.setFixedSize(dot_size, dot_size)
        self._dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(0)
        text.setContentsMargins(0, 0, 0, 0)
        self._first = QLabel()
        self._first.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._second = _ElidedLabel()
        self._second.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text.addWidget(self._first)
        text.addWidget(self._second)
        layout.addLayout(text)
        self._label = label
        self.set_value(value)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self.cursor().shape() == Qt.CursorShape.PointingHandCursor:
            self.clicked.emit(self._label)
        super().mousePressEvent(event)

    def set_value(self, value: str, detail: str = "") -> None:
        good = value.strip().lower() in self._GOOD
        self._dot.setStyleSheet(
            f"background:{'#27A032' if good else '#B7BFCA'}; border-radius:5px;"
        )
        self._first.setText(self._label)
        self._second.setText(detail or value)
        self._second.setVisible(self._show_value)
        self._first.setStyleSheet(f"color:{_INK}; font-size:{self._font_size}px; font-weight:700; background:transparent;")
        self._second.setStyleSheet(f"color:{_MUTED}; font-size:{self._font_size}px; font-weight:400; background:transparent;")
        self.setToolTip(detail or value)


class _CompactRepositoryStatus(QWidget):
    """Small inline manufacturer status used beneath the Active Repository heading."""

    clicked = Signal(str)
    _GOOD = {"connected", "available", "loaded", "ready"}

    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self._dot = QLabel()
        self._dot.setFixedSize(7, 7)
        layout.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._text = QLabel()
        self._text.setStyleSheet(f"color:{_MUTED}; font-size:10px; background:transparent;")
        layout.addWidget(self._text)
        self._label = label
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{label}: click to choose a repository folder (default is used otherwise).")
        self.set_value("Not checked")

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._label)
        super().mousePressEvent(event)

    def set_value(self, value: str, detail: str = "") -> None:
        good = value.strip().lower() in self._GOOD
        self._dot.setStyleSheet(
            f"background:{'#27A032' if good else '#B7BFCA'}; border-radius:3px;"
        )
        self._text.setText(f"{self._label}  {detail or value}")
        self.setToolTip(detail or value)


class _ModuleTile(QAbstractButton):
    """Clickable module launcher drawn like the reference cards."""

    _MARGIN = 10  # room for the soft shadow around the card

    def __init__(self, module: WorkbenchModule, number: str, icon: str, accent: str,
                 description: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.module = module
        self._number, self._icon, self._accent, self._description = number, icon, QColor(accent), description
        self._title = module_title(module)
        self._scale = 1.0
        self._hover = False
        self._keyboard_focus = False
        self.setObjectName("moduleOrbitButton")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAccessibleName(self._title)
        self.setToolTip(f"{self._title} – {description.replace(chr(10), ' ')}")

    def set_scale(self, scale: float) -> None:
        self._scale = scale
        self.update()

    def _card(self) -> QRectF:
        m = self._MARGIN * self._scale
        return QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)

    def hitButton(self, pos) -> bool:  # noqa: N802 - Qt override
        return self._card().contains(QPointF(pos))

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._keyboard_focus = False
        super().focusOutEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        card, s = self._card(), self._scale
        radius = 22 * s
        border = max(2.0, 3.6 * s)
        light = QColor(_GREEN_LIGHT if self._accent == QColor(_GREEN) else _RED_LIGHT)
        lift = -3 * s if self._hover else 0

        # soft shadow
        for i in range(7, 0, -1):
            grow = i * 1.6 * s
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(30, 40, 50, 7 if not self._hover else 9))
            p.drawRoundedRect(card.adjusted(-grow, -grow + 6 * s, grow, grow + 6 * s), radius + grow, radius + grow)
        card = card.translated(0, lift)

        clip = QPainterPath()
        clip.addRoundedRect(card, radius, radius)
        p.save()
        p.setClipPath(clip)
        body = QColor("#FFFFFF")
        if self._hover:
            body = QColor("#F7FBEF") if self._accent == QColor(_GREEN) else QColor("#FFF5F3")
        if self.isDown():
            body = body.darker(103)
        p.fillRect(card, body)
        band_h = card.height() * 0.16
        band = QRectF(card.x(), card.y(), card.width(), band_h)
        grad = QLinearGradient(band.topLeft(), band.bottomLeft())
        grad.setColorAt(0, light)
        grad.setColorAt(1, self._accent)
        p.fillRect(band, grad)
        p.restore()

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self._accent, border))
        p.drawRoundedRect(card.adjusted(border / 2, border / 2, -border / 2, -border / 2), radius, radius)

        p.setPen(QColor("#FFFFFF"))
        p.setFont(_font(card.height() * 0.118, QFont.Weight.Bold))
        p.drawText(band, Qt.AlignmentFlag.AlignCenter, self._number)

        icon_h = card.height() * 0.30
        icon_rect = QRectF(card.center().x() - icon_h / 2, card.y() + card.height() * 0.38 - icon_h / 2, icon_h, icon_h)
        draw_icon(p, self._icon, icon_rect, self._accent)

        p.setPen(QColor(_INK))
        p.setFont(_font(card.height() * 0.095, QFont.Weight.Bold))
        title_rect = QRectF(card.x(), card.y() + card.height() * 0.555, card.width(), card.height() * 0.15)
        p.drawText(title_rect, Qt.AlignmentFlag.AlignCenter, self._title)

        p.setPen(QColor(_MUTED))
        p.setFont(_font(card.height() * 0.067))
        desc_rect = QRectF(card.x(), card.y() + card.height() * 0.71, card.width(), card.height() * 0.24)
        p.drawText(desc_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, self._description)

        # chevron button
        cr = card.height() * 0.088
        centre = QPointF(card.x() + card.width() * 0.89, card.y() + card.height() * 0.73)
        pale = QColor(self._accent)
        pale.setAlpha(46 if not self._hover else 80)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pale)
        p.drawEllipse(centre, cr, cr)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self._accent, max(1.6, cr * 0.18), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        d = cr * 0.34
        p.drawPolyline(QPolygonF([QPointF(centre.x() - d * .6, centre.y() - d), QPointF(centre.x() + d * .6, centre.y()),
                                  QPointF(centre.x() - d * .6, centre.y() + d)]))
        if self._keyboard_focus:
            p.setPen(QPen(QColor(_INK), 1.2, Qt.PenStyle.DotLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(card.adjusted(-3, -3, 3, 3), radius + 3, radius + 3)


class _OrbitStage(QWidget):
    """Central ring + illustration with the module tiles positioned around it."""

    module_selected = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("moduleOrbitStage")
        self.setMinimumSize(760, 400)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._center_illustration = QPixmap(
            str(Path(__file__).resolve().parents[2] / "resources" / "home_page_engineer.png")
        )
        self.tiles: list[_ModuleTile] = []
        for module, number, icon, accent, description in _PRIMARY_MODULES:
            tile = _ModuleTile(module, number, icon, accent, description, self)
            tile.clicked.connect(lambda checked=False, selected=module: self.module_selected.emit(selected))
            self.tiles.append(tile)

    def _scale(self) -> tuple[float, float, float]:
        s = min(self.width() / _DESIGN_W, self.height() / _DESIGN_H)
        ox = (self.width() - _DESIGN_W * s) / 2
        oy = (self.height() - _DESIGN_H * s) / 2 - _DESIGN_Y0 * s
        return s, ox, oy

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        s, ox, oy = self._scale()
        for tile in self.tiles:
            x, y, w, h = _TILE_RECTS[tile.module]
            m = _ModuleTile._MARGIN * s
            tile.setGeometry(int(ox + x * s - m), int(oy + y * s - m), int(w * s + 2 * m), int(h * s + 2 * m))
            tile.set_scale(s)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s, ox, oy = self._scale()
        p.translate(ox, oy)
        p.scale(s, s)
        cx, cy = _RING_CENTER

        halo = QRadialGradient(QPointF(cx, cy), _RING_RADIUS)
        halo.setColorAt(0.0, QColor(255, 255, 255, 235))
        halo.setColorAt(0.72, QColor(246, 249, 246, 200))
        halo.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), _RING_RADIUS, _RING_RADIUS)

        ring = QPen(QColor("#9BC77A"), 1.6, Qt.PenStyle.CustomDashLine)
        ring.setDashPattern([5, 5])
        p.setPen(ring)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), _RING_RADIUS, _RING_RADIUS)
        p.setPen(Qt.PenStyle.NoPen)
        for x, y, colour, r in _RING_DOTS:
            p.setBrush(QColor(colour))
            p.drawEllipse(QPointF(x, y), r, r)

        if not self._center_illustration.isNull():
            # Fit the image inside the orbit without changing its aspect ratio.
            bounds = QRectF(535, 205, 465, 531)
            pixmap_width = self._center_illustration.width()
            pixmap_height = self._center_illustration.height()
            scale = min(bounds.width() / pixmap_width, bounds.height() / pixmap_height)
            draw_width = pixmap_width * scale
            draw_height = pixmap_height * scale
            image_rect = QRectF(
                bounds.center().x() - draw_width / 2,
                bounds.center().y() - draw_height / 2,
                draw_width,
                draw_height,
            )
            p.drawPixmap(image_rect, self._center_illustration, QRectF(self._center_illustration.rect()))

class ModuleHomePage(QWidget):
    """Landing screen with workspace actions arranged around the central visual."""

    module_selected = Signal(object)
    pdm_changes_requested = Signal()
    data_centre_requested = Signal()

    def __init__(self, context=None, parent: QWidget | None = None) -> None:
        # Backward compatibility with the former ModuleHomePage(parent) call.
        if isinstance(context, QWidget) and parent is None:
            parent, context = context, None
        super().__init__(parent)
        self._context = context
        self._repository_scan_generation = 0
        self._repository_scan_key = None
        self._repository_scan_completed_key = None
        self._repository_scan_workers = {}
        self.setObjectName("moduleHomePage")

        root = QVBoxLayout(self)
        root.setContentsMargins(52, 30, 52, 18)
        root.setSpacing(6)

        # --- header -------------------------------------------------------
        header = QHBoxLayout()
        # Match the right edge of the button to the rightmost footer status item.
        # _StatusStrip reserves 34 px of trailing content inset.
        header.setContentsMargins(0, 0, 34, 0)
        title_block = QVBoxLayout()
        title_block.setSpacing(0)
        title = QLabel("MK Product Workbench")
        title.setStyleSheet(f"color:{_INK}; font-size:36px; font-weight:800; background:transparent;")
        subtitle = QLabel("PDM · pCon Integration Suite")
        subtitle.setStyleSheet(f"color:{_MUTED}; font-size:18px; font-weight:500; background:transparent;")
        accent = QLabel()
        accent.setFixedSize(80, 5)
        accent.setStyleSheet(f"background:{_GREEN}; border-radius:2px;")
        title_block.addWidget(title)
        title_block.addWidget(subtitle)
        title_block.addSpacing(6)
        title_block.addWidget(accent)
        header.addLayout(title_block)
        header.addStretch(1)
        self._header_layout = header

        # PDM change review is a front-page utility, not a workflow-navigation
        # control. Keep it accessible before users enter a module.
        self._pdm_changes_button = QPushButton("Check PDM Changes", self)
        self._pdm_changes_button.setObjectName("pdmChangesHomeButton")
        self._pdm_changes_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pdm_changes_button.setMinimumWidth(0)
        self._pdm_changes_button.setFixedHeight(CONTROL_HEIGHT)
        self._pdm_changes_button.setStyleSheet(
            f"QPushButton {{ color:#1B2433; background:#FFFFFF; border:1px solid #C9D3DF; "
            f"border-radius:{theme.RADIUS_MD}px; min-height:{CONTROL_HEIGHT}px; "
            f"max-height:{CONTROL_HEIGHT}px; padding:0 14px; font-size:12px; font-weight:600; }} "
            "QPushButton:hover { background:#F3F7FB; border-color:#9AAABD; } "
            "QPushButton:pressed { background:#E8EEF5; }"
        )
        self._pdm_changes_button.clicked.connect(self.pdm_changes_requested.emit)

        # Keep the title/header clean; PDM controls live in the lower utility row.
        root.addLayout(header)

        # --- orbit ----------------------------------------------------------
        self._stage = _OrbitStage(self)
        self._stage.module_selected.connect(self.module_selected)
        self._module_buttons: list[QAbstractButton] = self._stage.tiles
        root.addWidget(self._stage, 1)

        # --- status strip ---------------------------------------------------
        strip = _StatusStrip()

        # Repository uses the same large icon / status / two-line typography
        # as PDM Database, MDB Snapshot and the other shared status items.
        self._active_repository_group = _StatusItem(
            "folder", "Repository", "Not checked", icon_size=34, font_size=12,
        )
        # The HM / Knoll summary remains compact, but clicking it exposes the
        # per-manufacturer folder overrides that were available in the earlier dashboard.
        self._active_repository_group.setCursor(Qt.CursorShape.PointingHandCursor)
        self._active_repository_group.setToolTip(
            "HM and Knoll repository status. Click to set a separate repository folder."
        )
        self._active_repository_group.clicked.connect(self._show_repository_path_menu)

        self._pdm_status = _StatusItem("database", "PDM Database", "Not checked")
        self._pdm_controls = QWidget()
        self._pdm_controls_layout = QHBoxLayout(self._pdm_controls)
        self._pdm_controls_layout.setContentsMargins(0, 0, 0, 0)
        self._pdm_controls_layout.setSpacing(8)
        self._pdm_controls_layout.addWidget(self._pdm_changes_button)
        self._pdm_group = QWidget()
        pdm_group_layout = QHBoxLayout(self._pdm_group)
        pdm_group_layout.setContentsMargins(0, 0, 0, 0)
        pdm_group_layout.setSpacing(12)
        pdm_group_layout.addWidget(self._pdm_status)
        pdm_group_layout.addWidget(self._pdm_controls)
        self._mdb_status = _StatusItem("doc", "MDB Snapshot", "Not loaded")
        self._application_status = _StatusItem("gear", "Application", "Ready")
        self._data_centre_status = _StatusItem(
            "database", "Data Centre", "Open dashboard",
            icon_size=22, font_size=11, show_value=True,
        )
        self._data_centre_status.setCursor(Qt.CursorShape.PointingHandCursor)
        self._data_centre_status.setToolTip(
            "Open the independent MK Data Centre dashboard."
        )
        self._data_centre_status.clicked.connect(
            lambda _label: self.data_centre_requested.emit()
        )
        self._status_strip = strip
        strip.set_items((
            self._active_repository_group,
            self._pdm_group,
            self._mdb_status,
            self._application_status,
            self._data_centre_status,
        ))
        root.addWidget(strip)

        self.refresh_status()

    def set_database_selector(self, selector: QWidget) -> None:
        """Show the application-level PDM database selector on the home page."""
        selector.setParent(self)
        selector.setMinimumWidth(112)
        selector.setMaximumWidth(150)
        selector.setFixedHeight(CONTROL_HEIGHT)
        selector.setToolTip("Select the active PDM database")
        self._pdm_controls_layout.insertWidget(0, selector)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        base = QLinearGradient(0, 0, 0, h)
        base.setColorAt(0, QColor("#FFFFFF"))
        base.setColorAt(1, QColor("#F4F8F1"))
        p.fillRect(self.rect(), base)
        p.setPen(Qt.PenStyle.NoPen)

        def wave(points, colour_a: str, colour_b: str, alpha: int) -> None:
            path = QPainterPath()
            path.moveTo(*points[0])
            for c1, c2, end in points[1:]:
                path.cubicTo(QPointF(*c1), QPointF(*c2), QPointF(*end))
            path.closeSubpath()
            g = QLinearGradient(0, 0, w, 0)
            a, b = QColor(colour_a), QColor(colour_b)
            a.setAlpha(alpha)
            b.setAlpha(0)
            g.setColorAt(0, a)
            g.setColorAt(1, b)
            p.setBrush(g)
            p.drawPath(path)

        # soft red and green washes bleeding in from the page edges
        def wash(cx: float, cy: float, rx: float, ry: float, colour: str, alpha: int) -> None:
            p.save()
            p.translate(cx, cy)
            p.scale(rx, ry)
            g = QRadialGradient(QPointF(0, 0), 1.0)
            c0, c1 = QColor(colour), QColor(colour)
            c0.setAlpha(alpha)
            c1.setAlpha(0)
            g.setColorAt(0, c0)
            g.setColorAt(1, c1)
            p.setBrush(g)
            p.drawEllipse(QPointF(0, 0), 1.0, 1.0)
            p.restore()

        wash(w * .02, h * .80, w * .20, h * .26, "#F26B55", 70)
        wash(w * .08, h * .93, w * .30, h * .22, "#9BCB55", 80)
        wash(w * .94, h * .90, w * .34, h * .30, "#9BCB55", 80)
        wash(w * .30, h * .30, w * .28, h * .22, "#BFE08C", 28)

    def _choose_workspace_location(self) -> None:
        """Launch the Product workflow's existing Open Repository series selector."""
        if self._context is None:
            return
        from ui.widgets.repository_workspace import RepositoryWorkspace

        # Retain the workspace widget for the asynchronous extraction,
        # progress dialog, and completion callbacks launched by open_repository.
        self._home_repository_workspace = RepositoryWorkspace(self._context, self)
        workspace = self._home_repository_workspace
        workspace.repository_loaded.connect(lambda _snapshot: self.refresh_status())
        workspace.repository_cleared.connect(self.refresh_status)
        workspace.open_repository()
        self.refresh_status()

    def _show_repository_path_menu(self, _label: str = "") -> None:
        """Offer separate HM and Knoll repository folder overrides from the dashboard status card."""
        menu = QMenu(self)
        hm_action = menu.addAction("Set HM repository folder…")
        knoll_action = menu.addAction("Set Knoll repository folder…")
        chosen = menu.exec(self._active_repository_group.mapToGlobal(
            self._active_repository_group.rect().center()
        ))
        if chosen is hm_action:
            self._choose_manufacturer_repository("HM")
        elif chosen is knoll_action:
            self._choose_manufacturer_repository("Knoll")

    def _choose_manufacturer_repository(self, manufacturer: str) -> None:
        """Choose and persist a manufacturer repository override; defaults remain unchanged until chosen."""
        config = getattr(self._context, "config", None)
        if config is None:
            return
        attr = "hm_repository_workspace" if manufacturer == "HM" else "knoll_repository_workspace"
        current = getattr(config, attr, "")
        selected = QFileDialog.getExistingDirectory(self, f"Select {manufacturer} Repository Folder", current)
        if not selected:
            return
        QSettings().setValue(f"manufacturer_repository/{manufacturer}", selected)
        setattr(config, attr, selected)
        self.refresh_status()

    def _refresh_manufacturer_repository_status(self, config) -> None:
        """Start a silent, deduplicated background scan for the configured HM and Knoll roots."""
        settings = QSettings()
        for key, attr in (("HM", "hm_repository_workspace"), ("Knoll", "knoll_repository_workspace")):
            custom = settings.value(f"manufacturer_repository/{key}", "", type=str)
            if custom:
                setattr(config, attr, custom)

        workspaces = dict(getattr(config, "manufacturer_workspaces", {}) or {})
        metatype_roots = {
            "HM": getattr(config, "metatype_repository_root", ""),
            "Knoll": getattr(config, "knoll_repository_workspace", ""),
        }
        scan_key = (
            tuple((label, str(workspaces.get(label, "")), str(metatype_roots.get(label, "")))
                  for label in ("HM", "Knoll")),
        )
        if scan_key == self._repository_scan_completed_key:
            return
        if scan_key == self._repository_scan_key:
            return

        self._repository_scan_generation += 1
        generation = self._repository_scan_generation
        self._repository_scan_key = scan_key
        self._active_repository_group.set_value("Checking", "HM · Knoll checking…")
        self._active_repository_group.setToolTip("Checking configured HM and Knoll repositories in the background.")

        worker = _RepositoryStatusWorker(generation, workspaces, metatype_roots)
        # Keep the QRunnable and its signal QObject alive even if this page is
        # discarded before the scan completes. The module-level registry is
        # released by a completion connection that does not depend on the page.
        _REPOSITORY_SCAN_WORKERS[generation] = worker
        worker.signals.finished.connect(_release_repository_scan_worker)
        worker.signals.finished.connect(self._on_manufacturer_repository_scan_finished)
        self._repository_scan_workers[generation] = worker
        QThreadPool.globalInstance().start(worker)

    def _on_manufacturer_repository_scan_finished(self, generation: int, results: dict) -> None:
        """Apply only the latest scan; results from paths superseded by a refresh are ignored."""
        self._repository_scan_workers.pop(generation, None)
        if generation != self._repository_scan_generation:
            return

        details = []
        tooltips = []
        all_connected = True
        for label in ("HM", "Knoll"):
            connected, path, reason, count_detail, scan_error = results.get(
                label, (False, "", "Scan did not return a result.", "(—/—)", "")
            )
            if connected:
                details.append(f"{label} {count_detail}")
                tooltips.append(f"{label}: {path}\\nMetatypes built / total series: {count_detail}")
                if scan_error:
                    tooltips.append(f"{label} scan unavailable: {scan_error}")
            else:
                all_connected = False
                details.append(f"{label} unavailable")
                tooltips.append(f"{label}: {reason or path or 'Repository unavailable'}")
        state = "Connected" if all_connected else "Not connected"
        self._active_repository_group.set_value(state, " · ".join(details))
        self._active_repository_group.setToolTip("\\n".join(tooltips))
        self._repository_scan_key = None
        self._repository_scan_completed_key = (
            tuple((label, str(path), str(root))
                  for label, path, root in (
                      ("HM", getattr(self._context.config, "manufacturer_workspaces", {}).get("HM", ""),
                       getattr(self._context.config, "metatype_repository_root", "")),
                      ("Knoll", getattr(self._context.config, "manufacturer_workspaces", {}).get("Knoll", ""),
                       getattr(self._context.config, "knoll_repository_workspace", "")),
                  )),
        )

    def _refresh_repository_status(self, config, context) -> None:
        """Connected only for locations that can be listed on this computer; otherwise say why not."""
        from core.repository_workspace import check_location

        roots = getattr(config, "repository_browser_roots", {}) or {}
        checks = {name: check_location(path) for name, path in roots.items()}
        workspaces = [check_location(path) for path in getattr(config, "repository_workspaces", []) or []]
        connected = [name for name, status in checks.items() if status.connected]
        known = getattr(context, "repository_workspaces", {}) or {}
        manufacturers = sorted({m for w in workspaces if w.connected
                                for m in getattr(known.get(w.path), "manufacturers", ())})
        shown = connected + manufacturers
        problems = [s.detail for s in [*checks.values(), *workspaces] if not s.connected]
        tip = "\n".join([*(f"{n}: {roots[n]}" for n in connected), *problems])
        if shown:
            self._repository_status.set_value("Linked", ", ".join(shown))
        else:
            reason = problems[0] if problems else "No repository configured"
            self._repository_status.set_value("Not linked", reason)
        self._repository_status.setToolTip((tip or "No repository configured") + "\nClick to open repository series.")

    def refresh_status(self) -> None:
        """Show verified connection state; a configured but unverified or unreachable target is never shown as connected."""
        context = self._context
        if context is None:
            return
        config = getattr(context, "config", None)
        if config is not None:
            preset = config.active_pdm_preset() or "Custom configuration"
            label = f"{config.pdm_server}/{config.pdm_database}"
            state = getattr(context, "pdm_connection_state", None)
            # Selection (always the configured database) and verification (what a live connection showed) are
            # separate: the text names the selection, the suffix and dot report the verification.
            if state is not None and state.label == label:
                if state.verified:
                    self._pdm_status.set_value("Connected", f"{label} · Connected")
                    self._pdm_status.setToolTip(f"{preset} · connected to {label}")
                else:
                    self._pdm_status.set_value("Not connected", f"{label} · Not connected")
                    self._pdm_status.setToolTip(f"{preset} · {state.message}")
            elif getattr(self, "_pdm_verifying", False):
                self._pdm_status.set_value("Verifying", f"{label} · Verifying…")
                self._pdm_status.setToolTip(f"{preset} · checking connection")
            else:
                self._pdm_status.set_value("Not verified", f"{label} · Not verified")
                self._pdm_status.setToolTip(f"{preset} · connection not yet verified")
            self._refresh_manufacturer_repository_status(config)
        imported = getattr(context, "mdb_import_snapshot", None)
        self._mdb_status.set_value(
            "Loaded" if imported is not None else "Not loaded",
            "Loaded" if imported is not None else "Not loaded",
        )


class _StatusStrip(QWidget):
    """White rounded strip holding the footer status items."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(34, 12, 34, 12)
        self._layout.setSpacing(0)
        self._items = []
        self.setFixedHeight(76)

    def set_items(self, items) -> None:
        self._items = list(items)
        self._rebuild_items()

    def insert_item(self, index: int, item: QWidget) -> None:
        if item in self._items:
            self._items.remove(item)
        self._items.insert(max(0, min(index, len(self._items))), item)
        self._rebuild_items()

    def _rebuild_items(self) -> None:
        while self._layout.count():
            entry = self._layout.takeAt(0)
            widget = entry.widget()
            if widget is not None and widget not in self._items:
                widget.deleteLater()
        for index, item in enumerate(self._items):
            if index:
                sep = QLabel()
                sep.setFixedSize(1, 42)
                sep.setStyleSheet("background:#DCE2E8;")
                self._layout.addStretch(1)
                self._layout.addWidget(sep)
                self._layout.addStretch(1)
            self._layout.addWidget(item)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -3)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(30, 40, 50, 14))
        p.drawRoundedRect(rect.translated(0, 2), 16, 16)
        p.setPen(QPen(QColor("#E6EBF0"), 1))
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(rect, 16, 16)
