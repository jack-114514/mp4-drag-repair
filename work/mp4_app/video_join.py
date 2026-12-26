"""Join a playlist into one local MP4, copying compatible streams when possible."""
from fractions import Fraction
import math
import os
from pathlib import Path
import re
import tempfile
import time


VIDEO_FIELDS = ('codec_name', 'codec_tag_string', 'extradata_hash', 'time_base', 'width', 'height',
                'pix_fmt', 'sample_aspect_ratio', 'field_order', 'color_range', 'color_space',
                'color_transfer', 'color_primaries', 'chroma_location', 'side_data_list')
AUDIO_FIELDS = ('codec_name', 'extradata_hash', 'time_base', 'sample_rate', 'channels', 'channel_layout')
LOCAL_INPUT = ['-protocol_whitelist', 'file,pipe,crypto']
INPUT_ERRORS = re.compile(r'invalid data|corrupt|error (?:while )?decod|invalid nal|'
                          r'could not find codec parameters|decoder.*not found|missing picture', re.I)


class JoinInputError(Exception):
    def __init__(self, path, number, message):
        self.path = str(path)
        super().__init__(f'第 {number} 段「{path.name}」：{message}')


class JoinMissingError(JoinInputError):
    pass


def audio_streams(info):
    return [s for s in info.get('streams', []) if s.get('codec_type') == 'audio']


def media_duration(stream):
    try:
        value = float(stream['duration'])
        return value if math.isfinite(value) and value > 0 else 0
    except (KeyError, TypeError, ValueError):
        return 0


def copy_signature(info, video):
    audios = audio_streams(info)
    streams = [video, *audios]
    # The concat demuxer must see matching stream indexes, time bases and decoder setup.
    if ('mp4' not in info['format'].get('format_name', '').split(',')
            or info['streams'] != streams
            or video.get('codec_name') not in ('h264', 'hevc')
            or any(a.get('codec_name') != 'aac' for a in audios)
            or any(not s.get('extradata_hash') for s in streams)):
        return None
    return (tuple(video.get(key) for key in VIDEO_FIELDS),
            [tuple(audio.get(key) for key in AUDIO_FIELDS) for audio in audios])


def write_playlist(playlist, paths):
    # FFconcat uses single quotes, including for Windows paths with spaces.
    entries = ["file 'file:" + path.as_posix().replace("'", "'\\''") + "'\n" for path in paths]
    playlist.write_text('ffconcat version 1.0\n' + ''.join(entries), encoding='utf-8')


def join_video(core, engine, input_paths, cover_frame=None, auto_cover=False):
    from video_cover import apply_video_cover

    sources = [Path(path).resolve() for path in input_paths]
    if len(sources) < 2:
        raise core.ConversionError('请添加至少两个视频。')
    first = sources[0]
    started = engine.operation_started = time.monotonic()
    engine.phase_times = []
    engine.eta_tail = 0
    engine.output_directory = first.parent
    engine.log_path = None
    if engine.write_logs:
        engine.log_path = core.create_processing_log('视频拼接', '\n'.join(str(path) for path in sources))

    def fingerprint(path, number):
        try:
            stat = path.stat()
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise JoinMissingError(path, number, '原路径已失效，请重新添加。') from exc
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    before = [fingerprint(path, number) for number, path in enumerate(sources, 1)]
    clips = []
    for number, source in enumerate(sources, 1):
        engine.on_progress(f'正在读取第 {number}/{len(sources)} 段', 8 * (number - 1) / len(sources))
        try:
            info = engine.probe(source, data_hash=True)
            video = core.main_video(info)
            duration = media_duration(info.get('format', {}))
            if not video or not duration or not all(core.video_dimensions(video)):
                raise core.ConversionError('找不到有效的视频轨道或时长。')
        except core.ConversionError as exc:
            fingerprint(source, number)
            raise JoinInputError(source, number, str(exc)) from exc
        clips.append((source, info, video, duration))
    audio_count = max(len(audio_streams(info)) for _, info, _, _ in clips)
    expected = sum(duration for _, _, _, duration in clips)
    signature = copy_signature(clips[0][1], clips[0][2])
    can_copy = signature is not None and all(copy_signature(info, video) == signature
                                             for _, info, video, _ in clips[1:])

    with tempfile.TemporaryDirectory(prefix='.mp4join-', dir=first.parent) as scratch:
        workspace = Path(scratch)
        playlist = workspace / 'playlist.ffconcat'
        output = workspace / 'joined.mp4'

        def assemble(paths, duration, stage, progress_start):
            write_playlist(playlist, paths)
            # AAC encoder delay can slightly overlap at seams; the MP4 muxer adjusts those DTS values.
            args = ['-n', '-v', 'warning', *LOCAL_INPUT, '-f', 'concat', '-safe', '0', '-i', playlist,
                    '-map', '0:v:0', '-map', '0:a?', '-map_metadata', '-1', '-map_chapters', '-1',
                    '-c', 'copy', output]
            if engine.run_ffmpeg(args, duration, stage, progress_start, 96 - progress_start, writes_output=True):
                return False
            try:
                core.mp4_boxes(output, require_faststart=False)
                joined = engine.probe(output)
            except core.ConversionError as exc:
                engine.log(str(exc))
                return False
            actual = media_duration(joined.get('format', {}))
            tolerance = max(.25, .08 * len(paths), .005 * duration)
            if (not core.main_video(joined) or len(audio_streams(joined)) != audio_count
                    or not actual or abs(actual - duration) > tolerance):
                engine.log(f'拼接结果校验失败：预计 {duration:.3f} 秒，实际 {actual:.3f} 秒。')
                return False
            return True

        copied = can_copy and assemble(sources, expected, '正在无损拼接', 8)
        if not copied:
            if output.exists():
                output.unlink()
            first_video = clips[0][2]
            width, height = (2 * ((size + 1) // 2) for size in core.video_dimensions(first_video))
            try:
                fps = Fraction(first_video['avg_frame_rate'])
                if not 1 <= fps <= 120:
                    fps = Fraction(30)
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                fps = Fraction(30)
            filters = (f'scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1,'
                       f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}')
            normalized = []
            prepared_duration = 0
            elapsed_media = 0
            for number, (source, info, video, duration) in enumerate(clips, 1):
                audios = audio_streams(info)
                segment = workspace / f'segment-{number}.mp4'
                args = ['-n', '-xerror', '-v', 'warning', '-fflags', '+genpts', *LOCAL_INPUT, '-i', source]
                if len(audios) < audio_count:
                    args += ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo']
                args += ['-map', f'0:{video["index"]}', '-vf', filters,
                         '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '20', '-pix_fmt', 'yuv420p',
                         '-video_track_timescale', '90000', '-map_metadata', '-1', '-map_chapters', '-1']
                for index in range(audio_count):
                    args += ['-map', f'0:{audios[index]["index"]}' if index < len(audios) else '1:a:0']
                if audio_count:
                    args += ['-af', 'aresample=async=1:first_pts=0,apad', '-c:a', 'aac',
                             '-ar', '48000', '-ac', '2', '-b:a', '192k', '-shortest']
                args.append(segment)
                stage = f'正在统一格式 · 第 {number}/{len(clips)} 段'
                start = 8 + 76 * elapsed_media / expected
                span = 76 * duration / expected
                if engine.run_ffmpeg(args, duration, stage, start, span, writes_output=True):
                    fingerprint(source, number)
                    if INPUT_ERRORS.search(engine.last_stderr):
                        raise JoinInputError(source, number, '视频的音画数据无法正常解码。')
                    raise core.ConversionError(f'第 {number} 段「{source.name}」转换失败，请查看处理日志。')
                normalized.append(segment)
                prepared_duration += media_duration(engine.probe(segment).get('format', {}))
                elapsed_media += duration
            if not assemble(normalized, prepared_duration, '正在合并各段', 84):
                raise core.ConversionError('拼接结果未通过检查，请查看处理日志。')

        has_cover = apply_video_cover(engine, output, cover_frame, auto_cover)
        engine.check_cancel()
        if any(fingerprint(path, number) != original
               for number, (path, original) in enumerate(zip(sources, before), 1)):
            raise core.ConversionError('拼接期间源视频发生变化，请待文件写入完成后重试。')
        suggested_name = first.with_name(first.stem[:160] + '（拼接）.mp4')
        while True:
            engine.check_cancel()
            target = core.unique_output(suggested_name)
            try:
                # Publish the verified file without overwriting another output.
                if os.name == 'nt':
                    output.rename(target)
                else:
                    os.link(output, target)
                break
            except FileExistsError:
                continue
    method = '无损拼接' if copied else '统一格式后拼接'
    engine.log(f'{method}完成 · {len(sources)} 段：{target}')
    return {'ok': True, 'source': str(first), 'output': str(target), 'join_count': len(sources),
            'method': method, 'has_cover': has_cover, 'bytes': target.stat().st_size,
            'elapsed_seconds': round(time.monotonic() - started, 2)}
