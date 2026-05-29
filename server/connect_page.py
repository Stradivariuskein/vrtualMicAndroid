"""
Generate a desktop connection page with QR code + instructions.

The QR code points to the local HTTP server (``http://{lan_ip}:8080/``) so
the phone can download the APK directly from the PC over the LAN.  The page
is opened in the system's default browser via ``xdg-open``.

Used on first run or when ``virtualmic start -c`` is invoked.
"""

import base64
import io
import logging
import os
import socket
import subprocess
from pathlib import Path
from typing import Optional

try:
    import qrcode
except ImportError:
    qrcode = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configurable defaults
# ---------------------------------------------------------------------------

CONNECT_PAGE_PATH: str = "/tmp/virtualmic-connect.html"
DEFAULT_HTTP_PORT: int = 8080
APK_DIR: Path = Path.home() / ".virtualmic" / "apk"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_lan_ip() -> str:
    """Try to determine the primary LAN IP address."""
    try:
        # Connect to a dummy address to discover the route-used IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.1)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _get_apk_info() -> tuple[str, str]:
    """Return (size_label, status_label) for the APK file."""
    apk = APK_DIR / "virtualmic.apk"
    if apk.exists():
        size = apk.stat().st_size
        if size > 1_000_000:
            label = f"{size / 1_000_000:.1f} MB"
        else:
            label = f"{size / 1000:.0f} KB"
        return label, "APK disponible para descargar"
    return "—", "APK no encontrada — compilala con Android Studio"


# ---------------------------------------------------------------------------
# QR Code generation
# ---------------------------------------------------------------------------

def _generate_qr_data_uri(url: str) -> str:
    """Generate a QR code PNG and return it as a base64 data URI."""
    if qrcode is None:
        return ""
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    b64 = base64.b64encode(buf.read()).decode("utf-8")
    return f"data:image/png;base64,{b64}"


# ---------------------------------------------------------------------------
# HTML page
# ---------------------------------------------------------------------------

def _build_html(server_url: str, lan_ip: str, http_port: int) -> str:
    """Build the desktop connect page as an HTML string."""
    hostname = socket.gethostname()
    apk_size, apk_status = _get_apk_info()
    qr_data_uri = _generate_qr_data_uri(server_url)

    qr_block = ""
    if qr_data_uri:
        qr_block = f"""
        <div class="qr-box">
            <img src="{qr_data_uri}" alt="QR Code" class="qr-img">
            <p class="qr-caption">Escaneá con la cámara de tu teléfono</p>
        </div>
        """
    else:
        qr_block = f"""
        <div class="qr-box no-qr">
            <p class="qr-fallback">📱 Abrí esta URL en tu teléfono:</p>
            <a href="{server_url}" class="url-link">{server_url}</a>
        </div>
        """

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>VirtualMic — Conectar Teléfono</title>
<style>
    * {{ margin: 0; padding: 0; box-sizing: border-box; }}
    body {{
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
        background: #1a1a2e; color: #e0e0e0;
        min-height: 100vh;
        display: flex; flex-direction: column; align-items: center;
        padding: 2rem;
    }}
    .container {{ max-width: 650px; width: 100%; }}
    .header {{ text-align: center; margin-bottom: 1.5rem; }}
    .header h1 {{ font-size: 2rem; color: #7c3aed; margin-bottom: 0.25rem; }}
    .header .subtitle {{ color: #a0a0b0; font-size: 0.95rem; }}
    .server-info {{
        background: #16213e; border: 1px solid #2a2a4a;
        border-radius: 8px; padding: 0.75rem 1rem;
        text-align: center; margin-bottom: 1.25rem; font-size: 0.9rem;
    }}
    .server-info code {{ color: #7c3aed; font-weight: bold; }}
    .grid2 {{
        display: grid; grid-template-columns: 1fr 1fr; gap: 1rem;
        margin-bottom: 1.25rem;
    }}
    @media (max-width: 500px) {{ .grid2 {{ grid-template-columns: 1fr; }} }}
    .qr-box {{
        background: white; border-radius: 12px;
        padding: 1.25rem; text-align: center;
    }}
    .qr-img {{ width: 200px; height: 200px; }}
    .qr-caption {{ color: #555; margin-top: 0.4rem; font-size: 0.85rem; }}
    .no-qr {{
        background: #16213e; border: 2px dashed #7c3aed;
        display: flex; flex-direction: column;
        align-items: center; justify-content: center;
    }}
    .qr-fallback {{ color: #e0e0e0; font-size: 1rem; margin-bottom: 0.5rem; }}
    .url-link {{ color: #7c3aed; font-size: 0.9rem; word-break: break-all; }}
    .download-box {{
        background: #16213e; border: 1px solid #2a2a4a;
        border-radius: 12px; padding: 1.25rem;
        text-align: center;
        display: flex; flex-direction: column;
        align-items: center; justify-content: center;
    }}
    .btn {{
        display: inline-block;
        background: #7c3aed; color: white;
        padding: 0.75rem 1.75rem;
        border-radius: 8px; text-decoration: none;
        font-size: 1rem; font-weight: bold;
        margin: 0.75rem 0 0.5rem;
        transition: background 0.2s;
    }}
    .btn:hover {{ background: #6d28d9; }}
    .apk-status {{ font-size: 0.8rem; color: #888; }}
    .instructions {{
        background: #16213e; border: 1px solid #2a2a4a;
        border-radius: 8px; padding: 1.5rem;
    }}
    .instructions h2 {{ color: #7c3aed; margin-bottom: 0.75rem; font-size: 1.1rem; }}
    .instructions ol {{ padding-left: 1.5rem; }}
    .instructions li {{ margin-bottom: 0.6rem; line-height: 1.5; }}
    .note {{
        background: #2a1a3e; border-left: 3px solid #7c3aed;
        padding: 0.5rem 0.75rem; margin: 0.75rem 0;
        font-size: 0.85rem; border-radius: 0 4px 4px 0;
    }}
    .cli-box {{
        background: #0d0d1a; border: 1px solid #333;
        border-radius: 6px; padding: 0.6rem 0.8rem; margin-top: 0.4rem;
        font-family: 'Fira Code', monospace; font-size: 0.8rem;
        overflow-x: auto;
    }}
    .cli-box code {{ color: #a78bfa; }}
    .footer {{ margin-top: 1.5rem; text-align: center; color: #555; font-size: 0.8rem; }}
</style>
</head>
<body>
<div class="container">

    <div class="header">
        <h1>🎤 VirtualMic</h1>
        <p class="subtitle">Convertí tu Android en un micrófono virtual — sin cables</p>
    </div>

    <div class="server-info">
        Servidor: <code>{hostname}.local</code> &nbsp;|&nbsp;
        LAN: <code>{lan_ip}:{http_port}</code>
    </div>

    <div class="grid2">
        {qr_block}

        <div class="download-box">
            <p style="font-size:1rem">📱 Descargar APK</p>
            <p style="font-size:0.85rem;color:#a0a0b0;margin-top:0.25rem">{apk_status}</p>
            <a class="btn" href="{server_url}" target="_blank">⬇ Abrir en el teléfono</a>
            <p class="apk-status">Tamaño: {apk_size}</p>
        </div>
    </div>

    <div class="instructions">
        <h2>📱 Cómo instalar la app en Android</h2>
        <ol>
            <li>
                <strong>Permití orígenes desconocidos</strong><br>
                <small>Ajustes → Seguridad → Instalar apps desconocidas</small>
            </li>
            <li>
                <strong>Escaneá el QR con tu teléfono</strong> o abrí:<br>
                <div class="cli-box"><code>{server_url}</code></div>
            </li>
            <li>
                <strong>Tocá "Descargar APK"</strong> e instalala.
                Ignorá los avisos de Play Protect (la app es open source).
            </li>
            <li>
                <strong>Abrí la app y tocá "Conectar"</strong><br>
                El micrófono de tu teléfono aparece como fuente de audio en la PC.
            </li>
        </ol>

        <h2 style="margin-top: 1.25rem;">🖥️ Alternativa: ADB</h2>
        <div class="cli-box">
            <code>curl -O "{server_url}/virtualmic.apk" && adb install virtualmic.apk</code>
        </div>

        <div class="note">
            <strong>¿El teléfono y la PC están en la misma red WiFi?</strong><br>
            Ambos deben estar conectados a la misma red. Si no carga la página,
            verificá que no haya un firewall bloqueando el puerto {http_port}.
        </div>
    </div>

    <div class="footer">
        VirtualMic — Open Source (MIT) &nbsp;|&nbsp; Sin telemetría ni anuncios
    </div>

</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def generate_connect_page(
    lan_ip: Optional[str] = None,
    http_port: int = DEFAULT_HTTP_PORT,
    output_path: Optional[str] = None,
) -> str:
    """
    Generate the desktop connection page with QR code.

    The QR points to ``http://{lan_ip}:{http_port}/`` — the phone scans it
    and downloads the APK directly from the PC over the LAN.

    Args:
        lan_ip: LAN IP address of this PC. Auto-detected if None.
        http_port: Port of the local HTTP server.
        output_path: Where to write the HTML file.

    Returns:
        Path to the generated HTML file.
    """
    ip = lan_ip or _get_lan_ip()
    server_url = f"http://{ip}:{http_port}"
    path = output_path or CONNECT_PAGE_PATH

    html = _build_html(server_url, ip, http_port)

    with open(path, "w", encoding="utf-8") as f:
        f.write(html)

    # Ensure APK directory exists
    APK_DIR.mkdir(parents=True, exist_ok=True)

    logger.info("Connect page written to %s (QR → %s)", path, server_url)
    return path


def open_connect_page(
    lan_ip: Optional[str] = None,
    http_port: int = DEFAULT_HTTP_PORT,
    output_path: Optional[str] = None,
) -> bool:
    """
    Generate the connection page and open it with the system default browser.

    Uses ``xdg-open`` on Linux so the user's preferred browser is respected.
    """
    path = generate_connect_page(
        lan_ip=lan_ip, http_port=http_port, output_path=output_path
    )

    # Try xdg-open first (respects desktop environment's default browser)
    for opener in [_open_with_xdg, _open_with_webbrowser]:
        try:
            opener(path)
            logger.info("Browser opened with: %s", opener.__name__)
            return True
        except Exception:
            logger.debug("%s failed", opener.__name__)

    print(f"[virtualmic] Connect page generated at: {path}")
    print(f"[virtualmic] Open it manually in your browser.")
    return False


def _open_with_xdg(path: str) -> None:
    """Open path with xdg-open (system default handler)."""
    subprocess.run(
        ["xdg-open", path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=10,
    )


def _open_with_webbrowser(path: str) -> None:
    """Open path with Python's webbrowser module (fallback)."""
    import webbrowser
    webbrowser.open(f"file://{path}")
