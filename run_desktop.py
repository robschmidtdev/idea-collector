import argparse
import os
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import django
from django.core.management import call_command


HOST = os.getenv("IDEACOLLECTOR_HOST", "127.0.0.1")
LOAD_HOST = "127.0.0.1" if HOST in ("0.0.0.0", "::") else HOST
PORT = int(os.getenv("IDEACOLLECTOR_PORT", "8000"))
URL = f"http://{LOAD_HOST}:{PORT}"


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def get_base_dir():
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def get_icon_path(base_dir):
    if is_frozen():
        icon_path = base_dir / "main" / "static" / "main" / "favicon.ico"
    else:
        icon_path = base_dir / "idea_collector" / "main" / "static" / "main" / "favicon.ico"
    return icon_path if icon_path.is_file() else None


class _Tee:
    def __init__(self, stream, log_file):
        self.stream = stream
        self.log_file = log_file

    def write(self, data):
        if self.stream is not None:
            self.stream.write(data)
        try:
            self.log_file.write(data)
            self.log_file.flush()
        except Exception:
            pass

    def flush(self):
        if self.stream is not None:
            try:
                self.stream.flush()
            except Exception:
                pass
        try:
            self.log_file.flush()
        except Exception:
            pass

    def isatty(self):
        return False


def setup_logging():
    if not is_frozen():
        return
    try:
        from idea_collector import storage_config

        log_dir = storage_config.get_data_dir()
    except Exception:
        return
    try:
        log_file = open(log_dir / "app.log", "a", encoding="utf-8", buffering=1)
    except Exception:
        return
    sys.stdout = _Tee(sys.stdout, log_file)
    sys.stderr = _Tee(sys.stderr, log_file)


def wait_for_server(host, port, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            try:
                sock.connect((host, port))
                return True
            except OSError:
                time.sleep(0.2)
    return False


def wait_for_http(url, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False


def is_server_running(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            body = response.read(65536).decode("utf-8", errors="ignore").lower()
            return response.status == 200 and "favicon.svg" in body
    except Exception:
        return False


def start_django(base_dir):
    if is_frozen():
        sys.path.insert(0, str(base_dir))
    else:
        app_dir = base_dir / "idea_collector"
        os.chdir(app_dir)
        sys.path.insert(0, str(app_dir))

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "idea_collector.settings")
    django.setup()
    call_command("migrate", interactive=False, verbosity=1)


def start_server():
    errors = []

    def target():
        try:
            call_command("runserver", f"{HOST}:{PORT}", "--noreload")
        except BaseException as exc:
            errors.append(exc)
            traceback.print_exc()

    server = threading.Thread(target=target, daemon=True)
    server.start()
    return server, errors


def run_self_test():
    checks = [
        f"{URL}/",
        f"{URL}/static/main/vendor/bootstrap/bootstrap.min.css",
        f"{URL}/static/django_ckeditor_5/dist/bundle.js",
    ]
    for url in checks:
        if not wait_for_http(url):
            print(f"Self-test failed: {url} is not reachable", file=sys.stderr)
            return 1
        print(f"OK: {url}")
    print("Self-test passed")
    return 0


def serve_forever(url):
    print(f"Server running at {url}. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


def serve_in_browser(url):
    try:
        opened = webbrowser.open(url)
    except Exception:
        opened = False
    if not opened:
        print(f"Could not open a browser automatically. Open {url} manually.")
    return serve_forever(url)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Idea Collector desktop application")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="start the local server, check the bundled app and exit",
    )
    parser.add_argument(
        "--no-window",
        action="store_true",
        help="run the local server without opening a desktop window",
    )
    args = parser.parse_args(argv)

    setup_logging()

    base_dir = get_base_dir()
    icon_path = get_icon_path(base_dir)

    if not args.self_test and is_server_running(URL):
        if args.no_window:
            print(f"Server is already running at {URL}")
            return 0
        if sys.platform.startswith("linux"):
            try:
                webbrowser.open(URL)
            except Exception:
                print(f"Open {URL} in your browser.")
            return 0
    else:
        start_django(base_dir)
        server, server_errors = start_server()

        if args.self_test:
            return run_self_test()

        startup_timeout = int(os.getenv("IDEACOLLECTOR_STARTUP_TIMEOUT", "30"))
        if not wait_for_server(LOAD_HOST, PORT, timeout=startup_timeout):
            print(f"Could not start server at {URL}")
            for exc in server_errors:
                print(f"Server thread error: {exc!r}", file=sys.stderr)
            return 1

        if args.no_window:
            return serve_forever(URL)

        if sys.platform.startswith("linux"):
            return serve_in_browser(URL)

    import webview

    try:
        webview.create_window("Idea Collector", URL, width=1200, height=800)
        webview.start(icon=str(icon_path) if icon_path else None)
    except webview.WebViewException as exc:
        print(f"Could not open the desktop window: {exc}", file=sys.stderr)
        print(f"The app stays available in a browser at {URL}", file=sys.stderr)
        return serve_in_browser(URL)
    return 0


if __name__ == "__main__":
    exit_code = main()
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            try:
                stream.flush()
            except Exception:
                pass
    os._exit(exit_code)
