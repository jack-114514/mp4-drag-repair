"""Themed local UI. All Tk operations stay on the main thread."""
from collections import deque
import datetime
import io
import json
import math
import os
from pathlib import Path
import queue
import threading
import time
import uuid
from video_audio import convert_audio, set_cover
from video_cover import cover_jpeg, first_frame, replace_video_cover
from video_join import JoinInputError, JoinMissingError, join_video
from video_preview import HoverPreview
from video_split import MAX_PARTS, split_video

THEMES = {'深海蓝': 'superhero', '极夜黑': 'darkly', '明亮蓝': 'cosmo', '薄荷绿': 'minty'}
MODES = {'仅无损封装（推荐）': 'remux', '自动修复（允许转码）': 'auto', '强制转换 H.264': 'encode'}
SPEEDS = {'均衡（推荐）': 'balanced', '速度优先': 'fast', '画质优先': 'quality'}
CHECKS = {'快速检查': False, '完整检查': True}
SYSTEM_COVER = '系统默认封面'
OPERATIONS = {'repair': '一键修复', 'resize': '降低分辨率', 'split': '视频等分', 'join': '视频拼接',
              'audio': '视频转音频'}


def config_file():
    override = os.environ.get('MP4FIX_CONFIG')
    return Path(override) if override else Path(os.environ.get('LOCALAPPDATA', '.'))/'MP4一拖修复'/'设置.json'


def load_config():
    try:
        value = json.loads(config_file().read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def size_text(n):
    if n >= 1024**3:
        return f'{n/1024**3:.2f} GB'
    if n >= 1024**2:
        return f'{n/1024**2:.1f} MB'
    return f'{max(1, round(n/1024))} KB' if n else '0 B'


def split_size(n):
    for unit, scale in (('GB', 10**9), ('MB', 10**6), ('KB', 10**3)):
        if n >= scale:
            return f'{n/scale:.2f} {unit}'
    return f'{int(n)} B'


def reflow(frame, widgets, gap=5, right_align=None):
    """Lay out controls at their requested size, starting a new line as needed."""
    width = frame.winfo_width()
    if width <= 1:
        return False
    widgets = list(widgets)
    visible = set(widgets)
    for child in frame.winfo_children():
        if child not in visible and child.winfo_manager() == 'place':
            child.place_forget()
    x = y = height = 0
    for widget in widgets:
        item_width, item_height = widget.winfo_reqwidth(), widget.winfo_reqheight()
        if x and x + item_width > width:
            x, y, height = 0, y + height + gap, 0
        if widget is right_align and x:
            x = max(x, width - item_width)
        current = widget.place_info()
        if current.get('x') != str(x) or current.get('y') != str(y):
            widget.place(x=x, y=y)
        x += item_width + gap
        height = max(height, item_height)
    target_h = y + height
    if str(frame.cget('height')) != str(target_h):
        frame.configure(height=target_h)
        return True
    return False


def run_gui(core, initial_files, smoke_seconds=None, result_file=None, smoke_cancel_after=None,
            initial_full_check=False, smoke_theme=None, smoke_font=None):
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import filedialog, messagebox
    import ttkbootstrap as ttk
    from tkinterdnd2 import TkinterDnD, DND_FILES
    try:
        core.ctypes.windll.user32.SetProcessDpiAwarenessContext(core.ctypes.c_void_p(-4))
    except Exception:
        pass
    root = TkinterDnD.Tk()
    cfg = load_config()
    pane_fraction = cfg.get('pane_fraction')
    if type(pane_fraction) not in (int, float) or not 0 <= pane_fraction <= 1:
        pane_fraction = None
    theme_name = cfg.get('theme', '深海蓝')
    if theme_name not in THEMES:
        theme_name = '深海蓝'
    style = ttk.Style(theme=THEMES[theme_name])
    root.title(core.APP_NAME+' v'+core.VERSION+' · 快速检查')
    w = min(1180, root.winfo_screenwidth()-70)
    h = min(840, root.winfo_screenheight()-85)
    root.geometry(f'{w}x{h}')
    root.minsize(min(w, 520), min(h, 400))
    if smoke_seconds and os.environ.get('MP4FIX_TEST_SIZE'):
        root.geometry(os.environ['MP4FIX_TEST_SIZE'])
    if (core.ROOT/'app.ico').exists():
        root.iconbitmap(str(core.ROOT/'app.ico'))
    errors = []
    active_dialog = None
    dialog_focus = None
    native_dialog_depth = 0

    def main_visible():
        return root.state() in ('normal', 'zoomed') and root.winfo_viewable()

    def dialog_available():
        return main_visible() and active_dialog is None and not native_dialog_depth and root.grab_current() is None

    def native_dialog(action, *args, **kwargs):
        nonlocal native_dialog_depth
        kwargs.setdefault('parent', root)
        native_dialog_depth += 1
        try:
            return action(*args, **kwargs)
        finally:
            native_dialog_depth -= 1
            if not native_dialog_depth and active_dialog is not None:
                root.after_idle(resume_dialog)

    def create_dialog(title):
        dialog = tk.Toplevel(root)
        dialog.withdraw()
        dialog.title(title)
        dialog.transient(root)
        ico = core.ROOT/'app.ico'
        if ico.exists():
            try:
                dialog.iconbitmap(str(ico))
            except Exception:
                pass
        return dialog

    def resume_dialog():
        if active_dialog is not None and not native_dialog_depth and main_visible():
            if active_dialog.state() == 'withdrawn':
                active_dialog.deiconify()
            if active_dialog.winfo_viewable():
                active_dialog.lift()
                dialog_focus.focus_set()

    def present_dialog(dialog, focus):
        nonlocal active_dialog, dialog_focus
        active_dialog, dialog_focus = dialog, focus

        def dismissed(event):
            nonlocal active_dialog, dialog_focus
            if event.widget == dialog and dialog == active_dialog:
                active_dialog = dialog_focus = None

        dialog.bind('<Destroy>', dismissed)
        dialog.bind('<Map>', lambda event: resume_dialog() if event.widget == dialog else None)
        resume_dialog()

    window_error = None

    def callback_error(kind, value, tb):
        if len(errors) < 20:
            errors.append(str(value))
        if window_error is not None:
            window_error.set('窗口操作遇到错误：'+str(value))

    root.report_callback_exception = callback_error
    started = time.monotonic()
    font_size = tk.StringVar(value=str(cfg.get('font_size', 14)))
    if font_size.get() not in ('12', '14', '16'):
        font_size.set('14')
    theme_var = tk.StringVar(value=theme_name)
    named_fonts = {name: tkfont.nametofont(name) for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont')}
    title_font = tkfont.Font(family='Microsoft YaHei UI', size=24, weight='bold')
    small_font = tkfont.Font(family='Microsoft YaHei UI', size=12)
    settings_font = tkfont.Font(family='Microsoft YaHei UI', size=13)

    class OptionTip:
        delay = 450

        def __init__(self, widget, text):
            self.widget = widget
            self.text = text
            self.timer = None
            self.toplevel = None
            widget.bind('<Enter>', self.enter, add='+')
            widget.bind('<Leave>', self.leave, add='+')
            widget.bind('<ButtonPress>', self.leave, add='+')

        def enter(self, event):
            self.leave()
            self.timer = root.after(self.delay, self.show)

        def leave(self, event=None):
            if self.timer is not None:
                root.after_cancel(self.timer)
                self.timer = None
            if self.toplevel is not None:
                self.toplevel.destroy()
                self.toplevel = None

        def show(self):
            self.timer = None
            if not main_visible() or active_dialog is not None or native_dialog_depth or (
                    not smoke_seconds and root.focus_displayof() is None):
                return
            pointer_x, pointer_y = self.widget.winfo_pointerxy()
            widget_x, widget_y = self.widget.winfo_rootx(), self.widget.winfo_rooty()
            widget_width, widget_height = self.widget.winfo_width(), self.widget.winfo_height()
            if not (widget_x <= pointer_x < widget_x+widget_width and widget_y <= pointer_y < widget_y+widget_height):
                pointer_x, pointer_y = widget_x+widget_width//2, widget_y+widget_height//2
            popup = self.toplevel = tk.Toplevel(root)
            popup.withdraw()
            popup.overrideredirect(True)
            popup.transient(root)
            popup.attributes('-transparentcolor', '#ff00ff')
            canvas = tk.Canvas(popup, bd=0, highlightthickness=0)
            canvas.configure(bg='#ff00ff')
            canvas.pack()
            text = canvas.create_text(0, 0, text=self.text, font=settings_font, fill='white',
                                      width=305, anchor='nw')
            x1, y1, x2, y2 = canvas.bbox(text)
            width, height = x2-x1+24, y2-y1+16
            tail, gap, radius = 9, 12, 9
            canvas.configure(width=width, height=height+tail)
            left, top = root.winfo_rootx(), root.winfo_rooty()
            right, bottom = left+root.winfo_width(), top+root.winfo_height()
            x = min(max(pointer_x-width//2, left+4), right-width-4)
            above = pointer_y+gap+tail+height > bottom
            y = pointer_y-gap-tail-height if above else pointer_y+gap
            start = 0 if above else tail
            end = start+height
            canvas.create_polygon(
                0,start+radius, 0,start, radius,start, width-radius,start, width,start, width,start+radius,
                width,end-radius, width,end, width-radius,end, radius,end, 0,end, 0,end-radius,
                fill='black', smooth=True)
            anchor = min(max(pointer_x-x, 14), width-14)
            base = end-1 if above else start+1
            canvas.create_polygon(anchor-8,base, anchor,end+tail if above else 0, anchor+8,base, fill='black')
            canvas.coords(text, 12, start+8)
            canvas.tag_raise(text)
            popup.geometry(f'+{x}+{y}')
            popup.deiconify()
    def apply_fonts(event=None):
        n = int(font_size.get())
        for font in named_fonts.values():
            font.configure(family='Microsoft YaHei UI', size=n)
        root.option_add('*Font', named_fonts['TkDefaultFont'])
        title_font.configure(size=n+10)
        small_font.configure(size=max(12, n-1))
        settings_font.configure(size=max(11, n-1))
        style.configure('Treeview', font=named_fonts['TkDefaultFont'], rowheight=max(38, int(n*2.8)))
        style.configure('Join.Treeview', rowheight=max(24, n + 12))
        style.configure('Treeview.Heading', font=('Microsoft YaHei UI', n, 'bold'))
        style.configure('TButton', padding=(12, 8))
        style.configure('TCombobox', padding=(6, 5))
        style.configure('TNotebook.Tab', padding=(14, 8))
        root.event_generate('<<ReflowLayout>>', when='tail')
    apply_fonts()
    shell = ttk.Frame(root, padding=(26, 22, 26, 18))
    shell.pack(fill='both', expand=True)
    shell.columnconfigure(0, weight=1)
    shell.rowconfigure(1, weight=1)
    header = ttk.Frame(shell)
    header.grid(row=0, column=0, sticky='ew')
    header_line = ttk.Frame(header)
    header_line.pack(fill='x')
    app_title = ttk.Label(header_line, text='MP4 一拖修复', font=title_font)
    tools = ttk.Frame(header_line)
    appearance = ttk.Frame(header_line)
    subtitle = ttk.Label(header, text='可将视频或文件夹拖到窗口任意位置 · 本地离线处理',
                         font=small_font, style='Muted.TLabel')
    subtitle.pack(fill='x', pady=(4, 0))
    ttk.Label(appearance, text='主题', font=small_font).grid(row=0, column=0, padx=(0, 8))
    theme_box = ttk.Combobox(appearance, textvariable=theme_var, values=list(THEMES), state='readonly', width=8)
    theme_box.grid(row=0, column=1)
    ttk.Label(appearance, text='字号', font=small_font).grid(row=0, column=2, padx=(14, 8))
    font_box = ttk.Combobox(appearance, textvariable=font_size, values=['12', '14', '16'], state='readonly', width=3)
    font_box.grid(row=0, column=3)
    font_box.bind('<<ComboboxSelected>>', apply_fonts)

    viewport = tk.Canvas(shell, width=1, height=1, bd=0, highlightthickness=0, yscrollincrement=1)
    viewport.grid(row=1, column=0, sticky='nsew', pady=(14, 0))
    page_scroll = ttk.Scrollbar(shell, orient='vertical', command=viewport.yview)
    page_scroll.grid(row=1, column=1, sticky='ns', pady=(14, 0))
    # Reserve the scrollbar width so showing it cannot trigger a different layout.
    shell.columnconfigure(1, minsize=page_scroll.winfo_reqwidth())
    viewport.configure(yscrollcommand=page_scroll.set)
    page = ttk.Frame(viewport)
    page.columnconfigure(0, weight=1)
    page.rowconfigure(0, weight=1)
    page_window = viewport.create_window((0, 0), window=page, anchor='nw')

    body = ttk.Frame(page)
    body.grid(row=0, column=0, sticky='nsew')
    body.columnconfigure(0, weight=1)
    body.rowconfigure(0, weight=1)
    left = ttk.Frame(body)
    left.grid(row=0, column=0, sticky='nsew')
    left.columnconfigure(0, weight=1)
    left.rowconfigure(0, weight=1)
    divider_width = 16
    pane_divider = tk.Canvas(body, width=divider_width, height=1, bd=0, highlightthickness=0,
                             cursor='sb_h_double_arrow', takefocus=True)
    pane_divider.grid(row=0, column=1, sticky='ns')
    divider_dragging = False
    right_panel = ttk.Frame(body)
    right_panel.grid(row=0, column=2, sticky='nsew')
    resource_bar = ttk.Frame(right_panel)
    resource_bar.grid(row=0, column=0, columnspan=2, sticky='ew', padx=8, pady=(0, 8))
    settings_title = ttk.Label(right_panel, font=('Microsoft YaHei UI', 15, 'bold'))
    settings_title.grid(row=1, column=0, sticky='w', padx=8, pady=(0, 6))
    right_panel.columnconfigure(0, weight=1)
    right_panel.rowconfigure(2, weight=1)
    settings_canvas = tk.Canvas(right_panel, width=352, height=150, bd=0, highlightthickness=0, yscrollincrement=1)
    settings_canvas.grid(row=2, column=0, sticky='nsew')
    settings_scroll = ttk.Scrollbar(right_panel, orient='vertical', command=settings_canvas.yview)
    settings_scroll.grid(row=2, column=1, sticky='ns')
    settings_canvas.configure(yscrollcommand=settings_scroll.set)
    right = ttk.Frame(settings_canvas, padding=(8, 2, 8, 6))
    settings_window = settings_canvas.create_window((0, 0), window=right, anchor='nw')
    panels = {feature: ttk.Frame(right) for feature in OPERATIONS}
    repair_settings = panels['repair']
    active_page = 'repair'
    option_tips = []
    settings_stacked = False

    def scroll_page(event):
        if event.delta and viewport.yview() != (0.0, 1.0):
            viewport.yview_scroll(round(-event.delta * .4), 'units')
            return 'break'

    def scroll_settings(event):
        if event.widget == listing and listing.yview() != (0.0, 1.0):
            return
        if settings_stacked or active_page == 'join':
            scroll_page(event)
            return 'break'
        if event.delta and settings_canvas.yview() != (0.0, 1.0):
            for tip in option_tips:
                tip.leave()
            pixels = max(1, round(abs(event.delta)*.4))
            settings_canvas.yview_scroll(-pixels if event.delta > 0 else pixels, 'units')
        return 'break'

    wheel_tag = 'SettingsWheel'
    root.bind_class(wheel_tag, '<MouseWheel>', scroll_settings)

    def bind_settings_wheel(widget):
        # Run before the combobox class binding so scrolling never changes a setting.
        widget.bindtags((wheel_tag, *widget.bindtags()))
        for child in widget.winfo_children():
            bind_settings_wheel(child)
    notebook = ttk.Notebook(left)
    notebook.grid(row=0, column=0, sticky='nsew')
    task_tab, log_tab, help_tab = (ttk.Frame(notebook, padding=8) for _ in range(3))
    notebook.add(task_tab, text='任务列表')
    notebook.add(log_tab, text='处理记录')
    notebook.add(help_tab, text='使用帮助')
    columns = ('name', 'size', 'status', 'time', 'eta', 'cover')
    tree = ttk.Treeview(task_tab, columns=columns, show='headings', selectmode='extended', height=3)
    for col, title, width in [('name', '文件', 140), ('size', '大小', 103), ('status', '状态 / 处理方式', 146), ('time', '用时', 88), ('eta', '预计剩余', 112), ('cover', '封面', 130)]:
        tree.heading(col, text=title)
        tree.column(col, width=width, minwidth=70, stretch=False)
    task_tab.rowconfigure(0, weight=1)
    task_tab.columnconfigure(0, weight=1)
    tree.grid(row=0, column=0, sticky='nsew')
    yscroll = ttk.Scrollbar(task_tab, orient='vertical', command=tree.yview)
    yscroll.grid(row=0, column=1, sticky='ns')
    xscroll = ttk.Scrollbar(task_tab, orient='horizontal', command=tree.xview)
    xscroll.grid(row=1, column=0, sticky='ew')
    auto_width = tk.BooleanVar(value=cfg.get('auto_width', True) is not False)
    saved_widths = cfg.get('task_widths', {})
    if not auto_width.get() and isinstance(saved_widths, dict):
        for key in columns:
            value = saved_widths.get(key)
            if type(value) is int and 70 <= value <= 10000:
                tree.column(key, width=value)
    for key in columns:
        align = 'w' if key in ('name', 'status') else 'center'
        tree.column(key, anchor=align)
        tree.heading(key, anchor=align)
    grid_tools = ttk.Frame(task_tab)
    grid_tools.grid(row=2, column=0, columnspan=2, sticky='ew', pady=(5, 0))
    ttk.Checkbutton(grid_tools, text='自动拉伸', variable=auto_width, bootstyle='round-toggle',
                    command=lambda: layout_table()).pack(side='left')
    ttk.Label(grid_tools, text='拖动分隔线调整列宽，双击适应内容',
              font=small_font).pack(side='right')
    dividers = []
    rules = []
    grid_color = '#778da3'

    def paint_rows(*args):
        if args:
            yscroll.set(*args)
        used = 0
        y = 1
        while y < tree.winfo_height():
            iid = tree.identify_row(y+1)
            if not iid:
                if used:
                    break
                y += 1
                continue
            box = tree.bbox(iid)
            if not box or box[1] + box[3] <= y:
                break
            y = box[1] + box[3]
            if used == len(rules):
                rule = tk.Frame(tree, background=grid_color)
                rule.bind('<MouseWheel>', lambda e: tree.event_generate('<MouseWheel>', delta=e.delta))
                rules.append(rule)
            rules[used].configure(background=grid_color)
            rules[used].place(x=1, y=y-1, relwidth=1, height=1)
            used += 1
        for rule in rules[used:]:
            rule.place_forget()

    def layout_table(event=None):
        nonlocal grid_color
        if drag:
            return
        font = named_fonts['TkDefaultFont']
        bg, fg = (tree.winfo_rgb(c) for c in (style.colors.inputbg, style.colors.inputfg))
        grid_color = '#' + ''.join(f'{round((a*.82+b*.18)/257):02x}' for a,b in zip(bg,fg))
        for line in dividers:
            line.configure(background=grid_color)
        style.configure('Tasks.Treeview', rowheight=font.metrics('linespace')+7)
        if auto_width.get() and tree.winfo_width() > 10:
            visible = tree['displaycolumns']
            samples = dict(name='视频文件名_示例', size='999.9 MB', status='状态 / 处理方式',
                           time='00:00:00', eta='约 00:00:00', cover=SYSTEM_COVER)
            widths = {k: max(66, font.measure(samples[k])+12) for k in visible}
            extra = max(0, tree.winfo_width()-4-sum(widths.values()))
            name_extra = round(extra * 0.68)
            widths['name'] += name_extra
            widths['status'] += extra - name_extra
            for k,w in widths.items():
                if tree.column(k,'width') != w:
                    tree.column(k, width=w)
        position_columns()
        paint_rows()

    def fit_column(event):
        if event.widget == tree and tree.identify_region(event.x,event.y) != 'separator':
            return play(event) if tree.identify_region(event.x,event.y) == 'cell' else 'break'
        start_column(event)
        if drag:
            col = drag['column']
            drag.clear()
            auto_width.set(False)
            measure = named_fonts['TkDefaultFont'].measure
            width = max([measure(tree.heading(col,'text'))+24] +
                        [measure(tree.set(i,col))+16 for i in tree.get_children()])
            tree.column(col,width=max(70,min(10000,width)))
            position_columns()
        return 'break'

    drag = {}

    def drag_column(event):
        if drag:
            width = max(70, drag['width'] + event.x_root - drag['x'])
            auto_width.set(False)
            tree.column(drag['column'], width=width)
            position_columns()
            return 'break'

    def start_column(event):
        if event.widget == tree:
            if tree.identify_region(event.x, event.y) != 'separator':
                return
            index = int(tree.identify_column(event.x)[1:]) - 1
            if index < 0:
                return 'break'
            col = tree['displaycolumns'][index]
        else:
            col = event.widget.column_id
        drag.update(column=col, width=tree.column(col, 'width'), x=event.x_root)
        return 'break'

    def end_column(event):
        if drag:
            drag.clear()
            return 'break'

    def position_columns(*args):
        if args:
            xscroll.set(*args)
        visible = tree['displaycolumns']
        total = sum(tree.column(c, 'width') for c in visible)
        x = 1 - round(tree.xview()[0] * total)
        for i, divider in enumerate(dividers):
            if i >= len(visible):
                divider.place_forget()
                continue
            divider.column_id = visible[i]
            x += tree.column(visible[i], 'width')
            divider.place(x=x-1, y=0, width=1, relheight=1)
            divider.lift()

    for column in columns:
        line = tk.Frame(tree, background='#778da3', cursor='sb_h_double_arrow')
        line.bind('<Enter>', lambda e: e.widget.configure(background=style.colors.info))
        line.bind('<Leave>', lambda e: e.widget.configure(background=grid_color))
        line.bind('<Double-1>', fit_column)
        line.bind('<Button-1>', start_column)
        line.bind('<B1-Motion>', drag_column)
        line.bind('<ButtonRelease-1>', end_column)
        dividers.append(line)
    tree.configure(style='Tasks.Treeview', displaycolumns=columns, yscrollcommand=paint_rows, xscrollcommand=position_columns)
    tree.bind('<Configure>', layout_table, add='+')
    tree.bind('<Button-1>', start_column)
    tree.bind('<B1-Motion>', drag_column)
    tree.bind('<ButtonRelease-1>', end_column)
    log_text = tk.Text(log_tab, wrap='word', height=4, bd=0, font=named_fonts['TkTextFont'], state='disabled')
    log_text.pack(side='left', fill='both', expand=True)
    log_scroll = ttk.Scrollbar(log_tab, command=log_text.yview)
    log_scroll.pack(side='right', fill='y')
    log_text.configure(yscrollcommand=log_scroll.set)
    help_text = tk.Text(help_tab, wrap='word', bd=0, height=4, font=named_fonts['TkTextFont'])
    help_scroll = ttk.Scrollbar(help_tab, command=help_text.yview)
    help_scroll.pack(side='right', fill='y')
    help_text.pack(fill='both', expand=True)
    help_text.configure(yscrollcommand=help_scroll.set)
    help_text.insert('end', '怎么用\n先用顶部按钮切换页面，再添加文件或拖到窗口任意位置。'
        '一键修复页支持批量添加，关闭“拖入即开始”后可以先排好任务，再点击“开始修复”。'
        '左右并排时，拖动任务区和设置区之间的分隔线可以调整宽度。\n\n'
        '降低分辨率\n添加一个视频，选择目标档位后点击“另存并开始”。\n\n'
        '视频等分\n添加一个视频，填入份数后查看估算，再点击“开始等分”。'
        '每份都是可单独播放的 MP4，保存到源视频旁的新文件夹。默认保留原视频。\n\n'
        '视频拼接\n先添加开头视频，再拖入其余视频。确认列表顺序后点击“开始拼接”。'
        '相容的视频无损合并，规格不同时自动统一格式。拼接后的 MP4 保存到首段所在文件夹。'
        '片段格式有误时，可按提示将它添加到“一键修复”。切换页面会保留拼接列表。\n\n'
        '视频转音频\n添加一个或多个视频，点击“开始转换”无损提取同名音频，按原音轨编码选择格式，保存到各自原视频所在文件夹。'
        '默认保留原视频。勾选“替换原视频”后，音频验证并保存成功才会回收原视频。\n\n'
        '资源限制\n各功能页共用一套设置。可选“不限”、80%、50%、30%，也可手动调整 CPU、内存和 GPU。'
        '队列中的每个文件开始处理时会读取最新设置。\n\n'
        '一键修复\n默认“仅无损封装”，直接复制原始视频和全部音轨，保留画质及音质。'
        '无法无损封装时提示原因并保留源文件。接受画质或音质损失时，可手动选择“自动修复（允许转码）”。\n\n'
        '怎么更快\n推荐使用快速检查。'
        '需要转码时实测 NVIDIA / Intel / AMD 硬件编码器，自动选择可用 GPU，否则使用 CPU。速度优先可进一步减少编码计算，但压缩效率和细节可能变化。'
        '分辨率与帧率不会为提速而降低。\n\n'
        '检查的区别\n快速检查会验证容器、编码、时长、帧数，并解码 5 个位置；不等于全片检查。'
        '完整检查会逐帧解码，长视频会明显更慢。\n\n'
        '预计时间\n分析后给出初步用时范围；处理过程中根据实际速度更新剩余时间。'
        '会记住这台电脑成功任务的平均速度，逐步校准估计；不会保存视频内容或文件名。'
        '首次估计较粗，文件损坏、长关键帧间隔和磁盘忙碌均可能增加时间。\n\n'
        '批量智能筛选\n可一次拖入多个文件。跳过通过兼容性和解码检查的 MP4，'
        '其余文件默认无损封装为 MP4。默认快速抽查、替换源文件，每批保存一份日志。\n\n'
        '输出与日志\n修复后沿用原主名，扩展名为 .mp4。勾选“使用原文件名”时，同名结果会放到新建的“修复结果”文件夹。替换前默认完整解码。'
        '勾选“快速替换验证”且检查方式为快速检查时，只解码关键位置，适合想缩短大文件处理时间时使用。'
        '双击已完成任务播放；选择任务可查看日志或视频信息。\n\n'
        '边界\n不会恢复下载时已丢失的视频数据。修复格式不能解除 Telegram 上传大小限制。'
        '保留主视频及全部音轨，移除封面、字幕、数据轨和章节以提高兼容性。\n\n'
        '分享给别人\n支持 Windows 10 / 11 的 64 位电脑。自带 Python 运行环境和 FFmpeg，'
        '无需另装依赖，不要求安装 NVIDIA 显卡。GPU 编码不可用时自动使用 CPU。\n\n'
        '开源组件\nFFmpeg / FFprobe（GPLv3），ttkbootstrap 1.20.3（MIT），tkinterdnd2。\n'
        'https://github.com/israel-dryer/ttkbootstrap\n'
        '更多通用功能可参考：\nhttps://github.com/eibols/ffmpeg_batch\nhttps://github.com/mifi/lossless-cut')
    help_text.configure(state='disabled')

    saved_mode = cfg.get('mode') if cfg.get('lossless_default') else 'remux'
    mode_var = tk.StringVar(value=next((k for k, v in MODES.items() if v == saved_mode), next(iter(MODES))))
    speed_var = tk.StringVar(value=next((k for k, v in SPEEDS.items() if v == cfg.get('speed')), next(iter(SPEEDS))))
    check_var = tk.StringVar(value=list(CHECKS)[1] if initial_full_check or cfg.get('full_check_enabled', False)
                             else list(CHECKS)[0])
    destination_var = tk.StringVar(value=cfg.get('destination', ''))
    autostart = tk.BooleanVar(value=cfg.get('autostart', True))
    smart_scan = tk.BooleanVar(value=cfg.get('smart_scan', False))
    replace_source = tk.BooleanVar(value=cfg.get('replace_source', smart_scan.get()))
    fast_replace = tk.BooleanVar(value=cfg.get('fast_replace', False))
    original_name = tk.BooleanVar(value=cfg.get('original_name', smart_scan.get()))
    use_gpu = tk.BooleanVar(value=cfg.get('use_gpu', True))
    auto_close = tk.BooleanVar(value=cfg.get('auto_close', False))
    configured_limits = cfg.get('resource_limits', {})
    if not isinstance(configured_limits, dict):
        configured_limits = {}
    limits = core.ResourceLimits(*(value if type(value) is int and 0 <= value <= 100 else 0
                                   for value in (configured_limits.get(key) for key in ('cpu', 'memory', 'gpu'))))
    limit_presets = {'不限': core.ResourceLimits(),
                     **{f'{percent}%': core.ResourceLimits(percent, percent, percent) for percent in (80, 50, 30)}}

    def limit_mode():
        return next((name for name, preset in limit_presets.items() if preset == limits), '手动')

    def limit_summary():
        mode = limit_mode()
        return limits.describe() if mode == '手动' else mode
    regular_settings = [False, False, next(iter(MODES))]
    def smart_defaults():
        if smart_scan.get():
            regular_settings[:] = [replace_source.get(), original_name.get(), mode_var.get()]
            replace_source.set(True)
            original_name.set(True)
            mode_var.set(next(iter(MODES)))
        else:
            for variable, previous in zip((replace_source, original_name, mode_var), regular_settings):
                variable.set(previous)

    options_grid = ttk.Frame(repair_settings)
    options_grid.pack(fill='x')
    options_grid.columnconfigure(0, weight=1)
    options_grid.columnconfigure(1, weight=1)
    smart_toggle = ttk.Checkbutton(options_grid, text='批量智能筛选', variable=smart_scan,
                                   command=smart_defaults, bootstyle='round-toggle')
    smart_toggle.grid(row=0, column=0, sticky='w', pady=3)
    option_tips.append(OptionTip(smart_toggle, '批量检查文件，跳过通过检查的 MP4，只修复需要处理的文件。开启时默认替换源文件，同名时自动编号。'))
    option_widgets = {}
    for index, (label, var, tip_text) in enumerate([
        ('使用 GPU 加速', use_gpu, '需要转码时优先使用可用的 GPU 编码器，失败时自动改用 CPU。无损封装用不到 GPU。'),
        ('替换原文件', replace_source, '修复结果通过检查后，替换原目录中的源文件。已有同名 MP4 时自动加（1）、（2）等编号。检查失败时保留源文件。'),
        ('快速替换验证', fast_replace, '选择快速检查时，替换前只解码抽查关键位置，可缩短处理时间。选择完整检查时仍逐帧验证。'),
        ('使用原文件名', original_name, '输出沿用原文件主名，扩展名为 .mp4。遇到同名文件时另建“修复结果”文件夹，保留原名。'),
        ('拖入即开始', autostart, '拖入或添加文件后立即按当前设置处理。关闭后可先整理队列，再点击“开始修复”。'),
        ('成功后关闭', auto_close, '队列里的文件全部修复或跳过后自动关闭窗口。遇到失败或取消时保留窗口。'),
    ], start=1):
        option = ttk.Checkbutton(options_grid, text=label, variable=var)
        option.grid(row=index//2, column=index%2, sticky='w', pady=3)
        option_tips.append(OptionTip(option, tip_text))
        option_widgets[label] = option
    ttk.Button(options_grid, text='查看日志', command=lambda: open_log_directory(), bootstyle='info-outline',
               padding=(8, 3)).grid(row=3, column=1, sticky='w', pady=3)

    ttk.Separator(repair_settings).pack(fill='x', pady=8)
    selectors = ttk.Frame(repair_settings)
    selectors.pack(fill='x')
    selectors.columnconfigure(1, weight=1)
    for row, (label, var, choices) in enumerate([
        ('修复方式', mode_var, MODES), ('转码速度', speed_var, SPEEDS), ('检查方式', check_var, CHECKS),
    ]):
        ttk.Label(selectors, text=label, font=settings_font).grid(row=row, column=0, sticky='w', padx=(0, 12))
        ttk.Combobox(selectors, textvariable=var, values=list(choices), state='readonly', width=1,
                     font=settings_font).grid(row=row, column=1, sticky='ew', pady=2)
    mode_box = selectors.grid_slaves(row=0, column=1)[0]
    ttk.Separator(repair_settings).pack(fill='x', pady=8)
    dest_label = ttk.Label(repair_settings, font=settings_font, wraplength=318, bootstyle='info')
    dest_label.pack(fill='x', pady=(0, 4))
    def update_dest():
        destination = '原目录（替换原文件）' if replace_source.get() else destination_var.get() or '原文件所在文件夹'
        dest_label.configure(text='输出到 '+destination)
        if '使用原文件名' in option_widgets:
            option_widgets['使用原文件名'].configure(state='disabled' if replace_source.get() else 'normal')
    update_dest()
    replace_source.trace_add('write', lambda *_: update_dest())
    def choose_destination():
        folder = native_dialog(filedialog.askdirectory, title='选择修复结果的保存位置')
        if folder:
            destination_var.set(folder)
            update_dest()
    dest_buttons = ttk.Frame(repair_settings)
    dest_buttons.pack(fill='x')
    ttk.Button(dest_buttons, text='选择目录', command=choose_destination, bootstyle='primary-outline')
    ttk.Button(dest_buttons, text='恢复默认', command=lambda: (destination_var.set(''), update_dest()),
               bootstyle='info-outline')
    repair_start = ttk.Button(repair_settings, text='开始修复', command=lambda: start_repair(),
                              bootstyle='primary', state='disabled')
    repair_start.pack(fill='x', pady=(12, 0))

    def edit_resource_limits():
        if not dialog_available():
            return
        dialog = create_dialog('全局资源限制')
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='性能档位').grid(row=0, column=0, sticky='w', pady=(0, 8))
        mode = tk.StringVar(value=limit_mode())
        preset_box = ttk.Combobox(body, textvariable=mode, values=(*limit_presets, '手动'), width=9,
                                  state='readonly')
        preset_box.grid(row=0, column=1, sticky='e', pady=(0, 8))
        choices = ('不限', *(str(n) for n in range(1, 101)))
        entries = []
        for row, label in enumerate(('CPU 上限（%）', '内存上限（%）', 'GPU 平均占用目标（%）'), 1):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky='w', pady=4, padx=(0, 14))
            entry = ttk.Spinbox(body, values=choices, width=8)
            entry.grid(row=row, column=1, sticky='e', pady=4)
            entries.append(entry)

        def show_preset(event=None):
            preset = limit_presets.get(mode.get())
            for entry, value in zip(entries, preset if preset is not None else limits):
                entry.state(['!disabled'])
                if preset is not None or event is None:
                    entry.set(str(value) if value else '不限')
                if preset is not None:
                    entry.state(['disabled'])

        preset_box.bind('<<ComboboxSelected>>', show_preset)
        show_preset()
        ttk.Label(body, text='所有功能页共用设置，每个文件开始处理时应用。'
                             '\n内存上限按电脑总内存换算。GPU 档位控制硬件转码的平均占用，瞬时读数可能更高。',
                  justify='left', wraplength=430).grid(row=4, columnspan=2, sticky='w', pady=(10, 12))
        buttons = ttk.Frame(body)
        buttons.grid(row=5, columnspan=2, sticky='ew')

        def apply():
            nonlocal limits
            selected = limit_presets.get(mode.get())
            if selected is None:
                values = [entry.get().strip().removesuffix('%').strip() for entry in entries]
                try:
                    selected = core.ResourceLimits(*(0 if value == '不限' else int(value) for value in values))
                    if any(not 0 <= value <= 100 for value in selected):
                        raise ValueError()
                except ValueError:
                    native_dialog(messagebox.showerror, '资源限制', '请输入 0–100 之间的整数，0 表示不限。', parent=dialog)
                    return
            with job_lock:
                limits = selected
            join_preview.engine.resource_limits = limits
            limit_label.configure(text=limit_summary())
            update_batch_estimate()
            save_config()
            dialog.destroy()

        ttk.Button(buttons, text='保存', command=apply, bootstyle='primary').pack(side='right')
        ttk.Button(buttons, text='取消', command=dialog.destroy).pack(side='right', padx=8)
        dialog.bind('<Escape>', lambda event: dialog.destroy())
        present_dialog(dialog, preset_box)

    resource_button = ttk.Button(resource_bar, text='资源限制', command=edit_resource_limits,
                                 bootstyle='info-outline')
    resource_button.pack(side='left', padx=(0, 8))
    limit_label = ttk.Label(resource_bar, text=limit_summary(), font=small_font, bootstyle='info', wraplength=180)
    limit_label.pack(side='left', fill='x', expand=True)
    actions = ttk.Frame(left)
    actions.grid(row=1, column=0, sticky='ew', pady=(12, 0))
    secondary_actions = ttk.Frame(left)
    secondary_actions.grid(row=2, column=0, sticky='ew', pady=(8, 0))
    footer = ttk.Frame(page)
    footer.grid(row=1, column=0, sticky='ew', pady=(16, 0))
    idle_status = {'repair': '添加视频后开始修复', 'resize': '添加视频后选择目标分辨率',
                   'split': '添加视频后选择等分份数', 'join': '添加首段视频，再拖入其余片段',
                   'audio': '添加视频后开始转换'}
    activity = {feature: {'status': status, 'estimate': '', 'percent': 0, 'output': None, 'logs': deque(maxlen=200)}
                for feature, status in idle_status.items()}
    state = tk.StringVar(value=idle_status['repair'])
    window_error = state
    summary = tk.StringVar(value='0 个任务')
    hardware_var = tk.StringVar(value='正在识别 CPU 和 GPU…')
    estimate_var = tk.StringVar(value='预计用时：分析视频后显示；处理时自动更新')
    batch_estimate_var = tk.StringVar()
    hardware_label = ttk.Label(footer, textvariable=hardware_var, font=small_font, style='Muted.TLabel')
    hardware_label.pack(fill='x', pady=(0, 4))
    estimate_label = ttk.Label(footer, bootstyle='info', font=small_font)
    estimate_label.pack(fill='x', pady=(0, 5))
    def update_estimate_label(*_):
        estimate_label.configure(text='    '.join(filter(None, (estimate_var.get(), batch_estimate_var.get()))))
    estimate_var.trace_add('write', update_estimate_label)
    batch_estimate_var.trace_add('write', update_estimate_label)
    update_estimate_label()
    status_label = ttk.Label(footer, textvariable=state)
    status_label.pack(fill='x')
    progress = ttk.Progressbar(footer, maximum=100, bootstyle='primary')
    progress.pack(fill='x', pady=(8, 8))
    bottom = ttk.Frame(footer)
    bottom.pack(fill='x')
    summary_label = ttk.Label(bottom, textvariable=summary, font=small_font, style='Muted.TLabel')
    mode_badge = tk.StringVar()
    badge_label = ttk.Label(bottom, textvariable=mode_badge, font=small_font, style='Muted.TLabel')

    def show_activity():
        data = activity[active_page]
        state.set(data['status'])
        estimate_var.set(data['estimate'])
        progress['value'] = data['percent']

    def update_activity(feature=None, **values):
        feature = feature or active_page
        activity[feature].update(values)
        if feature == active_page:
            show_activity()

    events, pending = queue.Queue(), queue.Queue()
    job_lock = threading.Lock()
    running_feature = [None]
    rows = {}
    busy, quitting = threading.Event(), threading.Event()
    current = [None]
    current_started = [0]
    engine = core.Engine(lambda stage, val: events.put(('progress', stage, val)))
    engine.on_estimate = lambda value: events.put(('estimate', '', value))
    hardware_data = [None]
    estimate_events = []
    batch_estimates = []
    if smoke_seconds:
        batch_estimate_var.trace_add('write', lambda *_: batch_estimates.append(batch_estimate_var.get()))
    inspection_running = threading.Event()
    inspector = core.Engine()
    failures = {}
    failure_window = None
    join_repair_prompts = {}
    def log_ui(text, feature=None):
        feature = feature or active_page
        line = datetime.datetime.now().strftime('%H:%M:%S')+'  '+text+'\n'
        activity[feature]['logs'].append(line)
        if feature != active_page:
            return
        log_text.configure(state='normal')
        log_text.insert('end', line)
        if int(log_text.index('end-1c').split('.')[0]) > 900:
            log_text.delete('1.0', '200.0')
        log_text.see('end')
        log_text.configure(state='disabled')

    def show_page_log():
        log_text.configure(state='normal')
        log_text.delete('1.0', 'end')
        log_text.insert('end', ''.join(activity[active_page]['logs']))
        log_text.see('end')
        log_text.configure(state='disabled')
    def paint_text_widgets():
        viewport.configure(background=style.colors.bg)
        settings_canvas.configure(background=style.colors.bg)
        is_dark = style.theme.name in ('superhero', 'darkly')
        style.configure('Muted.TLabel', foreground='#a3b8cc' if is_dark else '#495057', background=style.colors.bg)
        for widget in (log_text, help_text):
            widget.configure(background=style.colors.inputbg, foreground=style.colors.inputfg,
                             insertbackground=style.colors.inputfg, selectbackground=style.colors.primary)
    def change_theme(event=None):
        for tip in option_tips:
            tip.leave()
        style.theme_use(THEMES[theme_var.get()])
        apply_fonts()
        paint_text_widgets()
    theme_box.bind('<<ComboboxSelected>>', change_theme)
    paint_text_widgets()
    def show_mode(check_all=None):
        mode = '完整检查（较慢）' if (CHECKS[check_var.get()] if check_all is None else check_all) else '快速检查'
        if active_page in ('split', 'join', 'audio'):
            mode = OPERATIONS[active_page]
        badge = 'v'+core.VERSION+' · '+mode+' · 本机离线处理'
        if badge != mode_badge.get():
            mode_badge.set(badge)
        root.title(core.APP_NAME+' v'+core.VERSION+' · '+OPERATIONS[active_page])
    show_mode()
    def row_update(iid, status=None, elapsed=None):
        row = rows[iid]
        if status is not None:
            row['status'] = status
        if elapsed is not None:
            row['time'] = core.Engine._clock(elapsed)
        name = Path(row['source']).name
        if row['feature'] == 'join':
            name += f' · {len(row["options"]["join_sources"])} 段'
        feature = row['feature']
        default_cover = SYSTEM_COVER
        cover_mode = cover_modes[feature]
        if row.get('cover_first') or cover_mode == 'first':
            default_cover = '首帧'
        elif feature != 'audio' and cover_mode == 'image':
            default_cover = '已选图片' if feature in cover_images else '待选图片'
        cover = row.get('cover_label', default_cover)
        tree.item(iid, values=(name, size_text(row['size']), row['status'], row['time'], row.get('eta', '分析后显示'), cover))
    active_run = {}
    batch_rates = {}

    def job_sources(row, options):
        return {path.casefold() for path in options.get('join_sources') or (row['source'],)}

    def job_profile(feature, options, resource_limits):
        if feature in ('join', 'audio'):
            return (feature, resource_limits)
        keys = ('mode', 'speed', 'smart_scan', 'use_gpu', 'full_check', 'replace_source',
                'fast_replace', 'resolution', 'split_count')
        return (*[options[key] for key in keys], resource_limits)

    def submit(only=None, overrides=None):
        if only is None:
            only = [iid for iid, row in rows.items()
                    if row['feature'] == active_page and row['status'] == '等待开始']
        only = set(only)
        waiting = [(iid, row) for iid, row in rows.items() if iid in only]
        if not waiting:
            return
        feature = waiting[0][1]['feature']
        active_sources = {source for row in rows.values() if row['status'] in ('排队中', '处理中')
                          for source in job_sources(row, row['options'])}
        available = [(iid, row) for iid, row in waiting
                     if job_sources(row, overrides or {}).isdisjoint(active_sources)]
        if not available:
            update_activity(feature, status='该视频已在处理队列中，请完成后再试')
            return False
        waiting = available
        cover_mode = cover_modes[feature]
        missing_covers = [row for _, row in waiting
                          if feature != 'audio' and cover_mode == 'image'
                          and 'cover_frame' not in row and not row.get('cover_first')]
        if missing_covers:
            data = cover_images.get(feature) or browse_picture()
            if data is None:
                return False
            for row in missing_covers:
                row.update(cover_frame=data, cover_label='已选图片')
        options = {'mode': MODES[mode_var.get()], 'speed': SPEEDS[speed_var.get()],
                   'full_check': CHECKS[check_var.get()],
                   'destination': None if replace_source.get() else destination_var.get() or None,
                   'smart_scan': smart_scan.get(), 'replace_source': replace_source.get(),
                   'fast_replace': fast_replace.get(),
                   'original_name': original_name.get(),
                   'use_gpu': use_gpu.get(), 'batch_log': None, 'resolution': None,
                   'split_count': None, 'split_recycle': False, 'join_sources': None}
        options.update(overrides or {})
        if feature == 'audio':
            options.update(smart_scan=False, replace_source=False, destination=None, audio_recycle=audio_recycle.get())
        if options['smart_scan']:
            try:
                batch_log = core.create_processing_log('批量修复', f'批量智能筛选 · {len(waiting)} 个文件')
            except OSError as exc:
                update_activity(feature, status='无法创建批量日志：'+str(exc))
                return False
            options['batch_log'] = str(batch_log)
        with job_lock:
            for iid, row in waiting:
                failures.pop(iid, None)
                active_run[iid] = (auto_close.get() and feature == 'repair', None)
                row.update(options=options, prediction=None, remaining=None, eta='分析后显示', time='—')
                auto_cover = 'cover_frame' not in row and (row.get('cover_first', False) or cover_mode == 'first')
                if 'cover_frame' not in row:
                    row['cover_label'] = '首帧' if auto_cover else SYSTEM_COVER
                row_update(iid, '排队中')
                row['result'] = None
                job_options = dict(options, cover_frame=row.get('cover_frame'),
                                   auto_cover=auto_cover)
                pending.put((iid, row['source'], feature, job_options))
        return True
    extensions = {'.mp4', '.mkv', '.mov', '.m4v', '.ts', '.mts', '.m2ts', '.vss', '.ssv', '.tsv', '.css', '.avi', '.webm', '.flv', '.wmv'}
    video_filters = [('视频文件', ' '.join('*'+ext for ext in sorted(extensions))), ('所有文件', '*.*')]

    def add_files(paths, feature='repair', start=True, join_sources=None):
        expanded = []
        for item in paths:
            path = Path(item)
            if path.is_dir():
                try:
                    expanded.extend(p for p in sorted(path.iterdir()) if p.is_file() and p.suffix.lower() in extensions)
                except OSError as exc:
                    log_ui('无法读取文件夹 '+str(path)+'：'+str(exc), feature)
            else:
                expanded.append(path)
        active_sources = {row['source'].casefold() for row in rows.values()
                          if row['feature'] == feature and row['status'] in ('等待开始', '排队中', '处理中')}
        added = []
        for path in expanded:
            try:
                path = path.resolve()
                if not path.is_file() or str(path).casefold() in active_sources:
                    continue
                iid = uuid.uuid4().hex
                size = sum(Path(source).stat().st_size for source in join_sources) if join_sources else path.stat().st_size
                rows[iid] = {'source': str(path), 'size': size, 'status': '等待开始',
                             'time': '—', 'result': None, 'feature': feature}
                if join_sources:
                    rows[iid]['options'] = {'join_sources': join_sources}
                tree.insert('', 'end', iid=iid)
                if feature != active_page:
                    tree.detach(iid)
                row_update(iid)
                added.append(iid)
                active_sources.add(str(path).casefold())
            except OSError as exc:
                log_ui('无法添加 '+str(path)+'：'+str(exc), feature)
        if start and feature == 'repair' and autostart.get():
            submit([iid for iid, row in rows.items() if row['feature'] == feature and row['status'] == '等待开始'])
        return added

    def queue_operation(source, feature, options):
        source = str(source)
        if any(row['source'].casefold() == source.casefold() and row['status'] in ('排队中', '处理中')
               for row in rows.values()):
            update_activity(feature, status='该视频已在处理队列中，请完成后再试')
            return False
        iids = add_files([source], feature=feature, start=False, join_sources=options.get('join_sources'))
        if not iids:
            update_activity(feature, status='无法添加该视频，请确认原文件仍在原位置')
            return False
        if feature in draft_covers:
            rows[iids[0]].update(draft_covers[feature])
        submitted = submit(iids, {'smart_scan': False, 'replace_source': False, **options})
        if not submitted:
            for iid in iids:
                tree.delete(iid)
                del rows[iid]
        return submitted

    def selected_row():
        return next((rows[iid] for iid in tree.selection() if rows[iid]['feature'] == active_page), None)
    def open_output():
        row = selected_row()
        result = (row.get('result') or {}) if row else {}
        output = result.get('output') if row else activity[active_page]['output']
        folder = Path(result['output_dir']) if result.get('output_dir') else (
            Path(output).parent if output else Path(row['source']).parent if row else None)
        if row is None and active_page == 'split':
            folder = result_path
        if folder and folder.is_dir():
            os.startfile(str(folder))
    def play(event=None):
        row = selected_row()
        result = (row.get('result') or {}) if row else {}
        if result.get('parts'):
            show_split_result(result)
            return
        output = result.get('output')
        if output and Path(output).is_file():
            os.startfile(output)
    def open_log_directory():
        try:
            core.LOG_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(str(core.LOG_DIR))
        except OSError as exc:
            update_activity(status='无法打开日志目录：'+str(exc))

    def inspect_file(source, feature, purpose='info'):
        if inspection_running.is_set():
            return False
        inspection_running.set()
        inspector.cancelled.clear()
        inspector.resource_limits = limits
        def job():
            try:
                data = inspector.probe(source)
                events.put((purpose, (feature, source), data))
            except Exception as exc:
                events.put(('info_error', (feature, purpose, source), str(exc)))
            finally:
                inspection_running.clear()
        threading.Thread(target=job, daemon=True).start()
        update_activity(feature, status='正在读取视频信息…')
        return True

    def inspect_selected():
        row = selected_row()
        if row:
            source = row['source'] if Path(row['source']).is_file() else (row.get('result') or {}).get('output')
            if source and not inspect_file(source, active_page):
                update_activity(status='正在读取其他视频，请稍候')
            elif not source:
                update_activity(status='找不到可查看的视频文件')
        else:
            update_activity(status='请先选择一个任务，再查看视频信息')

    form_labels = []

    def form_label(panel, *, pady=(0, 8), **options):
        label = ttk.Label(panel, wraplength=300, **options)
        label.pack(fill='x', pady=pady)
        form_labels.append(label)
        return label

    audio_panel = panels['audio']
    audio_recycle = tk.BooleanVar(value=False)

    modes = {'manual': '从视频选帧', 'first': '使用首帧', 'image': '选择图片', 'none': SYSTEM_COVER}
    saved_cover_modes = cfg.get('cover_modes', {})
    if not isinstance(saved_cover_modes, dict):
        saved_cover_modes = {}
    cover_modes = {}
    for feature in OPERATIONS:
        mode = 'none' if feature == 'audio' else saved_cover_modes.get(feature, 'none')
        if mode == 'video':
            mode = 'first'
        cover_modes[feature] = mode if mode in modes else 'none'
    cover_images = {}
    draft_covers = {}
    cover_buttons = {}

    def remember_cover(feature, mode):
        cover_modes[feature] = mode
        for key, button in cover_buttons[feature].items():
            button.configure(bootstyle='primary' if key == mode else 'info-outline')
        for iid, row in rows.items():
            if row['feature'] == feature and row['status'] in ('等待开始', '失败', '已取消'):
                row_update(iid)
        save_config()

    def browse_picture():
        image = native_dialog(filedialog.askopenfilename, title='选择封面图片',
                              filetypes=[('封面图片', '*.jpg *.jpeg *.png *.webp')])
        if image:
            try:
                from PIL import Image
                data = Path(image).read_bytes()
                with Image.open(io.BytesIO(data), formats=['JPEG', 'PNG', 'WEBP']) as picture:
                    picture.verify()
                return data
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                update_activity(status='无法读取封面图片 · ' + str(exc))

    def start_audio():
        if not any(row['feature'] == 'audio' and row['status'] == '等待开始' for row in rows.values()):
            update_activity('audio', status='请先添加要转换的视频')
            return
        submit()

    form_label(audio_panel, text='无损提取原音轨，自动选择音频格式。\n同名音频保存到原视频所在文件夹。')
    ttk.Checkbutton(audio_panel, text='替换原视频（移入回收站）', variable=audio_recycle).pack(anchor='w')
    form_label(audio_panel, text='音频验证并保存成功后才会回收原视频。', font=small_font, pady=(6, 10))
    audio_start = ttk.Button(audio_panel, text='开始转换', command=start_audio, bootstyle='primary', state='disabled')
    audio_start.pack(fill='x')

    def pick_frame(source, accept):
        dialog = create_dialog('从视频选帧 · ' + source.name)
        try:
            from frame_picker import open_picker
            open_picker(dialog, present_dialog, source, accept, core.TOOLS_DIR)
        except (ImportError, OSError, RuntimeError) as exc:
            dialog.destroy()
            update_activity(status='无法打开选帧窗口 · ' + str(exc))

    def choose_cover(feature, mode):
        if inspection_running.is_set():
            update_activity(feature, status='正在处理文件，请稍候')
            return
        selected = [iid for iid in tree.selection() if rows[iid]['feature'] == feature]
        editable = ('等待开始', '失败', '已取消')
        if not selected:
            selected = [iid for iid, row in rows.items()
                        if row['feature'] == feature and row['status'] == '等待开始']
            if not selected and feature == 'audio':
                completed = [iid for iid, row in rows.items() if row['feature'] == feature
                             and (row.get('result') or {}).get('output')]
                if len(completed) == 1:
                    selected = completed
        iid = selected[0] if len(selected) == 1 else None
        row = rows[iid] if iid else None
        output = (row.get('result') or {}).get('output') if row else None
        if row and row['status'] not in editable and not output:
            update_activity(feature, status='请选择待处理任务，或取消任务选中后为下次处理设置封面')
            return
        if row:
            source = Path(output) if output and feature != 'audio' else Path(row['source'])
        elif feature == 'join' and join_sources:
            selection = join_order.selection()
            source = join_sources[int(selection[0])] if selection else join_sources[0]
        else:
            source = {'resize': resize_source, 'split': split_source}.get(feature)

        def accept(data, label):
            if not selected and source is None and mode == 'image':
                cover_images[feature] = data
            remember_cover(feature, mode)
            if output:
                save_cover(iid, feature, Path(output), data)
                return
            settings = {'cover_frame': data, 'cover_label': label}
            if selected:
                for key in selected:
                    if rows[key]['status'] in editable:
                        rows[key].pop('cover_first', None)
                        rows[key].update(settings)
                        row_update(key)
            elif source is not None:
                draft_covers[feature] = settings
            update_activity(feature, status='封面 · ' + label)

        if mode == 'manual':
            if source is not None and len(selected) <= 1:
                if not source.is_file():
                    path = native_dialog(filedialog.askopenfilename, title='选择用于取帧的视频',
                                         filetypes=video_filters)
                    if not path:
                        return
                    source = Path(path)
                pick_frame(source, lambda data: accept(data, '视频帧'))
            else:
                update_activity(feature, status='请选择一条视频任务，再手动选帧')
        elif mode == 'first':
            if output and not source.is_file():
                update_activity(feature, status='找不到用于提取首帧的源视频')
                return
            draft_covers.pop(feature, None)
            for key in selected:
                if rows[key]['status'] in editable:
                    rows[key].pop('cover_frame', None)
                    rows[key].pop('cover_label', None)
                    rows[key]['cover_first'] = True
            remember_cover(feature, mode)
            if output:
                save_cover(iid, feature, Path(output), None, frame_source=source)
            else:
                update_activity(feature, status='封面 · 使用首帧')
        elif mode == 'image':
            data = browse_picture()
            if data:
                accept(data, '已选图片')
        else:
            accept(None, SYSTEM_COVER)

    def save_cover(iid, feature, output, data, frame_source=None):
        inspection_running.set()
        inspector.cancelled.clear()
        inspector.resource_limits = limits
        update_activity(feature, status='正在写入封面 · ' + output.name)

        def write_cover():
            try:
                image = first_frame(inspector, frame_source) if frame_source is not None else data
                if feature == 'audio':
                    set_cover(inspector, output, io.BytesIO(image) if image else None)
                else:
                    jpeg = cover_jpeg(io.BytesIO(image))[0] if image else None
                    replace_video_cover(inspector, output, jpeg)
                events.put(('cover', iid, (feature, True, ('封面已保存 · ' if image else '已恢复系统默认封面 · ')
                                           + output.name, bool(image))))
            except Exception as exc:
                events.put(('cover', iid, (feature, False, '封面保存失败 · ' + str(exc), False)))
            finally:
                inspection_running.clear()

        threading.Thread(target=write_cover, daemon=True).start()

    resize_panel = panels['resize']
    resize_source = resize_pending = None
    resize_choices = {}
    resize_filename = tk.StringVar(value='尚未添加视频')
    resize_target = tk.StringVar()
    resize_speed = tk.StringVar(value='速度优先')
    resize_destination = tk.StringVar(value=cfg.get('resize_destination', ''))
    resize_save_label = tk.StringVar()

    def set_resize_destination():
        folder = native_dialog(filedialog.askdirectory, title='选择降低分辨率后的保存位置')
        if folder:
            resize_destination.set(folder)

    def resize_destination_changed(*_):
        resize_save_label.set('保存到 '+(resize_destination.get() or '原视频所在文件夹'))

    def start_resize():
        edge = resize_choices.get(resize_target.get())
        if resize_source is not None and edge is not None:
            queue_operation(resize_source, 'resize', {
                'resolution': edge, 'mode': 'encode', 'speed': SPEEDS[resize_speed.get()],
                'original_name': False, 'destination': resize_destination.get() or None,
            })

    form_label(resize_panel, textvariable=resize_filename)
    form_label(resize_panel, text='目标分辨率', pady=(6, 4))
    resize_box = ttk.Combobox(resize_panel, textvariable=resize_target, width=1, state='disabled')
    resize_box.pack(fill='x', pady=(0, 10))
    form_label(resize_panel, text='转码速度', pady=(0, 4))
    ttk.Combobox(resize_panel, textvariable=resize_speed, width=1, values=list(SPEEDS),
                 state='readonly').pack(fill='x', pady=(0, 10))
    form_label(resize_panel, textvariable=resize_save_label, font=small_font)
    resize_destination.trace_add('write', resize_destination_changed)
    resize_destination_changed()
    resize_buttons = ttk.Frame(resize_panel)
    resize_buttons.pack(fill='x', pady=(0, 10))
    ttk.Button(resize_buttons, text='选择目录', command=set_resize_destination, bootstyle='info-outline')
    ttk.Button(resize_buttons, text='恢复默认', command=lambda: resize_destination.set(''), bootstyle='info-outline')
    resize_start = ttk.Button(resize_panel, text='另存并开始', command=start_resize, bootstyle='primary', state='disabled')
    resize_start.pack(anchor='w')

    def probe_resize():
        nonlocal resize_pending
        if resize_pending and inspect_file(str(resize_pending), 'resize', 'resolution'):
            resize_pending = None

    def set_resize_source(path):
        nonlocal resize_source, resize_pending
        if path != resize_source:
            draft_covers.pop('resize', None)
        resize_source = resize_pending = path
        resize_choices.clear()
        resize_filename.set(path.name+' · 正在读取分辨率…')
        resize_target.set('')
        resize_box.configure(values=(), state='disabled')
        resize_start.configure(state='disabled')
        probe_resize()

    def show_resolution(source, info):
        if resize_source is None or Path(source) != resize_source:
            return
        video = core.main_video(info)
        width, height = core.video_dimensions(video) if video else (0, 0)
        resize_filename.set(f'{resize_source.name}\n源分辨率 {width} × {height}' if width and height else resize_source.name)
        resize_choices.update((label, edge) for label, edge in core.RESOLUTIONS.items() if edge < min(width, height))
        if resize_choices:
            resize_target.set(next(reversed(resize_choices)))
            resize_box.configure(values=list(resize_choices), state='readonly')
            resize_start.configure(state='normal')
            update_activity('resize', status='请选择目标分辨率')
        else:
            update_activity('resize', status='此视频没有可用的降分辨率档位')

    split_panel = panels['split']
    split_source = None
    split_source_size = None
    split_filename = tk.StringVar(value='尚未添加视频')
    split_count = tk.StringVar()
    recycle = tk.BooleanVar(value=False)
    split_preview = tk.StringVar()

    def part_count():
        try:
            value = int(split_count.get())
        except ValueError:
            return None
        return value if 2 <= value <= MAX_PARTS else None

    def update_split_preview(*_):
        number = part_count()
        ready = split_source_size is not None and number is not None
        split_preview.set(f'{number} 份，每份预计约 {split_size(split_source_size / number)}\n完成后显示每份实际大小。'
                          if ready else f'请输入 2–{MAX_PARTS} 份。')
        split_start.configure(state='normal' if ready else 'disabled')

    def set_split_source(path):
        nonlocal split_source, split_source_size
        size = path.stat().st_size
        if path != split_source:
            draft_covers.pop('split', None)
            split_count.set('')
        split_source, split_source_size = path, size
        split_filename.set(f'{path.name} · {split_size(size)}')
        recycle.set(False)
        update_split_preview()
        update_activity('split', status='请选择等分份数')

    def start_split():
        number = part_count()
        if split_source is not None and number is not None:
            queue_operation(split_source, 'split', {
                'split_count': number, 'split_recycle': recycle.get(), 'destination': None,
            })

    form_label(split_panel, textvariable=split_filename)
    form_label(split_panel, text='等分份数', pady=(6, 4))
    number_box = ttk.Spinbox(split_panel, from_=2, to=MAX_PARTS, textvariable=split_count, width=6)
    number_box.pack(anchor='w', pady=(0, 8))
    form_label(split_panel, textvariable=split_preview, bootstyle='info')
    ttk.Checkbutton(split_panel, text='替换原文件（移入回收站）', variable=recycle).pack(anchor='w')
    form_label(split_panel, text='分段保存到原视频旁的新文件夹。全部分段验证通过后才会回收原视频。',
               font=small_font, pady=(6, 10))
    split_start = ttk.Button(split_panel, text='开始等分', command=start_split, bootstyle='primary', state='disabled')
    split_start.pack(anchor='w')
    split_count.trace_add('write', update_split_preview)
    update_split_preview()

    split_results = ttk.Frame(split_panel)
    result_path = None
    result_note = tk.StringVar()
    form_label(split_results, textvariable=result_note, font=small_font)
    result_table = ttk.Frame(split_results)
    result_table.pack(fill='both', expand=True)
    listing = ttk.Treeview(result_table, columns=('filename', 'size'), show='headings', height=3)
    listing.heading('filename', text='分段文件')
    listing.heading('size', text='实际大小')
    listing.column('filename', width=125, minwidth=60)
    listing.column('size', width=100, minwidth=80, stretch=False, anchor='e')
    result_scroll = ttk.Scrollbar(result_table, orient='vertical', command=listing.yview)
    result_scroll.pack(side='right', fill='y')
    listing.pack(fill='both', expand=True)
    listing.configure(yscrollcommand=result_scroll.set)

    def open_split_output():
        if result_path and result_path.is_dir():
            os.startfile(str(result_path))

    def play_part(event):
        item = listing.identify_row(event.y)
        if item and result_path:
            part = result_path / listing.item(item, 'values')[0]
            if part.is_file():
                os.startfile(str(part))

    listing.bind('<Double-1>', play_part)
    ttk.Button(split_results, text='打开分段文件夹', command=open_split_output,
               bootstyle='info-outline').pack(anchor='w', pady=(8, 0))

    def show_split_result(result):
        nonlocal result_path
        result_path = Path(result['output_dir'])
        result_note.set(result['warning'] or '双击分段文件即可播放')
        listing.delete(*listing.get_children())
        for part in result['parts']:
            listing.insert('', 'end', values=(part['name'], split_size(part['bytes'])))
        split_results.pack(fill='x', pady=(14, 0))
        schedule_layout()

    join_panel = panels['join']
    join_sources = []
    join_note = tk.StringVar()
    join_path_dialog = None
    join_path_check_at = 0
    join_start_requested = False
    join_hover_source = None
    join_page_size = 8
    join_page = 0
    join_hint = form_label(join_panel, text='先添加首段，再拖入其余片段。', pady=(0, 5))
    join_order = ttk.Treeview(join_panel, show='tree', selectmode='browse', height=join_page_size,
                              style='Join.Treeview')
    join_order.column('#0', width=230, minwidth=60)
    join_order.pack(fill='x')
    join_name_scroll = ttk.Scrollbar(join_panel, orient='horizontal', command=join_order.xview)

    def show_join_name_scroll(first, last):
        join_name_scroll.set(first, last)
        overflow = float(first) > 0 or float(last) < 1
        if overflow and not join_name_scroll.winfo_manager():
            join_name_scroll.pack(after=join_order, fill='x')
        elif not overflow and join_name_scroll.winfo_manager():
            join_name_scroll.pack_forget()

    join_order.configure(xscrollcommand=show_join_name_scroll)
    join_page_text = tk.StringVar()

    def turn_join_page(offset):
        update_join_list((join_page + offset) * join_page_size)
        join_order.xview_moveto(0)
        join_order.focus_set()

    def update_join_list(selected=None):
        nonlocal join_path_check_at, join_hover_source, join_page
        join_path_check_at = 0
        join_hover_source = None
        join_preview.clear()
        pages = max(1, (len(join_sources) + join_page_size - 1) // join_page_size)
        if selected is not None:
            selected = min(selected, len(join_sources) - 1)
            join_page = max(0, selected // join_page_size)
        join_page = min(join_page, pages - 1)
        first = join_page * join_page_size
        visible = join_sources[first:first + join_page_size]
        join_order.delete(*join_order.get_children())
        for index, path in enumerate(visible, first):
            join_order.insert('', 'end', iid=str(index), text=f'{index + 1}. {path.name}')
        join_order.configure(height=join_page_size if pages > 1 else max(3, len(visible)))
        if selected is not None and join_sources:
            iid = str(selected)
            join_order.selection_set(iid)
            join_order.focus(iid)
        if join_sources:
            join_hint.pack_forget()
        else:
            join_hint.pack(before=join_order, fill='x', pady=(0, 5))
        join_page_text.set(f'{join_page + 1} / {pages}')
        join_prev.configure(state='normal' if join_page else 'disabled')
        join_next.configure(state='normal' if join_page + 1 < pages else 'disabled')
        join_note.set(f'{len(join_sources)} 段 · 保存到首段目录' if join_sources else '尚未添加视频')
        join_start.configure(state='normal' if len(join_sources) >= 2 else 'disabled')
        update_join_actions()
        schedule_layout()

    def update_join_actions(event=None):
        nonlocal join_hover_source
        selection = join_order.selection()
        index = int(selection[0]) if selection else -1
        if event is not None and index >= 0:
            join_hover_source = join_sources[index]
        for button, enabled in ((join_up, index > 0), (join_down, 0 <= index < len(join_sources) - 1),
                                (join_replace, index >= 0), (join_remove, index >= 0),
                                (join_clear, bool(join_sources))):
            button.configure(state='normal' if enabled else 'disabled')

    def edit_join_order(offset=0):
        selection = join_order.selection()
        if not selection:
            return
        index = int(selection[0])
        if not offset:
            del join_sources[index]
        elif 0 <= index + offset < len(join_sources):
            join_sources.insert(index + offset, join_sources.pop(index))
        update_join_list(index + offset)

    def start_join():
        nonlocal join_start_requested, join_path_check_at
        if len(join_sources) < 2:
            return
        join_start_requested = True
        join_path_check_at = 0
        check_join_paths()

    def submit_join():
        if queue_operation(join_sources[0], 'join', {
                'join_sources': tuple(map(str, join_sources)), 'destination': None}):
            update_activity('join', status='视频拼接任务已加入队列', estimate='', percent=0)

    def choose_join_replacement(index, parent):
        selected = native_dialog(filedialog.askopenfilename, title='选择替换第 '+str(index + 1)+' 段的视频',
                                 filetypes=video_filters, parent=parent)
        if not selected:
            return False
        try:
            path = Path(selected).resolve(strict=True)
            if not path.is_file():
                raise OSError()
        except OSError:
            native_dialog(messagebox.showerror, '无法添加视频', '找不到所选文件，请重新选择。', parent=parent)
            return False
        join_sources[index] = path
        update_join_list(index)
        return True

    def replace_join_selection():
        selection = join_order.selection()
        if selection:
            choose_join_replacement(int(selection[0]), root)

    def check_join_paths():
        nonlocal join_path_dialog, join_path_check_at, join_start_requested
        if (active_page != 'join' or join_path_dialog is not None or not dialog_available()
                or time.monotonic() < join_path_check_at):
            return
        join_path_check_at = time.monotonic() + 1.5
        for index, path in enumerate(join_sources):
            try:
                present = path.is_file()
            except OSError:
                continue
            if not present:
                break
        else:
            if join_start_requested:
                join_start_requested = False
                if len(join_sources) >= 2:
                    submit_join()
                else:
                    update_activity('join', status='至少需要两段视频才能拼接')
            return

        dialog = join_path_dialog = create_dialog('视频路径已失效')
        join_preview.pause()
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=f'第 {index + 1} 段「{path.name}」在原位置找不到。\n'
                             '重新添加会替换这一段，忽略会移除这一段。\n\n'
                             + str(path), wraplength=460, justify='left').pack(anchor='w')
        buttons = ttk.Frame(body)
        buttons.pack(fill='x', pady=(12, 0))

        def close_path_dialog(resolved=False):
            nonlocal join_path_dialog, join_path_check_at, join_start_requested
            dialog.destroy()
            join_path_dialog = None
            join_path_check_at = 0 if resolved else math.inf
            if resolved:
                root.after_idle(check_join_paths)
            else:
                join_start_requested = False

        def reselect():
            if choose_join_replacement(index, dialog):
                close_path_dialog(True)

        def ignore():
            del join_sources[index]
            update_join_list(index)
            close_path_dialog(True)

        add_again = ttk.Button(buttons, text='重新添加', command=reselect, bootstyle='primary')
        add_again.pack(side='right')
        ttk.Button(buttons, text='忽略', command=ignore, bootstyle='secondary-outline').pack(side='right', padx=8)
        dialog.protocol('WM_DELETE_WINDOW', close_path_dialog)
        dialog.bind('<Escape>', lambda event: close_path_dialog())
        present_dialog(dialog, add_again)

    def clear_join_list():
        join_sources.clear()
        draft_covers.pop('join', None)
        update_join_list()

    join_actions = ttk.Frame(join_panel)
    join_actions.pack(fill='x', pady=(6, 4))
    join_up = ttk.Button(join_actions, text='上移', command=lambda: edit_join_order(-1), bootstyle='info-outline')
    join_down = ttk.Button(join_actions, text='下移', command=lambda: edit_join_order(1), bootstyle='info-outline')
    join_replace = ttk.Button(join_actions, text='替换', command=replace_join_selection, bootstyle='info-outline')
    join_remove = ttk.Button(join_actions, text='移除', command=edit_join_order, bootstyle='info-outline')
    join_clear = ttk.Button(join_actions, text='清空', command=clear_join_list, bootstyle='info-outline')
    for button in (join_up, join_down, join_replace, join_remove, join_clear):
        button.configure(padding=(7, 4))
        button.pack(side='left', padx=(0, 4))
    join_order.bind('<<TreeviewSelect>>', update_join_actions)
    join_submit_bar = ttk.Frame(join_panel)
    join_submit_bar.pack(fill='x')
    join_start = ttk.Button(join_submit_bar, text='开始拼接', command=start_join, bootstyle='primary', padding=(8, 5))
    join_summary = ttk.Label(join_submit_bar, textvariable=join_note, font=small_font, padding=(4, 4))
    join_pager = ttk.Frame(join_submit_bar)
    join_prev = ttk.Button(join_pager, text='上一页', command=lambda: turn_join_page(-1), padding=(5, 3))
    join_prev.pack(side='left')
    ttk.Label(join_pager, textvariable=join_page_text, font=small_font, padding=(4, 0)).pack(side='left')
    join_next = ttk.Button(join_pager, text='下一页', command=lambda: turn_join_page(1), padding=(5, 3))
    join_next.pack(side='left')
    preview_panel = ttk.Frame(join_panel)
    preview_panel.pack(fill='x', pady=(10, 0))
    join_preview = HoverPreview(preview_panel, root, style, core)
    join_preview.engine.resource_limits = limits

    def hover_join_row(event):
        nonlocal join_hover_source
        if divider_dragging:
            return
        row = join_order.identify_row(event.y)
        if row:
            join_hover_source = join_sources[int(row)]
            join_preview.hover(join_hover_source)
        else:
            join_preview.pause()

    def hover_join_track(event):
        if not divider_dragging and join_hover_source is not None:
            join_preview.hover(join_hover_source, event.x)

    join_order.bind('<Motion>', hover_join_row)
    join_order.bind('<Enter>', hover_join_row)
    join_order.bind('<Leave>', join_preview.pause)
    join_preview.track.bind('<Motion>', hover_join_track)
    join_preview.track.bind('<Enter>', hover_join_track)
    join_preview.track.bind('<Leave>', join_preview.pause)

    def receive_paths(paths):
        if not paths:
            return False
        if active_page == 'repair':
            notebook.select(task_tab)
            return bool(add_files(paths))
        if active_page == 'audio':
            added = add_files((path for path in paths if Path(path).is_file()), feature='audio', start=False)
            update_activity(status='点击“开始转换”无损提取音频' if added else '没有可添加的新视频')
            if added:
                notebook.select(task_tab)
            return bool(added)
        if active_page == 'join':
            start = len(join_sources)
            for item in paths:
                try:
                    path = Path(item).resolve(strict=True)
                    if path.is_file():
                        join_sources.append(path)
                    else:
                        log_ui('请拖入视频文件：'+str(path))
                except OSError as exc:
                    log_ui('无法添加 '+str(item)+'：'+str(exc))
            if len(join_sources) == start:
                update_activity(status='无法添加所选视频，请确认文件仍在原位置')
                return False
            update_join_list(start)
            update_activity(status='继续拖入视频，或点击“开始拼接”' if len(join_sources) >= 2
                            else '首段已添加，请拖入其余视频')
            notebook.select(task_tab)
            return True
        if len(paths) != 1:
            update_activity(status='此页面每次添加一个视频')
            return False
        try:
            source = Path(paths[0]).resolve(strict=True)
            if not source.is_file():
                raise OSError('Not a file')
            if active_page == 'resize':
                set_resize_source(source)
            else:
                set_split_source(source)
        except OSError:
            update_activity(status='无法读取所选视频')
            return False
        notebook.select(task_tab)
        return True

    def select_files():
        if active_page == 'repair':
            paths = native_dialog(filedialog.askopenfilenames, title='添加要修复的视频', filetypes=video_filters)
        elif active_page == 'audio':
            paths = native_dialog(filedialog.askopenfilenames, title='添加要转为音频的视频', filetypes=video_filters)
        elif active_page == 'join' and join_sources:
            paths = native_dialog(filedialog.askopenfilenames, title='添加要接在后面的视频', filetypes=video_filters)
        else:
            path = native_dialog(filedialog.askopenfilename, title=OPERATIONS[active_page]+' · 添加视频',
                                 filetypes=video_filters)
            paths = (path,) if path else ()
        receive_paths(paths)

    def clear_completed():
        nonlocal result_path
        for iid in list(rows):
            if rows[iid]['feature'] == active_page and rows[iid]['status'] not in ('排队中', '处理中'):
                tree.delete(iid)
                del rows[iid]
                failures.pop(iid, None)
                join_repair_prompts.pop(iid, None)
        if active_page == 'split':
            result_path = None
            split_results.pack_forget()
            schedule_layout()
    def retry_rows(candidates, statuses):
        active = {row['source'].casefold() for row in rows.values()
                  if row['status'] in ('等待开始', '排队中', '处理中')}
        retry_ids = set()
        for iid in candidates:
            row = rows[iid]
            source = row['source'].casefold()
            if row['feature'] == active_page and row['status'] in statuses and source not in active:
                retry_ids.add(iid)
                active.add(source)
        if not retry_ids:
            update_activity(status='没有可重试的任务')
            return
        normal_ids = []
        for iid in retry_ids:
            options = rows[iid]['options']
            if options.get('split_count') or options.get('join_sources'):
                submit([iid], options)
            elif options['resolution'] is None:
                normal_ids.append(iid)
            else:
                submit([iid], {**options, 'destination': resize_destination.get() or options['destination']})
        submit(normal_ids)

    def retry_failed():
        retry_rows(rows, ('失败',))

    def show_join_repair_prompt():
        if active_page != 'join' or not join_repair_prompts or not dialog_available():
            return
        iid = next(iter(join_repair_prompts))
        source = join_repair_prompts.pop(iid)
        join_preview.pause()
        dialog = create_dialog('建议先修复视频')
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=rows[iid]['result']['error']+'\n\n'
                             '建议先运行“一键修复”。点击“确定”将此视频添加到修复列表。',
                  wraplength=460, justify='left').pack(anchor='w')
        buttons = ttk.Frame(body)
        buttons.pack(fill='x', pady=(12, 0))

        def accept():
            dialog.destroy()
            send_to_repair(source)

        confirm = ttk.Button(buttons, text='确定', command=accept, bootstyle='primary')
        confirm.pack(side='right')
        ttk.Button(buttons, text='取消', command=dialog.destroy).pack(side='right', padx=8)
        dialog.bind('<Escape>', lambda event: dialog.destroy())
        present_dialog(dialog, confirm)

    def send_to_repair(source):
        switch_page('repair')
        notebook.select(task_tab)
        candidates = add_files([source], start=False)
        if not candidates:
            candidates = [key for key, row in rows.items()
                          if row['feature'] == 'repair' and row['source'].casefold() == source.casefold()
                          and row['status'] in ('等待开始', '排队中', '处理中')]
        if candidates:
            key = candidates[0]
            tree.selection_set(key)
            tree.see(key)
            if rows[key]['status'] == '等待开始':
                update_activity('repair', status='待修复视频已添加，点击“开始修复”')
        else:
            update_activity('repair', status='无法添加待修复视频，请确认原文件仍在原位置')

    def show_failures():
        nonlocal failure_window
        if failure_window is not None or not failures or not dialog_available():
            return
        items = [iid for iid in failures if rows[iid]['feature'] == active_page]
        if not items:
            return
        for iid in items:
            del failures[iid]
        dialog = failure_window = create_dialog('修复建议')
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill='both', expand=True)
        count = tk.StringVar(value=f'{len(items)} 个文件需要处理')
        ttk.Label(body, textvariable=count).pack(anchor='w')
        listing = ttk.Treeview(body, show='tree', selectmode='browse', height=min(len(items), 5))
        listing.column('#0', width=500)
        listing.pack(fill='x', pady=(8, 10))
        for iid in items:
            tag = '[可按建议重试] ' if rows[iid]['result'].get('retry') else '[需手动处理] '
            listing.insert('', 'end', iid=iid, text=tag + Path(rows[iid]['source']).name)
        detail = tk.StringVar()
        ttk.Label(body, textvariable=detail, wraplength=500, justify='left').pack(anchor='w', fill='x')
        buttons = ttk.Frame(body)
        buttons.pack(fill='x', pady=(12, 0))

        def close_dialog():
            nonlocal failure_window
            failure_window = None
            dialog.destroy()

        def selection_changed(event=None):
            if not listing.selection():
                return
            result = rows[listing.selection()[0]]['result']
            detail.set(result['error']+'\n\n'+result['suggestion'])
            action = result['retry']
            retry_label = {'destination': '选目录并重试', 'auto': '允许转码并重试',
                           'encode': '允许转码并重试'}
            apply_retry.configure(text=retry_label.get(action, '按建议重试'),
                                  state='normal' if action else 'disabled')

        def retry():
            iid = listing.selection()[0]
            row = rows[iid]
            action = row['result']['retry']
            options = dict(row['result']['options'])
            if action == 'destination':
                folder = native_dialog(filedialog.askdirectory, title='选择可用的输出目录', parent=dialog)
                if not folder:
                    return
                options.update(destination=folder, replace_source=False)
            else:
                options['mode'] = action
            options['batch_log'] = None
            if submit([iid], options):
                listing.delete(iid)
                remaining = listing.get_children()
                if remaining:
                    count.set(f'{len(remaining)} 个文件需要处理')
                    listing.selection_set(remaining[0])
                    selection_changed()
                else:
                    close_dialog()

        def open_failure_log():
            result = rows[listing.selection()[0]]['result']
            if result['log'] and Path(result['log']).is_file():
                os.startfile(result['log'])
            else:
                open_log_directory()

        apply_retry = ttk.Button(buttons, text='按建议重试', command=retry, bootstyle='primary')
        apply_retry.pack(side='right')
        ttk.Button(buttons, text='关闭', command=close_dialog).pack(side='right', padx=8)
        ttk.Button(buttons, text='查看日志', command=open_failure_log).pack(side='left')
        listing.bind('<<TreeviewSelect>>', selection_changed)
        listing.selection_set(items[0])
        selection_changed()
        dialog.protocol('WM_DELETE_WINDOW', close_dialog)
        dialog.bind('<Escape>', lambda event: close_dialog())
        present_dialog(dialog, listing)

    def update_batch_estimate():
        waiting = [row for row in rows.values() if row['feature'] == active_page and row['status'] == '排队中']
        running = rows.get(current[0])
        if running and running['feature'] != active_page:
            batch_estimate_var.set('正在等待其他页面的任务完成' if waiting else '')
            return
        if not running and not waiting:
            batch_estimate_var.set('')
            return
        if running is None or running['remaining'] is None:
            batch_estimate_var.set('全部剩余 · 正在估算')
            return
        total = running['remaining']
        for row in waiting:
            profile = job_profile(row['feature'], row['options'], limits)
            rate = batch_rates.get(profile)
            if rate is None and profile == running['profile'] and running['prediction'] is not None:
                rate = running['prediction']/max(running['size'], 1)
            if rate is None:
                batch_estimate_var.set('全部剩余 · 正在估算')
                return
            total += max(.2, row['size']*rate)
        batch_estimate_var.set(f'全部剩余约 {core.Engine._clock(max(1, math.ceil(total)))}')
    def stop():
        with job_lock:
            if running_feature[0] == active_page:
                engine.stop()
            kept = []
            while True:
                try:
                    job = pending.get_nowait()
                    if job[2] == active_page:
                        events.put(('cancelled', job[0], '已取消，原文件保留'))
                    else:
                        kept.append(job)
                    pending.task_done()
                except queue.Empty:
                    break
            for job in kept:
                pending.put(job)
    def worker():
        while not quitting.is_set():
            with job_lock:
                try:
                    iid, path, feature, opts = pending.get_nowait()
                except queue.Empty:
                    iid = None
                else:
                    if quitting.is_set():
                        pending.task_done()
                        return
                    engine.cancelled.clear()
                    opts = {**opts, 'resource_limits': limits}
                    cover_frame = opts.pop('cover_frame', None)
                    auto_cover = opts.pop('auto_cover')
                    for name, value in opts.items():
                        setattr(engine, name, Path(value) if name in ('destination', 'batch_log') and value else value)
                    running_feature[0] = feature
                    busy.set()
            if iid is None:
                quitting.wait(.1)
                continue
            events.put(('start', iid, {'source': path, **opts}))
            try:
                if feature == 'join':
                    result = join_video(core, engine, opts['join_sources'], cover_frame, auto_cover)
                elif feature == 'split':
                    result = split_video(core, engine, path, opts['split_count'], opts['split_recycle'],
                                         cover_frame, auto_cover)
                elif feature == 'audio':
                    result = convert_audio(core, engine, path, opts['audio_recycle'], cover_frame, auto_cover=auto_cover)
                else:
                    result = engine.convert(path, cover_frame, auto_cover)
                events.put(('done', iid, result))
            except core.Cancelled:
                engine.log('已取消：'+path)
                events.put(('cancelled', iid, '已取消，原文件保留'))
            except Exception as exc:
                engine.log('失败：'+path+' · '+str(exc))
                retry = getattr(exc, 'retry', None)
                suggestion = getattr(exc, 'suggestion', None)
                if feature == 'join':
                    suggestion = suggestion or '请检查源视频、首段所在目录的权限和磁盘空间，再重试拼接。'
                elif feature == 'split':
                    suggestion = suggestion or '请检查原视频所在目录的权限和空间，再重试等分。'
                elif feature == 'audio':
                    suggestion = suggestion or '请根据错误提示检查原视频、同名文件或磁盘权限，再重试转换。'
                elif isinstance(exc, OSError) and getattr(exc, 'winerror', None) in (5, 32, 112):
                    retry = 'destination'
                    suggestion = '检查源文件是否被占用，或选择另一个可写的输出目录重试。'
                input_error = isinstance(exc, JoinInputError)
                missing = isinstance(exc, JoinMissingError)
                events.put(('error', iid, {'error': str(exc), 'log': str(engine.log_path) if engine.log_path else None,
                                           'retry': retry, 'options': opts,
                                           'join_input': exc.path if input_error and not missing else None,
                                           'join_missing': missing,
                                           'suggestion': suggestion or '查看日志确认原因。文件下载不完整时，请重新下载后再修复。'}))
            finally:
                with job_lock:
                    running_feature[0] = None
                    pending.task_done()
                    busy.clear()
    def poll_once():
        nonlocal join_start_requested, join_path_check_at
        try:
            while True:
                kind, iid, value = events.get_nowait()
                if kind == 'progress':
                    if current[0] in rows:
                        update_activity(rows[current[0]]['feature'], status=iid, percent=value)
                elif kind == 'start':
                    current[0], current_started[0] = iid, time.monotonic()
                    feature = rows[iid]['feature']
                    rows[iid]['profile'] = job_profile(feature, value, value['resource_limits'])
                    row_update(iid, '处理中')
                    if feature == active_page:
                        tree.see(iid)
                        show_mode(value['full_check'])
                    update_activity(feature, status='正在分析视频', estimate='正在分析当前文件，稍后显示预计用时')
                    log_ui('开始：'+value['source']+'\n设置：'+json.dumps(value, ensure_ascii=False), feature)
                elif kind == 'done':
                    row = rows[iid]
                    feature = row['feature']
                    row['result'] = value
                    row['cover_label'] = '已嵌入' if value.get('has_cover') else SYSTEM_COVER
                    row.pop('cover_frame', None)
                    measured = value['elapsed_seconds']/max(row['size'], 1)
                    previous = batch_rates.get(row['profile'], measured)
                    batch_rates[row['profile']] = .6*previous+.4*measured
                    active_run[iid] = (active_run[iid][0], True)
                    current[0] = None
                    if 'parts' in value:
                        count = len(value['parts'])
                        row['eta'] = '已完成'
                        row_update(iid, f'完成 · 等分 {count} 份', value['elapsed_seconds'])
                        update_activity(feature, status=value['warning'] or f'视频等分完成 · {count} 份',
                                        estimate='双击任务查看每份实际大小', percent=100)
                        log_ui('已保存：'+value['output_dir']+'\n'+'\n'.join(
                            part['name']+' · '+split_size(part['bytes']) for part in value['parts']), feature)
                        if value['warning']:
                            log_ui(value['warning'], feature)
                        show_split_result(value)
                        continue
                    if feature == 'join':
                        count, method = value['join_count'], value['method']
                        row['eta'] = '已完成'
                        row_update(iid, f'完成 · {method}', value['elapsed_seconds'])
                        update_activity(feature, status=f'{count} 段已合并 · {method}',
                                        estimate='双击任务播放拼接视频', percent=100, output=value['output'])
                        log_ui('已保存：'+value['output'], feature)
                        continue
                    if feature == 'audio':
                        row['eta'] = '已完成'
                        row_update(iid, '完成 · 无损 ' + Path(value['output']).suffix[1:].upper(), value['elapsed_seconds'])
                        update_activity(feature, status=value['warning'] or '音频转换完成',
                                        estimate='双击任务播放音频', percent=100, output=value['output'])
                        log_ui('已保存：'+value['output'], feature)
                        if value['warning']:
                            log_ui(value['warning'], feature)
                        continue
                    if value.get('skipped'):
                        row['eta'] = '—'
                        row_update(iid, '已跳过 · 正常 MP4', value['elapsed_seconds'])
                        update_activity(feature, status='正常 MP4，已跳过', estimate='已完成原文件检查', percent=100)
                        log_ui('已跳过：'+value['source'], feature)
                        continue
                    row['eta'] = '已完成'
                    label = next((name for name, edge in core.RESOLUTIONS.items() if edge == value.get('resolution')), None)
                    if label:
                        method = '降至 '+label
                    elif value['reencoded_video']:
                        method = 'H.264 转换'
                    elif value['reencoded_audio']:
                        method = '视频无损 · 音频转码'
                    else:
                        method = '音视频无损'
                    row_update(iid, '完成 · '+method, value['elapsed_seconds'])
                    mode = '完整检查' if value['validation_mode'] == 'full' else '快速检查'
                    elapsed = core.Engine._clock(value['elapsed_seconds'])
                    update_activity(feature, status='完成 · '+elapsed+' · '+mode+' · '+size_text(value['bytes']),
                                    estimate='已完成 · 实际用时 '+elapsed+' · '+value['selected_encoder']['name'],
                                    percent=100, output=value['output'])
                    log_ui('完成：'+value['output']+'\n方式：'+value['method']+'\n耗时：'+str(value['elapsed_seconds'])+' 秒\n'
                           +'阶段：'+json.dumps(value['phase_times'], ensure_ascii=False)
                           + ('\n日志：'+value['log'] if value['log'] else ''), feature)
                    if value['large_for_free_telegram']:
                        log_ui('此输出超过 2 GB；请另行确认 Telegram 账户上传上限。', feature)
                elif kind in ('error', 'cancelled'):
                    feature = rows[iid]['feature']
                    active_run[iid] = (active_run[iid][0], False)
                    if current[0] == iid:
                        current[0] = None
                    rows[iid]['eta'] = '—'
                    row_update(iid, '失败' if kind == 'error' else '已取消')
                    message = value['error'] if kind == 'error' else value
                    if kind == 'error':
                        rows[iid]['result'] = value
                        if feature == 'repair' and feature == active_page:
                            failures[iid] = None
                        if value['join_input']:
                            join_repair_prompts[iid] = value['join_input']
                        if value['join_missing'] and tuple(map(str, join_sources)) == value['options']['join_sources']:
                            join_start_requested = True
                            join_path_check_at = 0
                        log_ui(value['suggestion'], feature)
                    update_activity(feature, status=message, estimate='任务已停止，原文件保留', percent=0)
                    log_ui(message, feature)
                elif kind == 'cover':
                    feature, success, message, embedded = value
                    if success and iid in rows:
                        rows[iid]['cover_label'] = '已嵌入' if embedded else SYSTEM_COVER
                        row_update(iid)
                    update_activity(feature, status=message)
                    log_ui(message, feature)
                elif kind == 'info':
                    feature, source = iid
                    update_activity(feature, status='视频信息已显示在“处理记录”')
                    log_ui('视频信息：'+source+'\n'+json.dumps(value, ensure_ascii=False, indent=2), feature)
                    if feature == active_page:
                        notebook.select(log_tab)
                elif kind == 'info_error':
                    feature, purpose, source = iid
                    if purpose != 'resolution' or (resize_source is not None and Path(source) == resize_source):
                        if purpose == 'resolution':
                            resize_filename.set(Path(source).name)
                        update_activity(feature, status=value)
                        log_ui(value, feature)
                elif kind == 'resolution':
                    show_resolution(iid[1], value)
                elif kind == 'hardware':
                    hardware_data[0] = value
                    hardware_var.set('CPU：'+value['cpu']+'（'+str(value['logical_cores'])+' 线程） · GPU：'+('、'.join(value['gpus']) or '未识别到型号，转码时仍会实测'))
                    for feature in OPERATIONS:
                        log_ui('本机硬件：'+json.dumps(value, ensure_ascii=False), feature)
                elif kind == 'hardware_error':
                    hardware_var.set(value)
                elif kind == 'estimate':
                    estimate_events.append(value)
                    if len(estimate_events) > 20:
                        del estimate_events[:-20]
                    row = rows.get(current[0])
                    if row is None:
                        continue
                    feature = row['feature']
                    row['remaining'] = value['remaining_seconds']
                    row['prediction'] = value['elapsed_seconds']+value['remaining_seconds']
                    if value['kind'] == 'initial':
                        low, high = core.Engine._clock(value['low_seconds']), core.Engine._clock(value['high_seconds'])
                        update_activity(feature, estimate='当前文件预计总用时 '+low+'～'+high+' · '+value['method']
                                        +(' · 根据本机历史估计' if value['learned'] else ' · 初步估计'))
                        log_ui('自动选择：'+value['method']+'；预计总用时 '+low+'～'+high, feature)
                        row['eta'] = '约 '+core.Engine._clock(max(1, value['remaining_seconds']))
                    else:
                        remaining = core.Engine._clock(max(1, value['remaining_seconds']))
                        update_activity(feature, estimate='当前文件预计还需 '+remaining+' · 已用时 '
                                        +core.Engine._clock(value['elapsed_seconds'])+' · '+value['method'])
                        row['eta'] = remaining
        except queue.Empty:
            pass
        probe_resize()
        if current[0] in rows:
            row_update(current[0], elapsed=time.monotonic()-current_started[0])
        update_batch_estimate()
        refresh_summary()
        check_join_paths()
        show_join_repair_prompt()
        if not busy.is_set() and pending.empty():
            show_mode()
            if not smoke_seconds:
                show_failures()
            if active_run and all(done is not None for _, done in active_run.values()):
                close_when_done = all(requested and done for requested, done in active_run.values())
                active_run.clear()
                if close_when_done and active_page == 'repair' and not (resize_source or split_source or join_sources) and not any(
                        row['status'] == '等待开始' for row in rows.values()):
                    close()
                    return
    def poll():
        try:
            poll_once()
        finally:
            if not quitting.is_set():
                root.after(120, poll)

    def refresh_summary():
        statuses = [row['status'] for row in rows.values() if row['feature'] == active_page]
        completed = sum(status.startswith('完成') for status in statuses)
        skipped = sum(status.startswith('已跳过') for status in statuses)
        failed = sum(status.startswith('失败') for status in statuses)
        waiting = statuses.count('等待开始') + statuses.count('排队中')
        counts = f'{len(statuses)} 个任务 · 完成 {completed} · 跳过 {skipped} · 失败 {failed} · 等待 {waiting}'
        if counts != summary.get():
            summary.set(counts)
        has_repair_waiting = any(row['feature'] == 'repair' and row['status'] == '等待开始' for row in rows.values())
        repair_start.configure(state='normal' if has_repair_waiting else 'disabled')
        has_audio_waiting = any(row['feature'] == 'audio' and row['status'] == '等待开始' for row in rows.values())
        audio_start.configure(state='normal' if has_audio_waiting else 'disabled')
        if 'audio' in cover_buttons:
            has_audio_rows = any(row['feature'] == 'audio' for row in rows.values())
            for btn in cover_buttons['audio'].values():
                btn.configure(state='normal' if has_audio_rows else 'disabled')

    def start_repair():
        if not submit():
            if not any(row['feature'] == 'repair' and row['status'] == '等待开始' for row in rows.values()):
                update_activity('repair', status='请先添加要修复的视频')

    navigation = {}
    selected_tabs = dict.fromkeys(OPERATIONS, str(task_tab))
    selected_tasks = dict.fromkeys(OPERATIONS, ())

    def switch_page(feature):
        nonlocal active_page, join_path_check_at
        if feature == active_page and panels[feature].winfo_manager():
            return
        selected_tabs[active_page] = notebook.select() or str(task_tab)
        selected_tasks[active_page] = tree.selection()
        if active_page == 'repair':
            failures.clear()
        panels[active_page].pack_forget()
        if active_page == 'join':
            join_preview.pause()
        active_page = feature
        tree.after_idle(layout_table)
        panels[feature].pack(fill='x')
        settings_title.configure(text={'repair': '修复设置', 'resize': '分辨率设置',
                                       'split': '等分设置', 'join': '拼接顺序', 'audio': '音频设置'}[feature])
        for key, button in navigation.items():
            button.configure(bootstyle='primary' if key == feature else 'info-outline')
        tree.set_children('', *(iid for iid, row in rows.items() if row['feature'] == feature))
        tree.selection_set([iid for iid in selected_tasks[feature] if iid in rows])
        notebook.select(selected_tabs[feature])
        viewport.yview_moveto(0)
        settings_canvas.yview_moveto(0)
        show_mode()
        show_activity()
        show_page_log()
        refresh_summary()
        update_batch_estimate()
        schedule_layout()
        if feature == 'join':
            join_path_check_at = 0
            root.after_idle(check_join_paths)

    for feature, label in OPERATIONS.items():
        button = ttk.Button(tools, text=label, command=lambda feature=feature: switch_page(feature), padding=(9, 8))
        button.pack(side='left', padx=(0, 5 if feature != 'audio' else 0))
        navigation[feature] = button
    ttk.Button(actions, text='添加文件', command=select_files, bootstyle='primary-outline', padding=(7, 6))
    for text, action, bs in [
                             ('停止', stop, 'danger-outline'),
                             ('重试失败', retry_failed, 'warning-outline')]:
        ttk.Button(actions, text=text, command=action, bootstyle=bs, padding=(7, 6))
    for text, action in [('视频信息', inspect_selected), ('打开目录', open_output), ('日志目录', open_log_directory),
                         ('重试选中', lambda: retry_rows(tree.selection(), ('失败', '已取消'))), ('清空记录', clear_completed)]:
        ttk.Button(secondary_actions, text=text, command=action, bootstyle='info-outline', padding=(6, 5))

    flow_rows = [(header_line, (app_title, tools, appearance), appearance), (bottom, (summary_label, badge_label), badge_label)]
    flow_rows.append((secondary_actions, secondary_actions.winfo_children(), None))
    cover_bars = {}
    for feature, panel in panels.items():
        cover_section = ttk.Frame(panel)
        if feature == 'repair':
            cover_section.pack(fill='x', before=options_grid, pady=(0, 8))
        else:
            cover_section.pack(fill='x', pady=(8, 0))
        ttk.Separator(cover_section).pack(fill='x', pady=(0, 8))
        form_label(cover_section, text='封面设置', pady=(0, 4))
        cover_help = '可自动取首帧，也可添加视频后手动选帧。'
        if feature == 'repair':
            cover_help = '手动选帧前，关闭“拖入即开始”，再添加和选中任务。'
        elif feature == 'split':
            cover_help = '使用首帧时，各段取自己的首帧。手动选择的封面用于所有分段。'
        elif feature == 'join':
            cover_help = '使用首帧时，从拼接结果取帧。也可选中任一片段手动选帧。'
        elif feature == 'audio':
            cover_help = '默认使用系统默认封面。可主动选用首帧、手动选帧或选择图片。'
        form_label(cover_section, text=cover_help, font=small_font)
        bar = cover_bars[feature] = ttk.Frame(cover_section)
        bar.pack(fill='x')
        cover_buttons[feature] = {}
        for key, label in modes.items():
            cover_buttons[feature][key] = ttk.Button(
                bar, text=label, padding=(5, 6),
                bootstyle='primary' if key == cover_modes[feature] else 'info-outline',
                command=lambda feature=feature, mode=key: choose_cover(feature, mode))
    settings_bars = {'repair': dest_buttons, 'resize': resize_buttons, 'join': join_actions}

    def draw_pane_divider(event=None):
        pane_divider.configure(background=style.colors.bg)
        pane_divider.delete('all')
        x = divider_width / 2
        y = pane_divider.winfo_height() / 2
        try:
            focused = root.focus_get()
        except KeyError:
            focused = None
        color = style.colors.info if focused == pane_divider else style.colors.secondary
        pane_divider.create_line(x, y - 14, x, y + 14, fill=color, width=3, capstyle='round')

    def set_pane_width(width):
        nonlocal pane_fraction
        usable = viewport.winfo_width() - divider_width
        if usable > 0 and not settings_stacked:
            pane_fraction = max(0, min(1, width / usable))
            schedule_layout()

    divider_grip = 0

    def grip_pane_divider(event):
        nonlocal divider_grip, divider_dragging
        divider_grip = event.x
        divider_dragging = True
        join_preview.pause()
        pane_divider.focus_set()

    def drag_pane_divider(event):
        set_pane_width(event.x_root - body.winfo_rootx() - divider_grip)

    def release_pane_divider(event):
        nonlocal divider_dragging
        divider_dragging = False
        save_config()

    def move_pane_divider(event):
        set_pane_width(left.winfo_width() + (-24 if event.keysym == 'Left' else 24))
        save_config()
        return 'break'

    def refresh_layout():
        nonlocal layout_pending, settings_stacked
        layout_pending = None
        width = viewport.winfo_width()
        if width <= 1:
            return

        settings_width = max(292, options_grid.winfo_reqwidth() + 16,
                             settings_font.measure('修复方式自动修复（允许转码）') + 56)
        scroll_width = settings_scroll.winfo_reqwidth()
        minimum_right = settings_width + scroll_width
        minimum_left = 296
        usable = width - divider_width
        available = root.winfo_screenwidth() - 70
        minimum_width = max(520, settings_width + 66, tools.winfo_reqwidth() + 52, appearance.winfo_reqwidth() + 52)
        minimum = (min(available, minimum_width), min(h, 400))
        if root.minsize() != minimum:
            root.minsize(*minimum)
        stacked = usable < minimum_left + minimum_right
        if stacked != settings_stacked:
            settings_stacked = stacked
            if stacked:
                pane_divider.grid_remove()
                body.rowconfigure(0, weight=1, minsize=240)
                right_panel.grid_configure(row=1, column=0, pady=(14, 0))
            else:
                pane_divider.grid()
                body.rowconfigure(0, weight=1, minsize=0)
                right_panel.grid_configure(row=0, column=2, pady=0)
        full_settings = stacked or active_page == 'join'
        settings_scroll_visible = bool(settings_scroll.winfo_manager())
        if full_settings and settings_scroll_visible:
            settings_scroll.grid_remove()
        elif not full_settings and not settings_scroll_visible:
            settings_scroll.grid()
        if not stacked:
            default_left = usable - max(352 + scroll_width, minimum_right)
            desired_left = default_left if pane_fraction is None else round(usable * pane_fraction)
            left_width = max(minimum_left, min(usable - minimum_right, desired_left))
            settings_width = usable - left_width - (0 if full_settings else scroll_width)
        canvas_width = 1 if stacked else settings_width
        content_height = right.winfo_reqheight()
        canvas_height = content_height if full_settings else 150
        layout_changed = False
        if (int(settings_canvas.cget('width')), int(settings_canvas.cget('height'))) != (canvas_width, canvas_height):
            settings_canvas.configure(width=canvas_width, height=canvas_height)
            layout_changed = True
        content_width = width if stacked else canvas_width
        if int(float(settings_canvas.itemcget(settings_window, 'width'))) != content_width:
            settings_canvas.itemconfigure(settings_window, width=content_width)
            layout_changed = True
        settings_region = (0, 0, content_width, content_height)
        if tuple(map(int, root.tk.splitlist(settings_canvas.cget('scrollregion')))) != settings_region:
            settings_canvas.configure(scrollregion=settings_region)
        if full_settings and settings_canvas.yview()[0]:
            settings_canvas.yview_moveto(0)

        if active_page == 'join':
            font = named_fonts['TkDefaultFont']
            name_width = max((font.measure(join_order.item(iid, 'text')) + 24
                              for iid in join_order.get_children()), default=60)
            name_width = max(60, name_width)
            if name_width != join_order.column('#0', 'minwidth'):
                join_order.column('#0', width=name_width, minwidth=name_width)

        for bar, widgets, alignment in flow_rows:
            if reflow(bar, widgets, right_align=alignment):
                layout_changed = True
        settings_bar = settings_bars.get(active_page)
        if settings_bar is not None and reflow(settings_bar, settings_bar.winfo_children()):
            layout_changed = True
        cover_bar = cover_bars[active_page]
        if reflow(cover_bar, cover_bar.winfo_children()):
            layout_changed = True
        if active_page == 'join':
            paging = len(join_sources) > join_page_size
            hidden = join_summary if paging else join_pager
            if hidden.winfo_manager() == 'place':
                hidden.place_forget()
            if reflow(join_submit_bar, (join_start, join_pager if paging else join_summary)):
                layout_changed = True
        if reflow(actions, actions.winfo_children()):
            layout_changed = True
        for label, limit in ((subtitle, header.winfo_width()), (hardware_label, width),
                             (estimate_label, width), (status_label, width),
                             (limit_label, resource_bar.winfo_width()-resource_button.winfo_reqwidth()-8),
                             *((label, right.winfo_width()-16) for label in (dest_label, *form_labels))):
            wraplength = max(1, limit - 4)
            if label.winfo_ismapped() and str(label.cget('wraplength')) != str(wraplength):
                label.configure(wraplength=wraplength)
                layout_changed = True

        if layout_changed:
            page.update_idletasks()
        visible_height = viewport.winfo_height()
        height = max(visible_height, page.winfo_reqheight())
        region = (0, 0, width, height)
        if tuple(map(int, root.tk.splitlist(viewport.cget('scrollregion')))) != region:
            viewport.itemconfigure(page_window, width=width, height=height)
            viewport.configure(scrollregion=region)
            layout_changed = True
        page_scroll_visible = bool(page_scroll.winfo_manager())
        if height > visible_height and not page_scroll_visible:
            page_scroll.grid()
        elif height == visible_height and page_scroll_visible:
            viewport.yview_moveto(0)
            page_scroll.grid_remove()
        if layout_changed:
            schedule_layout()

    layout_pending = None
    def schedule_layout(event=None):
        nonlocal layout_pending
        if layout_pending is None and not quitting.is_set():
            # Coalesce live resize events and yield to input, paint and close handlers.
            layout_pending = root.after(24, refresh_layout)

    layout_sizes = {}

    def on_layout_resize(event):
        size = event.width, event.height
        if layout_sizes.get(event.widget) != size:
            layout_sizes[event.widget] = size
            schedule_layout()

    for widget in (viewport, page, right, resource_bar, settings_canvas, header_line, body, footer, actions, join_submit_bar,
                   *settings_bars.values(), *cover_bars.values(),
                   *panels.values(), *[row[0] for row in flow_rows[1:]]):
        widget.bind('<Configure>', on_layout_resize, add='+')
    root.bind('<<ReflowLayout>>', schedule_layout)
    for event in ('<Configure>', '<<ThemeChanged>>', '<FocusIn>', '<FocusOut>'):
        pane_divider.bind(event, draw_pane_divider)
    pane_divider.bind('<ButtonPress-1>', grip_pane_divider)
    pane_divider.bind('<B1-Motion>', drag_pane_divider)
    pane_divider.bind('<ButtonRelease-1>', release_pane_divider)
    pane_divider.bind('<Left>', move_pane_divider)
    pane_divider.bind('<Right>', move_pane_divider)
    summary.trace_add('write', lambda *_: schedule_layout())
    mode_badge.trace_add('write', lambda *_: schedule_layout())
    update_join_list()
    switch_page('repair')
    bind_settings_wheel(right_panel)

    def wheel_over_page(event):
        widget = event.widget
        if widget in (tree, log_text, help_text, listing) and widget.yview() != (0.0, 1.0):
            return
        if widget == viewport or str(widget).startswith(str(viewport) + '.'):
            return scroll_page(event)

    root.bind('<MouseWheel>', wheel_over_page, add='+')
    tree.bind('<Double-1>', fit_column)
    root.bind('<<ReflowLayout>>', layout_table, add='+')
    def receive_drop(event):
        if active_dialog is not None or native_dialog_depth or root.grab_current() is not None:
            return 'refuse_drop'
        return 'copy' if receive_paths(root.tk.splitlist(event.data)) else 'refuse_drop'

    dialog_input_tag = 'AppDialogInput'

    def protect_dialog_input(event):
        if active_dialog is not None:
            resume_dialog()
            return 'break'

    for sequence in ('<ButtonPress>', '<KeyPress>', '<MouseWheel>'):
        root.bind_class(dialog_input_tag, sequence, protect_dialog_input)

    def register_drop(widget):
        # Block edits behind an owned dialog without grabbing Windows taskbar input.
        widget.bindtags((dialog_input_tag, *widget.bindtags()))
        widget.drop_target_register(DND_FILES)
        widget.dnd_bind('<<Drop>>', receive_drop)
        for child in widget.winfo_children():
            register_drop(child)
    register_drop(root)
    dnd_version = str(root.tk.call('package', 'present', 'tkdnd'))

    def hide_tips():
        for tip in option_tips:
            tip.leave()

    def on_main_hidden(event):
        if event.widget != root:
            return
        hide_tips()
        join_preview.pause()
        if active_dialog is not None and not native_dialog_depth:
            active_dialog.withdraw()

    def on_main_restored(event):
        if event.widget == root:
            root.after_idle(resume_dialog)

    def hide_tips_if_inactive():
        focus = root.focus_displayof()
        if focus is None or focus.winfo_toplevel() != root:
            hide_tips()

    root.bind('<Unmap>', on_main_hidden, add='+')
    root.bind('<Map>', on_main_restored, add='+')
    root.bind('<FocusOut>', lambda event: root.after_idle(hide_tips_if_inactive), add='+')

    def save_config():
        if smoke_seconds:
            return
        try:
            path = config_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {'theme': theme_var.get(), 'font_size': int(font_size.get()), 'mode': MODES[mode_var.get()],
                       'lossless_default': True,
                       'speed': SPEEDS[speed_var.get()], 'destination': destination_var.get(), 'autostart': autostart.get(),
                       'resize_destination': resize_destination.get(),
                       'pane_fraction': pane_fraction,
                       'auto_width': auto_width.get(), 'task_widths': {k: tree.column(k,'width') for k in columns},
                       'smart_scan': smart_scan.get(), 'replace_source': replace_source.get(),
                       'fast_replace': fast_replace.get(),
                       'original_name': original_name.get(),
                       'use_gpu': use_gpu.get(), 'auto_close': auto_close.get(), 'full_check_enabled': CHECKS[check_var.get()],
                       'resource_limits': limits._asdict(), 'cover_modes': dict(cover_modes, audio='none')}
            temp = path.with_suffix('.tmp')
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            temp.replace(path)
        except OSError:
            pass
    close_confirming = False

    def close():
        nonlocal layout_pending, close_confirming
        if quitting.is_set() or close_confirming or native_dialog_depth:
            return
        if busy.is_set() and not smoke_seconds:
            close_confirming = True
            try:
                if not main_visible():
                    root.deiconify()
                    root.lift()
                resume_dialog()
                if not native_dialog(messagebox.askyesno, '停止处理？', '关闭会停止当前任务，原文件会保留。',
                                     parent=active_dialog or root):
                    return
            finally:
                close_confirming = False
        save_config()
        with job_lock:
            quitting.set()
            engine.stop()
        inspector.stop()
        join_preview.pause()
        hide_tips()
        if layout_pending is not None:
            root.after_cancel(layout_pending)
            layout_pending = None
        update_activity(status='正在停止，原文件保留…')
        def finish_close():
            if busy.is_set() or inspection_running.is_set() or join_preview.busy:
                root.after(100, finish_close)
            else:
                root.destroy()
        finish_close()
    root.protocol('WM_DELETE_WINDOW', close)
    threading.Thread(target=worker, daemon=True).start()
    def discover_hardware():
        try:
            from hardware_info import hardware_info
            events.put(('hardware', '', hardware_info()))
        except Exception as exc:
            events.put(('hardware_error', None, '硬件型号读取失败：'+str(exc)+'；转码时仍会实测编码器。'))
    threading.Thread(target=discover_hardware, daemon=True).start()
    root.after(120, poll)
    if initial_files:
        if smoke_seconds:
            autostart.set(True)
            event = type('DropTestEvent', (), {'data': root.tk.call('list', *initial_files)})()
            root.after(350, lambda: receive_drop(event))
        else:
            root.after(350, lambda: receive_paths(initial_files))
    if smoke_theme:
        def theme_test():
            theme_var.set(smoke_theme)
            change_theme()
        root.after(700, theme_test)
    if smoke_font:
        def font_test():
            font_size.set(str(smoke_font))
            apply_fonts()
        root.after(900, font_test)
    if smoke_seconds:
        test_retry = bool(os.environ.get('MP4FIX_TEST_RETRY'))
        if smoke_cancel_after is not None:
            root.after(int(smoke_cancel_after*1000), stop)
        def finish_smoke():
            nonlocal test_retry
            if busy.is_set() or not pending.empty() or not events.empty():
                root.after(200, finish_smoke)
                return
            if test_retry:
                test_retry = False
                retry_failed()
                root.after(200, finish_smoke)
                return
            root.update_idletasks()
            clipped = []
            def inspect_layout(widget, in_scroll_area=False):
                in_scroll_area = in_scroll_area or widget == page
                if widget.winfo_viewable():
                    x = widget.winfo_rootx()-root.winfo_rootx()
                    y = widget.winfo_rooty()-root.winfo_rooty()
                    if widget.winfo_class() in ('TButton', 'TCheckbutton', 'TCombobox', 'TLabel') and (
                        x < 0 or x+widget.winfo_width() > root.winfo_width()+2
                        or (not in_scroll_area and (y < 0 or y+widget.winfo_height() > root.winfo_height()+2))
                        or widget.winfo_x()+widget.winfo_width() > widget.master.winfo_width()+2
                        or widget.winfo_y()+widget.winfo_height() > widget.master.winfo_height()+2
                        or (widget.winfo_class() == 'TButton' and widget.winfo_width() < widget.winfo_reqwidth())):
                        clipped.append({'widget': str(widget), 'class': widget.winfo_class(),
                                        'bounds': [x, y, widget.winfo_width(), widget.winfo_height()]})
                    for child in widget.winfo_children():
                        inspect_layout(child, in_scroll_area)
            inspect_layout(root)
            hidden_settings = []
            def inspect_hidden(widget):
                if widget.winfo_class() in ('TButton', 'TCheckbutton', 'TCombobox', 'TLabel') and not widget.winfo_viewable():
                    hidden_settings.append(str(widget))
                for child in widget.winfo_children():
                    inspect_hidden(child)
            inspect_hidden(repair_settings)
            inspect_hidden(tools)
            inspect_hidden(actions)
            inspect_hidden(secondary_actions)
            wheel = {}
            if os.environ.get('MP4FIX_TEST_WHEEL'):
                settings_canvas.yview_moveto(0)
                initial_mode = mode_var.get()
                wheel['overflow'] = settings_canvas.yview()[1] < 1
                for target in (settings_canvas, smart_toggle, mode_box, dest_label):
                    settings_canvas.yview_moveto(0)
                    target.event_generate('<MouseWheel>', delta=-120)
                    down = settings_canvas.yview()[0] > 0
                    target.event_generate('<MouseWheel>', delta=120)
                    wheel[target.winfo_class()] = down and settings_canvas.yview()[0] == 0
                tree.event_generate('<MouseWheel>', delta=-120)
                wheel['settings_only'] = settings_canvas.yview()[0] == 0
                wheel['mode_unchanged'] = mode_var.get() == initial_mode
            tips = {}
            if os.environ.get('MP4FIX_TEST_TIPS'):
                for tip in option_tips:
                    tip.widget.event_generate('<Enter>')
                    ready = tk.BooleanVar(root)
                    root.after(tip.delay+30, lambda: ready.set(True))
                    root.wait_variable(ready)
                    visible = bool(tip.toplevel and tip.toplevel.winfo_viewable())
                    if visible:
                        canvas, = tip.toplevel.winfo_children()
                        bubble, tail, text = canvas.find_all()
                        visible = (canvas.itemcget(text, 'fill') == 'white'
                                   and canvas.itemcget(bubble, 'fill') == 'black'
                                   and canvas.itemcget(tail, 'fill') == 'black')
                    tip.widget.event_generate('<Leave>')
                    tips[tip.widget.cget('text')] = visible and tip.toplevel is None
            payload = {'ok': not errors, 'version': core.VERSION, 'tkdnd': dnd_version,
                       'alive_seconds': time.monotonic()-started, 'errors': errors, 'last_output': activity[active_page]['output'],
                       'jobs': [row['status']+' '+Path(row['source']).name for row in rows.values()],
                       'full_check': CHECKS[check_var.get()], 'title': root.title(), 'mode_badge': mode_badge.get(),
                       'theme': theme_var.get(), 'tk_theme': style.theme.name, 'font_size': int(font_size.get()),
                       'font_actual': named_fonts['TkDefaultFont'].actual(), 'rowheight': style.lookup('Treeview', 'rowheight'),
                       'window_size': [root.winfo_width(), root.winfo_height()], 'clipped_controls': clipped,
                       'hidden_settings': hidden_settings,
                       'settings_height': [right.winfo_height(), right.winfo_reqheight()],
                       'settings_viewport': settings_canvas.winfo_height(), 'settings_wheel': wheel,
                       'page_view': viewport.yview(),
                       'settings_tips': tips,
                       'hardware': hardware_data[0], 'estimate_events': estimate_events,
                       'estimate_display': estimate_var.get(),
                       'batch_estimates': list(dict.fromkeys(batch_estimates)),
                       'layout': {name: {'actual': [widget.winfo_width(), widget.winfo_height()],
                                         'requested': [widget.winfo_reqwidth(), widget.winfo_reqheight()],
                                         'mapped': bool(widget.winfo_ismapped())}
                                  for name, widget in [('shell',shell),('header',header),('body',body),
                                                       ('left',left),('right',right),('footer',footer),('actions',actions)]}}
            if result_file:
                Path(result_file).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            close()
        root.after(max(1000, int(smoke_seconds*1000)), finish_smoke)
    root.mainloop()
