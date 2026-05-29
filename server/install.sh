#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# VirtualMic Installer — install.sh
#
# One-shot script that sets up the VirtualMic server daemon on a Linux
# machine.  Handles system dependencies, Python virtual environment,
# pip packages, and the systemd user service — all in a single invocation.
#
# Safe to run multiple times (idempotent).  Use --no-start to install
# everything without launching the daemon immediately.
#
# Usage:
#     ./install.sh              # Full install + start
#     ./install.sh --no-start   # Install only, do not start
#     ./install.sh --help       # Show this message
# ---------------------------------------------------------------------------

set -euo pipefail

# ---------------------------------------------------------------------------
# Colour helpers
# ---------------------------------------------------------------------------
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'  # No Color

ok_msg()   { echo -e "  ${GREEN}[OK]${NC} $*"; }
warn_msg() { echo -e "  ${YELLOW}[WARN]${NC} $*"; }
err_msg()  { echo -e "  ${RED}[ERROR]${NC} $*"; }
info_msg() { echo -e "  ${CYAN}[...]${NC} $*"; }
step_msg() { echo -e "\n${BOLD}>>> $*${NC}"; }

# ---------------------------------------------------------------------------
# Banner
# ---------------------------------------------------------------------------
print_banner() {
    echo -e "${CYAN}"
    echo ' __      ___      _                _  __  __  _            '
    echo ' \ \    / (_)_ __| |_ _   _  ___  | |/ / |  \/ (_) ___ ___  '
    echo '  \ \/\/ /| |  __| __| | | |/ _ \ |   /| | |\/| | |/ __/ __|'
    echo '   \_/\_/ |_|_|   \__|\___/ \___/ |_|\_\|_|  |_|_|\___\___|'
    echo -e "${NC}"
    echo '         Turn your Android phone into a wireless PC mic'
    echo '         ------------------------------------------------'
    echo ''
}

# ---------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------
usage() {
    cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Options:
  --no-start    Install everything but do NOT start the daemon service.
  --help, -h    Show this help message.

What this script does:
  1. Detects your Linux distribution (Arch, Debian/Ubuntu, Fedora).
  2. Installs required system packages (pipewire, opus, gstreamer, etc.).
  3. Creates a Python virtual environment at ~/.virtualmic/venv/.
  4. Installs Python dependencies (zeroconf, opuslib, pytest).
  5. Installs the systemd user service for auto-start on login.
  6. Enables and starts the service (unless --no-start is given).

EOF
}

# ---------------------------------------------------------------------------
# CLI flags
# ---------------------------------------------------------------------------
NO_START=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h)
            print_banner
            usage
            exit 0
            ;;
        --no-start)
            NO_START=true
            shift
            ;;
        *)
            err_msg "Unknown option: $1"
            usage
            exit 1
            ;;
    esac
done

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(dirname "$(realpath "${BASH_SOURCE[0]}")")"
SOURCE_DIR="$(dirname "$SCRIPT_DIR")"          # virtualmic/ root
VENV_DIR="${HOME}/.virtualmic/venv"
SERVICE_SRC="${SCRIPT_DIR}/virtualmic.service"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"
REQUIREMENTS_FILE="${SCRIPT_DIR}/requirements.txt"

# ---------------------------------------------------------------------------
# Pre-flight checks
# ---------------------------------------------------------------------------

check_command() {
    local cmd="$1"
    local friendly="${2:-$cmd}"
    if ! command -v "$cmd" &>/dev/null; then
        err_msg "${friendly} is not installed or not in PATH."
        return 1
    fi
    return 0
}

run_preflight() {
    step_msg "Pre-flight checks"

    if ! check_command systemctl "systemd (systemctl)"; then
        err_msg "systemd is required for the user service. This script only supports systemd-based Linux distributions."
        exit 1
    fi
    ok_msg "systemd detected"

    if ! check_command pw-cli "PipeWire (pw-cli)"; then
        warn_msg "PipeWire CLI not found.  It may be installed during the package install step."
    else
        ok_msg "PipeWire detected"
    fi

    case "$(detect_distro)" in
        arch|debian|fedora)
            ok_msg "Supported distribution detected: $(detect_distro_label "$(detect_distro)")"
            ;;
        *)
            warn_msg "Could not detect a supported distro (Arch, Debian/Ubuntu, Fedora)."
            warn_msg "System package installation will be skipped — install deps manually."
            ;;
    esac
}

# ---------------------------------------------------------------------------
# Distro detection
# ---------------------------------------------------------------------------

detect_distro() {
    if command -v pacman &>/dev/null; then
        echo "arch"
    elif command -v apt-get &>/dev/null; then
        echo "debian"
    elif command -v dnf &>/dev/null; then
        echo "fedora"
    else
        echo "unknown"
    fi
}

detect_distro_label() {
    case "$1" in
        arch)   echo "Arch Linux" ;;
        debian) echo "Debian / Ubuntu" ;;
        fedora) echo "Fedora" ;;
        *)      echo "Unknown" ;;
    esac
}

# ---------------------------------------------------------------------------
# System package installation
# ---------------------------------------------------------------------------

install_system_deps() {
    local distro="$1"

    step_msg "Installing system dependencies ($(detect_distro_label "$distro"))"

    # Ask for sudo if needed
    if [[ "$(id -u)" -eq 0 ]]; then
        warn_msg "Running as root — skipping sudo for package manager commands."
        local SUDO=""
    else
        if ! command -v sudo &>/dev/null; then
            err_msg "sudo is required to install system packages but is not available."
            exit 1
        fi
        local SUDO="sudo"
    fi

    case "$distro" in
        arch)
            info_msg "Updating pacman database…"
            $SUDO pacman -Sy --noconfirm --needed \
                pipewire \
                opus \
                gstreamer \
                gst-plugins-base \
                gst-plugins-good
            ;;
        debian)
            info_msg "Updating apt package lists…"
            $SUDO apt-get update -qq
            $SUDO apt-get install -y -qq \
                pipewire \
                libopus0 \
                gstreamer1.0-tools \
                gstreamer1.0-plugins-base \
                gstreamer1.0-plugins-good \
                gstreamer1.0-pipewire
            ;;
        fedora)
            $SUDO dnf install -y \
                pipewire \
                opus \
                gstreamer1 \
                gstreamer1-plugins-base \
                gstreamer1-plugins-good
            ;;
        unknown)
            warn_msg "Skipping system package installation (unsupported distro)."
            warn_msg "Please install these packages manually:"
            echo ""
            echo "    Required: pipewire, opus, gstreamer + base/good plugins."
            echo ""
            return 0
            ;;
    esac

    ok_msg "System dependencies installed."
}

# ---------------------------------------------------------------------------
# Virtual environment
# ---------------------------------------------------------------------------

create_virtualenv() {
    step_msg "Creating Python virtual environment"

    # Ensure the parent directory exists
    mkdir -p "$(dirname "$VENV_DIR")"

    # Check if venv already exists — idempotent
    if [[ -f "${VENV_DIR}/bin/python" ]]; then
        ok_msg "Virtual environment already exists at ${VENV_DIR}"
        return 0
    fi

    # Find a suitable Python 3 interpreter
    local PYTHON=""
    for candidate in python3 python3.12 python3.11 python3.10 python; do
        if command -v "$candidate" &>/dev/null; then
            local ver
            ver="$("$candidate" -c 'import sys; print(sys.version_info[:2] >= (3,10))' 2>/dev/null || echo 'False')"
            if [[ "$ver" == "True" ]]; then
                PYTHON="$candidate"
                break
            fi
        fi
    done

    if [[ -z "$PYTHON" ]]; then
        err_msg "Python 3.10 or newer is required but was not found."
        err_msg "Install Python 3.10+ and try again."
        exit 1
    fi

    info_msg "Creating venv with $( "$PYTHON" --version 2>&1 )…"
    "$PYTHON" -m venv "$VENV_DIR"

    if [[ ! -f "${VENV_DIR}/bin/python" ]]; then
        err_msg "Failed to create virtual environment at ${VENV_DIR}"
        exit 1
    fi

    ok_msg "Virtual environment created at ${VENV_DIR}"
}

# ---------------------------------------------------------------------------
# Python dependencies
# ---------------------------------------------------------------------------

install_python_deps() {
    step_msg "Installing Python dependencies"

    local PIP="${VENV_DIR}/bin/pip"

    if [[ ! -f "$PIP" ]]; then
        err_msg "pip not found inside the virtual environment (${PIP})"
        exit 1
    fi

    info_msg "Upgrading pip inside the venv…"
    "$PIP" install --upgrade pip --quiet

    if [[ ! -f "$REQUIREMENTS_FILE" ]]; then
        err_msg "requirements.txt not found at ${REQUIREMENTS_FILE}"
        exit 1
    fi

    info_msg "Installing packages from ${REQUIREMENTS_FILE}…"
    "$PIP" install -r "$REQUIREMENTS_FILE"

    ok_msg "Python dependencies installed."
}

# ---------------------------------------------------------------------------
# systemd user service installation
# ---------------------------------------------------------------------------

install_systemd_service() {
    step_msg "Installing systemd user service"

    # Ensure the systemd user directory exists
    mkdir -p "$SYSTEMD_USER_DIR"

    local SERVICE_DST="${SYSTEMD_USER_DIR}/virtualmic.service"

    if [[ ! -f "$SERVICE_SRC" ]]; then
        err_msg "Service template not found at ${SERVICE_SRC}"
        exit 1
    fi

    # Copy the template and substitute placeholders
    info_msg "Writing service unit to ${SERVICE_DST}…"

    cp "$SERVICE_SRC" "$SERVICE_DST"

    # Replace placeholders with actual paths
    sed -i "s|__VENV_DIR__|${VENV_DIR}|g"   "$SERVICE_DST"
    sed -i "s|__SOURCE_DIR__|${SOURCE_DIR}|g" "$SERVICE_DST"

    ok_msg "Service unit installed at ${SERVICE_DST}"

    # Reload systemd user daemon
    systemctl --user daemon-reload
    ok_msg "systemd user daemon reloaded"
}

# ---------------------------------------------------------------------------
# Enable & start
# ---------------------------------------------------------------------------

enable_and_start() {
    step_msg "Enabling and starting the service"

    systemctl --user enable virtualmic.service
    ok_msg "Service enabled (auto-start on login)"

    systemctl --user restart virtualmic.service 2>/dev/null || \
        systemctl --user start virtualmic.service

    # Give the daemon a moment to boot
    sleep 2
}

# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------

verify_installation() {
    step_msg "Verifying installation"

    # Check service status
    local status
    status="$(systemctl --user is-active virtualmic.service 2>/dev/null || echo "inactive")"

    if [[ "$status" == "active" ]]; then
        ok_msg "Service is running (systemctl --user status virtualmic.service)"
    elif $NO_START; then
        ok_msg "Service installed but not started (--no-start was passed)."
        ok_msg "Start it manually: systemctl --user start virtualmic.service"
    else
        warn_msg "Service is not active (status: ${status})."
        warn_msg "Check logs: journalctl --user -u virtualmic.service -n 30"
    fi

    # Check if VirtualMic source is registered in PipeWire
    if command -v pw-cli &>/dev/null; then
        if pw-cli list-objects 2>/dev/null | grep -q "VirtualMic"; then
            ok_msg "PipeWire virtual source 'VirtualMic' is registered"
        elif [[ "$status" == "active" ]]; then
            warn_msg "PipeWire source 'VirtualMic' not found — waiting for client connection."
        fi
    fi
}

# ---------------------------------------------------------------------------
# Success
# ---------------------------------------------------------------------------

print_success() {
    echo -e "\n${GREEN}${BOLD}  VirtualMic installation complete!${NC}\n"
    echo -e "  ${BOLD}🎤 VirtualMic is ready! Open the Android app and tap Connect.${NC}"
    echo ""

    if $NO_START; then
        echo "  Start the daemon when you are ready:"
        echo -e "    ${CYAN}systemctl --user start virtualmic.service${NC}"
        echo ""
    fi

    echo "  Quick commands:"
    echo -e "    ${CYAN}systemctl --user status virtualmic${NC}       # check daemon status"
    echo -e "    ${CYAN}journalctl --user -u virtualmic -f${NC}       # follow the logs"
    echo -e "    ${CYAN}${VENV_DIR}/bin/python -m server.main status${NC}  # client info"
    echo ""
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

main() {
    print_banner

    run_preflight

    local DISTRO
    DISTRO="$(detect_distro)"
    install_system_deps "$DISTRO"

    create_virtualenv

    install_python_deps

    install_systemd_service

    if ! $NO_START; then
        enable_and_start
    else
        step_msg "Skipping service start (--no-start)"
        ok_msg "Run 'systemctl --user start virtualmic.service' when ready."
    fi

    verify_installation

    print_success
}

main "$@"
