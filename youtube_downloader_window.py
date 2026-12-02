"""Interface CustomTkinter do Downloader do Herickão.

As operações demoradas são executadas em ``ThreadPoolExecutor``. Workers nunca
tocam widgets: enviam eventos a uma fila, consumida pela thread do Tk.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import subprocess
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import customtkinter as ctk
from PIL import Image
from tkinter import filedialog, messagebox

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

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

# Paletas inspiradas nos temas nativos do VS Code (Dark Modern e Light Modern).
THEMES: dict[str, dict[str, str]] = {
    "Dark": {
        "bg": "#1E1E1E",
        "surface": "#252526",
        "surface_alt": "#2D2D30",
        "input_bg": "#3C3C3C",
        "input_border": "#3E3E42",
        "divider": "#333333",
        "text": "#CCCCCC",
        "text_strong": "#FFFFFF",
        "muted": "#9D9D9D",
        "placeholder": "#8A8A8A",
        "accent": "#007ACC",
        "accent_hover": "#1F8AD2",
        "secondary_btn": "#333337",
        "secondary_hover": "#45454A",
        "inactive": "#2D2D30",
        "inactive_hover": "#3E3E42",
        "inactive_text": "#CCCCCC",
        "thumb_bg": "#1B1B1C",
        "progress_bg": "#333337",
        "download": "#16825D",
        "download_hover": "#1E9B70",
        "stop": "#C72E2E",
        "stop_hover": "#A52424",
        "folder": "#007ACC",
        "folder_hover": "#1F8AD2",
        "choose": "#3A3D41",
        "choose_hover": "#4A4E54",
        "update": "#C97A16",
        "update_hover": "#AD6710",
        "gif": "#6A5ACD",
        "gif_hover": "#5949B8",
        "success_text": "#89D185",
        "error_text": "#F48771",
    },
    "Light": {
        "bg": "#FFFFFF",
        "surface": "#F3F3F3",
        "surface_alt": "#EAEAEA",
        "input_bg": "#FFFFFF",
        "input_border": "#CECECE",
        "divider": "#E5E5E5",
        "text": "#1F1F1F",
        "text_strong": "#111111",
        "muted": "#616161",
        "placeholder": "#767676",
        "accent": "#007ACC",
        "accent_hover": "#005FB8",
        "secondary_btn": "#E5E5E5",
        "secondary_hover": "#D4D4D4",
        "inactive": "#EBEBEB",
        "inactive_hover": "#DCDCDC",
        "inactive_text": "#2C2C2C",
        "thumb_bg": "#E4E4E4",
        "progress_bg": "#E0E0E0",
        "download": "#16825D",
        "download_hover": "#116B4C",
        "stop": "#D13438",
        "stop_hover": "#B12529",
        "folder": "#007ACC",
        "folder_hover": "#005FB8",
        "choose": "#E0E0E0",
        "choose_hover": "#CFCFCF",
        "update": "#C97A16",
        "update_hover": "#A86410",
        "gif": "#5B4BC4",
        "gif_hover": "#4A3BA8",
        "success_text": "#16825D",
        "error_text": "#C72E2E",
    },
}

PLATFORM_COLORS: dict[str, tuple[str, str]] = {
    "youtube": ("#E52D27", "#C62828"),
    "facebook": ("#1877F2", "#1464CC"),
    "instagram": ("#C13584", "#A12B6E"),
    "twitter": ("#24292F", "#161A1E"),
    "twitch": ("#9146FF", "#772CE8"),
    "tiktok": ("#18181B", "#09090B"),
}
PLATFORMS = (("YouTube", "youtube"), ("Facebook", "facebook"), ("Instagram", "instagram"), ("Twitter", "twitter"), ("Twitch", "twitch"), ("TikTok", "tiktok"))
GIF_QUALITY = {"Alta": (25, 720), "Média": (15, 480), "Baixa": (10, 320)}


def theme_pair(key: str) -> tuple[str, str]:
    """Retorna a tupla (cor_claro, cor_escuro) usada pelo CustomTkinter."""
    return (THEMES["Light"][key], THEMES["Dark"][key])


def short_text(text: str, length: int = 90) -> str:
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def format_duration(seconds: Any) -> str:
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "Não informada"
    hours, remaining = divmod(total, 3600)
    minutes, seconds = divmod(remaining, 60)
    return f"{hours:d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:d}:{seconds:02d}"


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


class DownloaderApp(ctk.CTk):
    def __init__(self) -> None:
        configure_logging()
        super().__init__()
        self.log = logging.getLogger(__name__)
        self.title("Downloader Pro v4.0")
        self.geometry("680x735")
        self.minsize(580, 620)
        self.resizable(True, True)
        self.protocol("WM_DELETE_WINDOW", self._close_app)

        self._closing = False
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="downloader")
        self._download_future: Future[Any] | None = None
        self._preview_future: Future[Any] | None = None
        self._gif_future: Future[Any] | None = None
        self._update_future: Future[Any] | None = None
        self._queue: list[DownloadRequest] = []
        self._platform_forced = False
        self._preview_url = ""
        self._preview_after: str | None = None
        self.settings = SettingsStore()
        self.config = self.settings.load()
        saved_appearance = str(self.config.get("appearance", "Dark"))
        self.appearance = saved_appearance if saved_appearance in THEMES else "Dark"
        ctk.set_appearance_mode(self.appearance)
        self.configure(fg_color=theme_pair("bg"))
        self._status_kind = "normal"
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

        self.platform_buttons: dict[str, ctk.CTkButton] = {}
        self._setup_header()
        self._setup_platforms()
        self._setup_inputs()
        self._setup_preview()
        self._setup_downloads()
        self._setup_gif()
        self._select_platform(str(self.config.get("platform", "YouTube")), manual=False)
        self._apply_theme()
        self._set_ffmpeg_notice()
        if self._startup_warning:
            self._set_status(self._startup_warning, error=True)
        self.after(80, self._drain_events)

    # ---------- UI setup ----------
    def _setup_header(self) -> None:
        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.pack(pady=(14, 4), padx=20, fill="x")
        ctk.CTkLabel(
            frame, text="Downloader Pro", font=("Roboto Black", 24),
            text_color=theme_pair("text_strong"),
        ).pack(side="left")
        self.theme_button = ctk.CTkButton(
            frame, text=self._theme_button_label(), width=108,
            fg_color=theme_pair("secondary_btn"), hover_color=theme_pair("secondary_hover"),
            text_color=theme_pair("text"), border_width=1, border_color=theme_pair("input_border"),
            command=self._toggle_theme,
        )
        self.theme_button.pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            frame, text="Histórico", width=88,
            fg_color=theme_pair("secondary_btn"), hover_color=theme_pair("secondary_hover"),
            text_color=theme_pair("text"), border_width=1, border_color=theme_pair("input_border"),
            command=self._open_history,
        ).pack(side="right", padx=(6, 0))
        self.update_button = ctk.CTkButton(
            frame, text="🛠 Atualizar", width=100,
            fg_color=theme_pair("update"), hover_color=theme_pair("update_hover"),
            text_color="#FFFFFF", command=self._update_yt_dlp,
        )
        self.update_button.pack(side="right")

    def _setup_platforms(self) -> None:
        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.pack(pady=7, padx=16, fill="x")
        for col in range(3):
            frame.grid_columnconfigure(col, weight=1)
        for index, (name, _color_key) in enumerate(PLATFORMS):
            button = ctk.CTkButton(
                frame, text=name.upper(), height=38, font=("Arial", 12, "bold"),
                command=lambda n=name: self._select_platform(n, manual=True),
            )
            button.grid(row=index // 3, column=index % 3, sticky="ew", padx=3, pady=3)
            self.platform_buttons[name] = button

    def _setup_inputs(self) -> None:
        wrapper = ctk.CTkFrame(self, fg_color="transparent")
        wrapper.pack(pady=(4, 0), padx=20, fill="x")
        row = ctk.CTkFrame(wrapper, fg_color="transparent")
        row.pack(fill="x")
        self.entry_url = ctk.CTkEntry(
            row, height=42, placeholder_text="Cole o link aqui…", font=("Arial", 14),
            fg_color=theme_pair("input_bg"), border_color=theme_pair("input_border"),
            text_color=theme_pair("text_strong"), placeholder_text_color=theme_pair("placeholder"),
        )
        self.entry_url.pack(side="left", fill="x", expand=True, padx=(0, 5))
        self.entry_url.bind("<Return>", lambda _event: self._request_preview())
        self.entry_url.bind("<KeyRelease>", self._on_url_changed)
        self.entry_url.bind("<Control-v>", lambda _event: self.after(80, self._on_paste))
        ctk.CTkButton(
            row, text="📋", width=45, height=42,
            fg_color=theme_pair("secondary_btn"), hover_color=theme_pair("secondary_hover"),
            text_color=theme_pair("text"), border_width=1, border_color=theme_pair("input_border"),
            command=self._paste_url,
        ).pack(side="right")

        options = ctk.CTkFrame(wrapper, fg_color="transparent")
        options.pack(fill="x", pady=(6, 0))
        ctk.CTkLabel(options, text="Qualidade:", text_color=theme_pair("text")).pack(side="left", padx=(0, 5))
        self.quality_combo = ctk.CTkComboBox(
            options, values=["Melhor", "1080p", "720p", "MP3"], width=110,
            fg_color=theme_pair("input_bg"), border_color=theme_pair("input_border"),
            button_color=theme_pair("accent"), button_hover_color=theme_pair("accent_hover"),
            dropdown_fg_color=theme_pair("surface"), dropdown_hover_color=theme_pair("secondary_hover"),
            dropdown_text_color=theme_pair("text"), text_color=theme_pair("text"),
        )
        self.quality_combo.pack(side="left")
        self.cookies_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            options, text="Usar cookies do Chrome", variable=self.cookies_var,
            fg_color=theme_pair("accent"), hover_color=theme_pair("accent_hover"),
            border_color=theme_pair("input_border"), text_color=theme_pair("text"),
        ).pack(side="left", padx=13)
        ctk.CTkButton(
            options, text="AUTO", width=58, height=26,
            fg_color=theme_pair("accent"), hover_color=theme_pair("accent_hover"),
            text_color="#FFFFFF", command=self._enable_auto_platform,
        ).pack(side="right")

        self.filename_entry = ctk.CTkEntry(
            wrapper, height=34, placeholder_text="Renomear arquivo (opcional)",
            fg_color=theme_pair("input_bg"), border_color=theme_pair("input_border"),
            text_color=theme_pair("text_strong"), placeholder_text_color=theme_pair("placeholder"),
        )
        self.filename_entry.pack(fill="x", pady=(6, 0))

    def _setup_preview(self) -> None:
        self.preview = ctk.CTkFrame(
            self, fg_color=theme_pair("surface"), border_width=1,
            border_color=theme_pair("input_border"), corner_radius=8, height=128,
        )
        self.preview.pack(pady=9, padx=20, fill="x")
        self.preview.pack_propagate(False)
        self.thumb = ctk.CTkLabel(
            self.preview, text="Preview", width=160, height=90, corner_radius=6,
            fg_color=theme_pair("thumb_bg"), text_color=theme_pair("muted"),
        )
        self.thumb.pack(side="left", padx=12, pady=14)
        info = ctk.CTkFrame(self.preview, fg_color="transparent")
        info.pack(side="left", fill="both", expand=True, padx=(0, 12), pady=12)
        self.title_label = ctk.CTkLabel(
            info, text="Cole um link para ver os detalhes.", font=("Arial", 14, "bold"),
            text_color=theme_pair("text_strong"), anchor="w", justify="left", wraplength=420,
        )
        self.title_label.pack(fill="x")
        self.details_label = ctk.CTkLabel(
            info, text="", text_color=theme_pair("muted"), anchor="w", justify="left", wraplength=420,
        )
        self.details_label.pack(fill="x", pady=(5, 0))

    def _setup_downloads(self) -> None:
        self.status_label = ctk.CTkLabel(self, text="Pronto", text_color=theme_pair("muted"), wraplength=620)
        self.status_label.pack(pady=(2, 0), padx=20)
        self.progress = ctk.CTkProgressBar(
            self, height=12, fg_color=theme_pair("progress_bg"), progress_color=theme_pair("accent"),
        )
        self.progress.set(0)
        self.progress.pack(pady=5, padx=20, fill="x")
        self.queue_label = ctk.CTkLabel(self, text="Fila: 0 item(ns)", text_color=theme_pair("muted"))
        self.queue_label.pack()

        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(pady=8, padx=20, fill="x")
        for col in range(4):
            actions.grid_columnconfigure(col, weight=1)
        self.download_button = ctk.CTkButton(
            actions, text="BAIXAR AGORA", height=48, font=("Arial", 14, "bold"),
            fg_color=theme_pair("download"), hover_color=theme_pair("download_hover"),
            text_color="#FFFFFF", command=self._add_download,
        )
        self.download_button.grid(row=0, column=0, padx=3, sticky="ew")
        self.stop_button = ctk.CTkButton(
            actions, text="PARAR", height=48,
            fg_color=theme_pair("stop"), hover_color=theme_pair("stop_hover"),
            text_color="#FFFFFF", command=self._cancel_download, state="disabled",
        )
        self.stop_button.grid(row=0, column=1, padx=3, sticky="ew")
        ctk.CTkButton(
            actions, text="PASTA", height=48,
            fg_color=theme_pair("folder"), hover_color=theme_pair("folder_hover"),
            text_color="#FFFFFF", command=lambda: self._open_folder(self.download_dir),
        ).grid(row=0, column=2, padx=3, sticky="ew")
        ctk.CTkButton(
            actions, text="ESCOLHER", height=48,
            fg_color=theme_pair("choose"), hover_color=theme_pair("choose_hover"),
            text_color=theme_pair("text_strong"), border_width=1, border_color=theme_pair("input_border"),
            command=self._choose_download_dir,
        ).grid(row=0, column=3, padx=3, sticky="ew")

    def _setup_gif(self) -> None:
        ctk.CTkFrame(self, height=2, fg_color=theme_pair("divider")).pack(fill="x", pady=10, padx=20)
        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.pack(padx=20, fill="x", pady=(0, 8))
        heading = ctk.CTkFrame(frame, fg_color="transparent")
        heading.pack(fill="x")
        ctk.CTkLabel(
            heading, text="🎞 Criador de GIF", font=("Arial", 15, "bold"),
            text_color=theme_pair("text_strong"),
        ).pack(side="left")
        ctk.CTkButton(
            heading, text="Opções", width=74, height=26,
            fg_color=theme_pair("secondary_btn"), hover_color=theme_pair("secondary_hover"),
            text_color=theme_pair("text"), border_width=1, border_color=theme_pair("input_border"),
            command=self._gif_options,
        ).pack(side="right")
        choose = ctk.CTkFrame(
            frame, fg_color=theme_pair("surface"), border_width=1,
            border_color=theme_pair("input_border"), corner_radius=6, height=39,
        )
        choose.pack(fill="x", pady=5)
        choose.pack_propagate(False)
        self.gif_file_label = ctk.CTkLabel(choose, text="Selecione um vídeo…", text_color=theme_pair("muted"))
        self.gif_file_label.pack(side="left", padx=12)
        ctk.CTkButton(
            choose, text="📂", width=42,
            fg_color=theme_pair("secondary_btn"), hover_color=theme_pair("secondary_hover"),
            text_color=theme_pair("text"), command=self._select_gif_source,
        ).pack(side="right", padx=4, pady=4)
        self.gif_name_label = ctk.CTkLabel(frame, text="Saída: selecione um vídeo", text_color=theme_pair("muted"), anchor="w")
        self.gif_name_label.pack(fill="x")
        self.gif_button = ctk.CTkButton(
            frame, text="CONVERTER PARA GIF", height=40, font=("Arial", 13, "bold"),
            fg_color=theme_pair("gif"), hover_color=theme_pair("gif_hover"),
            text_color="#FFFFFF", command=self._convert_gif,
        )
        self.gif_button.pack(fill="x", pady=(5, 0))

    # ---------- platform, preview and folder ----------
    def _refresh_platform_buttons(self) -> None:
        active = getattr(self, "current_platform", "YouTube")
        for platform, color_key in PLATFORMS:
            if platform == active:
                fg, hover = PLATFORM_COLORS[color_key]
                self.platform_buttons[platform].configure(
                    fg_color=fg, hover_color=hover, text_color="#FFFFFF", border_width=0,
                )
            else:
                self.platform_buttons[platform].configure(
                    fg_color=theme_pair("inactive"), hover_color=theme_pair("inactive_hover"),
                    text_color=theme_pair("inactive_text"), border_width=1,
                    border_color=theme_pair("input_border"),
                )

    def _select_platform(self, name: str, manual: bool = True) -> None:
        if name not in self.platform_buttons:
            name = "YouTube"
        previous_platform = getattr(self, "current_platform", "")
        self._platform_forced = manual
        self.current_platform = name
        self._refresh_platform_buttons()
        self.entry_url.configure(placeholder_text=f"Link do {name}…")
        if name != previous_platform and not self.settings.save({"platform": name, "download_dir": str(self.download_dir)}):
            self.log.warning("Não foi possível salvar a plataforma selecionada")

    def _enable_auto_platform(self) -> None:
        self._platform_forced = False
        self._detect_platform()
        self._set_status("Detecção automática de plataforma ativada.")

    def _detect_platform(self) -> None:
        if not self._platform_forced:
            detected = platform_from_url(self.entry_url.get().strip())
            if detected:
                self._select_platform(detected, manual=False)

    def _on_url_changed(self, _event: Any = None) -> None:
        self._detect_platform()
        if self._preview_after:
            self.after_cancel(self._preview_after)
        self._preview_after = self.after(700, self._request_preview)

    def _on_paste(self) -> None:
        self._detect_platform()
        self._request_preview()

    def _paste_url(self) -> None:
        try:
            self.entry_url.delete(0, "end")
            self.entry_url.insert(0, self.clipboard_get())
            self._on_paste()
        except Exception:
            self._set_status("Não foi possível ler a área de transferência.", error=True)

    def _request_preview(self) -> None:
        url = self.entry_url.get().strip()
        if not url or url == self._preview_url:
            return
        if not validate_url(url):
            self._set_status("Link inválido: cole uma URL que comece com http:// ou https://", error=True)
            return
        self._preview_url = url
        self.title_label.configure(text="⏳ Buscando informações…")
        self.details_label.configure(text="Isso pode levar alguns segundos.")
        self._preview_future = self._executor.submit(self._metadata_worker, url)

    def _metadata_worker(self, url: str) -> None:
        try:
            info = self.engine.metadata(url)
            image = self.engine.load_thumbnail(info["thumbnail"])
            self._events.put({"type": "preview", "url": url, "info": info, "image": image})
        except Exception as exc:
            self.log.exception("Falha ao obter metadados")
            self._events.put({"type": "preview_error", "url": url, "message": "Não foi possível ler este link. Verifique se ele é público e tente novamente."})

    def _choose_download_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=str(self.download_dir), title="Escolha a pasta de downloads")
        if chosen:
            try:
                self.download_dir = self._usable_download_dir(Path(chosen))
            except OSError:
                self._set_status("Não foi possível usar esta pasta. Escolha outra com permissão de escrita.", error=True)
                return
            self.gif_output_dir = self.download_dir
            saved = self.settings.save({"download_dir": str(self.download_dir)})
            message = f"Pasta de downloads: {self.download_dir}"
            self._set_status(message if saved else f"{message} (não foi possível salvar a preferência)", success=saved, error=not saved)

    def _usable_download_dir(self, requested: Path) -> Path:
        """Cria a pasta escolhida; em instalação protegida usa Downloads do usuário."""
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

    # ---------- downloads and queue ----------
    def _add_download(self) -> None:
        if self._gif_future and not self._gif_future.done():
            self._set_status("Aguarde a conversão de GIF terminar antes de iniciar downloads.", error=True)
            return
        if self._update_future and not self._update_future.done():
            self._set_status("Aguarde a atualização do yt-dlp terminar.", error=True)
            return
        # CTkEntry é uma linha só: aceitar links separados por espaço, vírgula
        # ou quebra de linha torna possível colar vários itens de uma vez.
        urls = [value.strip() for value in re.split(r"[\s,]+", self.entry_url.get()) if value.strip()]
        if not urls:
            self._set_status("Cole ao menos um link antes de baixar.", error=True)
            return
        invalid = [url for url in urls if not validate_url(url)]
        if invalid:
            self._set_status("Há um link inválido na fila.", error=True)
            return
        filename = self.filename_entry.get().strip()
        if len(urls) > 1:
            filename = ""  # um nome único seria ambíguo para vários links
        for url in urls:
            self._queue.append(DownloadRequest(url, self.download_dir, self.quality_combo.get(), filename, self.cookies_var.get()))
        self._update_queue_label()
        self.entry_url.delete(0, "end")
        self.filename_entry.delete(0, "end")
        self._start_next_download()

    def _start_next_download(self) -> None:
        if self._download_future and not self._download_future.done():
            return
        if not self._queue:
            self.download_button.configure(state="normal", text="BAIXAR AGORA", fg_color=theme_pair("download"))
            self.stop_button.configure(state="disabled")
            if not (self._gif_future and not self._gif_future.done()):
                self.gif_button.configure(state="normal")
            if not (self._update_future and not self._update_future.done()):
                self.update_button.configure(state="normal", text="🛠 Atualizar")
            self.engine.clear_cancellation()
            return
        request = self._queue.pop(0)
        self._update_queue_label()
        self.progress.set(0)
        # A fila continua recebendo links enquanto um item é processado.
        self.download_button.configure(state="normal", text="ADICIONAR À FILA", fg_color=theme_pair("download"))
        self.stop_button.configure(state="normal")
        self.gif_button.configure(state="disabled")
        self.update_button.configure(state="disabled")
        self._set_status("Preparando download…")
        self.engine.clear_cancellation()
        self._download_future = self._executor.submit(self._download_worker, request)

    def _download_worker(self, request: DownloadRequest) -> None:
        try:
            result = self.engine.download(request, self._events.put)
            self._events.put({"type": "download_done", "request": request, "result": result})
        except DownloadCancelled:
            self._events.put({"type": "download_cancelled"})
        except Exception as exc:
            self.log.exception("Download falhou")
            self._events.put({"type": "download_error", "message": self._friendly_error(exc)})

    def _cancel_download(self) -> None:
        if self._download_future and not self._download_future.done():
            self.engine.cancel()
            self.stop_button.configure(state="disabled")
            self._set_status("Cancelando download atual…")
        elif self._gif_future and not self._gif_future.done():
            self.engine.cancel()
            self.stop_button.configure(state="disabled")
            self._set_status("Cancelando conversão de GIF…")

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
        return "Não foi possível concluir o download. Verifique o link, sua conexão e app.log para detalhes."

    def _update_queue_label(self) -> None:
        self.queue_label.configure(text=f"Fila: {len(self._queue)} item(ns) restante(s)")

    # ---------- GIF ----------
    def _select_gif_source(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("Vídeos", "*.mp4 *.mkv *.avi *.mov *.webm")])
        if path:
            self.video_gif_path = Path(path)
            duration = self.engine.probe_video_duration(self.video_gif_path)
            self.video_gif_duration = duration
            self.gif_start = 0.0
            self.gif_end = round(min(5.0, duration), 1) if duration else 5.0
            label = short_text(self.video_gif_path.name, 46)
            if duration:
                label = f"{label} ({format_time_short(duration)})"
            self.gif_file_label.configure(text=label, text_color=theme_pair("text_strong"))
            self._update_gif_name()

    def _gif_options(self) -> None:
        dialog = ctk.CTkToplevel(self)
        dialog.title("Opções do GIF")
        dialog.geometry("460x455" if self.video_gif_duration else "460x365")
        dialog.minsize(420, 355)
        dialog.configure(fg_color=theme_pair("bg"))
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog, text="Opções do Criador de GIF", font=("Arial", 16, "bold"),
            text_color=theme_pair("text_strong"),
        ).pack(pady=(16, 8))

        quality_row = ctk.CTkFrame(dialog, fg_color="transparent")
        quality_row.pack(fill="x", padx=24, pady=(2, 8))
        ctk.CTkLabel(
            quality_row, text="Qualidade:", font=("Arial", 13, "bold"),
            text_color=theme_pair("text"),
        ).pack(side="left")
        quality = ctk.CTkComboBox(
            quality_row, values=list(GIF_QUALITY), width=150,
            fg_color=theme_pair("input_bg"), border_color=theme_pair("input_border"),
            button_color=theme_pair("accent"), button_hover_color=theme_pair("accent_hover"),
            dropdown_fg_color=theme_pair("surface"), dropdown_hover_color=theme_pair("secondary_hover"),
            dropdown_text_color=theme_pair("text"), text_color=theme_pair("text"),
        )
        quality.set(self.gif_quality)
        quality.pack(side="right")

        time_card = ctk.CTkFrame(
            dialog, fg_color=theme_pair("surface"), border_width=1,
            border_color=theme_pair("input_border"), corner_radius=8,
        )
        time_card.pack(fill="x", padx=20, pady=6)

        total_dur = self.video_gif_duration
        duration_text = (
            f"Faixa de tempo • Vídeo: {format_time_short(total_dur)} ({total_dur:.1f}s)"
            if total_dur
            else "Faixa de tempo (em segundos ou MM:SS)"
        )
        ctk.CTkLabel(
            time_card, text=duration_text, font=("Arial", 13, "bold"),
            text_color=theme_pair("text_strong"),
        ).pack(anchor="w", padx=14, pady=(10, 4))

        inputs_row = ctk.CTkFrame(time_card, fg_color="transparent")
        inputs_row.pack(fill="x", padx=14, pady=(2, 4))
        inputs_row.grid_columnconfigure(0, weight=1)
        inputs_row.grid_columnconfigure(1, weight=1)

        start_col = ctk.CTkFrame(inputs_row, fg_color="transparent")
        start_col.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ctk.CTkLabel(start_col, text="Início (ex.: 5 ou 0:05)", text_color=theme_pair("muted"), font=("Arial", 11)).pack(anchor="w")
        start_entry = ctk.CTkEntry(
            start_col, height=34, fg_color=theme_pair("input_bg"),
            border_color=theme_pair("input_border"), text_color=theme_pair("text_strong"),
        )
        start_entry.insert(0, format_time_short(self.gif_start))
        start_entry.pack(fill="x", pady=(2, 0))

        end_col = ctk.CTkFrame(inputs_row, fg_color="transparent")
        end_col.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        ctk.CTkLabel(end_col, text="Fim (ex.: 12 ou 0:12)", text_color=theme_pair("muted"), font=("Arial", 11)).pack(anchor="w")
        end_entry = ctk.CTkEntry(
            end_col, height=34, fg_color=theme_pair("input_bg"),
            border_color=theme_pair("input_border"), text_color=theme_pair("text_strong"),
        )
        end_entry.insert(0, format_time_short(self.gif_end))
        end_entry.pack(fill="x", pady=(2, 0))

        summary_label = ctk.CTkLabel(time_card, text="", font=("Arial", 12))
        summary_label.pack(anchor="w", padx=14, pady=(6, 10))

        syncing = {"active": False}
        start_slider: ctk.CTkSlider | None = None
        end_slider: ctk.CTkSlider | None = None

        def validate_times() -> tuple[float, float] | None:
            try:
                start_val = parse_time_seconds(start_entry.get())
                end_val = parse_time_seconds(end_entry.get())
            except ValueError as exc:
                summary_label.configure(text=str(exc), text_color=theme_pair("error_text"))
                return None
            if end_val <= start_val:
                summary_label.configure(text="O tempo final deve ser maior que o inicial.", text_color=theme_pair("error_text"))
                return None
            if total_dur is not None:
                if start_val >= total_dur:
                    summary_label.configure(text=f"O início ultrapassa a duração do vídeo ({format_time_short(total_dur)}).", text_color=theme_pair("error_text"))
                    return None
                if end_val > total_dur + 0.05:
                    summary_label.configure(text=f"O fim ultrapassa a duração do vídeo ({format_time_short(total_dur)}).", text_color=theme_pair("error_text"))
                    return None
                end_val = min(end_val, total_dur)
            span = end_val - start_val
            summary_label.configure(
                text=f"Trecho selecionado: {format_time_short(start_val)} → {format_time_short(end_val)} ({span:.1f}s)",
                text_color=theme_pair("success_text"),
            )
            return start_val, end_val

        def on_entry_change(_event: Any = None) -> None:
            if syncing["active"]:
                return
            parsed = validate_times()
            if parsed and total_dur and start_slider and end_slider:
                syncing["active"] = True
                start_slider.set(min(total_dur, max(0.0, parsed[0])))
                end_slider.set(min(total_dur, max(0.0, parsed[1])))
                syncing["active"] = False

        if total_dur and total_dur > 0.2:
            sliders = ctk.CTkFrame(time_card, fg_color="transparent")
            sliders.pack(fill="x", padx=14, pady=(0, 8), before=summary_label)

            def on_start_slide(val: float) -> None:
                if syncing["active"]:
                    return
                syncing["active"] = True
                clamped = round(min(val, max(0.0, total_dur - 0.1)), 1)
                start_entry.delete(0, "end")
                start_entry.insert(0, format_time_short(clamped))
                if end_slider is not None and clamped >= end_slider.get():
                    new_end = round(min(total_dur, clamped + 1.0), 1)
                    end_slider.set(new_end)
                    end_entry.delete(0, "end")
                    end_entry.insert(0, format_time_short(new_end))
                syncing["active"] = False
                validate_times()

            def on_end_slide(val: float) -> None:
                if syncing["active"]:
                    return
                syncing["active"] = True
                clamped = round(max(0.1, min(val, total_dur)), 1)
                end_entry.delete(0, "end")
                end_entry.insert(0, format_time_short(clamped))
                if start_slider is not None and clamped <= start_slider.get():
                    new_start = round(max(0.0, clamped - 1.0), 1)
                    start_slider.set(new_start)
                    start_entry.delete(0, "end")
                    start_entry.insert(0, format_time_short(new_start))
                syncing["active"] = False
                validate_times()

            ctk.CTkLabel(sliders, text="Ajustar início:", text_color=theme_pair("muted"), font=("Arial", 11)).pack(anchor="w")
            start_slider = ctk.CTkSlider(
                sliders, from_=0.0, to=total_dur, command=on_start_slide,
                fg_color=theme_pair("progress_bg"), progress_color=theme_pair("accent"),
                button_color=theme_pair("accent"), button_hover_color=theme_pair("accent_hover"),
            )
            start_slider.set(min(total_dur, max(0.0, self.gif_start)))
            start_slider.pack(fill="x", pady=(0, 6))

            ctk.CTkLabel(sliders, text="Ajustar fim:", text_color=theme_pair("muted"), font=("Arial", 11)).pack(anchor="w")
            end_slider = ctk.CTkSlider(
                sliders, from_=0.0, to=total_dur, command=on_end_slide,
                fg_color=theme_pair("progress_bg"), progress_color=theme_pair("accent"),
                button_color=theme_pair("accent"), button_hover_color=theme_pair("accent_hover"),
            )
            end_slider.set(min(total_dur, max(0.0, self.gif_end)))
            end_slider.pack(fill="x")

        start_entry.bind("<KeyRelease>", on_entry_change)
        end_entry.bind("<KeyRelease>", on_entry_change)
        validate_times()

        chosen_dir = {"path": self.gif_output_dir}
        folder_label = ctk.CTkLabel(dialog, text=f"Pasta: {short_text(str(self.gif_output_dir), 50)}", text_color=theme_pair("muted"))
        folder_label.pack(pady=(6, 2))

        def choose_folder() -> None:
            selected = filedialog.askdirectory(initialdir=str(chosen_dir["path"]), parent=dialog)
            if selected:
                chosen_dir["path"] = Path(selected)
                folder_label.configure(text=f"Pasta: {short_text(selected, 50)}")

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=24, pady=(8, 14))
        buttons.grid_columnconfigure(0, weight=1)
        buttons.grid_columnconfigure(1, weight=1)
        ctk.CTkButton(
            buttons, text="Escolher pasta",
            fg_color=theme_pair("secondary_btn"), hover_color=theme_pair("secondary_hover"),
            text_color=theme_pair("text"), border_width=1, border_color=theme_pair("input_border"),
            command=choose_folder,
        ).grid(row=0, column=0, padx=(0, 6), sticky="ew")

        def save() -> None:
            parsed = validate_times()
            if not parsed:
                return
            self.gif_start, self.gif_end = parsed
            self.gif_quality = quality.get()
            self.gif_output_dir = chosen_dir["path"]
            self._update_gif_name()
            dialog.destroy()

        ctk.CTkButton(
            buttons, text="SALVAR",
            fg_color=theme_pair("download"), hover_color=theme_pair("download_hover"),
            text_color="#FFFFFF", command=save,
        ).grid(row=0, column=1, padx=(6, 0), sticky="ew")

    def _gif_target(self) -> Path | None:
        return self.gif_output_dir / f"{self.video_gif_path.stem}_gif_{int(time.time())}.gif" if self.video_gif_path else None

    def _update_gif_name(self) -> None:
        if self.video_gif_path:
            span = max(0.0, self.gif_end - self.gif_start)
            range_info = f"{format_time_short(self.gif_start)}–{format_time_short(self.gif_end)} ({span:.1f}s) • {self.gif_quality}"
            preview = self.gif_output_dir / f"{self.video_gif_path.stem}_gif_{{data}}.gif"
            self.gif_name_label.configure(text=f"Trecho: {range_info} | {short_text(str(preview), 44)}")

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
        output = self._gif_target()
        assert output is not None
        fps, width = GIF_QUALITY[self.gif_quality]
        self.gif_button.configure(state="disabled", text="PROCESSANDO…")
        self.download_button.configure(state="disabled")
        self.update_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.engine.clear_cancellation()
        self._gif_future = self._executor.submit(self._gif_worker, self.video_gif_path, output, fps, width, self.gif_start, duration)

    def _gif_worker(self, source: Path, output: Path, fps: int, width: int, start: float, duration: float) -> None:
        try:
            result = self.engine.convert_gif(source, output, fps, width, start, duration, self._events.put)
            self._events.put({"type": "gif_done", "path": result})
        except DownloadCancelled:
            self._events.put({"type": "gif_cancelled"})
        except Exception as exc:
            self.log.exception("Conversão de GIF falhou")
            self._events.put({"type": "gif_error", "message": self._friendly_error(exc)})

    # ---------- update, history, and lifecycle ----------
    def _update_yt_dlp(self) -> None:
        if self._download_future and not self._download_future.done():
            self._set_status("A atualização não pode rodar durante um download.", error=True)
            return
        if self._gif_future and not self._gif_future.done():
            self._set_status("A atualização não pode rodar durante a conversão de GIF.", error=True)
            return
        self.update_button.configure(state="disabled", text="ATUALIZANDO…")
        self.download_button.configure(state="disabled")
        self.gif_button.configure(state="disabled")
        self._update_future = self._executor.submit(self._update_worker)

    def _update_worker(self) -> None:
        try:
            message = DownloaderEngine.update_yt_dlp(self._events.put)
            self._events.put({"type": "update_done", "message": message})
        except Exception as exc:
            self.log.exception("Atualização do yt-dlp falhou")
            self._events.put({"type": "update_error", "message": "Não foi possível atualizar o yt-dlp. Veja app.log para detalhes."})

    def _open_history(self) -> None:
        dialog = ctk.CTkToplevel(self)
        dialog.title("Histórico de downloads")
        dialog.geometry("650x480")
        dialog.minsize(540, 360)
        dialog.configure(fg_color=theme_pair("bg"))
        container = ctk.CTkScrollableFrame(dialog, fg_color=theme_pair("bg"))
        container.pack(fill="both", expand=True, padx=12, pady=12)
        entries = self.history.list()
        if not entries:
            ctk.CTkLabel(container, text="Ainda não há downloads no histórico.", text_color=theme_pair("muted")).pack(pady=30)
            return
        for item in entries:
            card = ctk.CTkFrame(
                container, fg_color=theme_pair("surface"), border_width=1,
                border_color=theme_pair("input_border"), corner_radius=8,
            )
            card.pack(fill="x", pady=4)
            ctk.CTkLabel(
                card, text=short_text(item.get("title", "Sem título"), 75),
                anchor="w", font=("Arial", 13, "bold"), text_color=theme_pair("text_strong"),
            ).pack(fill="x", padx=9, pady=(7, 0))
            ctk.CTkLabel(
                card, text=f"{item.get('date', '')}\n{short_text(item.get('path', ''), 78)}",
                anchor="w", justify="left", text_color=theme_pair("muted"),
            ).pack(fill="x", padx=9, pady=(2, 6))
            buttons = ctk.CTkFrame(card, fg_color="transparent")
            buttons.pack(fill="x", padx=7, pady=(0, 7))
            path = Path(item.get("path") or self.download_dir)
            ctk.CTkButton(
                buttons, text="Abrir pasta", width=94,
                fg_color=theme_pair("accent"), hover_color=theme_pair("accent_hover"),
                text_color="#FFFFFF",
                command=lambda p=path: self._open_folder(p.parent if p.suffix else p),
            ).pack(side="left")
            ctk.CTkButton(
                buttons, text="Copiar caminho", width=104,
                fg_color=theme_pair("secondary_btn"), hover_color=theme_pair("secondary_hover"),
                text_color=theme_pair("text"), border_width=1, border_color=theme_pair("input_border"),
                command=lambda p=path: self._copy_path(p),
            ).pack(side="left", padx=5)

    def _copy_path(self, path: Path) -> None:
        self.clipboard_clear()
        self.clipboard_append(str(path))
        self._set_status("Caminho copiado para a área de transferência.", success=True)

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

    def _set_ffmpeg_notice(self) -> None:
        if not self.engine.ffmpeg_path:
            self._set_status("FFmpeg não encontrado. Vídeo, MP3 e GIF exigem ffmpeg/bin/ffmpeg.exe ou FFmpeg no PATH.", error=True)

    def _theme_button_label(self) -> str:
        return "🌙 Escuro" if self.appearance == "Dark" else "☀ Claro"

    def _apply_theme(self) -> None:
        ctk.set_appearance_mode(self.appearance)
        self.configure(fg_color=theme_pair("bg"))
        self.theme_button.configure(text=self._theme_button_label())
        self._refresh_platform_buttons()
        self._refresh_status_color()
        self.gif_file_label.configure(
            text_color=theme_pair("text_strong") if self.video_gif_path else theme_pair("muted")
        )
        self.update_idletasks()

    def _toggle_theme(self) -> None:
        self.appearance = "Light" if self.appearance == "Dark" else "Dark"
        self._apply_theme()
        self.settings.save({"appearance": self.appearance})

    def _refresh_status_color(self) -> None:
        if self._status_kind == "error":
            color = theme_pair("error_text")
        elif self._status_kind == "success":
            color = theme_pair("success_text")
        else:
            color = theme_pair("text")
        self.status_label.configure(text_color=color)

    def _set_status(self, message: str, error: bool = False, success: bool = False) -> None:
        self._status_kind = "error" if error else "success" if success else "normal"
        self.status_label.configure(text=message)
        self._refresh_status_color()

    def _close_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.engine.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)
        self.destroy()

    # ---------- event bridge: runs only in the Tk thread ----------
    def _drain_events(self) -> None:
        if self._closing:
            return
        try:
            while True:
                self._handle_event(self._events.get_nowait())
        except queue.Empty:
            pass
        self.after(80, self._drain_events)

    def _handle_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "progress":
            self.progress.set(float(event.get("progress", 0)))
            self._set_status(str(event.get("text", "Baixando…")))
        elif event_type == "status":
            self._set_status(str(event.get("text", "")))
        elif event_type == "preview" and event["url"] == self.entry_url.get().strip():
            info = event["info"]
            views = info["view_count"]
            views_text = f"{int(views):,}".replace(",", ".") if isinstance(views, int) else "Não informado"
            self.title_label.configure(text=short_text(info["title"]))
            self.details_label.configure(text=f"Duração: {format_duration(info['duration'])}\nCanal: {short_text(info['uploader'], 45)} • Visualizações: {views_text}")
            image = event.get("image")
            if isinstance(image, Image.Image):
                image.thumbnail((160, 90))
                ctk_image = ctk.CTkImage(light_image=image, dark_image=image, size=(160, 90))
                self.thumb.configure(image=ctk_image, text="")
                self.thumb.image = ctk_image
            else:
                self.thumb.configure(image=None, text="Sem imagem")
            if not (self._download_future and not self._download_future.done()) and not (self._gif_future and not self._gif_future.done()):
                self._set_status("Pronto para baixar", success=True)
        elif event_type == "preview_error" and event["url"] == self.entry_url.get().strip():
            self._preview_url = ""  # Permite tentar o mesmo link novamente.
            self.title_label.configure(text="Não foi possível mostrar o preview.")
            self.details_label.configure(text="Confirme se o link está correto e é público.")
            self._set_status(event["message"], error=True)
        elif event_type == "download_done":
            result = event["result"]
            self.history.add(result["title"], event["request"].url, result["path"])
            self.progress.set(1)
            self._set_status("Download completo!", success=True)
            self._download_future = None
            self._start_next_download()
        elif event_type == "download_cancelled":
            self.progress.set(0)
            self._set_status("Download cancelado.", error=True)
            self._download_future = None
            self._start_next_download()
        elif event_type == "download_error":
            self.progress.set(0)
            self._set_status(event["message"], error=True)
            messagebox.showerror("Erro no download", event["message"], parent=self)
            self._download_future = None
            self._start_next_download()
        elif event_type == "gif_progress":
            self.progress.set(float(event.get("progress", 0)))
            self._set_status(str(event["text"]))
        elif event_type == "gif_done":
            self._gif_future = None
            self.gif_button.configure(state="normal", text="CONVERTER PARA GIF")
            self.download_button.configure(state="normal", text="BAIXAR AGORA", fg_color=theme_pair("download"))
            self.update_button.configure(state="normal", text="🛠 Atualizar")
            self.stop_button.configure(state="disabled")
            self.progress.set(1)
            self._set_status(f"GIF salvo em {event['path'].name}", success=True)
            messagebox.showinfo("GIF criado", f"GIF salvo em:\n{event['path']}", parent=self)
        elif event_type == "gif_error":
            self._gif_future = None
            self.gif_button.configure(state="normal", text="CONVERTER PARA GIF")
            self.download_button.configure(state="normal", text="BAIXAR AGORA", fg_color=theme_pair("download"))
            self.update_button.configure(state="normal", text="🛠 Atualizar")
            self.stop_button.configure(state="disabled")
            self._set_status(event["message"], error=True)
            messagebox.showerror("Erro na conversão", event["message"], parent=self)
        elif event_type == "gif_cancelled":
            self._gif_future = None
            self.gif_button.configure(state="normal", text="CONVERTER PARA GIF")
            self.download_button.configure(state="normal", text="BAIXAR AGORA", fg_color=theme_pair("download"))
            self.update_button.configure(state="normal", text="🛠 Atualizar")
            self.stop_button.configure(state="disabled")
            self.progress.set(0)
            self._set_status("Conversão de GIF cancelada.", error=True)
        elif event_type == "update_done":
            self._update_future = None
            self.update_button.configure(state="normal", text="🛠 Atualizar")
            self.download_button.configure(state="normal", text="BAIXAR AGORA", fg_color=theme_pair("download"))
            self.gif_button.configure(state="normal")
            self._set_status(event["message"], success=True)
            messagebox.showinfo("Atualização", event["message"], parent=self)
        elif event_type == "update_error":
            self._update_future = None
            self.update_button.configure(state="normal", text="🛠 Atualizar")
            self.download_button.configure(state="normal", text="BAIXAR AGORA", fg_color=theme_pair("download"))
            self.gif_button.configure(state="normal")
            self._set_status(event["message"], error=True)
            messagebox.showerror("Atualização", event["message"], parent=self)


if __name__ == "__main__":
    DownloaderApp().mainloop()
