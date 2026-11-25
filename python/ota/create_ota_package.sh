#!/bin/bash
OTA_PACKAGE_NAME="cloud"
OTA_VERSION=$(cat ${OTA_PACKAGE_NAME}.version)
OTA_DATE=$(date +%Y%m%d)
OTA_FILE_NAME="${OTA_PACKAGE_NAME}-${OTA_VERSION}-${OTA_DATE}.tgz"
OTA_SERVICE_NAME="rb_cloud_sync"
STRATUX_PATH="/opt/stratux"
SYSTEMD_PATH="/lib/systemd/system"
RB_SETTINGS_PATH="/boot/firmware/rb"
RB_ADDON_PATH="/opt/stratux/bin"

tar -czf ${OTA_FILE_NAME} ${SYSTEMD_PATH}/${OTA_SERVICE_NAME}.service ${RB_ADDON_PATH}/${OTA_SERVICE_NAME}* ${STRATUX_PATH}/${OTA_PACKAGE_NAME}.version