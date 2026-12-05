#!/bin/bash
cd /opt/stratux/bin/
while(sleep 300); do
python rb_cloud_sync.py -c /boot/firmware/rb/rb-cloud.json;
done