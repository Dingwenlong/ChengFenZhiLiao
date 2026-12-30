"""Use an explicitly authorized Android device as the cellular dialer."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from backend.storage.store import normalize_phone


def adb_executable():
    executable = shutil.which('adb')
    if executable:
        return executable
    roots = [Path(os.environ[k]) for k in ('ANDROID_HOME', 'ANDROID_SDK_ROOT') if os.environ.get(k)]
    if getattr(sys, 'frozen', False):
        app = Path(sys.executable).resolve().parent
        roots.append(app.parent if app.name.lower()=='resources' else app)
    if os.environ.get('LOCALAPPDATA'):
        roots.append(Path(os.environ['LOCALAPPDATA']) / 'Android' / 'Sdk')
    for root in roots:
        path = root / 'platform-tools' / ('adb.exe' if os.name == 'nt' else 'adb')
        if root.is_absolute() and path.is_file():
            return str(path)
    raise ValueError('未找到 Android SDK Platform-Tools。也可选择 Windows 电话应用或手动拨号。')


def _run(adb, *args):
    try:
        result = subprocess.run([adb, *args], capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=12, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError('Android 拨号工具未响应，请检查手机连接。') from exc
    if result.returncode or re.search(r'Exception|Error:|Permission Denial', result.stderr + result.stdout, re.I):
        raise RuntimeError('安卓设备操作未获确认，请检查手机连接、权限和通话状态。')
    return result.stdout


def connected_phone(expected_serial=None):
    adb = adb_executable()
    rows = [line.split() for line in _run(adb, 'devices').splitlines()]
    devices = [r[0] for r in rows if len(r) == 2 and r[1] == 'device']
    if not devices:
        if any(len(r) == 2 and r[1] == 'unauthorized' for r in rows):
            raise ValueError('手机尚未授权调试，请在手机上确认连接。')
        raise ValueError('未连接到已授权的安卓手机。无线拨号请先配对并连接手机上的无线调试。')
    if len(devices) != 1 or (expected_serial is not None and devices[0] != expected_serial):
        raise ValueError('请只连接本次通话使用的同一部安卓手机。')
    return adb, devices[0]


def dial(phone, number):
    adb, serial = phone
    number = normalize_phone(number)
    if number is None:
        raise ValueError('请选择有效的中国大陆手机号码。')
    _run(adb, '-s', serial, 'shell', 'am', 'start', '-a', 'android.intent.action.CALL', '-d', 'tel:' + number)
    return serial


def hang_up(serial):
    adb, serial = connected_phone(serial)
    end_current_call((adb,serial))


def end_current_call(phone):
    adb, serial = phone
    _run(adb, '-s', serial, 'shell', 'input', 'keyevent', 'KEYCODE_ENDCALL')


def current_telecom_calls(phone):
    """Read only CallsManager's live roster, excluding Telecom's historical event log."""
    adb, serial = phone
    # The device-side program is constant. No serial, dial string or user text is interpolated.
    # Keep both framing headings so a denial, truncated dump or different OEM format fails closed.
    command = ("dumpsys -t 3 telecom | sed -n "
               "'/^[[:space:]]*CallsManager:[[:space:]]*$/,"
               "/^[[:space:]]*mCallAudioManager:[[:space:]]*$/{p;"
               "/^[[:space:]]*mCallAudioManager:[[:space:]]*$/q;}'")
    return _run(adb, '-s', serial, 'shell', command)
