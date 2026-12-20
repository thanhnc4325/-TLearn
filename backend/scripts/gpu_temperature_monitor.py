"""Read-only GPU temperature monitor for the Windows/Linux HOST (standard library only). The TLearn containers cannot run nvidia-smi; they ask this process instead (app/services/ai/gpu_guard.py).

    python backend/scripts/gpu_temperature_monitor.py            # http://127.0.0.1:11435/

Listens on 127.0.0.1 only, changes nothing on the GPU, stores nothing. Any failure to read the sensor is a 503, never an old or invented value."""
import json
import math
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 11435
_lock, _last = threading.Lock(), {"at": 0.0, "temp": None}
PLAUSIBLE_C = range(1, 121)      # same window as app/services/ai/gpu_guard.py: anything else is a broken sensor, not a temperature


def parse_temperature(out: str) -> int | None:
    """nvidia-smi output -> hottest card in whole degrees, or None (fail closed). Newer drivers print decimals ("45.40"); a decimal is rounded UP so the 80/83 C limits are never reached
    late. Any line that is not a finite, plausible number makes the whole reading None: one unreadable card is an unknown temperature, never a skipped one."""
    values = []
    for token in out.split():
        try:
            value = float(token)
        except ValueError:
            return None
        if not math.isfinite(value):
            return None
        value = math.ceil(value)
        if value not in PLAUSIBLE_C:
            return None
        values.append(value)
    return max(values) if values else None


def read_temperature() -> int | None:
    with _lock:
        if time.monotonic() - _last["at"] > 0.8 or _last["temp"] is None:
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                out = subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, check=True, creationflags=flags).stdout
                _last["temp"] = parse_temperature(out)
            except (OSError, ValueError, subprocess.SubprocessError):
                _last["temp"] = None
            _last["at"] = time.monotonic()
        return _last["temp"]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        temp = read_temperature()
        body = json.dumps({"temperatureC": temp}).encode()
        self.send_response(200 if temp is not None else 503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False      # on Windows a second monitor could otherwise share the port: starting it twice must fail visibly


if __name__ == "__main__":
    server = Server(("127.0.0.1", PORT), Handler)
    print(f"GPU temperature monitor on http://127.0.0.1:{PORT}/ (now {read_temperature()} C)", flush=True)
    server.serve_forever()
