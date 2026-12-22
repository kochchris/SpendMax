"""`python -m spendmax`: start the local web app and open it in your browser."""

import sys
import threading
import webbrowser


def main() -> None:
    from spendmax import web

    port = 8000
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    if "--no-browser" in sys.argv:
        sys.argv.remove("--no-browser")
    else:
        threading.Timer(1.5, webbrowser.open, args=[f"http://127.0.0.1:{port}/"]).start()
    web.main()


if __name__ == "__main__":
    main()
