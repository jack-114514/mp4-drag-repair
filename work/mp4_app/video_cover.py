"""Read cover images and embed MP4 cover art without re-encoding media."""
import io
import shutil
import tempfile
from pathlib import Path


def cover_jpeg(image):
    from PIL import Image, ImageOps

    with Image.open(image, formats=['JPEG', 'PNG', 'WEBP']) as source:
        source.thumbnail((1600, 1600))
        picture = ImageOps.exif_transpose(source).convert('RGB')
        buffer = io.BytesIO()
        picture.save(buffer, 'JPEG', quality=94)
        return buffer.getvalue(), picture.size


def first_frame(engine, source, video_index=None):
    # Uppercase V excludes embedded artwork from the video selector.
    stream = '0:V:0' if video_index is None else f'0:{video_index}'
    code, data, _ = engine.capture([
        engine.ffmpeg, '-v', 'error', '-nostdin', '-protocol_whitelist', 'file,pipe,crypto',
        '-i', source, '-map', stream, '-frames:v', '1',
        '-vf', 'scale=1600:1600:force_original_aspect_ratio=decrease:reset_sar=1',
        '-c:v', 'png', '-f', 'image2pipe', '-'])
    engine.check_cancel()
    if code or not data:
        raise ValueError('读取首帧失败，请手动选帧或选择系统默认封面后重试。')
    return data


def write_mp4_cover(engine, path, jpeg):
    """Write to a staged output before it is published."""
    from mutagen.mp4 import MP4, MP4Cover

    engine.check_cancel()
    media = MP4(path)
    if jpeg is None:
        if 'covr' not in (media.tags or {}):
            return
        del media.tags['covr']
    else:
        media['covr'] = [MP4Cover(jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
    media.save()

    tags = MP4(path).tags or {}
    streams = engine.probe(path)['streams']
    videos = [s for s in streams if s['codec_type'] == 'video']
    pictures = [s for s in videos if s.get('disposition', {}).get('attached_pic')]
    if (list(tags.get('covr', [])) != ([jpeg] if jpeg is not None else [])
            or len(pictures) != int(jpeg is not None) or len(pictures) == len(videos)):
        raise ValueError('视频封面或视频轨道验证失败。')
    engine.check_cancel()


def apply_video_cover(engine, output, cover_frame, auto_cover):
    if not cover_frame and auto_cover:
        cover_frame = first_frame(engine, output)
    if not cover_frame:
        return False
    engine.on_progress('正在嵌入视频封面', 99)
    jpeg, _ = cover_jpeg(io.BytesIO(cover_frame))
    write_mp4_cover(engine, output, jpeg)
    return True


def replace_video_cover(engine, output, jpeg):
    before = output.stat()
    with tempfile.TemporaryDirectory(prefix='.cover-', dir=output.parent) as folder:
        staged = Path(folder) / output.name
        shutil.copyfile(output, staged)
        write_mp4_cover(engine, staged, jpeg)
        current = output.stat()
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns')
        if any(getattr(before, key) != getattr(current, key) for key in fields):
            raise ValueError('视频文件已更改，请重新选择。')
        engine.check_cancel()
        staged.replace(output)
