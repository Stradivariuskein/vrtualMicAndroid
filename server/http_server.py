"""
Tiny HTTP server that serves the connect page and the APK over the LAN.

The phone scans the QR code (which points to ``http://{lan_ip}:8080/``),
opens the page, and downloads the APK directly from the PC — no internet needed.
"""

import logging
import mimetypes
import os
import socket
import threading
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_HTTP_PORT: int = 8080
DEFAULT_APK_DIR: Path = Path.home() / ".virtualmic" / "apk"
DEFAULT_APK_PATH: Path = DEFAULT_APK_DIR / "virtualmic.apk"

# Inline mobile-friendly HTML served at ``/``.
# The string is built at startup so the LAN URL can be injected.
_CONNECT_HTML_TEMPLATE: str = """\
<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>VirtualMic — Descargar APK</title>
<style>
    * {{ margin: 0; padding: 0; box-sizing: border-box; }}
    body {{
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
        background: #1a1a2e; color: #e0e0e0;
        min-height: 100vh;
        display: flex; flex-direction: column; align-items: center;
        padding: 1.5rem;
    }}
    .container {{ max-width: 480px; width: 100%; }}
    .header {{ text-align: center; margin-bottom: 1.5rem; }}
    .header h1 {{ font-size: 1.6rem; color: #7c3aed; }}
    .header p {{ color: #a0a0b0; font-size: 0.9rem; margin-top: 0.25rem; }}
    .card {{
        background: #16213e; border: 1px solid #2a2a4a;
        border-radius: 10px; padding: 1.5rem; margin-bottom: 1rem;
        text-align: center;
    }}
    .btn {{
        display: inline-block;
        background: #7c3aed; color: white;
        padding: 0.9rem 2rem;
        border-radius: 8px; text-decoration: none;
        font-size: 1.1rem; font-weight: bold;
        margin: 1rem 0;
        transition: background 0.2s;
    }}
    .btn:hover {{ background: #6d28d9; }}
    .btn-secondary {{
        background: #2a2a4a; color: #c0c0d0;
        font-size: 0.9rem; padding: 0.6rem 1.2rem;
    }}
    .btn-secondary:hover {{ background: #3a3a5a; }}
    .info {{ font-size: 0.85rem; color: #888; margin-top: 0.5rem; }}
    .instructions {{
        background: #16213e; border: 1px solid #2a2a4a;
        border-radius: 8px; padding: 1.2rem;
    }}
    .instructions h2 {{ color: #7c3aed; font-size: 1rem; margin-bottom: 0.75rem; }}
    .instructions ol {{ padding-left: 1.2rem; font-size: 0.9rem; }}
    .instructions li {{ margin-bottom: 0.5rem; line-height: 1.4; }}
    .note {{
        background: #2a1a3e; border-left: 3px solid #7c3aed;
        padding: 0.5rem 0.75rem; margin-top: 0.75rem;
        font-size: 0.8rem; border-radius: 0 4px 4px 0;
    }}
    .footer {{ margin-top: 1.5rem; text-align: center; color: #555; font-size: 0.75rem; }}
</style>
</head>
<body>
<div class="container">
    <div class="header">
        <h1>🎤 VirtualMic</h1>
        <p>Servidor: {hostname}</p>
    </div>

    <div class="card">
        <p style="margin-bottom:0.5rem">Descargá la app para Android:</p>
        <a class="btn" href="/virtualmic.apk" download>⬇ Descargar APK</a>
        <p class="info">{apk_size}</p>
    </div>

    <div class="instructions">
        <h2>📱 Después de descargar:</h2>
        <ol>
            <li><strong>Permití orígenes desconocidos</strong><br>
            <small>Ajustes → Seguridad → Instalar apps desconocidas</small></li>
            <li><strong>Abrí la APK descargada</strong> e instalala</li>
            <li><strong>Abrí VirtualMic</strong> y tocá <em>Conectar</em></li>
        </ol>
        <div class="note">
            <strong>⚠️ Importante:</strong> El teléfono y la PC deben estar en
            la misma red WiFi. Si no funciona, verificá que no haya un firewall
            bloqueando el puerto 8080.
        </div>
    </div>

    <div class="footer">
        VirtualMic — Open Source (MIT) — Sin telemetría
    </div>
</div>
</body>
</html>"""


def _get_apk_size(path: Path) -> str:
    """Return a human-readable APK size or a placeholder message."""
    try:
        size = path.stat().st_size
        if size > 1_000_000:
            return f"{size / 1_000_000:.1f} MB"
        return f"{size / 1000:.0f} KB"
    except FileNotFoundError:
        return "APK no disponible — compilala con Android Studio"


def _build_connect_html(lan_ip: str, port: int, hostname: str) -> str:
    """Build the mobile connect page HTML with injected values."""
    apk_path = DEFAULT_APK_PATH
    apk_size = _get_apk_size(apk_path)
    return _CONNECT_HTML_TEMPLATE.format(
        hostname=hostname,
        apk_size=apk_size,
    )


# ---------------------------------------------------------------------------
# HTTP request handler
# ---------------------------------------------------------------------------

class _VirtualMicHandler(SimpleHTTPRequestHandler):
    """Custom handler that serves the connect page and APK file."""

    # Set by the server thread before starting
    lan_ip: str = "127.0.0.1"
    http_port: int = DEFAULT_HTTP_PORT
    hostname: str = "localhost"
    apk_path: Path = DEFAULT_APK_PATH

    def log_message(self, fmt, *args) -> None:
        """Redirect HTTP access logs to Python logging."""
        logger.debug("HTTP %s", fmt % args)

    def do_GET(self):
        """Route requests: / → connect page, /virtualmic.apk → APK file."""
        if self.path == "/" or self.path == "/index.html":
            self._serve_connect_page()
        elif self.path == "/virtualmic.apk":
            self._serve_apk()
        else:
            self.send_error(404, "Not Found")

    def _serve_connect_page(self):
        """Serve the mobile connect page."""
        html = _build_connect_html(self.lan_ip, self.http_port, self.hostname)
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_apk(self):
        """Serve the APK binary file."""
        apk = self.apk_path
        if not apk.exists():
            self.send_error(404, "APK not found - build it with Android Studio")
            return

        content_type, _ = mimetypes.guess_type(str(apk))
        if content_type is None:
            content_type = "application/vnd.android.package-archive"

        try:
            with open(apk, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header(
                "Content-Disposition",
                'attachment; filename="virtualmic.apk"',
            )
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            self.send_error(500, "Failed to read APK file")


# ---------------------------------------------------------------------------
# HTTP server thread
# ---------------------------------------------------------------------------

class HttpServer:
    """Tiny HTTP server that serves the connect page and APK over the LAN."""

    def __init__(
        self,
        lan_ip: str,
        port: int = DEFAULT_HTTP_PORT,
        apk_path: Optional[Path] = None,
    ) -> None:
        self._lan_ip = lan_ip
        self._port = port
        self._apk_path = apk_path or DEFAULT_APK_PATH
        self._hostname = socket.gethostname()
        self._server: Optional[HTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        """Return the base URL of this HTTP server."""
        return f"http://{self._lan_ip}:{self._port}"

    def start(self) -> None:
        """Start the HTTP server in a daemon thread."""
        # Configure the handler class with our settings
        _VirtualMicHandler.lan_ip = self._lan_ip
        _VirtualMicHandler.http_port = self._port
        _VirtualMicHandler.hostname = self._hostname
        _VirtualMicHandler.apk_path = self._apk_path

        self._server = HTTPServer(("0.0.0.0", self._port), _VirtualMicHandler)

        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="virtualmic-http",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "HTTP server listening on %s (APK dir: %s)",
            self.url,
            self._apk_path.parent,
        )

    def stop(self) -> None:
        """Shut down the HTTP server thread."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            logger.info("HTTP server stopped")
