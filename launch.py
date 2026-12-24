"""SupportIQ для Windows x64 без Docker. Рабочая БД хранится между запусками."""

import hashlib
import os
import secrets
import subprocess
import sys
from pathlib import Path

from qwen_runtime import URL, assistant


def storage_paths(root: Path, local_appdata: Path) -> tuple[Path, Path]:
    """Каталог зависимостей и отдельный каталог состояния для этой копии проекта."""
    if str(root).isascii():
        local = root / ".local" / "demo"
        return local, local

    # initdb MinGW не поддерживает некоторые пути в кириллице.
    # В старом общем каталоге могут остаться данные другой копии проекта.
    shared = local_appdata / "SupportIQ"
    key = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:16]
    return shared, shared / "instances" / key


ROOT = Path(__file__).resolve().parent
RUNTIME_HOME, HOME = storage_paths(ROOT, Path(os.environ.get("LOCALAPPDATA", Path.home())))
ENV = RUNTIME_HOME / "runtime"
PYTHON = ENV / "Scripts" / "python.exe"
BIN = ENV / "Lib" / "site-packages" / "pgserver" / "pginstall" / "bin"
PORT = os.environ.get("SUPPORTIQ_DB_PORT", "55438")


def run(*args):
    subprocess.run(args, check=True)


def install():
    RUNTIME_HOME.mkdir(parents=True, exist_ok=True)
    spec = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    marker = RUNTIME_HOME / "installed.txt"
    if (
        marker.is_file()
        and PYTHON.exists()
        and (BIN / "postgres.exe").exists()
        and marker.read_text(encoding="utf-8") == spec
    ):
        return
    print("Подготовка Python 3.12 и PostgreSQL. Первый запуск требует интернета.", flush=True)
    uv = RUNTIME_HOME / "bootstrap" / "Scripts" / "uv.exe"
    if not uv.exists():
        run(sys.executable, "-m", "venv", RUNTIME_HOME / "bootstrap")
        run(uv.with_name("python.exe"), "-m", "pip", "install", "uv==0.14.0")
    os.environ.update(
        UV_PYTHON_INSTALL_DIR=str(RUNTIME_HOME / "python"), UV_CACHE_DIR=str(RUNTIME_HOME / "cache")
    )
    if not PYTHON.exists():
        run(uv, "venv", "--python", "3.12", ENV)
    run(uv, "pip", "install", "--python", PYTHON, "-r", "requirements.txt", "pgserver==0.1.4")
    marker.write_text(spec, encoding="utf-8")


def test_suite():
    # Только в приватном кластере этого запуска. Рабочая БД называется postgres.
    env_url = f"postgresql+psycopg://support@127.0.0.1:{PORT}/supportiq_test"
    os.environ["TEST_DATABASE_URL"] = env_url
    exists = subprocess.check_output(
        [
            BIN / "psql.exe",
            "-h",
            "127.0.0.1",
            "-p",
            PORT,
            "-U",
            "support",
            "-d",
            "postgres",
            "-Atc",
            "select 1 from pg_database where datname='supportiq_test'",
        ]
    )
    if not exists.strip():
        run(BIN / "createdb.exe", "-h", "127.0.0.1", "-p", PORT, "-U", "support", "supportiq_test")
    if "--browser" in sys.argv:
        run(PYTHON, "tests/browser.py")
    else:
        run(PYTHON, "-m", "ruff", "check", ".")
        run(PYTHON, "-m", "ruff", "format", "--check", ".")
        run(PYTHON, "-m", "pytest")


def serve(mode):
    HOME.mkdir(parents=True, exist_ok=True)
    data = HOME / "db"
    secret = HOME / "password"
    if not (data / "PG_VERSION").exists():
        secret.write_text(secrets.token_hex(24), encoding="ascii")
        run(
            BIN / "initdb.exe",
            "-D",
            data,
            "-U",
            "support",
            "--locale=C",
            "-E",
            "UTF8",
            "-A",
            "scram-sha-256",
            "--pwfile",
            secret,
        )
    os.environ.update(
        PGPASSWORD=secret.read_text(encoding="ascii").strip(),
        DATABASE_URL=f"postgresql+psycopg://support@127.0.0.1:{PORT}/postgres",
        AI_MODE=mode,
        AI_STRATEGY="rag",
        OLLAMA_URL=URL,
        DEMO_ADMIN="true",
        OPENAI_API_KEY="",
    )
    ctl = BIN / "pg_ctl.exe"
    run(
        ctl,
        "-D",
        data,
        "-l",
        HOME / "postgres.log",
        "-o",
        f"-h 127.0.0.1 -p {PORT} -c shared_buffers=32MB",
        "-w",
        "start",
    )
    try:
        if "--test" in sys.argv or "--browser" in sys.argv:
            test_suite()
            return
        run(PYTHON, "-m", "alembic", "upgrade", "head")
        if "--audit-qwen" in sys.argv:
            run(PYTHON, "-m", "app.cli", "index")
            run(PYTHON, "-m", "app.cli", "audit-qwen")
            return
        run(PYTHON, "-m", "app.cli", "seed")
        if "--check" in sys.argv:
            run(PYTHON, "-m", "alembic", "check")
            run(PYTHON, "-c", "from app.services.tickets import card; print(card(1042)['id'])")
        elif "--eval" in sys.argv:
            run(PYTHON, "-m", "app.cli", "eval", "--mode", "demo", "--strategies", "baseline,rag")
        elif "--check-qwen" in sys.argv:
            run(PYTHON, "-m", "app.cli", "check-qwen")
        else:
            print(f"SupportIQ · {mode} · http://127.0.0.1:8000/ · Ctrl+C для остановки", flush=True)
            run(
                PYTHON,
                "-m",
                "app.desktop",
                HOME,
            )
    except KeyboardInterrupt:
        pass
    finally:
        run(ctl, "-D", data, "-m", "fast", "-w", "stop")


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Используйте Docker Compose на Linux")
    os.chdir(ROOT)
    if "--stop" in sys.argv:
        if HOME.exists():
            (HOME / "stop.request").touch()
        raise SystemExit(0)
    if "--setup-qwen" in sys.argv:
        with assistant(setup=True):
            print("Qwen 2.5 7B готова. Запустите Start-SupportIQ.cmd.")
        raise SystemExit(0)
    install()
    if any(flag in sys.argv for flag in ("--demo", "--test", "--browser", "--check", "--eval")):
        serve("demo")
    else:
        required = any(flag in sys.argv for flag in ("--local", "--check-qwen", "--audit-qwen"))
        with assistant(required=required) as available:
            if not available:
                print(
                    "Qwen не обнаружена. Включены правила и поиск. Установка через Setup-Qwen.cmd."
                )
            serve("local" if available else "demo")
