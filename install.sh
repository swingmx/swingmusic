#!/bin/bash
# shellcheck shell=dash
# shellcheck disable=SC2039  # local is non-POSIX
#
# Licensed under the AGPLv3 license
# <LICENSE-AGPLv3 or https://www.gnu.org/licenses/agpl-3.0.html>, at your
# option. This file may not be copied, modified, or distributed
# except according to those terms.

# This runs on Unix shells like bash/dash/ksh/zsh. It uses the common `local`
# extension. Note: Most shells limit `local` to 1 var per line, contra bash.

# Some versions of ksh have no `local` keyword. Alias it to `typeset`, but
# beware this makes variables global with f()-style function syntax in ksh93.
# mksh has this alias by default.
has_local() {
    # shellcheck disable=SC2034  # deliberately unused
    local _has_local
}

has_local 2>/dev/null || alias local=typeset

set -euo pipefail

# Global variables
VERBOSE=${VERBOSE:-0}
QUIET=${QUIET:-0}

# No global verbose options - handled by say_verbose() function

# Utility functions
say() {
    if [ "$QUIET" = "0" ]; then
        printf '%s\n' "$1" >&2
    fi
}

say_verbose() {
    if [ "$VERBOSE" = "1" ]; then
        printf '\033[90m%s\033[0m\n' "$1" >&2
    fi
}

err() {
    printf '%s\n' "$1" >&2
    exit 1
}

warn() {
    printf '%s\n' "$1" >&2
}

need_cmd() {
    if ! command -v "$1" >/dev/null 2>&1; then
        err "need '$1' (command not found)"
    fi
}

ensure() {
    if ! "$@"; then
        err "command failed: $*"
    fi
}

get_home() {
    if [ -n "${HOME:-}" ]; then
        echo "$HOME"
    elif [ -n "${USER:-}" ]; then
        getent passwd "$USER" | cut -d: -f6
    else
        getent passwd "$(id -un)" | cut -d: -f6
    fi
}

# System detection functions
get_architecture() {
    local os_type
    local arch
    
    os_type=$(uname -s)
    arch=$(uname -m)
    
    case "$os_type" in
        "Darwin")
            case "$arch" in
                "x86_64")
                    echo "x86_64-apple-darwin"
                    ;;
                "arm64")
                    echo "aarch64-apple-darwin"
                    ;;
                *)
                    echo "unknown-apple-darwin"
                    ;;
            esac
            ;;
        "Linux")
            case "$arch" in
                "x86_64")
                    echo "x86_64-unknown-linux-gnu"
                    ;;
                "aarch64"|"arm64")
                    echo "aarch64-unknown-linux-gnu"
                    ;;
                "armv7l")
                    echo "armv7-unknown-linux-gnueabihf"
                    ;;
                *)
                    echo "unknown-unknown-linux-gnu"
                    ;;
            esac
            ;;
        *)
            echo "unknown-unknown-unknown"
            ;;
    esac
}

get_os_type() {
    local os_type
    local distro
    
    os_type=$(uname -s)
    
    case "$os_type" in
        "Darwin")
            echo "macos"
            ;;
        "Linux")
            if [ -f /etc/os-release ]; then
                distro=$(grep '^ID=' /etc/os-release | cut -d'=' -f2 | tr -d '"')
                case "$distro" in
                    "ubuntu"|"debian"|"pop"|"linuxmint"|"elementary")
                        echo "debian"
                        ;;
                    "arch"|"manjaro"|"endeavouros"|"garuda")
                        echo "arch"
                        ;;
                    "fedora"|"centos"|"rhel"|"rocky"|"alma")
                        echo "redhat"
                        ;;
                    "alpine")
                        echo "alpine"
                        ;;
                    *)
                        echo "linux"
                        ;;
                esac
            else
                echo "linux"
            fi
            ;;
        *)
            echo "unknown"
            ;;
    esac
}

get_package_manager() {
    local os_type
    
    os_type=$(get_os_type)
    
    case "$os_type" in
        "debian")
            if command -v apt >/dev/null 2>&1; then
                echo "apt"
            else
                echo "unknown"
            fi
            ;;
        "arch")
            if command -v pacman >/dev/null 2>&1; then
                echo "pacman"
            else
                echo "unknown"
            fi
            ;;
        "redhat")
            if command -v dnf >/dev/null 2>&1; then
                echo "dnf"
            elif command -v yum >/dev/null 2>&1; then
                echo "yum"
            else
                echo "unknown"
            fi
            ;;
        "alpine")
            if command -v apk >/dev/null 2>&1; then
                echo "apk"
            else
                echo "unknown"
            fi
            ;;
        "macos")
            if command -v brew >/dev/null 2>&1; then
                echo "brew"
            else
                echo "unknown"
            fi
            ;;
        *)
            echo "unknown"
            ;;
    esac
}

# Swing Music runs on its own Python, fetched by uv, so the system Python never matters.
# 3.12: every dependency has a ready-made wheel for it on Linux, so no compiler is needed there.
PYTHON_VERSION="3.12"

as_root() {
    if [ "$(id -u)" = "0" ]; then
        "$@"
    else
        sudo "$@"
    fi
}

# ffmpeg is the only system package the server needs.
install_ffmpeg() {
    local pkg_manager

    if command -v ffmpeg >/dev/null 2>&1; then
        say_verbose "ffmpeg already installed: $(command -v ffmpeg)"
        return 0
    fi

    pkg_manager=$(get_package_manager)
    say "Installing ffmpeg..."
    say_verbose "Using package manager: $pkg_manager"

    case "$pkg_manager" in
        "apt")
            ensure as_root apt update
            ensure as_root apt install -y ffmpeg
            ;;
        "pacman")
            ensure as_root pacman -Sy --noconfirm ffmpeg
            ;;
        "dnf"|"yum")
            # Fedora's own package is ffmpeg-free. The RHEL family has no ffmpeg
            # in its repositories or in EPEL, so it is left to the user.
            if grep -qE '^ID="?fedora"?$' /etc/os-release; then
                ensure as_root "$pkg_manager" install -y ffmpeg-free
            else
                err "ffmpeg is required and is not in this system's repositories. Install it (for example from RPM Fusion), then run this installer again."
            fi
            ;;
        "apk")
            ensure as_root apk add ffmpeg
            ;;
        "brew")
            ensure brew install ffmpeg
            ;;
        *)
            err "ffmpeg is required but could not be installed automatically. Install ffmpeg, then run this installer again."
            ;;
    esac

    say "ffmpeg installed successfully"
}

# Determine installation directory using path resolution
get_install_dir() {
    if [ -n "${XDG_BIN_HOME:-}" ]; then
        echo "$XDG_BIN_HOME"
    elif [ -n "${XDG_DATA_HOME:-}" ]; then
        echo "$XDG_DATA_HOME/../bin"
    else
        echo "$(get_home)/.local/bin"
    fi
}

# Holds our own copy of uv and the Python it downloads, so uninstall can remove both.
get_uv_dir() {
    echo "$(get_install_dir)/swingmusic-uv"
}

# Prints the path of our uv, downloading it on first use.
ensure_uv() {
    local uv_dir

    uv_dir=$(get_uv_dir)

    if [ ! -x "$uv_dir/uv" ]; then
        say "Downloading uv..."
        ensure mkdir -p "$uv_dir"

        # UV_UNMANAGED_INSTALL: install into our folder only, leave PATH and shell profiles alone
        if command -v curl >/dev/null 2>&1; then
            curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$uv_dir" sh >&2 || err "Failed to download uv"
        else
            wget -qO- https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$uv_dir" sh >&2 || err "Failed to download uv"
        fi
    fi

    if [ ! -x "$uv_dir/uv" ]; then
        err "uv not found after download: $uv_dir/uv"
    fi

    printf '%s' "$uv_dir/uv"
}

create_virtual_environment() {
    local install_dir
    local venv_dir
    local uv_cmd

    install_dir=$(get_install_dir)
    venv_dir="$install_dir/swingmusic-venv"

    # Create base directory structure
    ensure mkdir -p "$install_dir"

    uv_cmd=$(ensure_uv)

    say "Creating virtual environment in $venv_dir..."
    say_verbose "Using uv: $uv_cmd"

    # Remove existing venv if it exists
    if [ -d "$venv_dir" ]; then
        say_verbose "Removing existing virtual environment..."
        rm -rf "$venv_dir"
    fi

    # --seed keeps pip in the venv: the wrapper's --upgrade uses it.
    # only-managed: never pick up a system Python, even a 3.12 one.
    say_verbose "Creating virtual environment with Python $PYTHON_VERSION..."
    ensure env UV_PYTHON_INSTALL_DIR="$(get_uv_dir)/python" UV_PYTHON_PREFERENCE=only-managed \
        "$uv_cmd" venv --seed --python "$PYTHON_VERSION" "$venv_dir" >&2

    # Verify venv creation
    if [ ! -f "$venv_dir/bin/activate" ]; then
        err "Failed to create virtual environment"
    fi

    say "Virtual environment created successfully"
    printf '%s' "$venv_dir"
}

# Create wrapper script to make swingmusic command accessible
create_wrapper_script() {
    local install_dir
    local venv_dir
    local wrapper_script
    
    install_dir=$(get_install_dir)
    venv_dir="$1"
    wrapper_script="$install_dir/swingmusic"
    
    say "Creating wrapper script in $install_dir..."
    
    # Create wrapper script
    cat > "$wrapper_script" << 'EOF'
#!/bin/sh
# Swing Music wrapper script
# This script activates the virtual environment and runs swingmusic

set -e

# Get the directory where this script is located
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="$SCRIPT_DIR/swingmusic-venv"

# Check if virtual environment exists
if [ ! -f "$VENV_DIR/bin/activate" ]; then
    echo "Error: Virtual environment not found at $VENV_DIR" >&2
    exit 1
fi

# Activate virtual environment
. "$VENV_DIR/bin/activate"

# Handle --upgrade flag
if [ "$1" = "--upgrade" ]; then
    echo "Swing Music Upgrade"
    echo "==================="
    echo ""

    # Show current version
    CURRENT_VERSION=$(python -P -m swingmusic --version 2>/dev/null | head -n1)
    echo "Current version: $CURRENT_VERSION"
    echo ""

    # Preview the version pip will resolve before committing to the upgrade.
    # --only-binary swingmusic forces a wheel match: if no compatible wheel
    # exists for this interpreter/platform, pip fails here instead of silently
    # downgrading to an older version that happens to have an sdist.
    # `pip index versions` hits only the PyPI JSON API — no wheel downloads.
    echo "Resolving available version..."
    RESOLVED=$(pip index versions swingmusic --disable-pip-version-check 2>/dev/null \
        | head -n1 \
        | sed -nE 's/^swingmusic \(([^)]+)\).*/swingmusic-\1/p' || true)
    if [ -n "$RESOLVED" ]; then
        echo "Will upgrade to: $RESOLVED"
    fi
    echo ""

    # Perform upgrade
    echo "Upgrading Swing Music and dependencies..."
    if ! pip install --upgrade swingmusic --only-binary swingmusic --disable-pip-version-check; then
        echo "Error: Upgrade failed" >&2
        exit 1
    fi
    echo ""

    # Show new version
    NEW_VERSION=$(python -P -m swingmusic --version 2>/dev/null | head -n1)
    echo "Successfully upgraded to: $NEW_VERSION"
    echo ""

    # Detect OS and restart service
    OS_TYPE=$(uname -s)
    echo "Restarting Swing Music service..."

    case "$OS_TYPE" in
        "Darwin")
            # macOS - use launchctl
            if launchctl kickstart -k "gui/$(id -u)/com.swingmusic" 2>/dev/null; then
                echo "Service restarted successfully (macOS)"
            elif launchctl stop com.swingmusic 2>/dev/null && launchctl start com.swingmusic 2>/dev/null; then
                echo "Service restarted successfully (macOS)"
            else
                echo "Warning: Could not restart service automatically" >&2
                echo "Please restart manually: launchctl restart com.swingmusic" >&2
            fi
            ;;
        "Linux")
            # Linux - use systemctl
            if systemctl --user restart swingmusic.service 2>/dev/null; then
                echo "Service restarted successfully (Linux)"
            else
                echo "Warning: Could not restart service automatically" >&2
                echo "Please restart manually: systemctl --user restart swingmusic" >&2
            fi
            ;;
        *)
            echo "Warning: Unknown OS type: $OS_TYPE" >&2
            echo "Please restart the service manually" >&2
            ;;
    esac

    echo ""
    echo "Upgrade complete!"
    exit 0
fi

# Run swingmusic with all arguments (normal operation).
exec python -P -m swingmusic "$@"
EOF
    
    # Make wrapper script executable
    ensure chmod +x "$wrapper_script"
    
    say "Wrapper script created successfully"
    printf '%s' "$wrapper_script"
}

install_swingmusic() {
    local venv_dir
    local python_cmd
    local pip_cmd
    
    venv_dir="$1"
    
    say_verbose "Installing Swing Music in virtual environment..."
    say_verbose "Virtual environment: $venv_dir"

    # Get Python and pip commands from virtual environment
    python_cmd="$venv_dir/bin/python"
    pip_cmd="$venv_dir/bin/pip"
    
    # Verify Python and pip exist in the virtual environment
    if [ ! -x "$python_cmd" ]; then
        err "Python not found in virtual environment: $python_cmd"
    fi
    
    if [ ! -x "$pip_cmd" ]; then
        err "pip not found in virtual environment: $pip_cmd"
    fi

    
    # Preview the version pip will resolve before committing to the install.
    # --only-binary swingmusic forces a wheel match: if no compatible wheel exists
    # for this interpreter/platform, pip fails here instead of silently
    # downgrading to an older version that happens to have an sdist.
    # `pip index versions` hits only the PyPI JSON API and filters by
    # interpreter compatibility — no wheel downloads, no resolver work.
    # First line is "swingmusic (X.Y.Z)" where X.Y.Z is the best candidate.
    say "Resolving Swing Music version..."
    local resolved
    resolved=$("$pip_cmd" index versions swingmusic --disable-pip-version-check 2>/dev/null \
        | head -n1 \
        | sed -nE 's/^swingmusic \(([^)]+)\).*/swingmusic-\1/p' || true)
    if [ -n "$resolved" ]; then
        say "Will install: $resolved"
    else
        say_verbose "Could not preview version"
    fi

    # Install Swing Music
    say "Installing Swing Music. This may take a while..."
    ensure "$pip_cmd" install swingmusic --only-binary swingmusic --disable-pip-version-check --quiet

    # Verify installation
    say "Verifying installation..."
    local verify_output
    if ! verify_output=$("$python_cmd" -P -m swingmusic --version 2>&1); then
        printf '%s\n' "$verify_output" >&2
        err "Failed to verify Swing Music installation"
    fi

    local version
    version=$(printf '%s' "$verify_output" | head -n1)
    say "Swing Music installed successfully: $version"
}

# Kill all Swing Music processes
kill_swingmusic_processes() {
    say "Stopping Swing Music processes..."
    say_verbose "Searching for running Swing Music processes"

    # Find and kill all Swing Music processes
    local killed_count=0

    # Use pkill to find and kill processes matching "swingmusic "
    if command -v pkill >/dev/null 2>&1; then
        say_verbose "Using pkill to find and kill processes"
        # Count processes before killing
        if command -v pgrep >/dev/null 2>&1; then
            killed_count=$(pgrep -f "swingmusic " 2>/dev/null | wc -l) || killed_count=0
            say_verbose "Found $killed_count Swing Music processes"
        fi

        # Kill all Swing Music processes
        if pkill -9 -f "swingmusic " >/dev/null 2>&1; then
            if [ "$killed_count" -gt 0 ]; then
                say "Killed $killed_count Swing Music process(es)"
                say_verbose "Successfully killed processes using SIGKILL"
            else
                say "No Swing Music processes found"
            fi
        else
            say "No Swing Music processes found"
        fi
    else
        say_verbose "pkill not available, using ps and kill fallback"
        # Fallback: use ps and kill manually
        local pids
        # || true: no match (or no ps) must not abort the uninstall under pipefail
        pids=$(ps aux 2>/dev/null | grep "swingmusic " | grep -v grep | awk '{print $2}') || true

        if [ -n "$pids" ]; then
            killed_count=$(echo "$pids" | wc -w)
            say_verbose "Found PIDs: $pids"
            for pid in $pids; do
                say_verbose "Killing process $pid"
                kill -9 "$pid" >/dev/null 2>&1
            done
            say "Killed $killed_count Swing Music process(es)"
        else
            say "No Swing Music processes found"
        fi
    fi
}

# Remove systemd service
remove_systemd_service() {
    local service_dir="$HOME/.config/systemd/user"
    local service_file="$service_dir/swingmusic.service"

    say "Removing systemd service..."
    say_verbose "Service directory: $service_dir"
    say_verbose "Service file: $service_file"

    # Check if systemd is available
    if ! command -v systemctl >/dev/null 2>&1; then
        say "systemd not available, skipping service removal"
        say_verbose "systemctl command not found"
        return 0
    fi

    # Stop the service
    say_verbose "Stopping systemd service: swingmusic.service"
    systemctl --user stop swingmusic.service >/dev/null 2>&1
    say "Stopped Swing Music service"

    # Disable the service
    say_verbose "Disabling systemd service: swingmusic.service"
    systemctl --user disable swingmusic.service >/dev/null 2>&1
    say "Disabled Swing Music service"

    # Remove service file
    if [ -f "$service_file" ]; then
        say_verbose "Removing service file: $service_file"
        if rm "$service_file" 2>/dev/null; then
            say "Removed: $service_file"
        else
            warn "Failed to remove: $service_file"
        fi
    else
        say "Service file not found: $service_file"
        say_verbose "Service file does not exist, nothing to remove"
    fi

    # Reload systemd
    say_verbose "Reloading systemd user daemon"
    systemctl --user daemon-reload >/dev/null 2>&1 || true
}

# Remove launchd service
remove_launchd_service() {
    local service_dir="$HOME/Library/LaunchAgents"
    local service_file="$service_dir/com.swingmusic.plist"

    say "Removing launchd service..."
    say_verbose "Service directory: $service_dir"
    say_verbose "Service file: $service_file"

    # Check if launchctl is available
    if ! command -v launchctl >/dev/null 2>&1; then
        say "launchctl not available, skipping service removal"
        say_verbose "launchctl command not found"
        return 0
    fi

    # Stop the service
    say_verbose "Stopping launchd service: com.swingmusic"
    launchctl stop com.swingmusic >/dev/null 2>&1 || true
    say "Stopped Swing Music service"

    # Unload the service
    say_verbose "Unloading launchd service: $service_file"
    launchctl unload "$service_file" >/dev/null 2>&1 || true
    say "Unloaded Swing Music service"

    # Remove service file
    if [ -f "$service_file" ]; then
        say_verbose "Removing service file: $service_file"
        if rm "$service_file" 2>/dev/null; then
            say "Removed: $service_file"
        else
            warn "Failed to remove: $service_file"
        fi
    else
        say "Service file not found: $service_file"
        say_verbose "Service file does not exist, nothing to remove"
    fi
}

# Remove wrapper script
remove_wrapper_script() {
    local install_dir
    local wrapper_script

    install_dir=$(get_install_dir)
    wrapper_script="$install_dir/swingmusic"

    say "Removing wrapper script..."
    say_verbose "Install directory: $install_dir"
    say_verbose "Wrapper script path: $wrapper_script"

    if [ -f "$wrapper_script" ]; then
        say_verbose "Removing wrapper script file"
        if rm "$wrapper_script" 2>/dev/null; then
            say "Removed: $wrapper_script"
        else
            warn "Failed to remove: $wrapper_script"
        fi
    else
        say "Wrapper script not found: $wrapper_script"
        say_verbose "Wrapper script does not exist, nothing to remove"
    fi
}

# Remove virtual environment
remove_virtual_environment() {
    local install_dir
    local venv_dir

    install_dir=$(get_install_dir)
    venv_dir="$install_dir/swingmusic-venv"

    say "Removing virtual environment..."
    say_verbose "Install directory: $install_dir"
    say_verbose "Virtual environment path: $venv_dir"

    if [ -d "$venv_dir" ]; then
        say_verbose "Removing virtual environment directory and contents"
        if rm -rf "$venv_dir" 2>/dev/null; then
            say "Removed: $venv_dir"
        else
            warn "Failed to remove: $venv_dir"
        fi
    else
        say "Virtual environment not found: $venv_dir"
        say_verbose "Virtual environment directory does not exist, nothing to remove"
    fi

    # Our own uv and the Python it downloaded
    rm -rf "$install_dir/swingmusic-uv"
}

# Main uninstall function
uninstall() {
    say "Starting Swing Music uninstallation..."
    say_verbose "Uninstall mode activated"
    say_verbose "OS type: $(get_os_type)"
    say ""

    # Stop and remove system services based on OS
    local os_type
    os_type=$(get_os_type)
    say_verbose "Detected OS type: $os_type"

    case "$os_type" in
        "macos")
            say_verbose "Running macOS service removal"
            remove_launchd_service
            ;;
        "linux"|"debian"|"arch"|"redhat"|"alpine")
            say_verbose "Running Linux systemd service removal"
            remove_systemd_service
            ;;
        *)
            say "Unknown OS, skipping service removal"
            say_verbose "Unsupported OS type: $os_type"
            ;;
    esac

    # Kill any remaining Swing Music processes
    kill_swingmusic_processes

    # Remove application files
    remove_wrapper_script
    remove_virtual_environment

    say ""
    say "Swing Music uninstalled successfully!"
    say_verbose "Uninstallation process completed"
}

# Test basic functionality
test_installation() {
    local wrapper_script
    local venv_dir
    
    wrapper_script="$1"
    venv_dir="$2"
    
    say "Testing installation..."
    
    # Test wrapper script
    if [ ! -x "$wrapper_script" ]; then
        err "Wrapper script is not executable"
    fi
    
    # Test swingmusic command
    if ! "$wrapper_script" --version >/dev/null 2>&1; then
        err "Swing Music command failed"
    fi
    
    local version
    version=$("$wrapper_script" --version 2>/dev/null | head -n1)
    say "Installation test successful: $version"
    
    # Test which command
    if ! command -v swingmusic >/dev/null 2>&1; then
        warn "swingmusic command not found in PATH (may need to restart shell)"
    else
        say "swingmusic command is available in PATH"
    fi
}

# Phase 4: System Integration
create_systemd_service() {
    local venv_dir
    local install_dir
    local service_dir
    local service_file
    
    venv_dir="$1"
    install_dir=$(get_install_dir)
    service_dir="$HOME/.config/systemd/user"
    service_file="$service_dir/swingmusic.service"
    
    say "Creating systemd service for Swing Music..."
    
    # Check if systemd is available
    if ! command -v systemctl >/dev/null 2>&1; then
        warn "systemd not available, skipping service creation"
        return 0
    fi

    # No user session bus (containers, some su/sudo shells): the install itself is already done
    if ! systemctl --user show-environment >/dev/null 2>&1; then
        warn "systemd user session not available, skipping service creation. Start the server with: swingmusic"
        return 0
    fi
    
    # Create service directory
    ensure mkdir -p "$service_dir"
    
    # Create service file
    cat > "$service_file" << EOF
[Unit]
Description=Swing Music Server
After=network.target

[Service]
Type=simple
WorkingDirectory=$install_dir
Environment=PATH=$venv_dir/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=$venv_dir/bin/python -P -m swingmusic
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
    
    # Reload systemd and enable service
    say_verbose "Reloading systemd user daemon..."
    ensure systemctl --user daemon-reload
    
    say_verbose "Enabling Swing Music service..."
    ensure systemctl --user enable swingmusic.service

    say_verbose "Starting Swing Music service..."
    ensure systemctl --user start swingmusic.service

    say "Systemd service created, enabled, and started successfully"
    say "Service file: $service_file"
    say ""
    say "Service Management Commands:"
    say "To start Swing Music service:"
    say "    systemctl --user start swingmusic"
    say ""
    say "To stop Swing Music service:"
    say "    systemctl --user stop swingmusic"
    say ""
    say "To check service status:"
    say "    systemctl --user status swingmusic"
    say ""
    say "To view service logs:"
    say "    journalctl --user -u swingmusic -f"
}

create_launchd_service() {
    local venv_dir
    local install_dir
    local service_dir
    local service_file
    
    venv_dir="$1"
    install_dir=$(get_install_dir)
    service_dir="$HOME/Library/LaunchAgents"
    service_file="$service_dir/com.swingmusic.plist"
    
    say "Creating launchd service for Swing Music..."
    
    # Create service directory
    ensure mkdir -p "$service_dir"
    
    # Create plist file
    cat > "$service_file" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.swingmusic</string>
    <key>Program</key>
    <string>$install_dir/swingmusic</string>
    <key>ProgramArguments</key>
    <array>
        <string>$install_dir/swingmusic</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$install_dir</string>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/swingmusic.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/swingmusic.error.log</string>
</dict>
</plist>
EOF
    
    # Load the service
    say_verbose "Loading Swing Music service..."
    ensure launchctl load "$service_file"
    
    say "Launchd service created and loaded successfully"
    say "Service file: $service_file"
    say ""
    say "Service Management Commands:"
    say "To start Swing Music service:"
    say "    launchctl start com.swingmusic"
    say ""
    say "To stop Swing Music service:"
    say "    launchctl stop com.swingmusic"
    say ""
    say "To check if service is running:"
    say "    launchctl list | grep swingmusic"
    say ""
    say "To view service logs:"
    say "    tail -f /tmp/swingmusic.log"
}

# Add swingmusic command to user's PATH
add_to_path() {
    local install_dir
    local shell_rc
    local path_line
    
    install_dir=$(get_install_dir)
    
    say "Adding Swing Music to PATH..."
    say_verbose "Installation directory: $install_dir"
    
    # Detect user's shell and appropriate rc file
    local shell_name
    shell_name=$(basename "$SHELL")
    
    case "$shell_name" in
        "bash")
            shell_rc="$HOME/.bashrc"
            ;;
        "zsh")
            shell_rc="$HOME/.zshrc"
            ;;
        "fish")
            shell_rc="$HOME/.config/fish/config.fish"
            ;;
        *)
            shell_rc="$HOME/.profile"
            ;;
    esac
    
    say_verbose "Using shell configuration file: $shell_rc"
    
    # Check if Swing Music path already exists in rc file
    if [ -f "$shell_rc" ] && grep -q "$install_dir" "$shell_rc"; then
        say "Swing Music PATH already configured in $shell_rc"
        return 0
    fi
    
    # Create rc file if it doesn't exist
    if [ ! -f "$shell_rc" ]; then
        ensure touch "$shell_rc"
    fi
    
    # Add path to rc file
    path_line="export PATH=\"$install_dir:\$PATH\""
    echo "" >> "$shell_rc"
    echo "# Swing Music installation" >> "$shell_rc"
    echo "$path_line" >> "$shell_rc"
    
    say "Added Swing Music to PATH in $shell_rc"
    say "Please restart your shell or run: source $shell_rc"
    
    # Also add to current session PATH
    export PATH="$install_dir:$PATH"
    say_verbose "Added to current session PATH"
}

# Main installation function
main() {
    local venv_dir
    local wrapper_script
    
    say "Starting Swing Music installation..."
    say_verbose "Architecture: $(get_architecture)"
    say_verbose "OS Type: $(get_os_type)"
    say_verbose "Package Manager: $(get_package_manager)"
    
    # Check for at least one download command
    if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
        err "Neither curl nor wget found. At least one is required for installation."
    fi
    
    # blurhash-python has no macOS wheels, so pip has to compile it there
    if [ "$(get_os_type)" = "macos" ] && ! xcode-select -p >/dev/null 2>&1; then
        err "Apple's command line tools are required. Run 'xcode-select --install', then run this installer again."
    fi

    install_ffmpeg
    
    # Create virtual environment
    venv_dir=$(create_virtual_environment)
    
    # Install Swing Music
    install_swingmusic "$venv_dir"
    
    # Create wrapper script
    wrapper_script=$(create_wrapper_script "$venv_dir")
    
    # Test installation
    test_installation "$wrapper_script" "$venv_dir"
    
    # Add to PATH
    add_to_path
    
    # Create system service
    case "$(get_os_type)" in
        "macos")
            create_launchd_service "$venv_dir"
            ;;
        "linux"|"debian"|"arch"|"redhat"|"alpine")
            create_systemd_service "$venv_dir"
            ;;
        *)
            warn "Unsupported OS for service creation"
            ;;
    esac
    
    say ""
    say "Executable path: $wrapper_script"
    say "Installation directory: $venv_dir"
    say ""
    say "Installation completed successfully! 🎉"
    say "Open http://localhost:1970 in your browser to start using Swing Music"
    say ""
    say "To uninstall Swing Music, run:"
    say "    curl -fsSL https://setup.swingmx.com | bash -s -- --uninstall"
}

# Show usage information
usage() {
    cat << EOF
Usage: $0 [OPTIONS]

Install or uninstall Swing Music on Unix-based systems.

OPTIONS:
    -v, --verbose      Enable verbose output
    -q, --quiet        Suppress normal output
    -h, --help         Show this help message
    --uninstall        Uninstall Swing Music and remove all files

ENVIRONMENT VARIABLES:
    VERBOSE=1          Enable verbose output
    QUIET=1            Suppress normal output

EXAMPLES:
    $0                      # Normal installation
    $0 --verbose           # Verbose installation
    $0 --uninstall        # Uninstall Swing Music
    VERBOSE=1 $0          # Verbose installation via environment

EOF
}

# Parse command line arguments
UNINSTALL_MODE=0

while [ $# -gt 0 ]; do
    case "$1" in
        -v|--verbose)
            VERBOSE=1
            shift
            ;;
        -q|--quiet)
            QUIET=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        --uninstall)
            UNINSTALL_MODE=1
            shift
            ;;
        *)
            err "Unknown option: $1"
            ;;
    esac
done

# Run appropriate function based on mode
if [ "$UNINSTALL_MODE" = "1" ]; then
    uninstall
else
    main
fi