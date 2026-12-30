"""Portable operator settings, independent of the process working directory and customer database."""
import json
import os
import sys
import tempfile
from pathlib import Path

from backend.integrations import voices
from backend.storage import credential_store


FILENAME = '成分知了配置.json'
SECRETS = frozenset(('rtc_app_key', 'ark_key', 'key', 'fish_key'))
_CHOICES = {
    'dialogue_provider': ('ark', 'gemini_live'),
    'audio_transport': ('rtc', 'local'),
    'asr_provider': ('local', 'dashscope'),
    'voice_provider': voices.PROVIDERS,
    'voice_id': tuple(voices.BY_ID),
}
_TEXT = {'caller_name': 60, 'rtc_app_id': 24, 'workspace_id': 200,
         'caller_device': 1024, 'agent_device': 1024, 'input_device': 1024, 'output_device': 1024}
KEYS = SECRETS.union(_CHOICES, _TEXT, ('rtc_budget', 'auto_analyze'))
_MAX_BYTES = 128 * 1024


def config_path():
    if getattr(sys, 'frozen', False):
        root = Path(sys.executable).resolve().parent
        if root.name.casefold() == 'resources':
            root = root.parent
    else:
        root = Path(__file__).resolve().parents[2]
    return root / FILENAME


def _validated(values):
    if not isinstance(values, dict) or not values.keys() <= KEYS:
        raise ValueError('便携配置中有不支持的设置项。')
    for key, value in values.items():
        if key in SECRETS:
            if not isinstance(value, str) or len(value) > 8192 or any(not 33 <= ord(c) <= 126 for c in value):
                raise ValueError('便携配置中的服务密钥格式无效。')
        elif key in _CHOICES:
            if not isinstance(value, str) or value not in _CHOICES[key]:
                raise ValueError(f'便携配置中的 {key} 选项无效。')
        elif key in _TEXT:
            if not isinstance(value, str) or len(value) > _TEXT[key] or any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValueError(f'便携配置中的 {key} 字段格式无效。')
            if key == 'rtc_app_id' and value and not (len(value) == 24 and value.isascii() and value.isalnum()):
                raise ValueError('便携配置中的 RTC AppID 应为 24 位字母或数字。')
        elif key == 'rtc_budget' and (type(value) is not int or not 0 <= value <= 10000):
            raise ValueError('便携配置中的 RTC 月预算应为 0 到 10000 之间的整数。')
        elif key == 'auto_analyze' and type(value) is not bool:
            raise ValueError('便携配置中的自动处理开关无效。')
    return values


def _unique_fields(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError('便携配置中有重复设置项。')
        values[key] = value
    return values


def load(path, *, warnings=None):
    """Return effective settings. Empty template credentials do not mask environment credentials."""
    try:
        with Path(path).open('rb') as f:
            payload = f.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(payload) > _MAX_BYTES:
        raise ValueError('便携配置文件过大。')
    try:
        values = json.loads(payload.decode('utf-8-sig'), object_pairs_hook=_unique_fields)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError('无法解析便携配置，请检查 JSON 文件和 UTF-8 编码。') from None
    if not isinstance(values, dict):
        raise ValueError('便携配置应为 JSON 对象。')
    version = values.pop('schema_version', 1)
    if type(version) is not int or version not in (1,2):
        raise ValueError('该便携配置版本与当前程序不兼容。')
    if version == 2:
        encrypted = values.pop('protected_keys',None)
        if (not isinstance(encrypted,dict) or not encrypted.keys() <= SECRETS
                or any(values.get(k) for k in SECRETS)):
            raise ValueError('受保护的服务密钥配置无效。')
        for field, blob in encrypted.items():
            if not isinstance(blob,str) or not blob:
                raise ValueError('受保护的服务密钥配置无效。')
            try:
                values[field] = credential_store.unseal(field,blob)
            except (OSError,ValueError):
                if warnings is not None and not warnings:
                    warnings.append('当前 Windows 用户无法读取部分密钥，请重新填写后保存。普通设置仍可使用。')
    elif warnings is not None and any(values.get(k) for k in SECRETS):
        warnings.append('此旧版配置含明文密钥。保存设置后将启用 Windows 用户保护。')
    # Version 1 files can contain the retired model selection and its credential.
    values.pop('inference_provider', None)
    values.pop('openai_key', None)
    _validated(values)
    optional = SECRETS | {'rtc_app_id', 'workspace_id'}
    return {k: v for k, v in values.items() if v or k not in optional}


def _encode(values):
    document = {'schema_version': 1, **_validated(values)}
    if any(values.get(k) for k in SECRETS):
        document.update(schema_version=2,protected_keys={})
        for field in sorted(SECRETS):
            if values.get(field):
                document['protected_keys'][field] = credential_store.seal(field,values[field])
                document[field] = ''
    return (json.dumps(document, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def save(path, values):
    """Atomically replace the full settings snapshot, leaving the previous file intact on failure."""
    path = Path(path)
    payload = _encode(values)
    if len(payload) > _MAX_BYTES:
        raise ValueError('便携配置文件过大。')
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', prefix='.' + path.name + '.', suffix='.tmp',
                                         dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        raise ValueError('无法保存便携配置，请检查程序目录的写入权限和可用空间。') from None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def write_template(destination):
    """Create a distributable template. Never copy environment credentials or overwrite an owner file."""
    values = dict(caller_name='', audio_transport='rtc', rtc_app_id='', rtc_app_key='', rtc_budget=10000,
                  ark_key='', key='', workspace_id='', fish_key='',
                  dialogue_provider='ark', asr_provider='local', voice_provider='local',
                  voice_id=voices.DEFAULT, input_device='', output_device='', caller_device='',
                  agent_device='', auto_analyze=False)
    with Path(destination).open('xb') as f:
        f.write(_encode(values))


def device_bindings():
    """Enumerate PortAudio endpoints using display names that include the host API."""
    inputs, outputs = [], []
    try:
        import sounddevice as sd
    except (ImportError, OSError):
        return {'inputs': inputs, 'outputs': outputs}
    try:
        hosts, devices = sd.query_hostapis(), sd.query_devices()
    except (OSError, sd.PortAudioError):
        return {'inputs': inputs, 'outputs': outputs}
    for index, device in enumerate(devices):
        name = f"{device['name']} · {hosts[device['hostapi']]['name']}"
        row = {'id': index, 'name': name}
        if device['max_input_channels']:
            inputs.append(row)
        if device['max_output_channels']:
            outputs.append(row)
    return {'inputs': inputs, 'outputs': outputs}


def device_id(name, rows):
    """An absent or ambiguous saved endpoint must be reselected on this workstation."""
    if not name:
        return None
    matches = [r['id'] for r in rows if r['name'] == name]
    return matches[0] if len(matches) == 1 else None


def device_name(selected_id, rows):
    if selected_id is None:
        return ''
    matches = [r['name'] for r in rows if type(selected_id) is int and r['id'] == selected_id]
    if len(matches) != 1 or device_id(matches[0], rows) != selected_id:
        raise ValueError('无法唯一匹配该音频端点，请重新扫描并选择。')
    return matches[0]


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='生成不含机主凭证的便携配置模板')
    parser.add_argument('destination', type=Path)
    write_template(parser.parse_args().destination)
