"""Capture explicitly chosen Windows call-audio endpoints using FFmpeg DirectShow."""

import os
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path


def _ffmpeg():
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("未找到 FFmpeg。请先安装含 DirectShow 输入的 FFmpeg，并确保当前程序能找到 ffmpeg.exe。")
    return exe


def _hidden():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def parse_devices(stderr: bytes) -> list[str]:
    lines = stderr.decode("utf-8", errors="replace").splitlines()
    pattern = re.compile(r'^\[dshow @ [^\]]+\]\s+"(.+)"\s+\(audio\)\s*$')
    matches = [m[1] for line in lines if (m := pattern.match(line))]
    return list(dict.fromkeys(matches))


def devices() -> list[str]:
    # FFmpeg deliberately returns a nonzero code when listing devices using "dummy".
    result = subprocess.run(
        [_ffmpeg(), "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
        capture_output=True, timeout=15, creationflags=_hidden(),
    )
    return parse_devices(result.stderr)


class Recorder:
    """Record a mono caller stream, or stereo with caller left and agent right."""

    def __init__(self, path: Path, caller_device: str, agent_device: str = ""):
        self.path = Path(path)
        self.caller = caller_device.strip()
        self.agent = agent_device.strip()
        if not self.caller:
            raise ValueError("请选择来话音频的录制端。")
        if self.agent == self.caller:
            raise ValueError("双方分轨录音需要两个不同的录制端。")
        self.process = None
        self._temp = None
        self._log = None

    def _command(self):
        args = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostats", "-y"]
        # Capture open endpoints one at a time. Both channel layouts are made explicit.
        for name in (self.caller, self.agent):
            if name:
                args += ["-thread_queue_size", "128", "-f", "dshow", "-i", "audio=" + name]
        if self.agent:
            channel = "aresample=16000:async=1:first_pts=0,aformat=channel_layouts=mono"
            graph = (f"[0:a]{channel}[caller];[1:a]{channel}[agent];"
                     "[caller][agent]join=inputs=2:channel_layout=stereo:"
                     "map=0.0-FL|1.0-FR[out]")
            args += ["-filter_complex", graph, "-map", "[out]"]
        else:
            args += ["-map", "0:a", "-ac", "1"]
        return args + ["-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", str(self._temp)]

    def _cleanup(self):
        if self._log is not None:
            self._log.close()
            self._log = None
        if self._temp is not None:
            self._temp.unlink(missing_ok=True)
            self._temp = None

    def _error(self):
        if self._log:
            self._log.seek(0)
            error = self._log.read(1600).decode("utf-8", errors="replace").strip()
            return error or "未收到设备音频。"
        return "未收到设备音频。"

    def start(self):
        if self.process is not None:
            raise RuntimeError("录音实例已启动。")
        if self.path.suffix.lower() != ".wav":
            raise ValueError("录音目标应为 WAV 文件。")
        if self.path.exists():
            raise FileExistsError("录音目标已存在。")
        # Reserve a unique staging file. Only publish the final name after a valid close.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".recording-", suffix=".wav", dir=self.path.parent)
        os.close(fd)
        self._temp = Path(name)
        try:
            self._log = tempfile.TemporaryFile()
            self.process = subprocess.Popen(
                self._command(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=self._log, creationflags=_hidden(),
            )
            try:
                self.process.wait(timeout=0.45)
            except subprocess.TimeoutExpired:
                return
            raise RuntimeError("录音设备启动失败：" + self._error())
        except Exception:
            self._cleanup()
            raise

    def stop(self) -> Path:
        p = self.process
        if p is None or self._temp is None:
            raise RuntimeError("当前没有进行中的录音。")
        try:
            if p.poll() is None:
                try:
                    p.stdin.write(b"q\n")
                    p.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
                try:
                    p.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
                    raise RuntimeError("音频设备停止响应，本次录音未完成。")
            if p.returncode:
                raise RuntimeError("录音失败：" + self._error())
            with wave.open(str(self._temp), "rb") as wav:
                channels = 2 if self.agent else 1
                if (wav.getnchannels() != channels or wav.getframerate() != 16000
                        or wav.getsampwidth() != 2 or wav.getnframes() == 0):
                    raise RuntimeError("设备未写入有效的通话音频。")
            if os.name == "nt":
                os.rename(self._temp, self.path)  # Windows rename fails if destination exists.
            else:
                os.link(self._temp, self.path)
            return self.path
        finally:
            if p.stdin:
                p.stdin.close()
            self._cleanup()
