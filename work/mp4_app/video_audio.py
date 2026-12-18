"""Extract a video's default audio track as a standalone MP3."""
import math
import os
from pathlib import Path
import tempfile
import time

from video_split import recycle_file


def convert_audio(core, engine, input_path, replace=False):
    source = Path(input_path).resolve()
    target = source.with_suffix('.mp3')
    started = engine.operation_started = time.monotonic()
    engine.phase_times = []
    engine.eta_tail = 0
    engine.output_directory = source.parent
    engine.log_path = core.create_processing_log('视频转音频', source.name) if engine.write_logs else None
    before = source.stat()

    def source_unchanged():
        current = source.stat()
        return (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) == (
            current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)

    conflict = f'已存在同名文件 {target.name}。请移走该文件后重试。'
    if os.path.lexists(target):
        raise core.ConversionError(conflict)

    engine.on_progress('正在读取音轨', 2)
    info = engine.probe(source)
    if not core.main_video(info):
        raise core.ConversionError('所选文件没有视频轨道，请添加视频文件。')
    tracks = [stream for stream in info.get('streams', []) if stream.get('codec_type') == 'audio']
    if not tracks:
        raise core.ConversionError('此视频没有音轨，无法转换为 MP3。')
    track = next((stream for stream in tracks if stream.get('disposition', {}).get('default')), tracks[0])
    try:
        duration = float(info.get('format', {}).get('duration', 0))
    except (TypeError, ValueError):
        duration = 0
    if not math.isfinite(duration) or duration < 0:
        duration = 0

    with tempfile.TemporaryDirectory(prefix='.mp4audio-', dir=source.parent) as directory:
        temp = Path(directory) / 'audio.mp3'
        args = ['-n', '-xerror', '-abort_on', 'empty_output', '-protocol_whitelist', 'file,pipe,crypto',
                '-i', source, '-map', f'0:{track["index"]}', '-map_chapters', '-1',
                '-c:a', 'libmp3lame', '-ac', '2' if int(track.get('channels', 2)) > 1 else '1', '-q:a', '2', temp]
        if engine.run_ffmpeg(args, duration, '正在转换为 MP3', 5, 75, writes_output=True):
            raise core.ConversionError('MP3 转换失败，请确认原视频的音轨可以正常播放。')
        args = ['-v', 'error', '-xerror', '-abort_on', 'empty_output', '-i', temp,
                '-map', '0:a:0', '-f', 'null', '-']
        if engine.run_ffmpeg(args, duration, '正在验证 MP3', 80, 18):
            raise core.ConversionError('生成的 MP3 未通过播放验证。')
        if not source_unchanged():
            raise core.ConversionError('原视频在转换期间发生变化，请重新添加。')
        engine.check_cancel()
        try:
            temp.rename(target)  # Windows rename refuses an existing target.
        except FileExistsError as exc:
            raise core.ConversionError(conflict) from exc

    warning = None
    if replace:
        try:
            if engine.cancelled.is_set() or not source_unchanged():
                warning = 'MP3 已保存，原视频未移入回收站。'
            else:
                recycle_file(source)
        except OSError as exc:
            warning = f'MP3 已保存，原视频未移入回收站。{exc}'
    engine.log(f'已保存纯音频：{target}')
    if warning:
        engine.log(warning)
    return {'output': str(target), 'warning': warning, 'elapsed_seconds': round(time.monotonic() - started, 2)}
