"""Остановка локального запуска без HTTP-метода и поиска чужих процессов."""

import sys
import threading
from pathlib import Path

import uvicorn


def serve(home: Path):
    flag = home / "stop.request"
    flag.unlink(missing_ok=True)
    config = uvicorn.Config("app.main:app", host="127.0.0.1", port=8000, access_log=False)
    server = uvicorn.Server(config)
    done = threading.Event()

    def watch():
        while not done.wait(0.5):
            if flag.exists():
                server.should_exit = True
                return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        server.run()
    finally:
        done.set()
        thread.join()


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
