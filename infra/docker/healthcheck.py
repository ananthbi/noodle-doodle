"""Container HEALTHCHECK probe for the Python services (slim images ship no curl).

Exits 0 when GET http://127.0.0.1:$PORT$HEALTH_PATH returns 2xx, else 1. Stdlib only.
"""

from __future__ import annotations

import http.client
import os
import sys


def main() -> int:
    port = int(os.environ.get("PORT", "8000"))
    path = os.environ.get("HEALTH_PATH", "/healthz")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", path)
        status = conn.getresponse().status
    except OSError:
        return 1
    finally:
        conn.close()
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
