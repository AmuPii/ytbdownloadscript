import PyInstaller.__main__

# Configurações
arquivo_principal = "youtube_downloader_window.py"
nome_app = "DownloaderHerickao"

print(">>> Iniciando a compilação (PySide6)...")
print(">>> Isso vai incluir PySide6, QtSvg, yt-dlp e FFmpeg.")

comandos = [
    arquivo_principal,
    f"--name={nome_app}",
    "--onefile",
    "--noconsole",
    "--windowed",
    "--clean",
    "--noupx",
    # Garante suporte a ícones vetoriais SVG (PySide6.QtSvg)
    "--hidden-import=PySide6.QtSvg",
    # Força o PyInstaller a pegar todos os extratores do yt-dlp
    "--collect-all=yt_dlp",
    # Inclui FFmpeg/FFprobe no executável onefile
    "--add-data=ffmpeg;ffmpeg",
    # Evita empacotar módulos pesados não utilizados do Qt
    "--exclude-module=PySide6.QtWebEngineWidgets",
    "--exclude-module=PySide6.QtWebEngineCore",
    "--exclude-module=PySide6.QtWebEngineQuick",
    "--exclude-module=PySide6.Qt3DCore",
    "--exclude-module=PySide6.Qt3DRender",
    "--exclude-module=PySide6.QtQuick",
    "--exclude-module=PySide6.QtQml",
    "--exclude-module=PySide6.QtPdf",
    "--exclude-module=tkinter",
]

PyInstaller.__main__.run(comandos)

print("\n>>> SUCESSO! Verifique a pasta 'dist'.")
