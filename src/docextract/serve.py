"""Run the API and the review UI in one container: `docextract-serve`.

For hosts that give one web port per service (Render free tier). The review UI listens on
$PORT, open to the internet; the API listens on 127.0.0.1 only and is reached by the UI inside
the container. A client install uses docker-compose.yml instead (two containers + Caddy).

If either process stops, the other is stopped too and the container exits with an error,
so the host restarts it instead of serving a UI with no API behind it.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

API_PORT = "8000"


def main() -> None:
    port = os.getenv("PORT", "8501")
    os.environ["DOCEXTRACT_API_URL"] = f"http://127.0.0.1:{API_PORT}"
    api = [sys.executable, "-m", "uvicorn", "docextract.api:app", "--host", "127.0.0.1", "--port", API_PORT]
    ui = [sys.executable, "-m", "streamlit", "run", str(Path(__file__).with_name("ui.py")),
          "--server.address=0.0.0.0", f"--server.port={port}", "--server.headless=true",
          "--browser.gatherUsageStats=false"]
    procs = [subprocess.Popen(api), subprocess.Popen(ui)]
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # host shutdown: stop both cleanly (finally below)
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    sys.exit(1)  # reached only when a child process stopped by itself


if __name__ == "__main__":
    main()
