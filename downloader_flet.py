"""Interface Flet (Material 3 + paletas VS Code) do Downloader do Herickão.

Reaproveita 100% do núcleo em ``core/`` (yt-dlp, API tikwm.com para TikTok,
FFmpeg, histórico e configurações), executando operações bloqueantes em
threads via ``asyncio.to_thread`` sem travar a interface.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from typing import Any

import flet as ft
from PIL import Image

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

# Paletas inspiradas nos temas nativos do VS Code (Dark Modern e Light Modern).
THEMES: dict[str, dict[str, str]] = {
    "Dark": {
        "bg": "#1E1E1E",
        "surface": "#252526",
        "surface_alt": "#2D2D30",
        "input_bg": "#3C3C3C",
        "border": "#3E3E42",
        "divider": "#333333",
        "text": "#CCCCCC",
        "text_strong": "#FFFFFF",
        "muted": "#9D9D9D",
        "accent": "#007ACC",
        "secondary_btn": "#333337",
        "inactive_bg": "#2D2D30",
        "inactive_text": "#CCCCCC",
        "thumb_bg": "#1B1B1C",
        "progress_bg": "#333337",
        "download": "#16A34A",
        "stop": "#DC2626",
        "folder": "#007ACC",
        "choose": "#3A3D41",
        "update": "#D97706",
        "gif": "#7C3AED",
        "success_text": "#89D185",
        "error_text": "#F48771",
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
        "secondary_btn": "#E5E5E5",
        "inactive_bg": "#EBEBEB",
        "inactive_text": "#2C2C2C",
        "thumb_bg": "#E4E4E4",
        "progress_bg": "#E0E0E0",
        "download": "#15803D",
        "stop": "#DC2626",
        "folder": "#007ACC",
        "choose": "#E2E2E2",
        "update": "#D97706",
        "gif": "#6D28D9",
        "success_text": "#15803D",
        "error_text": "#C72E2E",
    },
}

PLATFORMS: tuple[tuple[str, str, str, Any], ...] = (
    ("YouTube", "youtube", "#FF1F1F", ft.Icons.PLAY_CIRCLE_FILL),
    ("Facebook", "facebook", "#1877F2", ft.Icons.THUMB_UP),
    ("Instagram", "instagram", "#E1306C", ft.Icons.CAMERA_ALT),
    ("Twitter", "twitter", "#1D9BF0", ft.Icons.TAG),
    ("Twitch", "twitch", "#9146FF", ft.Icons.LIVE_TV),
    ("TikTok", "tiktok", "#FE2C55", ft.Icons.MUSIC_NOTE),
)
GIF_QUALITY: dict[str, tuple[int, int]] = {"Alta": (25, 720), "Média": (15, 480), "Baixa": (10, 320)}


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


def pil_to_png_bytes(image: Image.Image) -> bytes:
    thumb = image.copy()
    thumb.thumbnail((352, 198))
    buffer = BytesIO()
    thumb.save(buffer, format="PNG")
    return buffer.getvalue()


class DownloaderFletApp:
    def __init__(self, page: ft.Page) -> None:
        configure_logging()
        self.page = page
        self.log = logging.getLogger(__name__)
        self.loop = asyncio.get_running_loop()

        self.settings = SettingsStore()
        self.config = self.settings.load()
        saved_appearance = str(self.config.get("appearance", "Dark"))
        self.appearance = saved_appearance if saved_appearance in THEMES else "Dark"
        self.current_platform = str(self.config.get("platform", "YouTube"))
        if self.current_platform not in {name for name, *_ in PLATFORMS}:
            self.current_platform = "YouTube"
        self._platform_forced = False

        self._startup_warning = ""
        self.download_dir = self._usable_download_dir(Path(str(self.config["download_dir"])).expanduser())
        self.history = HistoryStore()
        self.engine = DownloaderEngine(find_ffmpeg())

        self.video_gif_path: Path | None = None
        self.video_gif_duration: float | None = None
        self.gif_output_dir = self.download_dir
        self.gif_quality = "Média"
        self.gif_start: float = 0.0
        self.gif_end: float = 5.0

        self._queue: list[DownloadRequest] = []
        self._downloading = False
        self._converting_gif = False
        self._updating = False
        self._preview_url = ""
        self._preview_debounce_task: Any = None
        self._last_progress_emit = 0.0
        self._status_kind = "normal"

        # Serviços nativos do Flet 1.x
        self.file_picker = ft.FilePicker()
        self.clipboard = ft.Clipboard()
        self.page.services.extend([self.file_picker, self.clipboard])

        self._configure_page()
        self._build_ui()
        self._apply_theme(update_page=False)

        if not self.engine.ffmpeg_path:
            self._set_status(
                "FFmpeg não encontrado. Vídeo, MP3 e GIF exigem ffmpeg/bin/ffmpeg.exe ou FFmpeg no PATH.",
                error=True,
                update_page=False,
            )
        elif self._startup_warning:
            self._set_status(self._startup_warning, error=True, update_page=False)

        self.page.update()

    # ---------- helpers de tema e página ----------
    def _t(self, key: str) -> str:
        return THEMES[self.appearance][key]

    def _configure_page(self) -> None:
        self.page.title = "Downloader Pro v4.0"
        self.page.window.width = 740
        self.page.window.height = 800
        self.page.window.min_width = 620
        self.page.window.min_height = 660
        self.page.padding = ft.Padding.symmetric(horizontal=22, vertical=16)
        self.page.scroll = ft.ScrollMode.AUTO
        self.page.theme = ft.Theme(color_scheme_seed="#007ACC", use_material3=True)
        self.page.dark_theme = ft.Theme(color_scheme_seed="#007ACC", use_material3=True)
        self.page.on_close = self._on_close

    def _on_close(self, _event: Any = None) -> None:
        self.engine.cancel()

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

    def _notify(self, message: str, error: bool = False, success: bool = False) -> None:
        bgcolor = self._t("stop") if error else self._t("download") if success else self._t("surface_alt")
        text_color = "#FFFFFF" if (error or success) else self._t("text_strong")
        self.page.show_dialog(
            ft.SnackBar(
                content=ft.Text(message, color=text_color, weight=ft.FontWeight.W_500),
                bgcolor=bgcolor,
                behavior=ft.SnackBarBehavior.FLOATING,
                duration=3200,
            )
        )

    # ---------- construção da UI ----------
    def _build_ui(self) -> None:
        # 1. Cabeçalho
        self.brand_badge = ft.Container(
            width=38,
            height=38,
            border_radius=ft.BorderRadius.all(10),
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(ft.Icons.DOWNLOAD_ROUNDED, color="#FFFFFF", size=22),
        )
        self.header_title = ft.Text("Downloader Pro", size=22, weight=ft.FontWeight.BOLD)
        self.version_chip = ft.Container(
            padding=ft.Padding.symmetric(horizontal=8, vertical=2),
            border_radius=ft.BorderRadius.all(12),
            content=ft.Text("v4.0 • Flet", size=11, weight=ft.FontWeight.W_600),
        )
        self.update_button = ft.FilledButton(
            content="Atualizar",
            icon=ft.Icons.SYSTEM_UPDATE_ALT,
            on_click=self._on_update_click,
        )
        self.history_button = ft.OutlinedButton(
            content="Histórico",
            icon=ft.Icons.HISTORY,
            on_click=self._on_open_history,
        )
        self.theme_button = ft.OutlinedButton(
            content="Escuro",
            icon=ft.Icons.DARK_MODE,
            on_click=self._on_toggle_theme,
        )
        header = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Row(
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[self.brand_badge, self.header_title, self.version_chip],
                ),
                ft.Row(
                    spacing=8,
                    controls=[self.update_button, self.history_button, self.theme_button],
                ),
            ],
        )

        # 2. Grade de plataformas (2 linhas x 3 colunas)
        self.platform_cards: dict[str, tuple[ft.Container, ft.Icon, ft.Text, str]] = {}
        row1_controls: list[ft.Control] = []
        row2_controls: list[ft.Control] = []
        for idx, (name, _key, color, icon_name) in enumerate(PLATFORMS):
            icon_ctrl = ft.Icon(icon_name, size=18)
            label_ctrl = ft.Text(name.upper(), size=12, weight=ft.FontWeight.BOLD)
            card = ft.Container(
                expand=True,
                height=42,
                border_radius=ft.BorderRadius.all(10),
                alignment=ft.Alignment.CENTER,
                ink=True,
                animate=160,
                on_click=lambda _e, n=name: self._select_platform(n, manual=True),
                content=ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=7,
                    controls=[icon_ctrl, label_ctrl],
                ),
            )
            self.platform_cards[name] = (card, icon_ctrl, label_ctrl, color)
            if idx < 3:
                row1_controls.append(card)
            else:
                row2_controls.append(card)

        platforms_section = ft.Column(
            spacing=8,
            controls=[
                ft.Row(spacing=8, controls=row1_controls),
                ft.Row(spacing=8, controls=row2_controls),
            ],
        )

        # 3. Card de URL e opções de download
        self.url_field = ft.TextField(
            expand=True,
            hint_text=f"Link do {self.current_platform}…",
            prefix_icon=ft.Icons.LINK,
            text_size=14,
            content_padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            on_change=self._on_url_change,
            on_submit=lambda _e: self.page.run_task(self._request_preview),
        )
        self.paste_button = ft.IconButton(
            icon=ft.Icons.CONTENT_PASTE,
            tooltip="Colar da área de transferência",
            on_click=self._on_paste_click,
        )
        self.paste_container = ft.Container(
            width=46,
            height=46,
            border_radius=ft.BorderRadius.all(10),
            alignment=ft.Alignment.CENTER,
            content=self.paste_button,
        )

        self.quality_label = ft.Text("Qualidade:", size=13, weight=ft.FontWeight.W_500)
        self.quality_dropdown = ft.Dropdown(
            value="Melhor",
            width=130,
            dense=True,
            options=[ft.DropdownOption(opt) for opt in ("Melhor", "1080p", "720p", "MP3")],
        )
        self.cookies_checkbox = ft.Checkbox(label="Usar cookies do Chrome", value=False)
        self.auto_button = ft.FilledButton(
            content="AUTO",
            icon=ft.Icons.AUTO_FIX_HIGH,
            on_click=self._on_auto_platform,
        )

        self.filename_field = ft.TextField(
            hint_text="Renomear arquivo (opcional)",
            prefix_icon=ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
            dense=True,
            text_size=13,
            content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        )

        self.input_card = ft.Container(
            padding=ft.Padding.all(14),
            border_radius=ft.BorderRadius.all(12),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Row(spacing=8, controls=[self.url_field, self.paste_container]),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Row(
                                spacing=10,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[self.quality_label, self.quality_dropdown, self.cookies_checkbox],
                            ),
                            self.auto_button,
                        ],
                    ),
                    self.filename_field,
                ],
            ),
        )

        # 4. Card de Preview
        self.thumb_placeholder_icon = ft.Icon(ft.Icons.ONDEMAND_VIDEO, size=32)
        self.thumb_placeholder_text = ft.Text("Preview", size=12)
        self.thumb_spinner = ft.ProgressRing(width=24, height=24, stroke_width=2.5, visible=False)
        self.thumb_box = ft.Container(
            width=176,
            height=99,
            border_radius=ft.BorderRadius.all(8),
            alignment=ft.Alignment.CENTER,
            content=self._make_thumb_placeholder("Preview"),
        )
        self.preview_title = ft.Text(
            "Cole um link para ver os detalhes.",
            size=14,
            weight=ft.FontWeight.BOLD,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.preview_details = ft.Text("", size=12, max_lines=3, overflow=ft.TextOverflow.ELLIPSIS)
        self.preview_card = ft.Container(
            padding=ft.Padding.all(12),
            border_radius=ft.BorderRadius.all(12),
            content=ft.Row(
                spacing=14,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    self.thumb_box,
                    ft.Column(
                        expand=True,
                        spacing=6,
                        controls=[self.preview_title, self.preview_details],
                    ),
                ],
            ),
        )

        # 5. Progresso, Fila e Ações principais
        self.status_text = ft.Text("Pronto", size=13, weight=ft.FontWeight.W_500, expand=True)
        self.queue_badge_text = ft.Text("Fila: 0 item(ns)", size=12, weight=ft.FontWeight.W_500)
        self.queue_badge = ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=3),
            border_radius=ft.BorderRadius.all(12),
            content=self.queue_badge_text,
        )
        self.progress_bar = ft.ProgressBar(value=0.0, bar_height=8, border_radius=ft.BorderRadius.all(8))

        self.download_button = ft.FilledButton(
            content="BAIXAR AGORA",
            icon=ft.Icons.DOWNLOAD,
            expand=2,
            height=46,
            on_click=self._on_add_download,
        )
        self.stop_button = ft.FilledButton(
            content="PARAR",
            icon=ft.Icons.STOP_CIRCLE_OUTLINED,
            expand=1,
            height=46,
            disabled=True,
            on_click=self._on_cancel_click,
        )
        self.folder_button = ft.FilledButton(
            content="PASTA",
            icon=ft.Icons.FOLDER_OPEN,
            expand=1,
            height=46,
            on_click=lambda _e: self._open_folder(self.download_dir),
        )
        self.choose_button = ft.OutlinedButton(
            content="ESCOLHER",
            icon=ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
            expand=1,
            height=46,
            on_click=self._on_choose_dir_click,
        )

        downloads_section = ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[self.status_text, self.queue_badge],
                ),
                self.progress_bar,
                ft.Row(
                    spacing=8,
                    controls=[self.download_button, self.stop_button, self.folder_button, self.choose_button],
                ),
            ],
        )

        # 6. Card do Criador de GIF
        self.gif_heading_icon = ft.Icon(ft.Icons.GIF_BOX, size=22)
        self.gif_heading_title = ft.Text("Criador de GIF", size=15, weight=ft.FontWeight.BOLD)
        self.gif_options_button = ft.OutlinedButton(
            content="Opções",
            icon=ft.Icons.TUNE,
            on_click=self._on_open_gif_options,
        )
        self.gif_file_text = ft.Text("Selecione um vídeo…", size=13, expand=True, overflow=ft.TextOverflow.ELLIPSIS)
        self.gif_browse_button = ft.OutlinedButton(
            content="Selecionar",
            icon=ft.Icons.VIDEO_FILE,
            on_click=self._on_select_gif_source,
        )
        self.gif_file_bar = ft.Container(
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            border_radius=ft.BorderRadius.all(10),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[self.gif_file_text, self.gif_browse_button],
            ),
        )
        self.gif_summary_text = ft.Text("Saída: selecione um vídeo", size=12)
        self.gif_convert_button = ft.FilledButton(
            content="CONVERTER PARA GIF",
            icon=ft.Icons.AUTO_AWESOME,
            height=44,
            expand=True,
            on_click=self._on_convert_gif_click,
        )
        self.gif_card = ft.Container(
            padding=ft.Padding.all(14),
            border_radius=ft.BorderRadius.all(12),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Row(spacing=8, controls=[self.gif_heading_icon, self.gif_heading_title]),
                            self.gif_options_button,
                        ],
                    ),
                    self.gif_file_bar,
                    self.gif_summary_text,
                    ft.Row(controls=[self.gif_convert_button]),
                ],
            ),
        )

        self.page.add(
            ft.Column(
                spacing=12,
                controls=[
                    header,
                    platforms_section,
                    self.input_card,
                    self.preview_card,
                    downloads_section,
                    self.gif_card,
                ],
            )
        )

    def _make_thumb_placeholder(self, text: str, loading: bool = False) -> ft.Control:
        if loading:
            return ft.Column(
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=8,
                controls=[
                    ft.ProgressRing(width=24, height=24, stroke_width=2.5, color=self._t("accent")),
                    ft.Text(text, size=11, color=self._t("muted")),
                ],
            )
        return ft.Column(
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=4,
            controls=[
                ft.Icon(ft.Icons.ONDEMAND_VIDEO, size=28, color=self._t("muted")),
                ft.Text(text, size=11, color=self._t("muted")),
            ],
        )

    # ---------- Tema VS Code (Dark / Light) ----------
    def _apply_theme(self, update_page: bool = True) -> None:
        t = THEMES[self.appearance]
        self.page.theme_mode = ft.ThemeMode.DARK if self.appearance == "Dark" else ft.ThemeMode.LIGHT
        self.page.bgcolor = t["bg"]

        # Header
        self.brand_badge.bgcolor = t["accent"]
        self.header_title.color = t["text_strong"]
        self.version_chip.bgcolor = t["surface_alt"]
        self.version_chip.border = ft.Border.all(1, t["border"])
        self.version_chip.content.color = t["muted"]

        self.update_button.style = ft.ButtonStyle(
            bgcolor=t["update"], color="#FFFFFF",
            shape=ft.RoundedRectangleBorder(radius=8),
        )
        sec_outline = ft.ButtonStyle(
            bgcolor=t["secondary_btn"], color=t["text_strong"],
            side=ft.BorderSide(1, t["border"]),
            shape=ft.RoundedRectangleBorder(radius=8),
        )
        self.history_button.style = sec_outline
        self.theme_button.style = sec_outline
        self.theme_button.content = "Escuro" if self.appearance == "Dark" else "Claro"
        self.theme_button.icon = ft.Icons.DARK_MODE if self.appearance == "Dark" else ft.Icons.LIGHT_MODE

        # Plataformas
        self._refresh_platform_cards()

        # Card de inputs
        self.input_card.bgcolor = t["surface"]
        self.input_card.border = ft.Border.all(1, t["border"])
        input_borders = {
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=ft.BorderRadius.all(10),
                side=ft.BorderSide(1, t["border"]),
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=ft.BorderRadius.all(10),
                side=ft.BorderSide(1.5, t["accent"]),
            ),
        }
        for field in (self.url_field, self.filename_field):
            field.bgcolor = t["input_bg"]
            field.color = t["text_strong"]
            field.border = input_borders
            field.hint_style = ft.TextStyle(color=t["muted"])

        self.paste_container.bgcolor = t["secondary_btn"]
        self.paste_container.border = ft.Border.all(1, t["border"])
        self.paste_button.icon_color = t["text_strong"]

        self.quality_label.color = t["text"]
        self.quality_dropdown.fill_color = t["input_bg"]
        self.quality_dropdown.filled = True
        self.quality_dropdown.color = t["text_strong"]
        self.quality_dropdown.border = ft.OutlineInputBorder(
            border_radius=ft.BorderRadius.all(8),
            side=ft.BorderSide(1, t["border"]),
        )
        self.cookies_checkbox.active_color = t["accent"]
        self.cookies_checkbox.check_color = "#FFFFFF"
        self.auto_button.style = ft.ButtonStyle(
            bgcolor=t["accent"], color="#FFFFFF",
            shape=ft.RoundedRectangleBorder(radius=8),
        )

        # Card de preview
        self.preview_card.bgcolor = t["surface"]
        self.preview_card.border = ft.Border.all(1, t["border"])
        self.thumb_box.bgcolor = t["thumb_bg"]
        self.thumb_box.border = ft.Border.all(1, t["border"])
        self.preview_title.color = t["text_strong"]
        self.preview_details.color = t["muted"]

        # Downloads & fila
        self._refresh_status_color()
        self.queue_badge.bgcolor = t["surface_alt"]
        self.queue_badge.border = ft.Border.all(1, t["border"])
        self.queue_badge_text.color = t["muted"]
        self.progress_bar.bgcolor = t["progress_bg"]
        self.progress_bar.color = t["accent"]

        self.download_button.style = ft.ButtonStyle(
            bgcolor=t["download"], color="#FFFFFF",
            shape=ft.RoundedRectangleBorder(radius=10),
        )
        self.stop_button.style = ft.ButtonStyle(
            bgcolor={ft.ControlState.DISABLED: t["surface_alt"], ft.ControlState.DEFAULT: t["stop"]},
            color={ft.ControlState.DISABLED: t["muted"], ft.ControlState.DEFAULT: "#FFFFFF"},
            shape=ft.RoundedRectangleBorder(radius=10),
        )
        self.folder_button.style = ft.ButtonStyle(
            bgcolor=t["folder"], color="#FFFFFF",
            shape=ft.RoundedRectangleBorder(radius=10),
        )
        self.choose_button.style = ft.ButtonStyle(
            bgcolor=t["choose"], color=t["text_strong"],
            side=ft.BorderSide(1, t["border"]),
            shape=ft.RoundedRectangleBorder(radius=10),
        )

        # Card GIF
        self.gif_card.bgcolor = t["surface"]
        self.gif_card.border = ft.Border.all(1, t["border"])
        self.gif_heading_icon.color = t["gif"]
        self.gif_heading_title.color = t["text_strong"]
        self.gif_options_button.style = sec_outline
        self.gif_file_bar.bgcolor = t["input_bg"]
        self.gif_file_bar.border = ft.Border.all(1, t["border"])
        self.gif_file_text.color = t["text_strong"] if self.video_gif_path else t["muted"]
        self.gif_browse_button.style = sec_outline
        self.gif_summary_text.color = t["muted"]
        self.gif_convert_button.style = ft.ButtonStyle(
            bgcolor=t["gif"], color="#FFFFFF",
            shape=ft.RoundedRectangleBorder(radius=10),
        )

        if update_page:
            self.page.update()

    def _refresh_platform_cards(self) -> None:
        t = THEMES[self.appearance]
        for name, (card, icon_ctrl, label_ctrl, brand_color) in self.platform_cards.items():
            if name == self.current_platform:
                card.bgcolor = brand_color
                card.border = None
                card.shadow = ft.BoxShadow(
                    spread_radius=0,
                    blur_radius=12,
                    color=ft.Colors.with_opacity(0.35, brand_color),
                    offset=ft.Offset(0, 3),
                )
                icon_ctrl.color = "#FFFFFF"
                label_ctrl.color = "#FFFFFF"
            else:
                card.bgcolor = t["inactive_bg"]
                card.border = ft.Border.all(1, t["border"])
                card.shadow = None
                icon_ctrl.color = brand_color
                label_ctrl.color = t["inactive_text"]

    def _on_toggle_theme(self, _event: Any) -> None:
        self.appearance = "Light" if self.appearance == "Dark" else "Dark"
        self._apply_theme()
        self.settings.save({"appearance": self.appearance})

    def _refresh_status_color(self) -> None:
        if self._status_kind == "error":
            self.status_text.color = self._t("error_text")
        elif self._status_kind == "success":
            self.status_text.color = self._t("success_text")
        else:
            self.status_text.color = self._t("text")

    def _set_status(self, message: str, error: bool = False, success: bool = False, update_page: bool = True) -> None:
        self._status_kind = "error" if error else "success" if success else "normal"
        self.status_text.value = message
        self._refresh_status_color()
        if update_page:
            self.page.update()

    # ---------- Plataforma e Preview ----------
    def _select_platform(self, name: str, manual: bool = True) -> None:
        if name not in self.platform_cards:
            name = "YouTube"
        previous = self.current_platform
        self._platform_forced = manual
        self.current_platform = name
        self._refresh_platform_cards()
        self.url_field.hint_text = f"Link do {name}…"
        if name != previous:
            self.settings.save({"platform": name, "download_dir": str(self.download_dir)})
        self.page.update()

    def _on_auto_platform(self, _event: Any) -> None:
        self._platform_forced = False
        self._detect_platform()
        self._set_status("Detecção automática de plataforma ativada.")

    def _detect_platform(self) -> None:
        if not self._platform_forced:
            detected = platform_from_url((self.url_field.value or "").strip())
            if detected and detected != self.current_platform:
                self._select_platform(detected, manual=False)

    def _on_url_change(self, _event: Any) -> None:
        self._detect_platform()
        if self._preview_debounce_task is not None and not self._preview_debounce_task.done():
            self._preview_debounce_task.cancel()
        self._preview_debounce_task = self.page.run_task(self._debounced_preview)

    async def _debounced_preview(self) -> None:
        try:
            await asyncio.sleep(0.7)
            await self._request_preview()
        except asyncio.CancelledError:
            pass

    def _on_paste_click(self, _event: Any) -> None:
        self.page.run_task(self._paste_from_clipboard)

    async def _paste_from_clipboard(self) -> None:
        try:
            text = await self.clipboard.get()
            if not text:
                self._set_status("Área de transferência vazia.", error=True)
                return
            self.url_field.value = text.strip()
            self._detect_platform()
            self.page.update()
            await self._request_preview()
        except Exception:
            self._set_status("Não foi possível ler a área de transferência.", error=True)

    async def _request_preview(self) -> None:
        url = (self.url_field.value or "").strip()
        if not url or url == self._preview_url:
            return
        if not validate_url(url):
            self._set_status("Link inválido: cole uma URL que comece com http:// ou https://", error=True)
            return
        self._preview_url = url
        self.preview_title.value = "Buscando informações…"
        self.preview_details.value = "Isso pode levar alguns segundos."
        self.thumb_box.content = self._make_thumb_placeholder("Carregando…", loading=True)
        self.page.update()

        try:
            info = await asyncio.to_thread(self.engine.metadata, url)
            image = await asyncio.to_thread(self.engine.load_thumbnail, info.get("thumbnail", ""))
            png_bytes = await asyncio.to_thread(pil_to_png_bytes, image) if isinstance(image, Image.Image) else None
        except Exception:
            self.log.exception("Falha ao obter metadados")
            if (self.url_field.value or "").strip() == url:
                self._preview_url = ""
                self.preview_title.value = "Não foi possível mostrar o preview."
                self.preview_details.value = "Confirme se o link está correto e é público."
                self.thumb_box.content = self._make_thumb_placeholder("Indisponível")
                self._set_status("Não foi possível ler este link. Verifique se ele é público e tente novamente.", error=True)
            return

        if (self.url_field.value or "").strip() != url:
            return

        views = info.get("view_count")
        views_text = f"{int(views):,}".replace(",", ".") if isinstance(views, int) else "Não informado"
        self.preview_title.value = short_text(str(info.get("title") or "Vídeo detectado"), 95)
        self.preview_details.value = (
            f"Duração: {format_duration(info.get('duration'))}\n"
            f"Canal: {short_text(str(info.get('uploader') or 'Não informado'), 45)} • Visualizações: {views_text}"
        )
        if png_bytes:
            self.thumb_box.content = ft.Image(
                src=png_bytes,
                width=176,
                height=99,
                fit=ft.BoxFit.COVER,
                border_radius=ft.BorderRadius.all(8),
            )
        else:
            self.thumb_box.content = self._make_thumb_placeholder("Sem imagem")

        if not self._downloading and not self._converting_gif and not self._updating:
            self._set_status("Pronto para baixar", success=True)
        else:
            self.page.update()

    # ---------- Downloads e Fila ----------
    def _update_queue_badge(self) -> None:
        self.queue_badge_text.value = f"Fila: {len(self._queue)} item(ns)"

    def _on_add_download(self, _event: Any) -> None:
        if self._converting_gif:
            self._set_status("Aguarde a conversão de GIF terminar antes de iniciar downloads.", error=True)
            return
        if self._updating:
            self._set_status("Aguarde a atualização do yt-dlp terminar.", error=True)
            return
        raw_urls = (self.url_field.value or "").strip()
        urls = [value.strip() for value in re.split(r"[\s,]+", raw_urls) if value.strip()]
        if not urls:
            self._set_status("Cole ao menos um link antes de baixar.", error=True)
            return
        if any(not validate_url(u) for u in urls):
            self._set_status("Há um link inválido na fila.", error=True)
            return
        filename = (self.filename_field.value or "").strip() if len(urls) == 1 else ""
        quality = self.quality_dropdown.value or "Melhor"
        use_cookies = bool(self.cookies_checkbox.value)
        for url in urls:
            self._queue.append(DownloadRequest(url, self.download_dir, quality, filename, use_cookies))
        self.url_field.value = ""
        self.filename_field.value = ""
        self._update_queue_badge()
        self.page.update()
        if not self._downloading:
            self.page.run_task(self._process_queue)

    def _schedule_progress(self, event: dict[str, Any]) -> None:
        now = time.monotonic()
        etype = event.get("type")
        is_progress = etype in {"progress", "gif_progress"}
        if is_progress and float(event.get("progress", 0)) < 1.0 and (now - self._last_progress_emit) < 0.08:
            return
        self._last_progress_emit = now

        def apply() -> None:
            if etype in {"progress", "gif_progress"}:
                self.progress_bar.value = max(0.0, min(1.0, float(event.get("progress", 0))))
                self._set_status(str(event.get("text", "Processando…")))
            elif etype == "status":
                self._set_status(str(event.get("text", "")))

        self.loop.call_soon_threadsafe(apply)

    async def _process_queue(self) -> None:
        if self._downloading:
            return
        self._downloading = True
        self.download_button.content = "ADICIONAR À FILA"
        self.stop_button.disabled = False
        self.gif_convert_button.disabled = True
        self.update_button.disabled = True
        self.page.update()

        try:
            while self._queue:
                request = self._queue.pop(0)
                self._update_queue_badge()
                self.progress_bar.value = 0.0
                self._set_status("Preparando download…")
                self.engine.clear_cancellation()
                try:
                    result = await asyncio.to_thread(self.engine.download, request, self._schedule_progress)
                    self.history.add(result["title"], request.url, result["path"])
                    self.progress_bar.value = 1.0
                    self._set_status("Download completo!", success=True)
                    self._notify(f"Download salvo: {result['path'].name}", success=True)
                except DownloadCancelled:
                    self.progress_bar.value = 0.0
                    self._set_status("Download cancelado.", error=True)
                except Exception as exc:
                    self.log.exception("Download falhou")
                    msg = self._friendly_error(exc)
                    self.progress_bar.value = 0.0
                    self._set_status(msg, error=True)
                    self._notify(msg, error=True)
        finally:
            self._downloading = False
            self.download_button.content = "BAIXAR AGORA"
            self.stop_button.disabled = True
            self.gif_convert_button.disabled = False
            self.update_button.disabled = False
            self.engine.clear_cancellation()
            self._update_queue_badge()
            self.page.update()

    def _on_cancel_click(self, _event: Any) -> None:
        if self._downloading or self._converting_gif:
            self.engine.cancel()
            self.stop_button.disabled = True
            self._set_status("Cancelando operação atual…")

    @staticmethod
    def _friendly_error(error: Exception) -> str:
        if isinstance(error, (FileNotFoundError, ValueError)):
            return str(error)
        if isinstance(error, (PermissionError, NotADirectoryError)):
            return "Não foi possível gravar na pasta escolhida. Escolha uma pasta com permissão de escrita."
        text = str(error)
        if "cookies" in text.lower():
            return "Não foi possível ler os cookies do Chrome. Feche o Chrome ou desmarque a opção."
        if "ffmpeg" in text.lower():
            return "O FFmpeg falhou. Confirme se os arquivos em ffmpeg/bin estão completos."
        return "Não foi possível concluir a operação. Verifique o link, sua conexão e app.log para detalhes."

    def _on_choose_dir_click(self, _event: Any) -> None:
        self.page.run_task(self._choose_download_dir)

    async def _choose_download_dir(self) -> None:
        chosen = await self.file_picker.get_directory_path(
            dialog_title="Escolha a pasta de downloads",
            initial_directory=str(self.download_dir),
        )
        if not chosen:
            return
        try:
            self.download_dir = self._usable_download_dir(Path(chosen))
        except OSError:
            self._set_status("Não foi possível usar esta pasta. Escolha outra com permissão de escrita.", error=True)
            return
        self.gif_output_dir = self.download_dir
        saved = self.settings.save({"download_dir": str(self.download_dir)})
        self._update_gif_summary()
        self._set_status(
            f"Pasta de downloads: {self.download_dir}",
            success=saved,
            error=not saved,
        )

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
    def _on_select_gif_source(self, _event: Any) -> None:
        self.page.run_task(self._select_gif_source)

    async def _select_gif_source(self) -> None:
        files = await self.file_picker.pick_files(
            dialog_title="Selecione um vídeo para o GIF",
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=["mp4", "mkv", "avi", "mov", "webm"],
            allow_multiple=False,
        )
        if not files or not files[0].path:
            return
        self.video_gif_path = Path(files[0].path)
        self.gif_file_text.value = f"{short_text(self.video_gif_path.name, 46)} (lendo duração…)"
        self.gif_file_text.color = self._t("text_strong")
        self.page.update()

        duration = await asyncio.to_thread(self.engine.probe_video_duration, self.video_gif_path)
        self.video_gif_duration = duration
        self.gif_start = 0.0
        self.gif_end = round(min(5.0, duration), 1) if duration else 5.0

        label = short_text(self.video_gif_path.name, 46)
        if duration:
            label = f"{label} ({format_time_short(duration)})"
        self.gif_file_text.value = label
        self._update_gif_summary()
        self.page.update()

    def _update_gif_summary(self) -> None:
        if not self.video_gif_path:
            self.gif_summary_text.value = "Saída: selecione um vídeo"
            return
        span = max(0.0, self.gif_end - self.gif_start)
        range_info = f"{format_time_short(self.gif_start)}–{format_time_short(self.gif_end)} ({span:.1f}s) • {self.gif_quality}"
        preview = self.gif_output_dir / f"{self.video_gif_path.stem}_gif_{{data}}.gif"
        self.gif_summary_text.value = f"Trecho: {range_info} | {short_text(str(preview), 46)}"

    def _on_open_gif_options(self, _event: Any) -> None:
        t = THEMES[self.appearance]
        total_dur = self.video_gif_duration
        chosen_dir = {"path": self.gif_output_dir}
        syncing = {"active": False}

        dialog_border = {
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=ft.BorderRadius.all(8),
                side=ft.BorderSide(1, t["border"]),
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=ft.BorderRadius.all(8),
                side=ft.BorderSide(1.5, t["accent"]),
            ),
        }
        quality_dd = ft.Dropdown(
            value=self.gif_quality,
            width=160,
            dense=True,
            filled=True,
            fill_color=t["input_bg"],
            color=t["text_strong"],
            border=ft.OutlineInputBorder(
                border_radius=ft.BorderRadius.all(8),
                side=ft.BorderSide(1, t["border"]),
            ),
            options=[ft.DropdownOption(k) for k in GIF_QUALITY],
        )

        start_field = ft.TextField(
            label="Início (seg ou MM:SS)",
            value=format_time_short(self.gif_start),
            expand=True,
            dense=True,
            bgcolor=t["input_bg"],
            color=t["text_strong"],
            border=dialog_border,
        )
        end_field = ft.TextField(
            label="Fim (seg ou MM:SS)",
            value=format_time_short(self.gif_end),
            expand=True,
            dense=True,
            bgcolor=t["input_bg"],
            color=t["text_strong"],
            border=dialog_border,
        )
        summary_text = ft.Text("", size=12, weight=ft.FontWeight.W_500)
        range_slider: ft.RangeSlider | None = None

        def validate() -> tuple[float, float] | None:
            try:
                s_val = parse_time_seconds(start_field.value or "")
                e_val = parse_time_seconds(end_field.value or "")
            except ValueError as exc:
                summary_text.value = str(exc)
                summary_text.color = t["error_text"]
                return None
            if e_val <= s_val:
                summary_text.value = "O tempo final deve ser maior que o inicial."
                summary_text.color = t["error_text"]
                return None
            if total_dur is not None:
                if s_val >= total_dur:
                    summary_text.value = f"O início ultrapassa a duração do vídeo ({format_time_short(total_dur)})."
                    summary_text.color = t["error_text"]
                    return None
                if e_val > total_dur + 0.05:
                    summary_text.value = f"O fim ultrapassa a duração do vídeo ({format_time_short(total_dur)})."
                    summary_text.color = t["error_text"]
                    return None
                e_val = min(e_val, total_dur)
            summary_text.value = f"Trecho selecionado: {format_time_short(s_val)} → {format_time_short(e_val)} ({e_val - s_val:.1f}s)"
            summary_text.color = t["success_text"]
            return s_val, e_val

        def on_fields_change(_e: Any) -> None:
            if syncing["active"]:
                return
            parsed = validate()
            if parsed and range_slider is not None and total_dur:
                syncing["active"] = True
                range_slider.start_value = max(0.0, min(total_dur, parsed[0]))
                range_slider.end_value = max(0.0, min(total_dur, parsed[1]))
                syncing["active"] = False
            self.page.update()

        start_field.on_change = on_fields_change
        end_field.on_change = on_fields_change

        time_controls: list[ft.Control] = [
            ft.Text(
                f"Faixa de tempo • Vídeo: {format_time_short(total_dur)} ({total_dur:.1f}s)"
                if total_dur
                else "Faixa de tempo (ex.: 5, 12.5 ou 0:05)",
                size=13,
                weight=ft.FontWeight.BOLD,
                color=t["text_strong"],
            ),
            ft.Row(spacing=10, controls=[start_field, end_field]),
        ]

        if total_dur and total_dur > 0.2:
            def on_range_change(e: Any) -> None:
                if syncing["active"]:
                    return
                syncing["active"] = True
                s_val = round(float(e.control.start_value), 1)
                e_val = round(float(e.control.end_value), 1)
                if e_val <= s_val:
                    e_val = round(min(total_dur, s_val + 0.5), 1)
                    e.control.end_value = e_val
                start_field.value = format_time_short(s_val)
                end_field.value = format_time_short(e_val)
                syncing["active"] = False
                validate()
                self.page.update()

            init_start = max(0.0, min(total_dur - 0.1, self.gif_start))
            init_end = max(init_start + 0.1, min(total_dur, self.gif_end))
            range_slider = ft.RangeSlider(
                min=0.0,
                max=total_dur,
                start_value=init_start,
                end_value=init_end,
                divisions=max(10, min(200, int(total_dur * 2))),
                active_color=t["accent"],
                inactive_color=t["progress_bg"],
                on_change=on_range_change,
            )
            time_controls.append(range_slider)

        time_controls.append(summary_text)
        validate()

        folder_text = ft.Text(f"Pasta: {short_text(str(chosen_dir['path']), 48)}", size=12, color=t["muted"])

        async def pick_gif_folder() -> None:
            selected = await self.file_picker.get_directory_path(
                dialog_title="Pasta de saída do GIF",
                initial_directory=str(chosen_dir["path"]),
            )
            if selected:
                chosen_dir["path"] = Path(selected)
                folder_text.value = f"Pasta: {short_text(selected, 48)}"
                self.page.update()

        def on_save(_e: Any) -> None:
            parsed = validate()
            if not parsed:
                self.page.update()
                return
            self.gif_start, self.gif_end = parsed
            self.gif_quality = quality_dd.value or "Média"
            self.gif_output_dir = chosen_dir["path"]
            self._update_gif_summary()
            self.page.pop_dialog()
            self.page.update()

        dialog = ft.AlertDialog(
            modal=True,
            bgcolor=t["bg"],
            title=ft.Text("Opções do Criador de GIF", color=t["text_strong"], weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=430,
                content=ft.Column(
                    tight=True,
                    spacing=12,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Text("Qualidade:", size=13, weight=ft.FontWeight.W_600, color=t["text"]),
                                quality_dd,
                            ],
                        ),
                        ft.Container(
                            padding=ft.Padding.all(12),
                            border_radius=ft.BorderRadius.all(10),
                            bgcolor=t["surface"],
                            border=ft.Border.all(1, t["border"]),
                            content=ft.Column(tight=True, spacing=8, controls=time_controls),
                        ),
                        folder_text,
                        ft.OutlinedButton(
                            content="Escolher pasta de saída",
                            icon=ft.Icons.FOLDER_OPEN,
                            on_click=lambda _e: self.page.run_task(pick_gif_folder),
                        ),
                    ],
                ),
            ),
            actions=[
                ft.TextButton(content="Cancelar", on_click=lambda _e: self.page.pop_dialog()),
                ft.FilledButton(
                    content="SALVAR",
                    style=ft.ButtonStyle(bgcolor=t["download"], color="#FFFFFF"),
                    on_click=on_save,
                ),
            ],
        )
        self.page.show_dialog(dialog)

    def _on_convert_gif_click(self, _event: Any) -> None:
        if self._downloading:
            self._set_status("Aguarde a fila de downloads terminar antes de converter um GIF.", error=True)
            return
        if self._updating:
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
        self.page.run_task(self._run_gif_conversion, duration)

    async def _run_gif_conversion(self, duration: float) -> None:
        assert self.video_gif_path is not None
        output = self.gif_output_dir / f"{self.video_gif_path.stem}_gif_{int(time.time())}.gif"
        fps, width = GIF_QUALITY[self.gif_quality]

        self._converting_gif = True
        self.gif_convert_button.disabled = True
        self.gif_convert_button.content = "PROCESSANDO…"
        self.download_button.disabled = True
        self.update_button.disabled = True
        self.stop_button.disabled = False
        self.progress_bar.value = 0.0
        self.engine.clear_cancellation()
        self._set_status("Gerando GIF…")

        try:
            result = await asyncio.to_thread(
                self.engine.convert_gif,
                self.video_gif_path,
                output,
                fps,
                width,
                self.gif_start,
                duration,
                self._schedule_progress,
            )
            self.progress_bar.value = 1.0
            self._set_status(f"GIF salvo em {result.name}", success=True)
            self._notify(f"GIF criado: {result.name}", success=True)
        except DownloadCancelled:
            self.progress_bar.value = 0.0
            self._set_status("Conversão de GIF cancelada.", error=True)
        except Exception as exc:
            self.log.exception("Conversão de GIF falhou")
            msg = self._friendly_error(exc)
            self._set_status(msg, error=True)
            self._notify(msg, error=True)
        finally:
            self._converting_gif = False
            self.gif_convert_button.disabled = False
            self.gif_convert_button.content = "CONVERTER PARA GIF"
            self.download_button.disabled = False
            self.update_button.disabled = False
            self.stop_button.disabled = True
            self.page.update()

    # ---------- Histórico e Atualização ----------
    def _on_open_history(self, _event: Any) -> None:
        t = THEMES[self.appearance]
        entries = self.history.list()

        async def copy_path(p: Path) -> None:
            await self.clipboard.set(str(p))
            self._notify("Caminho copiado para a área de transferência.", success=True)

        items_controls: list[ft.Control] = []
        if not entries:
            items_controls.append(
                ft.Container(
                    padding=ft.Padding.all(24),
                    alignment=ft.Alignment.CENTER,
                    content=ft.Text("Ainda não há downloads no histórico.", color=t["muted"]),
                )
            )
        else:
            for item in entries:
                path = Path(item.get("path") or self.download_dir)
                items_controls.append(
                    ft.Container(
                        padding=ft.Padding.all(10),
                        border_radius=ft.BorderRadius.all(8),
                        bgcolor=t["surface"],
                        border=ft.Border.all(1, t["border"]),
                        content=ft.Column(
                            spacing=4,
                            controls=[
                                ft.Text(
                                    short_text(str(item.get("title") or "Sem título"), 72),
                                    size=13,
                                    weight=ft.FontWeight.BOLD,
                                    color=t["text_strong"],
                                ),
                                ft.Text(
                                    f"{item.get('date', '')}\n{short_text(str(item.get('path', '')), 76)}",
                                    size=11,
                                    color=t["muted"],
                                ),
                                ft.Row(
                                    spacing=8,
                                    controls=[
                                        ft.FilledButton(
                                            content="Abrir pasta",
                                            icon=ft.Icons.FOLDER_OPEN,
                                            style=ft.ButtonStyle(bgcolor=t["accent"], color="#FFFFFF"),
                                            on_click=lambda _e, p=path: self._open_folder(p.parent if p.suffix else p),
                                        ),
                                        ft.OutlinedButton(
                                            content="Copiar caminho",
                                            icon=ft.Icons.CONTENT_COPY,
                                            on_click=lambda _e, p=path: self.page.run_task(copy_path, p),
                                        ),
                                    ],
                                ),
                            ],
                        ),
                    )
                )

        dialog = ft.AlertDialog(
            bgcolor=t["bg"],
            title=ft.Text("Histórico de downloads", color=t["text_strong"], weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=560,
                height=380,
                content=ft.ListView(spacing=8, controls=items_controls),
            ),
            actions=[ft.TextButton(content="Fechar", on_click=lambda _e: self.page.pop_dialog())],
        )
        self.page.show_dialog(dialog)

    def _on_update_click(self, _event: Any) -> None:
        if self._downloading:
            self._set_status("A atualização não pode rodar durante um download.", error=True)
            return
        if self._converting_gif:
            self._set_status("A atualização não pode rodar durante a conversão de GIF.", error=True)
            return
        self.page.run_task(self._run_update)

    async def _run_update(self) -> None:
        self._updating = True
        self.update_button.disabled = True
        self.update_button.content = "ATUALIZANDO…"
        self.download_button.disabled = True
        self.gif_convert_button.disabled = True
        self.page.update()

        try:
            message = await asyncio.to_thread(DownloaderEngine.update_yt_dlp, self._schedule_progress)
            self._set_status(message, success=True)
            self._notify(message, success=True)
        except Exception:
            self.log.exception("Atualização do yt-dlp falhou")
            msg = "Não foi possível atualizar o yt-dlp. Veja app.log para detalhes."
            self._set_status(msg, error=True)
            self._notify(msg, error=True)
        finally:
            self._updating = False
            self.update_button.disabled = False
            self.update_button.content = "Atualizar"
            self.download_button.disabled = False
            self.gif_convert_button.disabled = False
            self.page.update()


def main(page: ft.Page) -> None:
    DownloaderFletApp(page)


if __name__ == "__main__":
    ft.run(main)
