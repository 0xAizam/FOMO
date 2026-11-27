"""Token Radar desktop app.

One double-click does everything: starts the local API and the background worker
(hidden, no console windows), then opens the dashboard in its own native window.
Closing the window stops what this app started, unless KEEP_RUNNING_IN_BACKGROUND=true.

Run:  python scripts/app.py            (or double-click run.bat / the desktop shortcut)
      python scripts/app.py --check    (start services, verify, stop - no window)
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

HOST, PORT = "127.0.0.1", 8000
URL = f"http://{HOST}:{PORT}/ui"
LOGS = ROOT / "logs"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def api_up(timeout: float = 1.5) -> bool:
    try:
        with urlopen(f"http://{HOST}:{PORT}/health", timeout=timeout) as response:
            return response.status == 200
    except Exception:
        return False


def venv_python() -> str:
    """Console python.exe next to the (possibly windowless) interpreter."""
    candidate = Path(sys.executable).with_name("python.exe")
    return str(candidate if candidate.exists() else sys.executable)


def spawn(name: str, args: list[str]) -> subprocess.Popen:
    LOGS.mkdir(exist_ok=True)
    log = open(LOGS / f"{name}.log", "ab")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    return subprocess.Popen(
        [venv_python(), *args], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
    )


def stop(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    if os.name == "nt":  # kill the whole tree (uvicorn / node children)
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        process.terminate()


class Services:
    def __init__(self) -> None:
        self.api: subprocess.Popen | None = None
        self.worker: subprocess.Popen | None = None

    def start(self) -> bool:
        if not api_up():
            self.api = spawn("api", ["-m", "uvicorn", "app.api.main:app", "--host", HOST, "--port", str(PORT)])
        # The worker takes a single-instance lock itself, so a second copy exits at once.
        self.worker = spawn("worker", ["scripts/run_worker.py"])
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if api_up():
                return True
            if self.api is not None and self.api.poll() is not None:
                return False
            time.sleep(0.5)
        return False

    def stop(self) -> None:
        stop(self.worker)
        stop(self.api)


def keep_running() -> bool:
    try:
        from app.config.settings import get_settings

        return bool(get_settings().keep_running_in_background)
    except Exception:
        return False


def open_window(services: Services) -> None:
    try:
        import webview
    except ImportError:
        return fallback_window(services)
    window = webview.create_window(
        "Token Radar", URL, width=1440, height=900, min_size=(980, 600), background_color="#0b0e14",
    )
    _ = window
    try:
        webview.start()
    except Exception:  # no WebView2 runtime etc.
        return fallback_window(services)


def fallback_window(services: Services) -> None:
    """Tiny control window + the default browser, if the native web view is unavailable."""
    import tkinter as tk

    webbrowser.open(URL)
    root = tk.Tk()
    root.title("Token Radar")
    root.geometry("320x150")
    root.configure(bg="#0b0e14")
    tk.Label(root, text="Token Radar is running", fg="#e6eaf2", bg="#0b0e14", font=("Segoe UI", 12, "bold")).pack(pady=(18, 4))
    tk.Label(root, text=URL, fg="#8b95a9", bg="#0b0e14").pack()
    row = tk.Frame(root, bg="#0b0e14")
    row.pack(pady=16)
    tk.Button(row, text="Open dashboard", command=lambda: webbrowser.open(URL)).pack(side="left", padx=6)
    tk.Button(row, text="Quit", command=root.destroy).pack(side="left", padx=6)
    root.mainloop()


def error_box(message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Token Radar", message)
        root.destroy()
    except Exception:
        print(message, file=sys.stderr)


def main() -> int:
    services = Services()
    if not services.start():
        services.stop()
        error_box(f"Could not start the local server on port {PORT}.\nSee logs\\api.log for details.")
        return 1
    if "--check" in sys.argv:
        print("API up; worker pid", services.worker.pid if services.worker else None)
        time.sleep(3)
        alive = services.worker is not None and services.worker.poll() is None
        print("worker running:", alive)
        services.stop()
        return 0
    try:
        open_window(services)
    finally:
        if not keep_running():
            threading.Thread(target=services.stop).start()
            time.sleep(1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
