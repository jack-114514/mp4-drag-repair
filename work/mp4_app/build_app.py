import pathlib
import sys
from PIL import Image, ImageDraw
from mp4_normalizer import TOOLS_DIR, VERSION
B=pathlib.Path(__file__).resolve().parent
app_name = 'MP4一拖修复_v'+VERSION
version_parts = tuple(map(int, VERSION.split('.')))
version_tuple = version_parts + (0,) * (4 - len(version_parts))
manifest_version = '.'.join(map(str, version_tuple))
folder_build = '--folder' in sys.argv
source_files = ('mp4_normalizer.py', 'app_ui.py', 'frame_picker.py', 'hardware_info.py', 'resource_limits.py',
                'video_split.py', 'video_join.py', 'video_preview.py', 'video_audio.py', 'video_cover.py')
source_data = [(str(B / name), 'source') for name in source_files]
im=Image.new('RGBA',(256,256),(0,0,0,0));d=ImageDraw.Draw(im)
d.rounded_rectangle((8,8,248,248),48,fill='#2764e7')
d.rounded_rectangle((45,54,211,181),18,fill='white')
d.polygon([(111,83),(111,150),(168,116)],fill='#2764e7')
d.rounded_rectangle((83,198,173,210),6,fill='white')
im.save(B/'app.ico',sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
spec=f'''# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, collect_delvewheel_libs_directory
av_data, av_bins = collect_delvewheel_libs_directory("av")
a = Analysis([{str(B/'mp4_normalizer.py')!r}], pathex=[{str(B)!r}], binaries=av_bins,
    datas=av_data+[({str(TOOLS_DIR/'libmpv-2.dll')!r},'tools'),({str(TOOLS_DIR/'ffmpeg.exe')!r},'tools'),({str(TOOLS_DIR/'ffprobe.exe')!r},'tools'),
           ({str(B/'licenses')!r},'licenses'),({str(B/'app.ico')!r},'.')]+{source_data!r}+collect_data_files('tkinterdnd2')+collect_data_files('ttkbootstrap'),
    hiddenimports=['tkinter','tkinter.ttk','tkinter.filedialog','tkinter.messagebox','tkinterdnd2','ttkbootstrap','app_ui','hardware_info']+collect_submodules('av'),
    hookspath=[], hooksconfig={{}}, runtime_hooks=[],
    excludes=['numpy','pandas','matplotlib','scipy','IPython','pytest'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz,a.scripts,{('[]' if folder_build else 'a.binaries,a.datas,[]')},name={app_name!r},
          exclude_binaries={folder_build!r},
          debug=False,bootloader_ignore_signals=False,strip=False,upx=False,
          console=False,disable_windowed_traceback=False,icon={str(B/'app.ico')!r},
          version={str(B/'version.txt')!r},manifest={str(B/'app.manifest')!r})
'''
if folder_build:
    spec += f"coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name={app_name!r})\n"
(B/'mp4_normalizer.spec').write_text(spec,encoding='utf-8')
(B/'version.txt').write_text(f'''VSVersionInfo(ffi=FixedFileInfo(filevers={version_tuple},prodvers={version_tuple},mask=0x3f,flags=0,OS=0x40004,fileType=0x1,subtype=0,date=(0,0)),kids=[StringFileInfo([StringTable('080404B0',[StringStruct('CompanyName','Local Tools'),StringStruct('FileDescription','MP4一拖修复'),StringStruct('FileVersion','{VERSION}'),StringStruct('InternalName','MP4Normalizer'),StringStruct('OriginalFilename','{app_name}.exe'),StringStruct('ProductName','MP4一拖修复'),StringStruct('ProductVersion','{VERSION}')])]),VarFileInfo([VarStruct('Translation',[2052,1200])])])''',encoding='utf-8')
(B/'app.manifest').write_text(f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
 <assemblyIdentity version="{manifest_version}" processorArchitecture="amd64" name="LocalTools.MP4Normalizer" type="win32"/>
 <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges><requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges></security></trustInfo>
 <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application><supportedOS Id="{{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}}"/></application></compatibility>
 <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings><longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware><dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2</dpiAwareness></windowsSettings></application>
</assembly>''',encoding='utf-8')
(B/'licenses'/'NOTICE.txt').write_text(f'''MP4一拖修复 {VERSION}
所有视频均在本机处理，程序不上传视频，不读取 Telegram 账户。
视频转换使用独立运行的 FFmpeg/FFprobe 9.0.1 Essentials（Gyan.dev 构建），许可证 GPLv3。
FFmpeg 许可证、构建信息随包附带。FFmpeg 源码：https://ffmpeg.org/download.html
构建说明及外部依赖源码：https://www.gyan.dev/ffmpeg/builds/
本程序 Python 源文件随包放在 _internal/source 目录，采用 MIT License。
视频播放使用 libmpv (https://github.com/mpv-player/mpv)，Windows 构建 https://github.com/shinchiro/mpv-winbuild-cmake/releases/tag/20261210
Python 接口 python-mpv 1.0.8 https://github.com/jaseg/python-mpv
缩略图使用 PyAV 16.1.0（https://github.com/PyAV-Org/PyAV）及其随附的 FFmpeg 动态库。
界面使用 ttkbootstrap 1.20.3（MIT）：https://github.com/israel-dryer/ttkbootstrap\nPython、Tcl/Tk 和 PyInstaller 采用其各自开源许可证。
''',encoding='utf-8')
print('构建描述与图标已生成')
