"""Extract a video's default audio track without re-encoding."""
import math
import base64
import io
import shutil
import os
from pathlib import Path
import tempfile
import time

from video_split import recycle_file
from video_cover import cover_jpeg, first_frame


COVER_TYPES = ('.m4a', '.mp3', '.wav', '.flac', '.opus', '.ogg')


def set_cover(engine, audio, image):
    from mutagen import File
    from mutagen.flac import Picture
    from mutagen.id3 import APIC
    from mutagen.mp4 import MP4Cover

    suffix = audio.suffix.lower()
    if suffix not in COVER_TYPES:
        raise ValueError(f'暂不支持为 {suffix} 文件嵌入封面。')
    before = audio.stat()
    data = None
    if image is not None:
        data, dimensions = cover_jpeg(image)

    with tempfile.TemporaryDirectory(prefix='.cover-', dir=audio.parent) as folder:
        temp = Path(folder) / audio.name
        shutil.copyfile(audio, temp)
        engine.check_cancel()
        media = File(temp)
        if media is None:
            raise ValueError('无法读取音频标签。')
        if media.tags is None:
            media.add_tags()
        if data is None:
            if suffix == '.m4a':
                media.tags.pop('covr', None)
            elif suffix in ('.mp3', '.wav'):
                media.tags.delall('APIC')
            elif suffix == '.flac':
                media.clear_pictures()
            else:
                media.tags.pop('metadata_block_picture', None)
        elif suffix == '.m4a':
            media['covr'] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_JPEG)]
        elif suffix in ('.mp3', '.wav'):
            media.tags.delall('APIC')
            media.tags.add(APIC(mime='image/jpeg', type=3, data=data))
        else:
            cover = Picture()
            cover.type = 3
            cover.mime = 'image/jpeg'
            cover.width, cover.height = dimensions
            cover.depth = 24
            cover.data = data
            if suffix == '.flac':
                media.clear_pictures()
                media.add_picture(cover)
            else:
                media['metadata_block_picture'] = [base64.b64encode(cover.write()).decode('ascii')]
        media.save()
        saved = File(temp)
        if suffix == '.m4a':
            stored = saved.get('covr', [None])[0]
        elif suffix in ('.mp3', '.wav'):
            pictures = saved.tags.getall('APIC') if saved.tags else []
            stored = pictures[0].data if pictures else None
        elif suffix == '.flac':
            stored = saved.pictures[0].data if saved.pictures else None
        else:
            pictures = saved.get('metadata_block_picture')
            stored = Picture(base64.b64decode(pictures[0])).data if pictures else None
        if stored != data or not any(s['codec_type'] == 'audio' for s in engine.probe(temp)['streams']):
            raise ValueError('封面或音轨验证失败。')
        current = audio.stat()
        if not os.path.samestat(before, current) or (before.st_size, before.st_mtime_ns) != (
                current.st_size, current.st_mtime_ns):
            raise ValueError('音频文件已更改，请重新选择。')
        engine.check_cancel()
        temp.replace(audio)


EXTENSIONS = {
    'aac': '.m4a', 'alac': '.m4a', 'mp3': '.mp3', 'flac': '.flac',
    'opus': '.opus', 'vorbis': '.ogg', 'ac3': '.ac3', 'eac3': '.eac3',
    'pcm_s16le': '.wav', 'pcm_s24le': '.wav', 'pcm_s32le': '.wav',
    'pcm_f32le': '.wav', 'pcm_f64le': '.wav', 'pcm_u8': '.wav',
}


def convert_audio(core, engine, input_path, replace=False, cover_frame=None, *, auto_cover=False):
    source = Path(input_path).resolve()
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

    engine.on_progress('正在读取音轨', 2)
    info = engine.probe(source)
    video = core.main_video(info)
    if not video:
        raise core.ConversionError('所选文件没有视频轨道，请添加视频文件。')
    tracks = [stream for stream in info.get('streams', []) if stream.get('codec_type') == 'audio']
    if not tracks:
        raise core.ConversionError('此视频没有音轨，无法提取音频。')
    track = next((stream for stream in tracks if stream.get('disposition', {}).get('default')), tracks[0])
    codec = track.get('codec_name')
    try:
        duration = float(info.get('format', {}).get('duration', 0))
    except (TypeError, ValueError):
        duration = 0
    if not math.isfinite(duration) or duration < 0:
        duration = 0

    with tempfile.TemporaryDirectory(prefix='.mp4audio-', dir=source.parent) as directory:
        preferred = EXTENSIONS.get(codec, '.mka')
        extensions = (preferred, '.mka') if preferred != '.mka' else (preferred,)
        for extension in extensions:
            target = source.with_suffix(extension)
            conflict = f'已存在同名文件 {target.name}。请移走该文件后重试。'
            if os.path.lexists(target):
                raise core.ConversionError(conflict)
            temp = Path(directory) / ('audio' + extension)
            args = ['-n', '-xerror', '-abort_on', 'empty_output', '-protocol_whitelist', 'file,pipe,crypto',
                    '-i', source, '-map', f'0:{track["index"]}', '-map_chapters', '-1', '-c:a', 'copy', temp]
            if not engine.run_ffmpeg(args, duration, '正在无损提取音频', 5, 75, writes_output=True):
                break
        else:
            raise core.ConversionError('无法无损提取此音轨，请确认原视频的音轨正常且格式受支持。')
        streams = engine.probe(temp).get('streams', [])
        if (len(streams) != 1 or streams[0].get('codec_type') != 'audio'
                or any(streams[0].get(key) != track.get(key) for key in ('codec_name', 'channels', 'sample_rate'))):
            raise core.ConversionError('输出音轨的编码、声道或采样率检查失败。')
        args = ['-v', 'error', '-xerror', '-abort_on', 'empty_output', '-i', temp,
                '-map', '0:a:0', '-f', 'null', '-']
        if engine.run_ffmpeg(args, duration, '正在验证音频', 80, 18):
            raise core.ConversionError('生成的音频未通过播放验证。')
        if auto_cover and not cover_frame and extension in COVER_TYPES:
            try:
                cover_frame = first_frame(engine, source, video['index'])
            except ValueError as exc:
                engine.log(f'读取视频首帧失败，使用系统默认封面：{exc}')
        if cover_frame:
            engine.on_progress('正在嵌入视频封面', 99)
            set_cover(engine, temp, io.BytesIO(cover_frame))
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
                warning = '音频已保存，原视频未移入回收站。'
            else:
                recycle_file(source)
        except OSError as exc:
            warning = f'音频已保存，原视频未移入回收站。{exc}'
    engine.log(f'已保存纯音频：{target}')
    if warning:
        engine.log(warning)
    return {'output': str(target), 'has_cover': bool(cover_frame), 'warning': warning, 'elapsed_seconds': round(time.monotonic() - started, 2)}
