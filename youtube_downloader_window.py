"""Interface PySide6 (Qt6 + QSS moderno) do Downloader do Herickão.

Reaproveita 100% do núcleo em ``core/`` (yt-dlp, API tikwm.com para TikTok,
FFmpeg, histórico e configurações), com ícones vetoriais SVG via
``QSvgRenderer`` (incluindo logo tricolor do TikTok), gradientes vibrantes nas
plataformas, paletas nativas do VS Code (Escuro e Claro em 1 clique), barra de
título adaptativa no Windows e seletor duplo de faixa de tempo no Criador de GIF.
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import subprocess
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image
from PySide6.QtCore import QByteArray, QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.downloader import (
    DownloadCancelled,
    DownloadRequest,
    DownloaderEngine,
    platform_from_url,
    validate_url,
)
from core.history import HistoryStore
from core.logging_setup import configure_logging
from core.settings import SettingsStore
from core.utils import find_ffmpeg

# Paletas baseadas nos temas nativos do VS Code (Dark Modern e Light Modern).
THEMES: dict[str, dict[str, str]] = {
    "Dark": {
        "bg": "#1E1E1E",
        "surface": "#252526",
        "surface_alt": "#2D2D30",
        "input_bg": "#323236",
        "border": "#3E3E42",
        "divider": "#333333",
        "text": "#D4D4D4",
        "text_strong": "#FFFFFF",
        "muted": "#9D9D9D",
        "accent": "#007ACC",
        "accent_hover": "#1F8AD2",
        "secondary_bg": "#333337",
        "secondary_hover": "#424248",
        "inactive_bg": "#2A2A2E",
        "inactive_hover": "#37373D",
        "inactive_text": "#D4D4D4",
        "thumb_bg": "#18181A",
        "progress_bg": "#333337",
        "download_start": "#16A34A",
        "download_end": "#15803D",
        "download_hover": "#22C55E",
        "stop": "#DC2626",
        "stop_hover": "#EF4444",
        "folder_start": "#007ACC",
        "folder_end": "#005FB8",
        "folder_hover": "#1F8AD2",
        "update_start": "#D97706",
        "update_end": "#B45309",
        "update_hover": "#F59E0B",
        "gif_start": "#7C3AED",
        "gif_end": "#6D28D9",
        "gif_hover": "#8B5CF6",
        "success_text": "#89D185",
        "error_text": "#F48771",
        "disabled_bg": "#2D2D30",
        "disabled_text": "#6E6E73",
    },
    "Light": {
        "bg": "#FFFFFF",
        "surface": "#F3F3F3",
        "surface_alt": "#EAEAEA",
        "input_bg": "#FFFFFF",
        "border": "#D4D4D4",
        "divider": "#E5E5E5",
        "text": "#1F1F1F",
        "text_strong": "#111111",
        "muted": "#616161",
        "accent": "#007ACC",
        "accent_hover": "#005FB8",
        "secondary_bg": "#EAEAEA",
        "secondary_hover": "#DCDCDC",
        "inactive_bg": "#EFEFEF",
        "inactive_hover": "#E2E2E2",
        "inactive_text": "#2B2B2B",
        "thumb_bg": "#E5E5E5",
        "progress_bg": "#E0E0E0",
        "download_start": "#16A34A",
        "download_end": "#15803D",
        "download_hover": "#15803D",
        "stop": "#DC2626",
        "stop_hover": "#B91C1C",
        "folder_start": "#007ACC",
        "folder_end": "#005FB8",
        "folder_hover": "#005FB8",
        "update_start": "#D97706",
        "update_end": "#B45309",
        "update_hover": "#B45309",
        "gif_start": "#7C3AED",
        "gif_end": "#5B21B6",
        "gif_hover": "#6D28D9",
        "success_text": "#15803D",
        "error_text": "#C72E2E",
        "disabled_bg": "#E8E8E8",
        "disabled_text": "#9E9E9E",
    },
}

# (Nome, chave, cor destaque, gradiente QSS quando ativo)
PLATFORMS: tuple[tuple[str, str, str, str], ...] = (
    ("YouTube", "youtube", "#FF1F1F", "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #FF2A2A, stop:1 #C8102E)"),
    ("Facebook", "facebook", "#1877F2", "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #2585FF, stop:1 #1256C4)"),
    ("Instagram", "instagram", "#E1306C", "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #F58529, stop:0.5 #DD2A7B, stop:1 #8134AF)"),
    ("Twitter", "twitter", "#FFFFFF", "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #262A30, stop:1 #050507)"),
    ("Twitch", "twitch", "#9146FF", "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #A970FF, stop:1 #6F2CE8)"),
    ("TikTok", "tiktok", "#FE2C55", "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0D1117, stop:0.5 #241226, stop:1 #FE2C55)"),
)
GIF_QUALITY: dict[str, tuple[int, int]] = {"Alta": (25, 720), "Média": (15, 480), "Baixa": (10, 320)}

_TIKTOK_NOTE_PATH = (
    "M16.6 5.82A4.28 4.28 0 0 1 15.54 3h-3.09v12.4a2.59 2.59 0 0 1-2.59 2.5"
    "c-1.42 0-2.6-1.16-2.6-2.6 0-1.72 1.66-3.01 3.37-2.48V9.66"
    "c-3.45-.46-6.47 2.22-6.47 5.64 0 3.33 2.76 5.7 5.69 5.7"
    " 3.14 0 5.69-2.55 5.69-5.7V9.01a7.35 7.35 0 0 0 4.3 1.38V7.3"
    "s-1.88.09-3.24-1.48z"
)


def platform_svg(key: str, color: str, active: bool, dark_mode: bool) -> str:
    """Retorna o SVG vetorial da plataforma com cores adaptadas ao estado."""
    if key == "youtube":
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            f'<path fill="{color}" d="M21.8 8s-.2-1.4-.8-2c-.8-.8-1.6-.8-2-.9'
            f'C16.2 5 12 5 12 5s-4.2 0-7 .1c-.4.1-1.2.1-2 .9-.6.6-.8 2-.8 2'
            f'S2 9.6 2 11.2v1.5c0 1.6.2 3.2.2 3.2s.2 1.4.8 2c.8.8 1.8.8 2.2.9'
            f' 1.6.2 6.8.2 6.8.2s4.2 0 7-.2c.4-.1 1.2-.1 2-.9.6-.6.8-2 .8-2'
            f's.2-1.6.2-3.2v-1.5C22 9.6 21.8 8 21.8 8zM9.9 14.6V9.2l5.4 2.7-5.4 2.7z"/></svg>'
        )
    if key == "facebook":
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            f'<path fill="{color}" d="M22 12a10 10 0 1 0-11.56 9.88v-6.99H7.9V12h2.54V9.8'
            f'c0-2.5 1.49-3.89 3.78-3.89 1.09 0 2.24.2 2.24.2v2.46h-1.26'
            f'c-1.24 0-1.63.77-1.63 1.56V12h2.78l-.44 2.89h-2.34v6.99A10 10 0 0 0 22 12z"/></svg>'
        )
    if key == "instagram":
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
            f'<rect x="3" y="3" width="18" height="18" rx="5" stroke="{color}" stroke-width="2.1"/>'
            f'<circle cx="12" cy="12" r="4" stroke="{color}" stroke-width="2.1"/>'
            f'<circle cx="17.5" cy="6.5" r="1.2" fill="{color}"/></svg>'
        )
    if key == "twitter":
        x_path = (
            "M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17"
            "l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231z"
            "m-1.161 17.52h1.833L7.084 4.126H5.117z"
        )
        if not active and not dark_mode:
            return (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
                '<rect x="1" y="1" width="22" height="22" rx="5" fill="#18181B"/>'
                f'<g transform="translate(3.6,3.6) scale(0.7)"><path fill="#FFFFFF" d="{x_path}"/></g></svg>'
            )
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path fill="#FFFFFF" d="{x_path}"/></svg>'
    if key == "twitch":
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            f'<path fill="{color}" d="M4.3 3L3 6.4V19h4.6v2.7L10.3 19h3.4l6.3-6.3V3H4.3z'
            f'm14 8.9l-2.7 2.7h-4.4l-2.3 2.3v-2.3H6V4.8h12.3v7.1z'
            f'M14.8 7.5h1.8v4.8h-1.8V7.5zm-4.5 0h1.8v4.8h-1.8V7.5z"/></svg>'
        )
    # TikTok: logo tricolor oficial (ciano + rosa + branco/escuro)
    main_fill = "#FFFFFF" if (active or dark_mode) else "#111111"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path transform="translate(-1.1,-0.7)" fill="#25F4EE" d="{_TIKTOK_NOTE_PATH}"/>'
        f'<path transform="translate(1.1,0.7)" fill="#FE2C55" d="{_TIKTOK_NOTE_PATH}"/>'
        f'<path fill="{main_fill}" d="{_TIKTOK_NOTE_PATH}"/></svg>'
    )


def render_svg_icon(svg_markup: str, size: int = 18) -> QIcon:
    """Renderiza SVG vetorial nítido em 2x HiDPI para usar em QPushButton."""
    renderer = QSvgRenderer(QByteArray(svg_markup.encode("utf-8")))
    dpr = 2
    pixmap = QPixmap(size * dpr, size * dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(float(dpr))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pixmap)


def short_text(text: str, length: int = 90) -> str:
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def format_duration(seconds: Any) -> str:
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "Não informada"
    hours, remaining = divmod(total, 3600)
    minutes, secs = divmod(remaining, 60)
    return f"{hours:d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:d}:{secs:02d}"


def format_time_short(seconds: float) -> str:
    value = max(0.0, float(seconds))
    whole = int(value)
    frac = round(value - whole, 1)
    if frac >= 1.0:
        whole += 1
        frac = 0.0
    hours, remaining = divmod(whole, 3600)
    minutes, secs = divmod(remaining, 60)
    base = f"{hours:d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:d}:{secs:02d}"
    return f"{base}.{int(round(frac * 10))}" if frac >= 0.1 else base


def parse_time_seconds(text: str) -> float:
    raw = text.strip().replace(",", ".")
    if not raw:
        raise ValueError("Informe um tempo válido.")
    if ":" in raw:
        parts = raw.split(":")
        if len(parts) not in {2, 3}:
            raise ValueError("Use segundos (ex.: 5) ou MM:SS (ex.: 0:05).")
        nums = [float(part) for part in parts]
        if any(not (0 <= n < 1e9) for n in nums):
            raise ValueError("O tempo não pode ser negativo.")
        value = nums[0] * 60 + nums[1] if len(nums) == 2 else nums[0] * 3600 + nums[1] * 60 + nums[2]
    else:
        value = float(raw)
    if not (0 <= value < 1e9):
        raise ValueError("Informe um tempo válido (maior ou igual a 0).")
    return value


def set_windows_titlebar_dark(widget: QWidget, dark: bool) -> None:
    """Sincroniza a barra de título nativa do Windows 10/11 com o tema."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        value = ctypes.c_int(1 if dark else 0)
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 10 2004+ / Windows 11)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


def rounded_pixmap_from_pil(image: Image.Image, width: int, height: int, radius: int = 8) -> QPixmap:
    """Converte PIL Image em QPixmap 16:9 com corte suave e cantos arredondados."""
    buf = BytesIO()
    image.save(buf, format="PNG")
    raw = QPixmap()
    raw.loadFromData(buf.getvalue(), "PNG")
    if raw.isNull():
        return raw
    scaled = raw.scaled(QSize(width, height), Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - width) // 2)
    y = max(0, (scaled.height() - height) // 2)
    cropped = scaled.copy(x, y, width, height)

    result = QPixmap(width, height)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, width, height), radius, radius)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    return result


class ChevronComboBox(QComboBox):
    """QComboBox com setinha vetorial nítida pintada com antialiasing."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._arrow_color = QColor("#D4D4D4")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_arrow_color(self, color: str) -> None:
        self._arrow_color = QColor(color)
        self.update()

    def paintEvent(self, event: Any) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(self._arrow_color, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - 14.0
        cy = self.height() / 2.0 + 0.5
        path = QPainterPath()
        path.moveTo(cx - 4.0, cy - 2.0)
        path.lineTo(cx, cy + 2.5)
        path.lineTo(cx + 4.0, cy - 2.0)
        painter.drawPath(path)
        painter.end()


class DualRangeSlider(QWidget):
    """Barra deslizante dupla moderna desenhada em Qt6 para escolher início e fim."""

    rangeChanged = Signal(float, float)

    def __init__(
        self,
        minimum: float,
        maximum: float,
        start_val: float,
        end_val: float,
        palette: dict[str, str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._min = float(minimum)
        self._max = max(float(maximum), self._min + 0.2)
        self._start = max(self._min, min(float(start_val), self._max - 0.1))
        self._end = max(self._start + 0.1, min(float(end_val), self._max))
        self._palette = palette
        self._active_handle: str | None = None
        self._hover_handle: str | None = None
        self._margin = 12
        self._radius = 8
        self.setMinimumHeight(34)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_range_values(self, start_val: float, end_val: float) -> None:
        self._start = max(self._min, min(float(start_val), self._max - 0.1))
        self._end = max(self._start + 0.1, min(float(end_val), self._max))
        self.update()

    def _val_to_x(self, val: float) -> float:
        span = max(self._max - self._min, 0.001)
        usable = max(self.width() - 2 * self._margin, 1)
        return self._margin + ((val - self._min) / span) * usable

    def _x_to_val(self, x: float) -> float:
        usable = max(self.width() - 2 * self._margin, 1)
        ratio = max(0.0, min(1.0, (x - self._margin) / usable))
        return round(self._min + ratio * (self._max - self._min), 1)

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cy = self.height() / 2
        track_h = 6
        x0 = self._margin
        x1 = self.width() - self._margin
        sx = self._val_to_x(self._start)
        ex = self._val_to_x(self._end)

        # Trilha de fundo
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._palette["progress_bg"]))
        painter.drawRoundedRect(QRectF(x0, cy - track_h / 2, max(1.0, x1 - x0), track_h), 3, 3)

        # Trecho selecionado com gradiente vibrante
        grad = QLinearGradient(sx, 0, ex, 0)
        grad.setColorAt(0.0, QColor(self._palette["accent"]))
        grad.setColorAt(1.0, QColor(self._palette["gif_start"]))
        painter.setBrush(grad)
        painter.drawRoundedRect(QRectF(sx, cy - track_h / 2, max(2.0, ex - sx), track_h), 3, 3)

        # Alças (thumbs)
        for handle, hx, fill in (
            ("start", sx, self._palette["accent"]),
            ("end", ex, self._palette["gif_start"]),
        ):
            r = self._radius + (1.5 if self._hover_handle == handle or self._active_handle == handle else 0.0)
            if self._active_handle == handle or self._hover_handle == handle:
                glow = QColor(fill)
                glow.setAlpha(65)
                painter.setBrush(glow)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QRectF(hx - r - 4, cy - r - 4, (r + 4) * 2, (r + 4) * 2))
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(QPen(QColor(fill), 2.5))
            painter.drawEllipse(QRectF(hx - r, cy - r, r * 2, r * 2))
        painter.end()

    def mousePressEvent(self, event: Any) -> None:
        x = float(event.position().x())
        sx = self._val_to_x(self._start)
        ex = self._val_to_x(self._end)
        self._active_handle = "start" if abs(x - sx) <= abs(x - ex) else "end"
        self._update_from_x(x)

    def mouseMoveEvent(self, event: Any) -> None:
        x = float(event.position().x())
        if self._active_handle:
            self._update_from_x(x)
            return
        sx = self._val_to_x(self._start)
        ex = self._val_to_x(self._end)
        hover = None
        if abs(x - sx) <= self._radius + 6:
            hover = "start"
        elif abs(x - ex) <= self._radius + 6:
            hover = "end"
        if hover != self._hover_handle:
            self._hover_handle = hover
            self.update()

    def mouseReleaseEvent(self, _event: Any) -> None:
        self._active_handle = None
        self.update()

    def _update_from_x(self, x: float) -> None:
        val = self._x_to_val(x)
        if self._active_handle == "start":
            self._start = max(self._min, min(val, self._max - 0.1))
            if self._start >= self._end:
                self._end = round(min(self._max, self._start + 0.5), 1)
        elif self._active_handle == "end":
            self._end = max(self._min + 0.1, min(val, self._max))
            if self._end <= self._start:
                self._start = round(max(self._min, self._end - 0.5), 1)
        self.update()
        self.rangeChanged.emit(self._start, self._end)


class WorkerSignals(QObject):
    progress = Signal(float, str)
    status = Signal(str)
    preview_ready = Signal(str, dict, object)
    preview_error = Signal(str, str)
    download_done = Signal(object, dict)
    download_cancelled = Signal()
    download_error = Signal(str)
    gif_progress = Signal(float, str)
    gif_done = Signal(object)
    gif_cancelled = Signal()
    gif_error = Signal(str)
    update_done = Signal(str)
    update_error = Signal(str)
    gif_duration_ready = Signal(object, object)


class GifOptionsDialog(QDialog):
    """Diálogo moderno para configurar qualidade, início/fim e pasta do GIF."""

    def __init__(
        self,
        quality: str,
        start_sec: float,
        end_sec: float,
        total_duration: float | None,
        output_dir: Path,
        palette: dict[str, str],
        dark_mode: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Opções do Criador de GIF")
        self.setMinimumWidth(450)
        self.setModal(True)
        self._palette = palette
        self._total_dur = total_duration
        self.selected_quality = quality
        self.selected_start = start_sec
        self.selected_end = end_sec
        self.selected_dir = output_dir
        self._syncing = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("⚙  Opções do Criador de GIF")
        title.setObjectName("dialogTitle")
        layout.addWidget(title)

        # Qualidade
        q_row = QHBoxLayout()
        q_label = QLabel("Qualidade:")
        q_label.setObjectName("fieldLabel")
        self.quality_combo = ChevronComboBox()
        self.quality_combo.addItems(list(GIF_QUALITY))
        self.quality_combo.setCurrentText(quality)
        self.quality_combo.setFixedSize(150, 32)
        self.quality_combo.set_arrow_color(palette["text"])
        q_row.addWidget(q_label)
        q_row.addStretch()
        q_row.addWidget(self.quality_combo)
        layout.addLayout(q_row)

        # Card da faixa de tempo
        time_card = QFrame()
        time_card.setObjectName("card")
        tc_layout = QVBoxLayout(time_card)
        tc_layout.setContentsMargins(14, 12, 14, 12)
        tc_layout.setSpacing(8)

        dur_heading = (
            f"Faixa de tempo • Vídeo: {format_time_short(total_duration)} ({total_duration:.1f}s)"
            if total_duration
            else "Faixa de tempo (segundos ou MM:SS)"
        )
        heading_lbl = QLabel(dur_heading)
        heading_lbl.setObjectName("cardTitle")
        tc_layout.addWidget(heading_lbl)

        fields_row = QHBoxLayout()
        fields_row.setSpacing(10)

        s_box = QVBoxLayout()
        s_lbl = QLabel("Início (ex.: 5 ou 0:05)")
        s_lbl.setObjectName("mutedLabel")
        self.start_edit = QLineEdit(format_time_short(start_sec))
        self.start_edit.setFixedHeight(34)
        s_box.addWidget(s_lbl)
        s_box.addWidget(self.start_edit)

        e_box = QVBoxLayout()
        e_lbl = QLabel("Fim (ex.: 12 ou 0:12)")
        e_lbl.setObjectName("mutedLabel")
        self.end_edit = QLineEdit(format_time_short(end_sec))
        self.end_edit.setFixedHeight(34)
        e_box.addWidget(e_lbl)
        e_box.addWidget(self.end_edit)

        fields_row.addLayout(s_box)
        fields_row.addLayout(e_box)
        tc_layout.addLayout(fields_row)

        self.range_slider: DualRangeSlider | None = None
        if total_duration and total_duration > 0.2:
            self.range_slider = DualRangeSlider(0.0, total_duration, start_sec, end_sec, palette, time_card)
            self.range_slider.rangeChanged.connect(self._on_slider_changed)
            tc_layout.addWidget(self.range_slider)

        self.summary_label = QLabel("")
        tc_layout.addWidget(self.summary_label)
        layout.addWidget(time_card)

        # Pasta de saída
        self.folder_label = QLabel(f"Pasta: {short_text(str(self.selected_dir), 52)}")
        self.folder_label.setObjectName("mutedLabel")
        layout.addWidget(self.folder_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        choose_btn = QPushButton("📂  Escolher pasta")
        choose_btn.setObjectName("secondaryButton")
        choose_btn.setFixedHeight(38)
        choose_btn.clicked.connect(self._choose_folder)

        cancel_btn = QPushButton("Cancelar")
        cancel_btn.setObjectName("secondaryButton")
        cancel_btn.setFixedHeight(38)
        cancel_btn.clicked.connect(self.reject)

        save_btn = QPushButton("SALVAR")
        save_btn.setObjectName("primaryDownloadButton")
        save_btn.setFixedHeight(38)
        save_btn.clicked.connect(self._save)

        btn_row.addWidget(choose_btn)
        btn_row.addStretch()
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

        self.start_edit.textChanged.connect(self._on_text_changed)
        self.end_edit.textChanged.connect(self._on_text_changed)
        self._validate()
        set_windows_titlebar_dark(self, dark_mode)

    def _validate(self) -> tuple[float, float] | None:
        try:
            s_val = parse_time_seconds(self.start_edit.text())
            e_val = parse_time_seconds(self.end_edit.text())
        except ValueError as exc:
            self.summary_label.setText(str(exc))
            self.summary_label.setStyleSheet(f"color: {self._palette['error_text']}; font-weight: 600;")
            return None
        if e_val <= s_val:
            self.summary_label.setText("O tempo final deve ser maior que o inicial.")
            self.summary_label.setStyleSheet(f"color: {self._palette['error_text']}; font-weight: 600;")
            return None
        if self._total_dur is not None:
            if s_val >= self._total_dur:
                self.summary_label.setText(f"O início ultrapassa a duração do vídeo ({format_time_short(self._total_dur)}).")
                self.summary_label.setStyleSheet(f"color: {self._palette['error_text']}; font-weight: 600;")
                return None
            if e_val > self._total_dur + 0.05:
                self.summary_label.setText(f"O fim ultrapassa a duração do vídeo ({format_time_short(self._total_dur)}).")
                self.summary_label.setStyleSheet(f"color: {self._palette['error_text']}; font-weight: 600;")
                return None
            e_val = min(e_val, self._total_dur)
        self.summary_label.setText(
            f"Trecho selecionado: {format_time_short(s_val)} → {format_time_short(e_val)} ({e_val - s_val:.1f}s)"
        )
        self.summary_label.setStyleSheet(f"color: {self._palette['success_text']}; font-weight: 600;")
        return s_val, e_val

    def _on_text_changed(self) -> None:
        if self._syncing:
            return
        parsed = self._validate()
        if parsed and self.range_slider is not None:
            self._syncing = True
            self.range_slider.set_range_values(parsed[0], parsed[1])
            self._syncing = False

    def _on_slider_changed(self, s_val: float, e_val: float) -> None:
        if self._syncing:
            return
        self._syncing = True
        self.start_edit.setText(format_time_short(s_val))
        self.end_edit.setText(format_time_short(e_val))
        self._syncing = False
        self._validate()

    def _choose_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Pasta de saída do GIF", str(self.selected_dir))
        if chosen:
            self.selected_dir = Path(chosen)
            self.folder_label.setText(f"Pasta: {short_text(chosen, 52)}")

    def _save(self) -> None:
        parsed = self._validate()
        if not parsed:
            return
        self.selected_start, self.selected_end = parsed
        self.selected_quality = self.quality_combo.currentText()
        self.accept()


class HistoryDialog(QDialog):
    """Diálogo de histórico de downloads estilizado com o tema ativo."""

    def __init__(
        self,
        entries: list[dict[str, Any]],
        fallback_dir: Path,
        on_open_folder: Any,
        on_copy_path: Any,
        dark_mode: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Histórico de downloads")
        self.resize(620, 460)
        self.setMinimumSize(500, 340)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        header = QLabel("🕘  Histórico de downloads")
        header.setObjectName("dialogTitle")
        layout.addWidget(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget()
        items_layout = QVBoxLayout(container)
        items_layout.setContentsMargins(0, 0, 6, 0)
        items_layout.setSpacing(8)

        if not entries:
            empty = QLabel("Ainda não há downloads no histórico.")
            empty.setObjectName("mutedLabel")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            items_layout.addStretch()
            items_layout.addWidget(empty)
            items_layout.addStretch()
        else:
            for item in entries:
                card = QFrame()
                card.setObjectName("card")
                cl = QVBoxLayout(card)
                cl.setContentsMargins(12, 10, 12, 10)
                cl.setSpacing(4)

                t_lbl = QLabel(short_text(str(item.get("title") or "Sem título"), 75))
                t_lbl.setObjectName("cardTitle")
                meta_lbl = QLabel(f"{item.get('date', '')}\n{short_text(str(item.get('path', '')), 78)}")
                meta_lbl.setObjectName("mutedLabel")
                cl.addWidget(t_lbl)
                cl.addWidget(meta_lbl)

                path = Path(item.get("path") or fallback_dir)
                row = QHBoxLayout()
                row.setSpacing(8)
                open_btn = QPushButton("📁  Abrir pasta")
                open_btn.setObjectName("accentButton")
                open_btn.setFixedHeight(30)
                open_btn.clicked.connect(lambda _c=False, p=path: on_open_folder(p.parent if p.suffix else p))

                copy_btn = QPushButton("📋  Copiar caminho")
                copy_btn.setObjectName("secondaryButton")
                copy_btn.setFixedHeight(30)
                copy_btn.clicked.connect(lambda _c=False, p=path: on_copy_path(p))

                row.addWidget(open_btn)
                row.addWidget(copy_btn)
                row.addStretch()
                cl.addLayout(row)
                items_layout.addWidget(card)
            items_layout.addStretch()

        scroll.setWidget(container)
        layout.addWidget(scroll)

        close_row = QHBoxLayout()
        close_row.addStretch()
        close_btn = QPushButton("Fechar")
        close_btn.setObjectName("secondaryButton")
        close_btn.setFixedHeight(34)
        close_btn.setMinimumWidth(96)
        close_btn.clicked.connect(self.accept)
        close_row.addWidget(close_btn)
        layout.addLayout(close_row)
        set_windows_titlebar_dark(self, dark_mode)


class DownloaderApp(QMainWindow):
    def __init__(self) -> None:
        configure_logging()
        super().__init__()
        self.log = logging.getLogger(__name__)
        self.setWindowTitle("Downloader Pro v4.0")
        self.resize(720, 780)
        self.setMinimumSize(600, 660)

        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="downloader-qt")
        self._download_future: Future[Any] | None = None
        self._preview_future: Future[Any] | None = None
        self._gif_future: Future[Any] | None = None
        self._update_future: Future[Any] | None = None
        self._queue: list[DownloadRequest] = []
        self._preview_url = ""
        self._status_kind = "normal"
        self._last_progress_emit = 0.0
        self._icon_cache: dict[tuple[str, bool, bool], QIcon] = {}

        self.signals = WorkerSignals()
        self._connect_signals()

        self.settings = SettingsStore()
        self.config = self.settings.load()
        saved_appearance = str(self.config.get("appearance", "Dark"))
        self.appearance = saved_appearance if saved_appearance in THEMES else "Dark"
        self.current_platform = str(self.config.get("platform", "YouTube"))
        if self.current_platform not in {name for name, *_ in PLATFORMS}:
            self.current_platform = "YouTube"

        self._startup_warning = ""
        self.download_dir = self._usable_download_dir(Path(str(self.config["download_dir"])).expanduser())
        self.history = HistoryStore()
        self.engine = DownloaderEngine(find_ffmpeg())

        self.video_gif_path: Path | None = None
        self.video_gif_duration: float | None = None
        self.gif_output_dir = self.download_dir
        self.gif_quality = "Média"
        self.gif_start = 0.0
        self.gif_end = 5.0

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(700)
        self._preview_timer.timeout.connect(self._request_preview)

        self.platform_buttons: dict[str, QPushButton] = {}
        self._build_ui()
        self._apply_theme()
        self._select_platform(self.current_platform, manual=False)

        if not self.engine.ffmpeg_path:
            self._set_status("FFmpeg não encontrado. Vídeo, MP3 e GIF exigem ffmpeg/bin/ffmpeg.exe ou FFmpeg no PATH.", error=True)
        elif self._startup_warning:
            self._set_status(self._startup_warning, error=True)

    # ---------- construção da interface ----------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(12)

        # 1. Cabeçalho
        header = QHBoxLayout()
        header.setSpacing(10)

        badge = QLabel("⬇")
        badge.setObjectName("brandBadge")
        badge.setFixedSize(38, 38)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel("Downloader Pro")
        title.setObjectName("appTitle")

        ver_chip = QLabel("v4.0")
        ver_chip.setObjectName("versionChip")

        self.update_button = QPushButton("🛠 Atualizar")
        self.update_button.setObjectName("updateButton")
        self.update_button.setFixedHeight(34)
        self.update_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_button.clicked.connect(self._update_yt_dlp)

        self.history_button = QPushButton("🕘 Histórico")
        self.history_button.setObjectName("secondaryButton")
        self.history_button.setFixedHeight(34)
        self.history_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.history_button.clicked.connect(self._open_history)

        self.theme_button = QPushButton("🌙 Escuro")
        self.theme_button.setObjectName("secondaryButton")
        self.theme_button.setFixedHeight(34)
        self.theme_button.setMinimumWidth(104)
        self.theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_button.clicked.connect(self._toggle_theme)

        header.addWidget(badge)
        header.addWidget(title)
        header.addWidget(ver_chip)
        header.addStretch()
        header.addWidget(self.update_button)
        header.addWidget(self.history_button)
        header.addWidget(self.theme_button)
        root.addLayout(header)

        # 2. Grade de plataformas (2x3) com ícones vetoriais SVG
        grid = QGridLayout()
        grid.setSpacing(8)
        for idx, (name, _key, _color, _grad) in enumerate(PLATFORMS):
            btn = QPushButton(f"  {name.upper()}")
            btn.setFixedHeight(42)
            btn.setIconSize(QSize(18, 18))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _c=False, n=name: self._select_platform(n, manual=True))
            grid.addWidget(btn, idx // 3, idx % 3)
            self.platform_buttons[name] = btn
        root.addLayout(grid)

        # 3. Card de entrada de link e opções
        input_card = QFrame()
        input_card.setObjectName("card")
        ic = QVBoxLayout(input_card)
        ic.setContentsMargins(14, 14, 14, 14)
        ic.setSpacing(10)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(f"Link do {self.current_platform}…")
        self.url_edit.setFixedHeight(42)
        self.url_edit.textChanged.connect(self._on_url_changed)
        self.url_edit.returnPressed.connect(self._request_preview)

        paste_btn = QPushButton("📋")
        paste_btn.setObjectName("secondaryButton")
        paste_btn.setToolTip("Colar da área de transferência")
        paste_btn.setFixedSize(46, 42)
        paste_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        paste_btn.clicked.connect(self._paste_url)

        url_row.addWidget(self.url_edit)
        url_row.addWidget(paste_btn)
        ic.addLayout(url_row)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(10)
        q_lbl = QLabel("Qualidade:")
        q_lbl.setObjectName("fieldLabel")
        self.quality_combo = ChevronComboBox()
        self.quality_combo.addItems(["Melhor", "1080p", "720p", "MP3"])
        self.quality_combo.setFixedSize(130, 32)

        opts_row.addWidget(q_lbl)
        opts_row.addWidget(self.quality_combo)
        opts_row.addStretch()
        ic.addLayout(opts_row)

        self.filename_edit = QLineEdit()
        self.filename_edit.setPlaceholderText("Renomear arquivo (opcional)")
        self.filename_edit.setFixedHeight(36)
        ic.addWidget(self.filename_edit)
        root.addWidget(input_card)

        # 4. Card de Preview
        preview_card = QFrame()
        preview_card.setObjectName("card")
        preview_card.setFixedHeight(124)
        pc = QHBoxLayout(preview_card)
        pc.setContentsMargins(12, 12, 14, 12)
        pc.setSpacing(14)

        self.thumb_label = QLabel("Preview")
        self.thumb_label.setObjectName("thumbBox")
        self.thumb_label.setFixedSize(176, 99)
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(5)
        self.preview_title = QLabel("Cole um link para ver os detalhes.")
        self.preview_title.setObjectName("cardTitle")
        self.preview_title.setWordWrap(True)
        self.preview_details = QLabel("")
        self.preview_details.setObjectName("mutedLabel")
        self.preview_details.setWordWrap(True)
        meta_col.addWidget(self.preview_title)
        meta_col.addWidget(self.preview_details)
        meta_col.addStretch()

        pc.addWidget(self.thumb_label)
        pc.addLayout(meta_col, 1)
        root.addWidget(preview_card)

        # 5. Status, Progresso, Fila e Ações
        status_row = QHBoxLayout()
        self.status_label = QLabel("Pronto")
        self.status_label.setWordWrap(True)
        self.queue_badge = QLabel("Fila: 0 item(ns)")
        self.queue_badge.setObjectName("queueBadge")
        status_row.addWidget(self.status_label, 1)
        status_row.addWidget(self.queue_badge)
        root.addLayout(status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(10)
        root.addWidget(self.progress_bar)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.download_button = QPushButton("⬇  BAIXAR AGORA")
        self.download_button.setObjectName("primaryDownloadButton")
        self.download_button.setFixedHeight(46)
        self.download_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.download_button.clicked.connect(self._add_download)

        self.stop_button = QPushButton("⏹  PARAR")
        self.stop_button.setObjectName("stopButton")
        self.stop_button.setFixedHeight(46)
        self.stop_button.setEnabled(False)
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.clicked.connect(self._cancel_operation)

        folder_btn = QPushButton("📁  PASTA")
        folder_btn.setObjectName("folderButton")
        folder_btn.setFixedHeight(46)
        folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        folder_btn.clicked.connect(lambda: self._open_folder(self.download_dir))

        choose_btn = QPushButton("📂  ESCOLHER")
        choose_btn.setObjectName("secondaryButton")
        choose_btn.setFixedHeight(46)
        choose_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        choose_btn.clicked.connect(self._choose_download_dir)

        actions.addWidget(self.download_button, 2)
        actions.addWidget(self.stop_button, 1)
        actions.addWidget(folder_btn, 1)
        actions.addWidget(choose_btn, 1)
        root.addLayout(actions)

        # 6. Card do Criador de GIF
        gif_card = QFrame()
        gif_card.setObjectName("card")
        gc = QVBoxLayout(gif_card)
        gc.setContentsMargins(14, 14, 14, 14)
        gc.setSpacing(10)

        gif_hdr = QHBoxLayout()
        gif_title = QLabel("🎞  Criador de GIF")
        gif_title.setObjectName("sectionTitle")
        gif_opts_btn = QPushButton("⚙  Opções")
        gif_opts_btn.setObjectName("secondaryButton")
        gif_opts_btn.setFixedSize(96, 30)
        gif_opts_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        gif_opts_btn.clicked.connect(self._open_gif_options)
        gif_hdr.addWidget(gif_title)
        gif_hdr.addStretch()
        gif_hdr.addWidget(gif_opts_btn)
        gc.addLayout(gif_hdr)

        file_bar = QFrame()
        file_bar.setObjectName("inputBoxFrame")
        fb = QHBoxLayout(file_bar)
        fb.setContentsMargins(12, 6, 8, 6)
        self.gif_file_label = QLabel("Selecione um vídeo…")
        self.gif_file_label.setObjectName("mutedLabel")
        browse_btn = QPushButton("📂  Selecionar")
        browse_btn.setObjectName("secondaryButton")
        browse_btn.setFixedHeight(30)
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.clicked.connect(self._select_gif_source)
        fb.addWidget(self.gif_file_label, 1)
        fb.addWidget(browse_btn)
        gc.addWidget(file_bar)

        self.gif_name_label = QLabel("Saída: selecione um vídeo")
        self.gif_name_label.setObjectName("mutedLabel")
        gc.addWidget(self.gif_name_label)

        self.gif_button = QPushButton("✨  CONVERTER PARA GIF")
        self.gif_button.setObjectName("gifButton")
        self.gif_button.setFixedHeight(44)
        self.gif_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gif_button.clicked.connect(self._convert_gif)
        gc.addWidget(self.gif_button)

        root.addWidget(gif_card)
        root.addStretch()

    # ---------- Tema VS Code (QSS moderno) ----------
    def _build_qss(self, t: dict[str, str]) -> str:
        return f"""
        QMainWindow, QDialog {{
            background-color: {t["bg"]};
            color: {t["text"]};
            font-family: "Segoe UI Variable", "Segoe UI", Arial, sans-serif;
            font-size: 13px;
        }}
        QWidget {{
            color: {t["text"]};
            font-family: "Segoe UI Variable", "Segoe UI", Arial, sans-serif;
        }}
        QLabel#brandBadge {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {t["accent"]}, stop:1 {t["gif_start"]});
            color: #FFFFFF;
            font-size: 17px;
            font-weight: 700;
            border-radius: 10px;
        }}
        QLabel#appTitle {{
            color: {t["text_strong"]};
            font-size: 21px;
            font-weight: 700;
        }}
        QLabel#dialogTitle {{
            color: {t["text_strong"]};
            font-size: 17px;
            font-weight: 700;
        }}
        QLabel#sectionTitle {{
            color: {t["text_strong"]};
            font-size: 15px;
            font-weight: 700;
        }}
        QLabel#cardTitle {{
            color: {t["text_strong"]};
            font-size: 13.5px;
            font-weight: 700;
        }}
        QLabel#fieldLabel {{
            color: {t["text"]};
            font-weight: 600;
        }}
        QLabel#mutedLabel {{
            color: {t["muted"]};
            font-size: 12px;
        }}
        QLabel#versionChip, QLabel#queueBadge {{
            background-color: {t["surface_alt"]};
            color: {t["muted"]};
            border: 1px solid {t["border"]};
            border-radius: 10px;
            padding: 3px 10px;
            font-size: 11px;
            font-weight: 600;
        }}
        QFrame#card {{
            background-color: {t["surface"]};
            border: 1px solid {t["border"]};
            border-radius: 12px;
        }}
        QFrame#inputBoxFrame {{
            background-color: {t["input_bg"]};
            border: 1px solid {t["border"]};
            border-radius: 9px;
        }}
        QLabel#thumbBox {{
            background-color: {t["thumb_bg"]};
            color: {t["muted"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            font-size: 12px;
        }}
        QLineEdit {{
            background-color: {t["input_bg"]};
            color: {t["text_strong"]};
            border: 1px solid {t["border"]};
            border-radius: 9px;
            padding: 0 12px;
            font-size: 13.5px;
            selection-background-color: {t["accent"]};
        }}
        QLineEdit:focus {{
            border: 1.5px solid {t["accent"]};
        }}
        QComboBox {{
            background-color: {t["input_bg"]};
            color: {t["text_strong"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            padding: 0 26px 0 10px;
            font-weight: 600;
        }}
        QComboBox:hover {{
            border-color: {t["accent"]};
        }}
        QComboBox::drop-down {{
            border: none;
            width: 24px;
        }}
        QComboBox::down-arrow {{
            image: none;
            width: 0px;
            height: 0px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {t["surface"]};
            color: {t["text_strong"]};
            border: 1px solid {t["border"]};
            selection-background-color: {t["accent"]};
            selection-color: #FFFFFF;
            outline: none;
        }}
        QProgressBar {{
            background-color: {t["progress_bg"]};
            border: none;
            border-radius: 5px;
        }}
        QProgressBar::chunk {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {t["accent"]}, stop:1 {t["download_start"]});
            border-radius: 5px;
        }}
        QPushButton {{
            border-radius: 9px;
            padding: 0 12px;
            font-weight: 600;
            border: none;
        }}
        QPushButton#secondaryButton {{
            background-color: {t["secondary_bg"]};
            color: {t["text_strong"]};
            border: 1px solid {t["border"]};
        }}
        QPushButton#secondaryButton:hover {{
            background-color: {t["secondary_hover"]};
        }}
        QPushButton#accentButton {{
            background-color: {t["accent"]};
            color: #FFFFFF;
        }}
        QPushButton#accentButton:hover {{
            background-color: {t["accent_hover"]};
        }}
        QPushButton#primaryDownloadButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {t["download_start"]}, stop:1 {t["download_end"]});
            color: #FFFFFF;
            font-size: 13.5px;
            font-weight: 700;
        }}
        QPushButton#primaryDownloadButton:hover {{
            background-color: {t["download_hover"]};
        }}
        QPushButton#stopButton {{
            background-color: {t["stop"]};
            color: #FFFFFF;
            font-weight: 700;
        }}
        QPushButton#stopButton:hover {{
            background-color: {t["stop_hover"]};
        }}
        QPushButton#folderButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {t["folder_start"]}, stop:1 {t["folder_end"]});
            color: #FFFFFF;
            font-weight: 700;
        }}
        QPushButton#folderButton:hover {{
            background-color: {t["folder_hover"]};
        }}
        QPushButton#updateButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {t["update_start"]}, stop:1 {t["update_end"]});
            color: #FFFFFF;
            font-weight: 700;
        }}
        QPushButton#updateButton:hover {{
            background-color: {t["update_hover"]};
        }}
        QPushButton#gifButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {t["gif_start"]}, stop:1 {t["gif_end"]});
            color: #FFFFFF;
            font-size: 13.5px;
            font-weight: 700;
        }}
        QPushButton#gifButton:hover {{
            background-color: {t["gif_hover"]};
        }}
        QPushButton:disabled {{
            background: {t["disabled_bg"]};
            color: {t["disabled_text"]};
            border: 1px solid {t["border"]};
        }}
        QScrollArea {{
            background: transparent;
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 8px;
            margin: 2px;
        }}
        QScrollBar::handle:vertical {{
            background: {t["border"]};
            border-radius: 4px;
            min-height: 24px;
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
        """

    def _get_platform_icon(self, key: str, accent_color: str, active: bool) -> QIcon:
        dark_mode = self.appearance == "Dark"
        cache_key = (key, active, dark_mode)
        icon = self._icon_cache.get(cache_key)
        if icon is None:
            icon_color = "#FFFFFF" if active else accent_color
            icon = render_svg_icon(platform_svg(key, icon_color, active, dark_mode), size=18)
            self._icon_cache[cache_key] = icon
        return icon

    def _apply_theme(self) -> None:
        t = THEMES[self.appearance]
        app = QApplication.instance()
        qss = self._build_qss(t)
        if app is not None:
            app.setStyleSheet(qss)
        else:
            self.setStyleSheet(qss)
        self.theme_button.setText("🌙 Escuro" if self.appearance == "Dark" else "☀ Claro")
        self.quality_combo.set_arrow_color(t["text"])
        self._refresh_platform_buttons()
        self._refresh_status_style()
        self.gif_file_label.setStyleSheet(
            f"color: {t['text_strong']}; font-weight: 600;" if self.video_gif_path else f"color: {t['muted']};"
        )
        set_windows_titlebar_dark(self, self.appearance == "Dark")

    def _refresh_platform_buttons(self) -> None:
        t = THEMES[self.appearance]
        dark_mode = self.appearance == "Dark"
        for name, key, accent_color, gradient in PLATFORMS:
            btn = self.platform_buttons[name]
            active = name == self.current_platform
            btn.setIcon(self._get_platform_icon(key, accent_color, active))
            if active:
                active_border = "1px solid #4A4F57" if (key == "twitter" and dark_mode) else "none"
                btn.setStyleSheet(
                    f"QPushButton {{ background: {gradient}; color: #FFFFFF; border: {active_border}; "
                    f"border-radius: 10px; font-weight: 700; font-size: 12px; letter-spacing: 0.4px; }}"
                )
            else:
                border_accent = ("#FFFFFF" if dark_mode else "#18181B") if key == "twitter" else accent_color
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {t['inactive_bg']}; color: {t['inactive_text']}; "
                    f"border: 1px solid {t['border']}; border-left: 4px solid {border_accent}; "
                    f"border-radius: 10px; font-weight: 600; font-size: 12px; }}"
                    f"QPushButton:hover {{ background-color: {t['inactive_hover']}; }}"
                )

    def _toggle_theme(self) -> None:
        self.appearance = "Light" if self.appearance == "Dark" else "Dark"
        self._apply_theme()
        self.settings.save({"appearance": self.appearance})

    def _refresh_status_style(self) -> None:
        t = THEMES[self.appearance]
        if self._status_kind == "error":
            color = t["error_text"]
        elif self._status_kind == "success":
            color = t["success_text"]
        else:
            color = t["text"]
        self.status_label.setStyleSheet(f"color: {color}; font-weight: 600;")

    def _set_status(self, message: str, error: bool = False, success: bool = False) -> None:
        self._status_kind = "error" if error else "success" if success else "normal"
        self.status_label.setText(message)
        self._refresh_status_style()

    # ---------- Sinais de threads ----------
    def _connect_signals(self) -> None:
        self.signals.progress.connect(self._on_progress)
        self.signals.status.connect(lambda txt: self._set_status(txt))
        self.signals.preview_ready.connect(self._on_preview_ready)
        self.signals.preview_error.connect(self._on_preview_error)
        self.signals.download_done.connect(self._on_download_done)
        self.signals.download_cancelled.connect(self._on_download_cancelled)
        self.signals.download_error.connect(self._on_download_error)
        self.signals.gif_progress.connect(self._on_progress)
        self.signals.gif_done.connect(self._on_gif_done)
        self.signals.gif_cancelled.connect(self._on_gif_cancelled)
        self.signals.gif_error.connect(self._on_gif_error)
        self.signals.update_done.connect(self._on_update_done)
        self.signals.update_error.connect(self._on_update_error)
        self.signals.gif_duration_ready.connect(self._on_gif_duration_ready)

    def _emit_engine_event(self, event: dict[str, Any]) -> None:
        now = time.monotonic()
        etype = event.get("type")
        if etype in {"progress", "gif_progress"}:
            prog = float(event.get("progress", 0))
            if prog < 1.0 and (now - self._last_progress_emit) < 0.06:
                return
            self._last_progress_emit = now
            text = str(event.get("text", "Processando…"))
            if etype == "gif_progress":
                self.signals.gif_progress.emit(prog, text)
            else:
                self.signals.progress.emit(prog, text)
        elif etype == "status":
            self.signals.status.emit(str(event.get("text", "")))

    def _on_progress(self, ratio: float, text: str) -> None:
        self.progress_bar.setValue(int(max(0.0, min(1.0, ratio)) * 1000))
        self._set_status(text)

    # ---------- Plataforma e Preview ----------
    def _select_platform(self, name: str, manual: bool = True) -> None:
        if name not in self.platform_buttons:
            name = "YouTube"
        previous = getattr(self, "current_platform", "")
        self.current_platform = name
        self._refresh_platform_buttons()
        self.url_edit.setPlaceholderText(f"Link do {name}…")
        if name != previous:
            self.settings.save({"platform": name, "download_dir": str(self.download_dir)})

    def _detect_platform(self) -> None:
        detected = platform_from_url(self.url_edit.text().strip())
        if detected and detected != self.current_platform:
            self._select_platform(detected, manual=False)

    def _on_url_changed(self) -> None:
        self._detect_platform()
        self._preview_timer.start()

    def _paste_url(self) -> None:
        clipboard = QApplication.clipboard()
        text = clipboard.text().strip() if clipboard else ""
        if not text:
            self._set_status("Área de transferência vazia.", error=True)
            return
        self.url_edit.setText(text)
        self._detect_platform()
        self._request_preview()

    def _request_preview(self) -> None:
        url = self.url_edit.text().strip()
        if not url or url == self._preview_url:
            return
        if not validate_url(url):
            self._set_status("Link inválido: cole uma URL que comece com http:// ou https://", error=True)
            return
        self._preview_url = url
        self.preview_title.setText("⏳ Buscando informações…")
        self.preview_details.setText("Isso pode levar alguns segundos.")
        self.thumb_label.setPixmap(QPixmap())
        self.thumb_label.setText("Carregando…")
        self._preview_future = self._executor.submit(self._metadata_worker, url)

    def _metadata_worker(self, url: str) -> None:
        try:
            info = self.engine.metadata(url)
            image = self.engine.load_thumbnail(info.get("thumbnail", ""))
            self.signals.preview_ready.emit(url, info, image)
        except Exception:
            self.log.exception("Falha ao obter metadados")
            self.signals.preview_error.emit(url, "Não foi possível ler este link. Verifique se ele é público e tente novamente.")

    def _on_preview_ready(self, url: str, info: dict[str, Any], image: Any) -> None:
        if url != self.url_edit.text().strip():
            return
        views = info.get("view_count")
        views_text = f"{int(views):,}".replace(",", ".") if isinstance(views, int) else "Não informado"
        self.preview_title.setText(short_text(str(info.get("title") or "Vídeo detectado"), 95))
        self.preview_details.setText(
            f"Duração: {format_duration(info.get('duration'))}\n"
            f"Canal: {short_text(str(info.get('uploader') or 'Não informado'), 45)} • Visualizações: {views_text}"
        )
        if isinstance(image, Image.Image):
            pixmap = rounded_pixmap_from_pil(image, 176, 99, radius=8)
            if not pixmap.isNull():
                self.thumb_label.setText("")
                self.thumb_label.setPixmap(pixmap)
            else:
                self.thumb_label.setPixmap(QPixmap())
                self.thumb_label.setText("Sem imagem")
        else:
            self.thumb_label.setPixmap(QPixmap())
            self.thumb_label.setText("Sem imagem")
        if not self._is_busy():
            self._set_status("Pronto para baixar", success=True)

    def _on_preview_error(self, url: str, message: str) -> None:
        if url != self.url_edit.text().strip():
            return
        self._preview_url = ""
        self.preview_title.setText("Não foi possível mostrar o preview.")
        self.preview_details.setText("Confirme se o link está correto e é público.")
        self.thumb_label.setPixmap(QPixmap())
        self.thumb_label.setText("Indisponível")
        self._set_status(message, error=True)

    # ---------- Downloads e Fila ----------
    def _is_busy(self) -> bool:
        return any(
            fut is not None and not fut.done()
            for fut in (self._download_future, self._gif_future, self._update_future)
        )

    def _usable_download_dir(self, requested: Path) -> Path:
        try:
            requested.mkdir(parents=True, exist_ok=True)
            if requested.is_dir():
                return requested
        except OSError as exc:
            self.log.warning("Pasta de download indisponível (%s): %s", requested, exc)
        fallback = Path.home() / "Downloads" / "DownloaderHerickao"
        fallback.mkdir(parents=True, exist_ok=True)
        self._startup_warning = f"A pasta configurada não pôde ser usada. Usando: {fallback}"
        return fallback

    def _update_queue_badge(self) -> None:
        self.queue_badge.setText(f"Fila: {len(self._queue)} item(ns)")

    def _add_download(self) -> None:
        if self._gif_future and not self._gif_future.done():
            self._set_status("Aguarde a conversão de GIF terminar antes de iniciar downloads.", error=True)
            return
        if self._update_future and not self._update_future.done():
            self._set_status("Aguarde a atualização do yt-dlp terminar.", error=True)
            return
        urls = [v.strip() for v in re.split(r"[\s,]+", self.url_edit.text()) if v.strip()]
        if not urls:
            self._set_status("Cole ao menos um link antes de baixar.", error=True)
            return
        if any(not validate_url(u) for u in urls):
            self._set_status("Há um link inválido na fila.", error=True)
            return
        filename = self.filename_edit.text().strip() if len(urls) == 1 else ""
        quality = self.quality_combo.currentText()
        for url in urls:
            self._queue.append(DownloadRequest(url, self.download_dir, quality, filename))
        self.url_edit.clear()
        self.filename_edit.clear()
        self._update_queue_badge()
        self._start_next_download()

    def _start_next_download(self) -> None:
        if self._download_future and not self._download_future.done():
            return
        if not self._queue:
            self.download_button.setEnabled(True)
            self.download_button.setText("⬇  BAIXAR AGORA")
            self.stop_button.setEnabled(False)
            self.gif_button.setEnabled(True)
            self.update_button.setEnabled(True)
            self.engine.clear_cancellation()
            return
        request = self._queue.pop(0)
        self._update_queue_badge()
        self.progress_bar.setValue(0)
        self.download_button.setEnabled(True)
        self.download_button.setText("+  ADICIONAR À FILA")
        self.stop_button.setEnabled(True)
        self.gif_button.setEnabled(False)
        self.update_button.setEnabled(False)
        self._set_status("Preparando download…")
        self.engine.clear_cancellation()
        self._download_future = self._executor.submit(self._download_worker, request)

    def _download_worker(self, request: DownloadRequest) -> None:
        try:
            result = self.engine.download(request, self._emit_engine_event)
            self.signals.download_done.emit(request, result)
        except DownloadCancelled:
            self.signals.download_cancelled.emit()
        except Exception as exc:
            self.log.exception("Download falhou")
            self.signals.download_error.emit(self._friendly_error(exc))

    def _on_download_done(self, request: DownloadRequest, result: dict[str, Any]) -> None:
        self.history.add(result["title"], request.url, result["path"])
        self.progress_bar.setValue(1000)
        self._set_status(f"Download completo: {result['path'].name}", success=True)
        self._download_future = None
        self._start_next_download()

    def _on_download_cancelled(self) -> None:
        self.progress_bar.setValue(0)
        self._set_status("Download cancelado.", error=True)
        self._download_future = None
        self._start_next_download()

    def _on_download_error(self, message: str) -> None:
        self.progress_bar.setValue(0)
        self._set_status(message, error=True)
        QMessageBox.critical(self, "Erro no download", message)
        self._download_future = None
        self._start_next_download()

    def _cancel_operation(self) -> None:
        if self._download_future and not self._download_future.done():
            self.engine.cancel()
            self.stop_button.setEnabled(False)
            self._set_status("Cancelando download atual…")
        elif self._gif_future and not self._gif_future.done():
            self.engine.cancel()
            self.stop_button.setEnabled(False)
            self._set_status("Cancelando conversão de GIF…")

    @staticmethod
    def _friendly_error(error: Exception) -> str:
        if isinstance(error, (FileNotFoundError, ValueError)):
            return str(error)
        if isinstance(error, (PermissionError, NotADirectoryError)):
            return "Não foi possível gravar na pasta escolhida. Escolha uma pasta com permissão de escrita."
        text = str(error)
        if "ffmpeg" in text.lower():
            return "O FFmpeg falhou. Confirme se os arquivos em ffmpeg/bin estão completos."
        return "Não foi possível concluir a operação. Verifique o link, sua conexão e app.log para detalhes."

    def _choose_download_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Escolha a pasta de downloads", str(self.download_dir))
        if not chosen:
            return
        try:
            self.download_dir = self._usable_download_dir(Path(chosen))
        except OSError:
            self._set_status("Não foi possível usar esta pasta. Escolha outra com permissão de escrita.", error=True)
            return
        self.gif_output_dir = self.download_dir
        saved = self.settings.save({"download_dir": str(self.download_dir)})
        self._update_gif_name()
        self._set_status(f"Pasta de downloads: {self.download_dir}", success=saved, error=not saved)

    def _open_folder(self, folder: Path) -> None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except OSError:
            self._set_status("Não foi possível abrir a pasta selecionada.", error=True)

    # ---------- Criador de GIF ----------
    def _select_gif_source(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecione um vídeo para criar GIF",
            str(self.download_dir),
            "Vídeos (*.mp4 *.mkv *.avi *.mov *.webm)",
        )
        if not path:
            return
        selected = Path(path)
        self.video_gif_path = selected
        self.gif_file_label.setText(f"{short_text(selected.name, 46)} (lendo duração…)")
        self.gif_file_label.setStyleSheet(f"color: {THEMES[self.appearance]['text_strong']}; font-weight: 600;")
        self._executor.submit(self._probe_duration_worker, selected)

    def _probe_duration_worker(self, source: Path) -> None:
        duration = self.engine.probe_video_duration(source)
        self.signals.gif_duration_ready.emit(source, duration)

    def _on_gif_duration_ready(self, source: Path, duration: float | None) -> None:
        if source != self.video_gif_path:
            return
        self.video_gif_duration = duration
        self.gif_start = 0.0
        self.gif_end = round(min(5.0, duration), 1) if duration else 5.0
        label = short_text(source.name, 46)
        if duration:
            label = f"{label} ({format_time_short(duration)})"
        self.gif_file_label.setText(label)
        self._update_gif_name()

    def _update_gif_name(self) -> None:
        if not self.video_gif_path:
            self.gif_name_label.setText("Saída: selecione um vídeo")
            return
        span = max(0.0, self.gif_end - self.gif_start)
        range_info = f"{format_time_short(self.gif_start)}–{format_time_short(self.gif_end)} ({span:.1f}s) • {self.gif_quality}"
        preview = self.gif_output_dir / f"{self.video_gif_path.stem}_gif_{{data}}.gif"
        self.gif_name_label.setText(f"Trecho: {range_info} | {short_text(str(preview), 46)}")

    def _open_gif_options(self) -> None:
        dialog = GifOptionsDialog(
            quality=self.gif_quality,
            start_sec=self.gif_start,
            end_sec=self.gif_end,
            total_duration=self.video_gif_duration,
            output_dir=self.gif_output_dir,
            palette=THEMES[self.appearance],
            dark_mode=(self.appearance == "Dark"),
            parent=self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.gif_quality = dialog.selected_quality
            self.gif_start = dialog.selected_start
            self.gif_end = dialog.selected_end
            self.gif_output_dir = dialog.selected_dir
            self._update_gif_name()

    def _convert_gif(self) -> None:
        if self._download_future and not self._download_future.done():
            self._set_status("Aguarde a fila de downloads terminar antes de converter um GIF.", error=True)
            return
        if self._update_future and not self._update_future.done():
            self._set_status("Aguarde a atualização do yt-dlp terminar.", error=True)
            return
        if not self.video_gif_path:
            self._set_status("Escolha um vídeo para criar o GIF.", error=True)
            return
        if not self.engine.ffmpeg_path:
            self._set_status("FFmpeg não encontrado. A conversão de GIF não está disponível.", error=True)
            return
        duration = self.gif_end - self.gif_start
        if duration <= 0:
            self._set_status("Defina uma faixa de tempo válida nas Opções do GIF.", error=True)
            return
        if self.video_gif_duration is not None and self.gif_start >= self.video_gif_duration:
            self._set_status("O tempo inicial do GIF ultrapassa a duração do vídeo.", error=True)
            return
        output = self.gif_output_dir / f"{self.video_gif_path.stem}_gif_{int(time.time())}.gif"
        fps, width = GIF_QUALITY[self.gif_quality]
        self.gif_button.setEnabled(False)
        self.gif_button.setText("PROCESSANDO…")
        self.download_button.setEnabled(False)
        self.update_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.progress_bar.setValue(0)
        self.engine.clear_cancellation()
        self._set_status("Gerando GIF…")
        self._gif_future = self._executor.submit(self._gif_worker, self.video_gif_path, output, fps, width, self.gif_start, duration)

    def _gif_worker(self, source: Path, output: Path, fps: int, width: int, start: float, duration: float) -> None:
        try:
            result = self.engine.convert_gif(source, output, fps, width, start, duration, self._emit_engine_event)
            self.signals.gif_done.emit(result)
        except DownloadCancelled:
            self.signals.gif_cancelled.emit()
        except Exception as exc:
            self.log.exception("Conversão de GIF falhou")
            self.signals.gif_error.emit(self._friendly_error(exc))

    def _reset_after_gif(self) -> None:
        self._gif_future = None
        self.gif_button.setEnabled(True)
        self.gif_button.setText("✨  CONVERTER PARA GIF")
        self.download_button.setEnabled(True)
        self.update_button.setEnabled(True)
        self.stop_button.setEnabled(False)

    def _on_gif_done(self, path: Path) -> None:
        self._reset_after_gif()
        self.progress_bar.setValue(1000)
        self._set_status(f"GIF salvo em {path.name}", success=True)
        QMessageBox.information(self, "GIF criado", f"GIF salvo em:\n{path}")

    def _on_gif_cancelled(self) -> None:
        self._reset_after_gif()
        self.progress_bar.setValue(0)
        self._set_status("Conversão de GIF cancelada.", error=True)

    def _on_gif_error(self, message: str) -> None:
        self._reset_after_gif()
        self._set_status(message, error=True)
        QMessageBox.critical(self, "Erro na conversão", message)

    # ---------- Histórico e Atualização ----------
    def _copy_path(self, path: Path) -> None:
        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(str(path))
        self._set_status("Caminho copiado para a área de transferência.", success=True)

    def _open_history(self) -> None:
        dialog = HistoryDialog(
            entries=self.history.list(),
            fallback_dir=self.download_dir,
            on_open_folder=self._open_folder,
            on_copy_path=self._copy_path,
            dark_mode=(self.appearance == "Dark"),
            parent=self,
        )
        dialog.exec()

    def _update_yt_dlp(self) -> None:
        if self._download_future and not self._download_future.done():
            self._set_status("A atualização não pode rodar durante um download.", error=True)
            return
        if self._gif_future and not self._gif_future.done():
            self._set_status("A atualização não pode rodar durante a conversão de GIF.", error=True)
            return
        self.update_button.setEnabled(False)
        self.update_button.setText("ATUALIZANDO…")
        self.download_button.setEnabled(False)
        self.gif_button.setEnabled(False)
        self._update_future = self._executor.submit(self._update_worker)

    def _update_worker(self) -> None:
        try:
            message = DownloaderEngine.update_yt_dlp(self._emit_engine_event)
            self.signals.update_done.emit(message)
        except Exception:
            self.log.exception("Atualização do yt-dlp falhou")
            self.signals.update_error.emit("Não foi possível atualizar o yt-dlp. Veja app.log para detalhes.")

    def _reset_after_update(self) -> None:
        self._update_future = None
        self.update_button.setEnabled(True)
        self.update_button.setText("🛠 Atualizar")
        self.download_button.setEnabled(True)
        self.gif_button.setEnabled(True)

    def _on_update_done(self, message: str) -> None:
        self._reset_after_update()
        self._set_status(message, success=True)
        QMessageBox.information(self, "Atualização", message)

    def _on_update_error(self, message: str) -> None:
        self._reset_after_update()
        self._set_status(message, error=True)
        QMessageBox.critical(self, "Atualização", message)

    def closeEvent(self, event: Any) -> None:
        self.engine.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)


def main() -> None:
    app = QApplication(sys.argv)
    app.setFont(QFont("Segoe UI", 10))
    window = DownloaderApp()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
