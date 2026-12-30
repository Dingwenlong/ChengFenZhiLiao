from pathlib import Path


def positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError('请选择有效的记录。')
    return value


def local_import_path(raw):
    if not isinstance(raw, (str, Path)) or str(raw).replace('/', '\\').startswith('\\\\'):
        raise ValueError('请选择本机文件。')
    return Path(raw)


def safe_error(exc):
    if isinstance(exc,(ValueError,RuntimeError,FileNotFoundError)): return str(exc)[:700]
    if isinstance(exc,TypeError): return '请求参数不正确。'
    return '操作未完成。请检查文件、设备及其访问权限。'
