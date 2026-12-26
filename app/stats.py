"""Uso de la PC en vivo: procesador, memoria, placa de video y discos."""
from __future__ import annotations

import subprocess
import threading
import time

import psutil

_lock = threading.Lock()
_last: dict = {}
_before: tuple[float, int, int] | None = None


def _gpu() -> dict | None:
    try:
        done = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        use, used, total = (float(x) for x in done.stdout.splitlines()[0].split(","))
        return {"percent": use, "used": round(used / 1024, 1), "total": round(total / 1024, 1)}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None  # sin placa NVIDIA


def read(every: float = 1.5) -> dict:
    """Mide como mucho una vez cada `every` segundos, aunque haya varias pestañas abiertas."""
    global _last, _before
    with _lock:
        now = time.monotonic()
        if _last and _before and now - _before[0] < every:
            return _last
        memory, disk = psutil.virtual_memory(), psutil.disk_io_counters()
        done = (now, disk.read_bytes, disk.write_bytes) if disk else (now, 0, 0)
        span = now - _before[0] if _before else 0
        _last = {
            "cpu": psutil.cpu_percent(),
            "ram": {"percent": memory.percent, "used": round((memory.total - memory.available) / 2**30, 1),
                    "total": round(memory.total / 2**30, 1)},
            "gpu": _gpu(),
            "disk": {"read": round((done[1] - _before[1]) / span / 1e6, 1),
                     "write": round((done[2] - _before[2]) / span / 1e6, 1)} if span else {"read": 0, "write": 0},
        }
        _before = done
        return _last
