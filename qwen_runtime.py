"""Запуск локальной Ollama для Windows. Скачивание — только при явной установке."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

MODEL = "qwen2.5:7b"
URL = "http://127.0.0.1:11434"
ARCHIVE = "ollama-windows-amd64.zip"
RELEASE = f"https://github.com/ollama/ollama/releases/download/v0.40.25/{ARCHIVE}"
CHECKSUM = "200af8fb0c11526e1f35fff6302edd18908e571da77d30a228eeed49a73b0ec1"
SIZE = 1_808_745_969


def installed_models() -> set[str] | None:
    # Не отправляем запросы к локальному процессу через системный прокси.
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with client.open(URL + "/api/tags", timeout=2) as response:
            data = json.loads(response.read(2_000_000))
        return {model["name"] for model in data["models"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def portable() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "SupportIQ" / "ollama"


def verified(archive: Path) -> bool:
    digest = hashlib.sha256()
    with archive.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() == CHECKSUM


def install_ollama() -> Path:
    folder = portable()
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / ARCHIVE
    for attempt in range(2):
        size = archive.stat().st_size if archive.exists() else 0
        if size < SIZE:
            print("Загрузка портативной Ollama. Можно прервать и продолжить позднее.", flush=True)
            resume = ["-C", "-"] if size else []
            subprocess.run(
                ["curl.exe", "-fL", "--retry", "3", *resume, "-o", str(archive), RELEASE],
                check=True,
            )
        if verified(archive):
            break
        # Резервируем свободное имя, чтобы не затереть предыдущие повреждённые копии.
        with tempfile.NamedTemporaryFile(
            dir=folder, prefix=f"{ARCHIVE}.corrupt-", delete=False
        ) as backup:
            damaged = Path(backup.name)
        archive.replace(damaged)
        if attempt:
            raise SystemExit(f"SHA-256 снова не совпал. Повреждённый архив сохранён в {damaged}.")
        print(f"Повреждённый архив сохранён в {damaged}. Скачиваю заново.", flush=True)
    with ZipFile(archive) as release:
        release.extractall(folder)
    return folder / "ollama.exe"


@contextmanager
def assistant(*, setup=False, required=False):
    """Уже запущенная пользователем Ollama продолжит работать после выхода."""
    server = None
    models = installed_models()
    binary = shutil.which("ollama.exe")
    if not binary and (portable() / "ollama.exe").is_file():
        binary = str(portable() / "ollama.exe")
    if not binary and setup and (models is None or MODEL not in models):
        binary = str(install_ollama())
    env = dict(os.environ, OLLAMA_HOST=URL, OLLAMA_NO_CLOUD="1")
    try:
        if models is None and binary:
            server = subprocess.Popen(
                [binary, "serve"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            for _ in range(50):
                models = installed_models()
                if models is not None or server.poll() is not None:
                    break
                time.sleep(0.25)
        if setup and models is not None and MODEL not in models:
            print("Загрузка Qwen 2.5 7B в хранилище Ollama.", flush=True)
            subprocess.run([binary, "pull", MODEL], env=env, check=True)
            models = installed_models()
        available = models is not None and MODEL in models
        if not available and (setup or required):
            raise SystemExit("Qwen недоступна. Проверьте Ollama и запустите Setup-Qwen.cmd.")
        yield available
    finally:
        if server and server.poll() is None:
            server.terminate()
            server.wait(timeout=15)
