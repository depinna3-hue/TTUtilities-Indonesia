#!/bin/bash
get_linux_distribution() {
    if [ -f "/etc/os-release" ]; then
        os_info=$(cat /etc/os-release | tr '[:upper:]' '[:lower:]')
        if [[ "$os_info" == *"debian"* ]]; then
            echo "debian"
        elif [[ "$os_info" == *"rhel"* ]] || [[ "$os_info" == *"fedora"* ]]; then
            echo "redhat"
        elif [[ "$os_info" == *"arch"* ]]; then
            echo "arch"
        else
            echo "unknown"
        fi
    else
        echo "unknown"
    fi
}

# Check if the platform is Linux
if [[ "$(uname)" == "Linux" ]]; then
    distro=$(get_linux_distribution)
    if [[ "$distro" == "debian" ]]; then
        echo "Installing packages..."
        sudo apt install pulseaudio libmpv-dev mpv ffmpeg python3 python3-dev git -y
        echo "Running pulseaudio..."
        pulseaudio --start
        pacmd load-module module-null-sink
        echo "Copying files..."
        cp pulseaudio.service /etc/systemd/system
        cp pulseaudio.socket /etc/systemd/system
        cp TeamTalk_DLL/libTeamTalk5.so /usr/lib
        echo "Starting pulseaudio..."
        systemctl enable pulseaudio
        systemctl start pulseaudio
        echo "Installing python requirements..."
        pip3 install -r requirements.txt
        echo "Running bot..."
        python3 TTUtilities.py
    else
        echo "Warning: The script detected that you may be using a non-Debian-based Linux distribution."
        echo "Please manually install the following packages using your package manager:"
        echo "libmpv-dev"
        echo "ffmpeg"
        echo "mpv"
        echo "pulseaudio"
        exit 0
    fi
else
    echo "This script only works on Linux."
fi