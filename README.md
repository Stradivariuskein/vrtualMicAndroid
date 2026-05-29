# 🎤 VirtualMic

Convertí tu teléfono Android en un micrófono virtual para Linux. **Cero configuración.**

El servidor Python en tu PC crea un micrófono virtual via PipeWire, se anuncia en la red local (mDNS + barrido de IPs), y recibe audio Opus desde la app Android via UDP. El celu aparece como un micrófono más en Discord, OBS, Zoom, o cualquier app.

## 🚀 Instalación (Linux)

```bash
git clone https://github.com/user/virtualmic.git
cd virtualmic/server
./install.sh
```

El script detecta Arch, Debian/Ubuntu o Fedora, instala dependencias, crea un virtualenv, y configura el servicio systemd para que arranque automáticamente al iniciar sesión.

### Requisitos

- PipeWire (con pipewire-pulse)
- Python 3.10+
- Opus (`libopus`)

## 📱 App Android

La APK se sirve directamente desde el servidor HTTP integrado. Al primer inicio (o con `virtualmic start -c`), se abre el navegador con un QR:

1. Escaneá el QR con tu celu
2. Descargá la APK directamente por WiFi (sin internet)
3. Permití *orígenes desconocidos* e instalala
4. Abrí la app y tocá **Conectar**

### Compilar desde fuente

```bash
cd android
./gradlew assembleDebug
# APK en app/build/outputs/apk/debug/app-debug.apk
```

Usa `MediaCodec` para Opus (API 29+) con fallback PCM en dispositivos viejos.

## 🎛️ Uso

```bash
virtualmic start        # iniciar daemon
virtualmic start -c     # abrir página QR (siempre disponible)
virtualmic status       # ver estado y dispositivo conectado
virtualmic stop         # detener daemon
```

El micrófono aparece como **"Android Phone Microphone"** en la configuración de audio del sistema.

## 🧱 Arquitectura

```
┌──────────────┐    mDNS + IP sweep     ┌─────────────────┐
│  Android     │ ◄─────────────────────► │  Linux PC       │
│  (cliente)   │                         │  (servidor)     │
│              │ ──── audio UDP + Opus ► │                 │
│  - captura   │                         │  - PipeWire     │
│  - Opus      │                         │  - mDNS/zeroconf│
│  - UDP       │    HTTP (LAN)           │  - HTTP server  │
│              │ ◄── descarga APK ────── │  - systemd      │
└──────────────┘                         └─────────────────┘
```

| Componente | Tecnología |
|---|---|
| Servidor | Python 3 (threading) |
| Audio | PipeWire + PulseAudio (null-sink + remap-source) |
| Codec | Opus 48kHz mono 32kbps (libopus + MediaCodec) |
| Descubrimiento | mDNS (Avahi/zeroconf) + barrido UDP de subnet |
| Transporte | UDP puerto 9876, HTTP puerto 8080 |
| Servicio | systemd `--user` |

## 📡 Protocolo

Ver **[protocol.md](protocol.md)** para la especificación completa del protocolo de red.

Resumen:
- **mDNS**: `_virtualmic._udp.local`, TXT: `version`, `hostname`, `port`, `codecs`
- **UDP**: header de 5 bytes `[type][seq_hi][seq_lo][len_hi][len_lo][payload]`
- **Heartbeat**: cada 5 segundos, timeout 15 segundos
- **Audio**: Opus 48kHz mono 32kbps, fallback PCM 16-bit LE

## 📁 Estructura

```
virtualmic/
├── server/              # Servidor Python
│   ├── main.py          # CLI + daemon
│   ├── audio_receiver.py
│   ├── opus_decoder.py
│   ├── pipewire_sink.py
│   ├── mdns_server.py
│   ├── heartbeat.py
│   ├── packet_parser.py
│   ├── http_server.py   # Sirve APK por LAN
│   ├── connect_page.py  # Página QR
│   ├── install.sh
│   ├── virtualmic.service
│   ├── requirements.txt
│   └── tests/
├── android/             # App Android (Kotlin)
├── protocol.md
├── README.md
└── LICENSE
```

## 🔧 Para desarrollo

```bash
cd server
pip install -r requirements.txt
pytest tests/ -v
python -m server.main start --foreground  # debug
```

## 📄 Licencia

MIT — hacé lo que quieras, no hay garantía.
