"""Create independently playable MP4 parts next to the source video."""
from bisect import bisect_left
import ctypes
from ctypes import wintypes
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid
from resource_limits import ProcessLimits


MAX_PARTS = 100


def recycle_file(path):
    """Use the Windows recycle-only operation, including on volumes that reject it."""
    ole = ctypes.OleDLL('ole32')
    shell = ctypes.OleDLL('shell32')
    pointer = ctypes.c_void_p
    operation, item = pointer(), pointer()

    def guid(value):
        return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)

    def call(obj, index, types=(), *args):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(pointer))).contents
        method = ctypes.WINFUNCTYPE(ctypes.c_long, pointer, *types)(table[index])
        result = method(obj, *args)
        if result < 0:
            raise OSError(f'Windows 回收站操作失败（0x{result & 0xffffffff:08X}）')

    ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    try:
        ole.CoCreateInstance(guid('3ad05575-8857-4850-9277-11b85bdb8e09'), None, 1,
                             guid('947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8'), ctypes.byref(operation))
        shell.SHCreateItemFromParsingName(ctypes.c_wchar_p(str(path)), None,
                                         guid('43826d1e-e718-42ee-bc55-a1e261c37bfe'), ctypes.byref(item))
        # IFileOperation. Do not approve dialogs or use a permanent-delete fallback.
        FOF_SILENT, FOF_NOERRORUI = 0x4, 0x400
        FOFX_RECYCLEONDELETE, FOFX_EARLYFAILURE, FOFX_ADDUNDORECORD = 0x80000, 0x100000, 0x20000000
        call(operation, 5, (wintypes.DWORD,), FOF_SILENT | FOF_NOERRORUI |
             FOFX_RECYCLEONDELETE | FOFX_EARLYFAILURE | FOFX_ADDUNDORECORD)
        call(operation, 18, (pointer, pointer), item, None)  # DeleteItem
        call(operation, 21)  # PerformOperations
        aborted = wintypes.BOOL()
        call(operation, 22, (ctypes.POINTER(wintypes.BOOL),), ctypes.byref(aborted))
        if aborted.value or path.exists():
            raise OSError('当前磁盘或回收站设置无法回收此文件。')
    finally:
        if item:
            call(item, 2)  # IUnknown::Release
        if operation:
            call(operation, 2)
        ole.CoUninitialize()


def byte_balanced_cuts(engine, source, video_index, stream_indices, start, duration, count, no_window):
    """Read packet sizes once and pick the closest usable video keyframes."""
    command = [str(engine.ffprobe), '-v', 'error', '-protocol_whitelist', 'file,pipe,crypto',
               '-show_packets', '-show_entries', 'packet=stream_index,pts_time,size,flags',
               '-of', 'csv=p=0', str(source)]
    offsets, times = [], []
    total = 0
    source_bytes = source.stat().st_size
    scan_started = time.monotonic()
    last_report = scan_started
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=no_window, text=True, encoding='utf-8', errors='replace') as probe:
        engine.process = probe
        limits = None
        try:
            settings = engine.resource_limits
            if settings.cpu or settings.memory:
                limits = ProcessLimits(probe, settings)
            for line in probe.stdout:
                engine.check_cancel()
                fields = line.strip().split(',', 4)
                if len(fields) < 4 or fields[0] not in stream_indices or not fields[2].isdigit():
                    continue
                index, pts, size, flags = fields[:4]
                if index == video_index and 'K' in flags and pts != 'N/A':
                    seconds = float(pts) - start
                    if 0.05 < seconds < duration - 0.05 and (not times or seconds > times[-1]):
                        offsets.append(total)
                        times.append(seconds)
                total += int(size)
                now = time.monotonic()
                if now-last_report >= .5:
                    fraction = min(.99, total/source_bytes)
                    engine.on_progress(f'正在查找分段位置 · {fraction:.0%}', 3+22*fraction)
                    if total and now-scan_started >= 2:
                        remaining = (source_bytes-total)*(now-scan_started)/total + source_bytes/(40*1024**2)
                        engine.on_estimate({'kind': 'live', 'remaining_seconds': max(1, remaining),
                                            'elapsed_seconds': now-engine.operation_started,
                                            'method': '分析关键帧及预计写入'})
                    last_report = now
            code = probe.wait()
            engine.check_cancel()
            if limits:
                limits.check_result(code, '')
        finally:
            if probe.poll() is None:
                probe.kill()
            if limits:
                limits.close()
            engine.process = None
    if code or not total or len(times) < count - 1:
        return None
    cuts = []
    first = 0
    for part in range(1, count):
        last = len(offsets) - (count - part)
        target = total * part / count
        near = min(last, bisect_left(offsets, target, first, last + 1))
        if near > first and abs(offsets[near - 1] - target) <= abs(offsets[near] - target):
            near -= 1
        cuts.append(times[near])
        first = near + 1
    return cuts


def split_video(core, engine, input_path, count, replace, cover_frame=None, auto_cover=False):
    from video_cover import apply_video_cover

    if type(count) is not int or not 2 <= count <= MAX_PARTS:
        raise core.ConversionError(f'请选择 2–{MAX_PARTS} 份。')
    source = Path(input_path).resolve()
    started = engine.operation_started = time.monotonic()
    engine.phase_times = []
    engine.eta_tail = 0
    engine.output_directory = source.parent
    engine.log_path = core.create_processing_log('视频等分', source.name) if engine.write_logs else None
    before = source.stat()
    engine.on_progress('正在分析视频', 2)
    info = engine.probe(source)
    video = core.main_video(info)
    if not video:
        raise core.ConversionError('找不到可以等分的视频轨道。')
    try:
        duration = float(info['format']['duration'])
        start = float(info['format'].get('start_time', 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise core.ConversionError('无法确定视频时长。') from exc
    if not math.isfinite(duration) or not math.isfinite(start) or duration <= 0:
        raise core.ConversionError('无法确定视频时长。')
    fps = engine._fps(video)
    if fps > 0 and duration * fps < count + 1:
        raise core.ConversionError('视频太短，请减少等分份数。')

    audios = [stream for stream in info.get('streams', []) if stream.get('codec_type') == 'audio']
    video_index = str(video['index'])
    indexes = [video_index, *(str(audio['index']) for audio in audios)]
    mapping = [option for index in indexes for option in ('-map', '0:' + index)]
    can_copy = video.get('codec_name') in ('h264', 'hevc', 'av1', 'mpeg4', 'vp9')
    if shutil.disk_usage(source.parent).free < before.st_size + 32 * 1024**2:
        raise core.ConversionError('原视频所在磁盘空间不足。', '请释放空间后重试。')
    cuts = None
    if can_copy:
        engine.on_progress('正在按数据量查找分段位置', 4)
        cuts = byte_balanced_cuts(engine, source, video_index, set(indexes), start, duration, count, core.NO_WINDOW)

    engine.on_progress('正在准备分段文件', 25)
    with tempfile.TemporaryDirectory(prefix='.mp4split-', dir=source.parent) as scratch:
        workspace = Path(scratch)
        parts_folder = workspace / 'parts'
        parts_folder.mkdir()
        pattern = str(parts_folder).replace('%', '%%') + '/part-%03d.mp4'

        def make_parts(points, codecs, stage, delta, copying=False):
            times = ','.join(f'{point:.6f}' for point in points)
            boundaries = [0, *points, duration]
            longest = max(b-a for a,b in zip(boundaries, boundaries[1:]))
            video_estimate = {k: v for k, v in video.items() if k != 'nb_frames'}
            reservation = engine.index_reservation(video_estimate, audios, longest + 2)
            args = ['-n', '-fflags', '+genpts', '-protocol_whitelist', 'file,pipe,crypto', '-i', source,
                    *mapping, '-map_metadata', '-1', '-map_chapters', '-1', *codecs,
                    '-f', 'segment', '-segment_format', 'mp4', '-segment_format_options', f'moov_size={reservation}',
                    '-segment_times', times, '-segment_time_delta', f'{delta:.6f}', '-reset_timestamps', '1',
                    '-segment_start_number', '1', pattern]
            progress = (before.st_size, lambda: sum(part.stat().st_size for part in parts_folder.glob('part-*.mp4'))) if copying else None
            engine.eta_tail = count * .8
            engine.announce_estimate(before.st_size/(40*1024**2) + engine.eta_tail, False, stage, kind='phase') if copying else None
            code = engine.run_ffmpeg(args, duration, stage, 25, 60, writes_output=True, byte_progress=progress)
            if code and ('moov atom not large enough' in engine.last_stderr.lower() or
                         'reserved_moov_size' in engine.last_stderr.lower()):
                for part in parts_folder.glob('part-*.mp4'):
                    part.unlink()
                args[args.index('-segment_format_options')+1] = 'movflags=+faststart'
                code = engine.run_ffmpeg(args, duration, stage+'（索引回退）', 25, 60,
                                         writes_output=True, byte_progress=progress)
            return sorted(parts_folder.glob('part-*.mp4')) if code == 0 else []

        def verify_parts(parts):
            if len(parts) != count:
                return False
            validation_started = time.monotonic()
            for number, part in enumerate(parts, 1):
                engine.on_progress(f'正在验证第 {number}/{count} 份', 85 + 13 * number / count)
                average = (time.monotonic()-validation_started)/(number-1) if number > 1 else .8
                engine.announce_estimate((count-number+1)*average, False, '正在验证分段', kind='phase')
                try:
                    data = engine.probe(part)
                    part_duration = float(data['format']['duration'])
                except (core.ConversionError, KeyError, TypeError, ValueError):
                    return False
                if not core.main_video(data) or not math.isfinite(part_duration) or part_duration <= 0:
                    return False
                code, _, _ = engine.capture([engine.ffmpeg, '-v', 'error', '-xerror', '-nostdin', '-i', part,
                                              '-map', '0:v:0', '-map', '0:a?', '-t', '0.5', '-f', 'null', '-'])
                if code:
                    return False
            return True

        parts = make_parts(cuts, ['-c', 'copy'], '正在无损等分', .00001, copying=True) if cuts else []
        sizes = [part.stat().st_size for part in parts]
        mean = sum(sizes) / count
        balanced = len(sizes) == count and all(abs(size - mean) <= mean * .3 for size in sizes)
        lossless = verify_parts(parts)
        if not lossless:
            for part in parts_folder.glob('part-*.mp4'):
                part.unlink()
            group_duration = duration / count
            if fps > 0 and group_duration * fps < 2:
                raise core.ConversionError('视频太短，请减少等分份数。')
            cuts = [group_duration * part for part in range(1, count)]
            audio_bitrate = sum(384000 if int(audio.get('channels', 2)) > 2 else 192000 for audio in audios)
            bitrate = max(64000, round(before.st_size * 8 / duration - audio_bitrate))
            codecs = ['-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p',
                      '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2',
                      '-b:v', str(bitrate), '-minrate', str(bitrate), '-maxrate', str(bitrate),
                      '-bufsize', str(bitrate * 2), '-x264-params', 'nal-hrd=cbr:open-gop=0',
                      '-force_key_frames', ','.join(f'{point:.6f}' for point in cuts)]
            for number, audio in enumerate(audios):
                codecs += [f'-c:a:{number}', 'aac', f'-b:a:{number}',
                           '384k' if int(audio.get('channels', 2)) > 2 else '192k']
            parts = make_parts(cuts, codecs, '正在重新编码并等分', .5 / fps if fps > 0 else .01)
            if not verify_parts(parts):
                raise core.ConversionError('生成的分段未通过播放验证。', '请尝试减少等分份数或检查源视频。')

        has_cover = False
        for part in parts:
            has_cover = apply_video_cover(engine, part, cover_frame, auto_cover)
        engine.check_cancel()
        current = source.stat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns):
            raise core.ConversionError('源视频在等分期间发生了变化，请重新添加。')
        parts_info = []
        for number, part in enumerate(parts, 1):
            name = f'{source.stem}（{number}）.mp4'
            parts_info.append({'name': name, 'bytes': part.stat().st_size})
            part.rename(parts_folder / name)

        suffix = 1
        while True:
            target = source.parent / (source.stem if suffix == 1 else f'{source.stem}（{suffix}）')
            engine.check_cancel()
            try:
                parts_folder.rename(target)
                break
            except FileExistsError:
                suffix += 1
    warning = '已无损等分，受关键帧分布影响，各份大小存在差异。' if lossless and not balanced else None
    if replace:
        if engine.cancelled.is_set():
            warning = '分段已保存，原视频已保留。'
        else:
            try:
                recycle_file(source)
            except OSError as exc:
                warning = f'分段已保存，原视频未移入回收站。{exc}'
    engine.log(f'已保存 {count} 份可独立播放的 MP4：{target}')
    if warning:
        engine.log(warning)
    return {'ok': True, 'source': str(source), 'output_dir': str(target), 'parts': parts_info, 'has_cover': has_cover,
            'warning': warning, 'elapsed_seconds': round(time.monotonic() - started, 2)}
