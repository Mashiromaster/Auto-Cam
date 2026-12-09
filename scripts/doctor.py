"""Read-only USB/driver diagnosis. This script never releases the shutter."""
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from sony_agent.camera import Camera, CameraError


def main():
    root = Path(os.environ.get('SONY_AGENT_DATA', 'data')).resolve()
    root.mkdir(parents=True, exist_ok=True)
    camera = Camera(root, os.environ.get('CAMERA_BACKEND', 'gphoto2'))
    report = {'driver': camera.status(), 'shutter_released': False}
    if sys.platform == 'darwin':
        p = subprocess.run(['ioreg', '-a', '-r', '-c', 'IOUSBHostDevice'], capture_output=True, check=False)
        devices = plistlib.loads(p.stdout) if p.returncode == 0 else []
        report['sony_usb_devices'] = [{key: d.get(key) for key in
                                      ['USB Product Name', 'USB Vendor Name', 'idVendor', 'idProduct']}
                                     for d in devices if d.get('idVendor') == 0x054c]
    try:
        report['devices'] = camera.discover()
        report['connection'] = camera.connect()
        report['writable_settings'] = [key for key, value in camera.settings().items()
                                       if not value.get('readonly', True)]
    except CameraError as error:
        report['error'] = {'code': error.code, 'message': str(error)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if 'error' in report else 0


if __name__ == '__main__':
    raise SystemExit(main())
