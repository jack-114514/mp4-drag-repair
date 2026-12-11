"""Silent hover preview for the playlist, with one cancellable frame reader."""
import queue
import threading
import time
import tkinter as tk

from video_join import LOCAL_INPUT, media_duration

PREVIEW_WIDTH = 192
PREVIEW_HEIGHT = 108


class HoverPreview:
    def __init__(self, panel, root, style, core):
        self.root = root
        self.style = style
        self.core = core
        self.engine = core.Engine()
        self.frames = queue.Queue()
        self.busy = False
        self.timer = None
        self.path = None
        self.generation = 0
        self.media = None
        self.anchor = None
        self.requested = None
        self.last_request = None
        self.next_frame = 0
        self.fraction = 0
        self.photo = None
        self.image = tk.Canvas(panel, height=PREVIEW_HEIGHT, width=1, highlightthickness=0)
        self.image.pack(fill='x')
        self.picture = self.image.create_image(0, PREVIEW_HEIGHT / 2)
        self.track = tk.Canvas(panel, height=17, width=1, highlightthickness=0)
        self.track.pack(fill='x')
        self.image.bind('<Configure>', self.draw)
        self.track.bind('<Configure>', self.draw)
        self.track.bind('<<ThemeChanged>>', self.draw)

    def draw(self, event=None):
        self.image.configure(background=self.style.colors.dark)
        self.image.coords(self.picture, self.image.winfo_width() / 2, PREVIEW_HEIGHT / 2)
        self.track.configure(background=self.style.colors.bg)
        self.track.delete('all')
        width = max(1, self.track.winfo_width() - 12)
        head = 6 + self.fraction * width
        self.track.create_line(6, 8, 6 + width, 8, fill=self.style.colors.secondary, width=3)
        self.track.create_line(6, 8, head, 8, fill=self.style.colors.info, width=3)
        self.track.create_oval(head - 4, 4, head + 4, 12, fill=self.style.colors.info, outline='')

    def hover(self, path, x=None):
        if path is None:
            self.pause()
            return
        fraction = None if x is None else min(1, max(0, (x - 6) / max(1, self.track.winfo_width() - 12)))
        if path != self.path:
            self.pause()
            self.path = path
            self.media = self.anchor = self.last_request = None
            self.requested = fraction or 0
            self.next_frame = time.monotonic() + .12
            self.photo = None
            self.image.itemconfigure(self.picture, image='')
            self.fraction = self.requested
            self.draw()
        elif fraction is not None:
            self.requested = fraction
            self.fraction = fraction
            self.draw()
        self.schedule()

    def pause(self, event=None):
        if self.path is not None:
            self.path = None
            self.generation += 1
            if self.busy:
                self.engine.stop()

    def clear(self):
        self.pause()
        self.photo = None
        self.fraction = 0
        self.image.itemconfigure(self.picture, image='')
        self.draw()

    def schedule(self):
        if self.timer is None:
            self.timer = self.root.after(55, self.tick)

    def tick(self):
        self.timer = None
        if self.busy:
            try:
                generation, data, media, position, error = self.frames.get_nowait()
            except queue.Empty:
                self.schedule()
                return
            self.busy = False
            if generation == self.generation:
                if error:
                    return
                self.media = media
                if self.anchor is None:
                    self.anchor = (time.monotonic(), position)
                duration, _ = media
                if data:
                    self.photo = tk.PhotoImage(master=self.root, data=data, format='png')
                    self.image.itemconfigure(self.picture, image=self.photo)
                if self.requested is None:
                    self.fraction = position / duration
                    self.draw()
        if self.path is None:
            return
        now = time.monotonic()
        if now >= self.next_frame:
            media = self.media
            fraction = self.requested
            position = 0
            if media:
                duration, _ = media
                if fraction is not None:
                    self.anchor = (now, fraction * duration)
                start, anchor = self.anchor
                position = min(duration - min(.12, duration / 4), anchor + now - start)
                if fraction is None and position == self.last_request:
                    return
            self.last_request = position
            self.requested = None
            self.next_frame = now + .25
            self.engine.cancelled.clear()
            self.busy = True
            threading.Thread(target=self.read_frame, args=(self.generation, self.path, media, position, fraction),
                             daemon=True).start()
        self.schedule()

    def read_frame(self, generation, path, media, position, fraction):
        data, error = b'', False
        try:
            if media is None:
                info = self.engine.probe(path, timeout=4)
                video = self.core.main_video(info)
                duration = media_duration(info.get('format', {}))
                if not video or not duration:
                    raise self.core.ConversionError('无法预览此片段。')
                media = duration, video['index']
                position = min(duration - min(.12, duration / 4), (fraction or 0) * duration)
            _, index = media
            args = [self.engine.ffmpeg, '-v', 'error', '-nostdin', '-ss', f'{position:.4f}',
                    *LOCAL_INPUT, '-i', path, '-map', f'0:{index}', '-frames:v', '1',
                    '-filter_threads', '1', '-vf',
                    f'scale={PREVIEW_WIDTH}:{PREVIEW_HEIGHT}:force_original_aspect_ratio=decrease:'
                    'force_divisible_by=2:reset_sar=1,'
                    f'pad={PREVIEW_WIDTH}:{PREVIEW_HEIGHT}:(ow-iw)/2:(oh-ih)/2',
                    '-c:v', 'png', '-threads', '1', '-f', 'image2pipe', '-']
            code, data, _ = self.engine.capture(args, timeout=4)
            error = bool(code) or (not data and position == 0)
        except Exception:
            error = True
        finally:
            self.frames.put((generation, data, media, position, error))
