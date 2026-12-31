#!/bin/bash

set -euo pipefail

export USER_NAME="user"
export USER_HOME="/home/${USER_NAME}"

# Execute the rest of the commands as the specified user
bash << 'EOF'
set -euo pipefail
mkdir -p "${USER_HOME}/Desktop"
cd /tmp
[[ -n ${PINOKIO_VERSION:-} ]] || PINOKIO_VERSION=$(curl -s https://api.github.com/repos/pinokiocomputer/pinokio/releases/latest |jq -r .tag_name)
VERSION_NUMBER=${PINOKIO_VERSION:-v6.0.10}
FILE_NAME="Pinokio-${VERSION_NUMBER#v}.AppImage"
wget -O "${FILE_NAME}" "https://github.com/pinokiocomputer/pinokio/releases/download/${VERSION_NUMBER}/${FILE_NAME}"
chmod +x "${FILE_NAME}"
./"${FILE_NAME}" --appimage-extract
mv /tmp/squashfs-root /opt/pinokio
# Under gVisor, measure app folder sizes with du: Pinokio's bundled helper
# starts more threads than the process limit allows.
if /opt/instance-tools/bin/is-gvisor; then
  for helper in /opt/pinokio/resources/app.asar.unpacked/node_modules/go-get-folder-size/dist/*linux*/go-get-folder-size; do
    [ -f "$helper" ] || continue
    printf '%s\n' '#!/bin/sh' 'size=$(du -sb .) && set -- $size && printf %s "$1"' > "$helper"
  done
fi
chown -R "${USER_NAME}:root" /opt/pinokio
rm -f "/tmp/${FILE_NAME}"
EOF

# Create the desktop file as the user
sudo -u "${USER_NAME}" bash -c "cat > ${USER_HOME}/Desktop/Pinokio.desktop << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Pinokio
Comment=Pinokio Application
Exec=env HOME=${WORKSPACE} APPDIR=/opt/pinokio /opt/pinokio/AppRun --no-sandbox %U
Icon=/opt/pinokio/pinokio.png
Terminal=false
Categories=Utility;
StartupNotify=true
EOF"

# Make the desktop file executable as the user
sudo -u "${USER_NAME}" chmod +x "${USER_HOME}/Desktop/Pinokio.desktop"
