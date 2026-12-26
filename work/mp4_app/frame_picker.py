"""Silent, timestamp-based cover picker. Only the decoder thread touches FFmpeg."""
import os
import io
import queue
import threading
import time
import tkinter as tk

import av
import ttkbootstrap as ttk
from PIL import Image, ImageTk


def stamp(seconds):
    minutes, ms = divmod(round(seconds * 1000), 60000)
    return f'{minutes // 60:02}:{minutes % 60:02}:{ms // 1000:02}.{ms % 1000:03}'


def render(frame, bounds, aspect):
    angle = frame.rotation % 360
    w, h = frame.width * aspect, frame.height
    x, y = bounds[::-1] if angle in (90, 270) else bounds
    scale = min(x / w, y / h, 1)
    size = max(1, round(w * scale)), max(1, round(h * scale))
    plane = frame.reformat(width=size[0], height=size[1], format='rgb24').planes[0]
    image = Image.frombytes('RGB', size, bytes(plane), 'raw', 'RGB', plane.line_size)
    return image.rotate(angle, expand=True) if angle else image


def open_picker(dialog, present, source, accept, tools_dir):
    width = min(880, dialog.winfo_screenwidth() - 90)
    height = min(width * 9 // 16, max(180, dialog.winfo_screenheight() - 390))
    body = ttk.Frame(dialog, padding=12)
    body.pack(fill='both', expand=True)
    screen = tk.Canvas(body, width=width, height=height, bg='#090d12', highlightthickness=0)
    info = ttk.Frame(body)
    info.pack(fill='x', pady=(8, 0))
    caption = ttk.Label(info, text='正在读取视频…')
    caption.pack(side='left')
    hint = ttk.Label(info, text='空格 播放    ← → 逐帧    Tab + 滚轮 缩放    滚轮 平移')
    hint.pack(side='right')
    bar = tk.Canvas(body, height=98, bg="#172330", width=1, highlightthickness=0, cursor='hand2')
    bar.pack(fill='x', pady=6)
    controls = ttk.Frame(body)
    controls.pack(fill='x')
    screen.pack(fill='both', expand=True, before=info)
    for widget in (controls, bar, info):
        widget.pack_forget()
        widget.pack(side='bottom', fill='x', before=screen, pady=3)
    folder = str(tools_dir)
    if folder not in os.environ.get('PATH','').split(os.pathsep):
        os.environ['PATH'] = folder + os.pathsep + os.environ.get('PATH','')
    import mpv
    player = mpv.MPV(wid=str(screen.winfo_id()), config=False, pause=True,
                     keep_open='yes', hwdec='auto-safe', audio='no', sub='no',
                     osc=False, input_default_bindings=False, osd_level=0,
                     hr_seek_framedrop=True, demuxer_max_bytes='64MiB')
    player.play(str(source))
    duration = 0
    dragging = saving = False
    seek_at = last_quick = 0
    messages = queue.Queue()
    opened = time.monotonic()

    left = 0
    span = 0
    tab = False
    photos = {}
    thumbs = queue.Queue()
    tiles = queue.Queue()
    generation = 0
    pending = None
    target = 0


    def thumbnails():
        try:
            with av.open(str(source)) as media:
                v = next(s for s in media.streams.video if not s.disposition.value & s.disposition.attached_pic.value)
                v.thread_count = 1
                while True:
                    job = thumbs.get()
                    while not thumbs.empty():
                        job = thumbs.get()
                    if job is None:
                        return
                    number, moments, precise = job
                    previous = None
                    for sec in moments:
                        if not thumbs.empty():
                            break
                        try:
                            tick = (v.start_time or 0) + int(sec / v.time_base)
                            if previous is None or not precise:
                                media.seek(tick, stream=v)
                                sequence = media.decode(v)
                            for f in sequence:
                                if not thumbs.empty():
                                    break
                                if not precise or (f.pts is not None and f.pts >= tick):
                                    previous = f
                                    tiles.put((number, sec, render(f, (100, 56), float(v.sample_aspect_ratio or 1))))
                                    break
                        except (av.FFmpegError, ValueError):
                            previous = None
        except Exception:
            tiles.put((None, None, None))

    def refresh():
        nonlocal generation, pending
        pending = None
        if not duration:
            return
        generation += 1
        w = max(1, bar.winfo_width())
        count = max(1, round(w / 100))
        moments = [left + span * (i + .5) / count for i in range(count)]
        bar.delete('all')
        bar.create_rectangle(0, 24, w, 82, fill='#263849', outline='')
        for i, sec in enumerate(moments):
            x = i*w/count
            bar.create_line(x, 20, x, 82, fill='#52677a')
            label = stamp(left + span*i/count)
            bar.create_text(x+3, 10, text=label if span < 15 else label[:8],
                            font=('Consolas', 9), fill='#cedceb', anchor='w')
            bar.create_image(x+w/count/2, 53, tags='tile'+str(sec), image=photos.get(sec, ''))
        thumbs.put((generation, [s for s in moments if s not in photos], span/count < 3))
        draw(target, False)

    def schedule():
        nonlocal pending, generation
        generation += 1
        if pending is not None:
            dialog.after_cancel(pending)
        pending = dialog.after(85, refresh)

    def draw(t, follow=True):
        nonlocal left, span, target
        target = t
        if not span:
            span = duration
            schedule()
        if follow and (t < left or t > left + span):
            left = min(duration-span, max(0, t-span*.25))
            schedule()
        w = max(1, bar.winfo_width())
        x = max(2, min(w-2, (t-left)*w/(span or 1)))
        bar.delete('cursor')
        bar.create_line(x, 0, x, 83, width=2, fill='#ffffff', tags='cursor')
        bar.create_polygon(x-6, 0, x+6, 0, x, 9, fill='#ffffff', tags='cursor')
        bar.create_rectangle(0, 88, w, 94, fill='#384959', outline='', tags='cursor')
        bar.create_rectangle(left*w/duration, 88, (left+span)*w/duration, 94,
                             fill='#57affe', outline='', tags='cursor') if duration else None
        caption.configure(text=stamp(t) + ' / ' + stamp(duration))

    def set_tab(value):
        nonlocal tab
        tab = value
        return 'break'

    def wheel(e):
        nonlocal left, span
        if not duration or saving:
            return 'break'
        ratio = max(0, min(1, (e.x_root-bar.winfo_rootx()) / max(1,bar.winfo_width())))
        if tab:
            anchor = left + span*ratio
            span = min(duration, max(.25, span * (.65 if e.delta > 0 else 1/.65)))
            left = anchor - ratio*span
        else:
            left += span * (-.18 if e.delta > 0 else .18)
        left = max(0, min(duration-span, left))
        schedule()
        return 'break'

    def fit(event=None):
        nonlocal left, span
        left, span = 0, duration
        refresh()

    def pause():
        player.pause = True
        play.configure(text='播放')

    def toggle(event=None):
        if duration and not saving:
            if player.eof_reached:
                jump(0)
            player.pause = not player.pause
            play.configure(text='播放' if player.pause else '暂停')
        return 'break'

    def step(mode):
        nonlocal seek_at
        if duration and not dragging and not saving:
            pause()
            player.command('frame-back-step' if mode == 'prev' else 'frame-step')
            seek_at = time.monotonic()
            use.configure(state='disabled')
        return 'break'

    def jump(t, quick=False):
        nonlocal seek_at, last_quick
        if duration and not saving:
            pause()
            t = max(0, min(duration - .001, t))
            draw(t)
            use.configure(state='disabled')
            now = time.monotonic()
            if quick and now - last_quick < .055:
                return 'break'
            last_quick = seek_at = now
            player.seek(t, 'absolute', 'keyframes' if quick else 'exact')
        return 'break'

    navigating = False

    def scrub(event, release=False):
        nonlocal dragging, navigating, left
        if not dragging and not release:
            navigating = event.y >= 85 and span < duration
        dragging = not release
        if navigating:
            left = max(0, min(duration-span, duration*event.x/max(1,bar.winfo_width()) - span/2))
            draw(target, False)
            schedule()
            if release:
                navigating = False
            return
        jump(left + span*max(0, min(1, event.x/max(1, bar.winfo_width()))), dragging)

    def capture():
        try:
            image = player.screenshot_raw('video')
            image.thumbnail((1600,1600), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            image.save(buf, 'PNG')
            messages.put(buf.getvalue())
        except Exception as exc:
            messages.put(str(exc))

    def save(event=None):
        nonlocal saving
        if duration and not saving and not dragging and not seek_at and not player.seeking:
            pause()
            saving = True
            use.configure(state='disabled')
            threading.Thread(target=capture, daemon=True).start()
        return 'break'

    def button(text, action, side='left', style='secondary'):
        widget = ttk.Button(controls, text=text, command=action, takefocus=False, bootstyle=style)
        widget.pack(side=side, padx=3)
        return widget

    play = button('播放', toggle, style='primary')
    button('−5 秒', lambda: jump(target-5))
    button('上一帧', lambda: step('prev'))
    button('下一帧', lambda: step('next'))
    button('+5 秒', lambda: jump(target+5))
    use = button('用作封面', save, 'right', 'primary')
    button('取消', dialog.destroy, 'right')
    screen.bind('<Button-1>', toggle)
    clicks = queue.SimpleQueue()
    player.register_key_binding('MBTN_LEFT', lambda: clicks.put(True))
    bar.bind('<Button-1>', scrub)
    bar.bind('<B1-Motion>', scrub)
    bar.bind('<ButtonRelease-1>', lambda e: scrub(e, True))
    button('全片', fit)
    use.configure(state='disabled')
    bar.bind('<Configure>', lambda e: schedule())
    dialog.bind('<KeyPress-Tab>', lambda e: set_tab(True))
    dialog.bind('<KeyRelease-Tab>', lambda e: set_tab(False))
    dialog.bind('<FocusOut>', lambda e: set_tab(False) if e.widget == dialog else None)
    dialog.bind('<MouseWheel>', wheel)
    dialog.minsize(720, 425)
    for key, action in [('space', toggle), ('Left', lambda e: step('prev')),
                        ('Right', lambda e: step('next')), ('Return', save),
                        ('Shift-Left', lambda e: jump(target-5)), ('Shift-Right', lambda e: jump(target+5)),
                        ('Escape', lambda e: dialog.destroy())]:
        dialog.bind('<'+key+'>', action)

    def hover(e):
        bar.delete('hover')
        x = max(0, min(bar.winfo_width(), e.x))
        bar.create_line(x, 21, x, 83, fill='#62d6ff', tags='hover')
        center = max(50, min(bar.winfo_width()-50, x))
        bar.create_rectangle(center-49, 0, center+49, 20, fill='#172330', outline='', tags='hover')
        bar.create_text(center, 10, text=stamp(left+span*x/max(1,bar.winfo_width())),
                        fill='#62d6ff', font=('Consolas',9), tags='hover')

    bar.bind('<Motion>', hover)
    bar.bind('<Leave>', lambda e: bar.delete('hover'))
    def poll():
        nonlocal duration, seek_at, saving
        while not clicks.empty():
            clicks.get()
            toggle()
        while not tiles.empty():
            n, sec, tile = tiles.get()
            if n is None:
                hint.configure(text='缩略图不可用，仍可拖动定位')
            elif n == generation:
                photos[sec] = ImageTk.PhotoImage(tile, master=bar)
                bar.itemconfigure('tile'+str(sec), image=photos[sec])
                if len(photos) > 180:
                    photos.pop(next(iter(photos)))
        if not messages.empty():
            result = messages.get()
            if isinstance(result, bytes):
                dialog.destroy()
                accept(result)
                return
            saving = False
            hint.configure(text='取帧失败，请重新定位')
        if not duration:
            duration = player.duration or 0
            if not duration and time.monotonic()-opened > 6:
                caption.configure(text='未能读取视频，请检查文件')
        if duration and not dragging and not saving:
            t = player.time_pos
            if t is not None and not player.seeking and time.monotonic()-seek_at > .09:
                seek_at = 0
                if not span or abs(t-target) > .00001 or use.instate(['disabled']):
                    draw(t, not player.pause or t != target)
                    use.configure(state='normal')
                if player.eof_reached:
                    play.configure(text='播放')
        dialog.after(25, poll)

    def cleanup(e):
        if e.widget == dialog:
            thumbs.put(None)
            threading.Thread(target=player.terminate, daemon=True).start()

    present(dialog, screen)
    dialog.bind('<Destroy>', cleanup, add='+')
    threading.Thread(target=thumbnails, daemon=True).start()
    poll()

