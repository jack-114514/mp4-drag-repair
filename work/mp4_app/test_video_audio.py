"""Exercise audio extraction with generated video files."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest.mock import patch

import mp4_normalizer as core
from video_audio import convert_audio


def run_tests():
    engine = core.Engine()
    engine.write_logs = False
    with tempfile.TemporaryDirectory(prefix='mp4-audio-test-') as directory:
        folder = Path(directory)

        def make_video(name, *audio_args, codec='aac'):
            path = folder / name
            subprocess.run([engine.ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                            'color=s=96x64:d=0.5', *audio_args, '-c:v', 'libx264', '-c:a', codec, path], check=True)
            return path

        def packet_hashes(path, stream):
            data = subprocess.check_output([engine.ffprobe, '-v', 'error', '-select_streams', stream,
                                            '-show_packets', '-show_data_hash', 'sha256',
                                            '-show_entries', 'packet=data_hash', '-of', 'json', path])
            return [packet['data_hash'] for packet in json.loads(data)['packets']]

        source = make_video('旅途.片段.mkv', '-f', 'lavfi', '-i', 'sine=r=32000:d=0.5',
                            '-f', 'lavfi', '-i', 'sine=r=48000:d=0.5', '-map', '0:v', '-map', '1:a',
                            '-map', '2:a', '-disposition:a:0', '0', '-disposition:a:1', 'default')
        original = source.read_bytes()
        target = source.with_suffix('.m4a')
        result = convert_audio(core, engine, source)
        assert Path(result['output']) == target
        assert source.read_bytes() == original
        streams = engine.probe(target)['streams']
        assert [(s['codec_type'], s['codec_name'], s['sample_rate']) for s in streams] == [('audio', 'aac', '48000')]
        assert packet_hashes(source, 'a:1') == packet_hashes(target, 'a:0')

        for codec, extension in [('flac', '.flac'), ('libmp3lame', '.mp3'), ('libopus', '.opus')]:
            video = make_video(codec + '.mkv', '-f', 'lavfi', '-i', 'sine=r=48000:d=0.5', codec=codec)
            result = convert_audio(core, engine, video)
            audio = video.with_suffix(extension)
            assert Path(result['output']) == audio
            assert packet_hashes(video, 'a:0') == packet_hashes(audio, 'a:0')

        def expect_failure(path, exception):
            with patch('video_audio.recycle_file') as recycle:
                try:
                    convert_audio(core, engine, path, replace=True)
                except exception:
                    recycle.assert_not_called()
                    assert path.is_file()
                else:
                    raise AssertionError(f'Expected conversion to fail for {path}')

        previous = target.read_bytes()
        expect_failure(source, core.ConversionError)
        assert target.read_bytes() == previous
        silent = make_video('silent.mp4')
        expect_failure(silent, core.ConversionError)
        assert not silent.with_suffix('.m4a').exists()

        replaced = folder / 'replaced.mkv'
        shutil.copyfile(source, replaced)

        def recycle_after_publish(path):
            assert path.with_suffix('.m4a').is_file()
            path.unlink()

        with patch('video_audio.recycle_file', side_effect=recycle_after_publish) as recycle:
            convert_audio(core, engine, replaced, replace=True)
            recycle.assert_called_once_with(replaced)
        assert not replaced.exists()

        def cancel_after_verification(_stage, progress):
            if progress == 98:
                engine.stop()

        cancelled = folder / 'cancelled.mkv'
        shutil.copyfile(source, cancelled)
        engine.on_progress = cancel_after_verification
        expect_failure(cancelled, core.Cancelled)
        assert not cancelled.with_suffix('.m4a').exists()
        assert not list(folder.glob('.mp4audio-*'))
    print('Audio conversion tests passed.')


if __name__ == '__main__':
    run_tests()
