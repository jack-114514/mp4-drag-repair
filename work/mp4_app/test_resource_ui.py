"""Check shared resource controls and the settings used by queued work."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from tkinter import filedialog
from unittest.mock import patch

from tkinterdnd2 import TkinterDnD

import app_ui
import mp4_normalizer as core


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


def run_test(folder):
    sources = [folder / 'first.mp4', folder / 'second.mp4']
    subprocess.run([core.Engine().ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=s=96x64:d=0.5',
                    '-f', 'lavfi', '-i', 'sine=d=0.5', '-c:v', 'libx264', '-c:a', 'aac', sources[0]], check=True)
    shutil.copyfile(*sources)
    report = folder / 'result.json'
    recorded = []
    first_started = threading.Event()
    finish_first = threading.Event()
    original_convert = app_ui.convert_audio

    def record_limits(core_module, engine, path, replace):
        recorded.append(engine.resource_limits)
        if len(recorded) == 1:
            first_started.set()
            if not finish_first.wait(5):
                raise AssertionError('Timed out waiting for the shared setting to change')
        return original_convert(core_module, engine, path, replace)

    class TrialWindow(TkinterDnD.Tk):
        def __init__(self):
            super().__init__()
            self.after(650, self.exercise_controls)

        def button(self, label):
            return next(w for w in widgets(self) if w.winfo_class() == 'TButton' and w.cget('text') == label)

        def select_mode(self, mode, manual=None):
            self.button('资源限制').invoke()
            dialog = next(w for w in self.winfo_children() if w.winfo_class() == 'Toplevel')
            picker, = [w for w in widgets(dialog) if w.winfo_class() == 'TCombobox']
            original_mode = picker.get()
            picker.set(mode)
            picker.event_generate('<<ComboboxSelected>>')
            entries = [w for w in widgets(dialog) if w.winfo_class() == 'TSpinbox']
            if manual is not None:
                assert all(entry.instate(['!disabled']) for entry in entries)
                for entry, value in zip(entries, manual):
                    entry.set(value)
            else:
                expected = mode.rstrip('%')
                assert [entry.get() for entry in entries] == [expected] * 3
                assert all(entry.instate(['disabled']) for entry in entries)
            self.button('保存').invoke()
            return original_mode

        def exercise_controls(self):
            try:
                shared = self.button('资源限制')
                for name in app_ui.OPERATIONS.values():
                    self.button(name).invoke()
                    self.update_idletasks()
                    assert self.button('资源限制') is shared and shared.winfo_viewable(), name
                assert self.select_mode('不限') == '不限'
                self.select_mode('80%')
                assert self.select_mode('30%') == '80%'
                assert self.select_mode('手动', ['67', '42', '35']) == '30%'
                self.button('添加文件').invoke()
                self.button('开始转换').invoke()
                assert first_started.wait(3)
                self.button('一键修复').invoke()
                assert self.select_mode('50%') == '手动'
                self.button('视频转音频').invoke()
            finally:
                finish_first.set()

    with patch.dict(os.environ, {'MP4FIX_CONFIG': str(folder / 'settings.json')}), \
            patch.object(core, 'LOG_DIR', folder / 'logs'), patch.object(TkinterDnD, 'Tk', TrialWindow), \
            patch.object(filedialog, 'askopenfilenames', return_value=tuple(map(str, sources))), \
            patch.object(app_ui, 'convert_audio', side_effect=record_limits):
        core.gui([], smoke_seconds=4, result_file=report)
    payload = json.loads(report.read_text(encoding='utf-8'))
    assert payload['ok'], payload['errors']
    assert recorded == [core.ResourceLimits(67, 42, 35), core.ResourceLimits(50, 50, 50)], recorded
    assert all(source.with_suffix('.m4a').is_file() for source in sources), payload['jobs']


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='mp4-resource-ui-') as directory:
        run_test(Path(directory))
    print('Global resource limits UI test passed.')
