# -*- coding: utf-8 -*-
"""微信聊天记录本地导出工具 v1.2.1"""
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import os, sys, threading, time, datetime, json, ctypes, shutil, re
from queue import Empty, Queue
from collections import deque
from pathlib import Path

if getattr(sys, 'frozen', False):
    BASE = os.path.dirname(sys.executable)
else:
    BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, 'scripts'))
sys.path.insert(0, os.path.join(BASE, 'exporters'))
if sys.stdout: sys.stdout.reconfigure(encoding='utf-8', errors='replace')

ROOT = BASE
OUT = os.path.join(os.environ.get('USERPROFILE', BASE), 'Desktop', 'wx_export')
KEY_FILE = os.path.join(OUT, 'key.txt')
os.makedirs(OUT, exist_ok=True)
# 启动时尝试加载已有密钥
_LOADED_KEY = ''
for _key_path_candidate in [
        KEY_FILE,  # Desktop/wx_export/key.txt
        os.path.join(os.environ.get('USERPROFILE', 'C:'), 'Desktop', 'wechat_export', 'WeChat', 'key.txt'),  # 默认工作目录
    ]:
    if os.path.exists(_key_path_candidate):
        try:
            with open(_key_path_candidate) as _f:
                _k = _f.read().strip()
                if len(_k) == 64:
                    _LOADED_KEY = _k
                    break
        except: pass

from wcdb_server import WCDBClient
from batch_exporter import (
    display_name, export_all, format_time, load_display_names, select_sessions, write_text_message,
)
# 顶层 import 确保 PyInstaller 打包这些依赖
import fpdf, openpyxl, PIL

# 日志系统
from logger import (
    init as log_init, info as log_info, error as log_error, except_hook, get_log_path, set_listener,
)
sys.excepthook = except_hook

BG = '#eef3f9'
SURFACE = '#ffffff'
INK = '#172c48'
MUTED = '#586c85'
LINE = '#d2deeb'
BLUE = '#155cc4'
FONT = 'Microsoft YaHei UI'


def find_xwechat_dirs():
    """扫描常见位置找 xwechat_files 目录"""
    profile = os.environ.get('USERPROFILE', 'C:')
    docs_dirs = [os.path.join(profile, 'Documents')]
    if os.name == 'nt':
        import winreg
        try:
            key_path = r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                personal, _ = winreg.QueryValueEx(key, 'Personal')
            if isinstance(personal, str) and personal:
                docs_dirs.insert(0, os.path.expandvars(personal))
        except OSError:
            pass

    candidates = [
        os.path.join(docs_dir, name)
        for docs_dir in docs_dirs
        for name in ('xwechat_files', 'WeChat Files')
    ]
    # 扫描所有盘符根目录
    for letter in 'CDEFGH':
        for sub in ['xwechat_files', 'WeChat Files', 'wxxinxi\\xwechat_files', '储存信息\\xwechat_files']:
            p = f'{letter}:\\{sub}'
            if os.path.isdir(p):
                candidates.append(p)
    for d in dict.fromkeys(candidates):
        try:
            with os.scandir(d) as entries:
                for entry in entries:
                    if entry.is_dir() and os.path.isfile(
                        os.path.join(entry.path, 'db_storage', 'session', 'session.db')
                    ):
                        return d
        except OSError:
            continue
    return ''


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("微信聊天记录本地导出工具 v1.2.1")
        self.root.geometry("1080x790")
        self.root.minsize(810, 690)
        self.root.configure(background=BG)
        self._set_icon()
        self.key = _LOADED_KEY or None
        self.wcdb = None
        self.sessions = []
        self.account_username = ''
        self.display_names = {}
        self.batch_cancel = None
        self._connecting = False
        self._log_events = deque(maxlen=400)
        self._last_export = None
        self.dir_var = tk.StringVar(self.root, find_xwechat_dirs())
        self.out_dir_var = tk.StringVar(self.root, os.path.join(
            os.environ.get('USERPROFILE', 'C:'), 'Desktop', 'wechat_export',
        ))
        self.key_input_var = tk.StringVar(self.root, _LOADED_KEY)
        self.key_input_var.trace_add('write', self._sync_connection_button)
        set_listener(self._log_events.append)
        log_init(OUT)
        log_info("启动", "工具启动")
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._configure_style()
        self.setup_ui()
        self.show_home()

    def _configure_style(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', font=(FONT, 10), background=BG, foreground=INK)
        style.configure('TFrame', background=BG)
        style.configure('TLabel', background=BG, foreground=INK)
        style.configure('Card.TFrame', background=SURFACE)
        style.configure('Card.TLabel', background=SURFACE, foreground=INK)
        style.configure('Title.TLabel', font=(FONT, 24, 'bold'), foreground=INK)
        style.configure('Section.TLabel', font=(FONT, 12, 'bold'), background=SURFACE, foreground=INK)
        style.configure('Meta.TLabel', foreground=MUTED)
        style.configure('Hint.TLabel', background=SURFACE, foreground=MUTED, font=(FONT, 9))
        style.configure('TButton', font=(FONT, 10, 'bold'), padding=(12, 7),
                        background=SURFACE, foreground=INK, bordercolor=LINE,
                        lightcolor=LINE, darkcolor=LINE, focuscolor=BLUE)
        style.map('TButton', background=[('disabled', '#e8eef5'), ('pressed', '#dbe8f8'),
                                         ('active', '#eaf2fe')],
                  foreground=[('disabled', '#788aa0')])
        style.configure('Accent.TButton', background=BLUE, foreground=SURFACE,
                        bordercolor=BLUE, lightcolor=BLUE, darkcolor=BLUE, padding=(16, 8))
        style.map('Accent.TButton', background=[('disabled', '#dce7f5'), ('pressed', '#124992'),
                                                ('active', '#1e69d0')],
                  foreground=[('disabled', '#56728f'), ('!disabled', SURFACE)],
                  bordercolor=[('disabled', '#dce7f5')])
        style.configure('TEntry', padding=(8, 6), fieldbackground=SURFACE,
                        bordercolor=LINE, lightcolor=LINE, darkcolor=LINE)
        style.configure('TCombobox', padding=(5, 5), fieldbackground=SURFACE)
        style.configure('TSpinbox', padding=(5, 5), fieldbackground=SURFACE)
        style.configure('Treeview', rowheight=33, background=SURFACE, fieldbackground=SURFACE,
                        foreground=INK, bordercolor=LINE)
        style.configure('Treeview.Heading', padding=(8, 7), font=(FONT, 10, 'bold'),
                        background='#dfeaf8', foreground=INK, bordercolor=LINE)
        style.map('Treeview', background=[('selected', '#d5e6ff')], foreground=[('selected', '#103968')])
        style.configure('Horizontal.TProgressbar', background=BLUE, troughcolor='#dce7f5',
                        bordercolor=LINE, lightcolor=BLUE, darkcolor=BLUE)

    def _set_icon(self):
        self._ico = ''
        try:
            for p in [os.path.join(BASE, 'gui', 'icon.ico'), os.path.join(BASE, 'icon.ico')]:
                if os.path.exists(p):
                    self._ico = p
                    self.root.iconbitmap(p)
                    break
        except:
            pass

    def setup_ui(self):
        m = tk.Menu(self.root)
        self.root.config(menu=m)
        fm = tk.Menu(m, tearoff=0)
        fm.add_command(label="获取密钥", command=self.do_getkey)
        fm.add_command(label="连接数据库", command=self.do_connect)
        fm.add_separator()
        fm.add_command(label="打开日志文件", command=self._open_log_file)
        fm.add_command(label="退出", command=self._close)
        m.add_cascade(label="操作", menu=fm)
        self.view = ttk.Frame(self.root)
        self._build_log_panel()
        self.view.pack(fill=tk.BOTH, expand=True, padx=26, pady=(18, 10))

    def clear(self):
        for w in self.view.winfo_children():
            w.destroy()

    def _close(self):
        if self.batch_cancel is not None:
            self.batch_cancel.set()
            self.root.after(250, self._close)
            return
        if self.wcdb:
            self.wcdb.stop()
        set_listener(None)
        self.root.destroy()

    def log(self, msg):
        log_info("状态", str(msg)[:2000])

    def _build_log_panel(self):
        dock = ttk.Frame(self.root, style='Card.TFrame', padding=(14, 8, 14, 10))
        dock.pack(side=tk.BOTTOM, fill=tk.X, padx=26, pady=(0, 16))
        header = ttk.Frame(dock, style='Card.TFrame')
        header.pack(fill=tk.X)
        ttk.Label(header, text="运行日志", style='Section.TLabel').pack(side=tk.LEFT, padx=(0, 12))
        self.status = ttk.Label(header, text="就绪", style='Hint.TLabel', width=48)
        self.status.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.log_panel = ttk.Frame(dock, style='Card.TFrame')
        self.log_panel.pack(fill=tk.X, pady=(7, 0))
        self.log_text = tk.Text(
            self.log_panel, height=6, wrap=tk.WORD, bg='#10243b', fg='#e1ebf7',
            font=(FONT, 9), borderwidth=0, highlightthickness=0, padx=10, pady=6, state=tk.DISABLED,
        )
        self.log_text.tag_configure('ERROR', foreground='#ffb4a6')
        self.log_text.tag_configure('FATAL', foreground='#ffb4a6')
        scroll = ttk.Scrollbar(self.log_panel, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(fill=tk.X, expand=True)
        ttk.Button(header, text="打开日志文件", command=self._open_log_file).pack(side=tk.RIGHT)
        self.log_toggle = ttk.Button(header, text="收起", width=5, command=self._toggle_log_panel)
        self.log_toggle.pack(side=tk.RIGHT, padx=6)
        self._poll_logs()

    def _toggle_log_panel(self):
        if self.log_panel.winfo_manager():
            self.log_panel.pack_forget()
            self.log_toggle.config(text="展开")
        else:
            self.log_panel.pack(fill=tk.X, pady=(7, 0))
            self.log_toggle.config(text="收起")

    def _poll_logs(self):
        entries = []
        while self._log_events and len(entries) < 200:
            entries.append(self._log_events.popleft())
        if entries:
            follow = self.log_text.yview()[1] >= 0.995
            self.log_text.configure(state=tk.NORMAL)
            for timestamp, level, tag, detail in entries:
                self.log_text.insert(tk.END, f'{timestamp}  [{tag}] {detail}\n', (level,))
                if level != 'INFO' or tag in ('状态', '启动', '导出', '批量导出'):
                    summary = detail.splitlines()[0] if detail else tag
                    self.status.config(text=summary[:64], foreground='#a42b1f' if level != 'INFO' else MUTED)
            lines = int(self.log_text.index('end-1c').split('.')[0])
            if lines > 320:
                self.log_text.delete('1.0', f'{lines - 320 + 1}.0')
            self.log_text.configure(state=tk.DISABLED)
            if follow:
                self.log_text.see(tk.END)
        self.root.after(120, self._poll_logs)

    def _open_path(self, path):
        if not path or not os.path.exists(path):
            messagebox.showwarning("无法打开", "文件或目录已移走，或尚未生成。", parent=self.root)
            return
        try:
            os.startfile(os.path.normpath(os.fspath(path)))
        except OSError as error:
            log_error("打开文件", str(error))
            messagebox.showerror("无法打开", str(error), parent=self.root)

    def _open_log_file(self):
        self._open_path(get_log_path())

    def _center_window(self, window, owner):
        window.update_idletasks()
        min_width, min_height = window.minsize()
        width = max(min_width, window.winfo_reqwidth(), window.winfo_width())
        height = max(min_height, window.winfo_reqheight(), window.winfo_height())
        x = max(0, owner.winfo_rootx() + (owner.winfo_width() - width) // 2)
        y = max(0, owner.winfo_rooty() + (owner.winfo_height() - height) // 2)
        window.geometry(f'{width}x{height}+{x}+{y}')
        window.deiconify()

    def show_home(self):
        self.clear()
        header = ttk.Frame(self.view)
        header.pack(fill=tk.X, pady=(0, 14))
        ttk.Label(header, text="微信聊天记录导出", style='Title.TLabel').pack(side=tk.LEFT)
        ttk.Label(header, text="v1.2.1", style='Meta.TLabel').pack(side=tk.RIGHT)

        card = ttk.Frame(self.view, style='Card.TFrame', padding=(20, 15, 20, 16))
        card.pack(fill=tk.X)
        card.columnconfigure(1, weight=1)
        ttk.Label(card, text="连接与输出", style='Section.TLabel').grid(
            row=0, column=0, columnspan=4, sticky='w', pady=(0, 9),
        )
        for row, caption in ((1, "微信数据目录"), (2, "导出工作目录"), (4, "数据库密钥")):
            ttk.Label(card, text=caption, style='Card.TLabel').grid(
                row=row, column=0, sticky='w', padx=(0, 14), pady=5,
            )
        ttk.Entry(card, textvariable=self.dir_var).grid(row=1, column=1, sticky='ew', pady=5)
        ttk.Button(card, text="选择目录", command=self._browse_data_dir).grid(
            row=1, column=2, sticky='ew', padx=(8, 0),
        )
        ttk.Entry(card, textvariable=self.out_dir_var).grid(row=2, column=1, sticky='ew', pady=5)
        ttk.Button(card, text="选择目录", command=self._browse_output_dir).grid(
            row=2, column=2, sticky='ew', padx=(8, 0),
        )
        ttk.Button(card, text="应用", command=self._setup_out_dir).grid(
            row=2, column=3, sticky='ew', padx=(8, 0),
        )
        self.out_dir_label = ttk.Label(card, text=f"当前输出：{OUT}", style='Hint.TLabel')
        self.out_dir_label.grid(row=3, column=1, columnspan=3, sticky='w', pady=(0, 4))
        self.key_input_entry = ttk.Entry(card, textvariable=self.key_input_var, show='*')
        self.key_input_entry.grid(row=4, column=1, sticky='ew', pady=4)
        self.key_toggle = ttk.Button(card, text="显示密钥", command=self._toggle_key_show)
        self.key_toggle.grid(row=4, column=2, sticky='ew', padx=(8, 0))
        self.key_label = ttk.Label(card, style='Hint.TLabel', text=(
            "已加载数据库密钥" if self.key_input_var.get() else "粘贴已有的 64 位密钥，或使用下方的「获取密钥」。"
        ))
        self.key_label.grid(row=5, column=1, columnspan=3, sticky='w', pady=(2, 0))

        actions = ttk.Frame(self.view)
        actions.pack(fill=tk.X, pady=(16, 0))
        self.b1 = ttk.Button(actions, text="获取密钥", command=self.do_getkey)
        self.b1.pack(side=tk.LEFT)
        self.b2 = ttk.Button(actions, text="连接数据库", command=self.do_connect, style='Accent.TButton')
        self.b2.pack(side=tk.LEFT, padx=8)
        self.b3 = ttk.Button(actions, text="浏览会话", command=self.show_sessions, style='Accent.TButton',
                             state='normal' if self.sessions and not self._connecting else 'disabled')
        self.b3.pack(side=tk.LEFT)
        recent = 'normal' if self._last_export else 'disabled'
        self.open_recent = ttk.Button(actions, text="打开最近导出", state=recent,
                                      command=lambda: self._open_path(self._last_export))
        self.open_recent.pack(side=tk.RIGHT)
        ttk.Button(actions, text="打开导出目录", command=lambda: self._open_path(OUT)).pack(side=tk.RIGHT, padx=8)
        self._sync_connection_button()

    def _browse_data_dir(self):
        directory = filedialog.askdirectory(parent=self.root, initialdir=self.dir_var.get() or None)
        if directory:
            self.dir_var.set(directory)

    def _browse_output_dir(self):
        directory = filedialog.askdirectory(parent=self.root, initialdir=self.out_dir_var.get() or None)
        if directory:
            self.out_dir_var.set(directory)
            self._setup_out_dir()

    def _sync_connection_button(self, *_):
        if not hasattr(self, 'b2') or not self.b2.winfo_exists():
            return
        valid_key = bool(re.fullmatch(r'[0-9a-fA-F]{64}', self.key_input_var.get().strip()))
        if self.key_label.winfo_exists():
            self.key_label.config(text=(
                "已填写数据库密钥" if valid_key else "粘贴已有的 64 位密钥，或使用下方的「获取密钥」。"
            ))
        self.b2.config(
            state='normal' if valid_key and not self._connecting else 'disabled',
            text="连接中…" if self._connecting else "连接数据库",
        )

    def _setup_out_dir(self):
        base = self.out_dir_var.get().strip()
        if not base:
            messagebox.showerror("错误", "请先选择导出工作目录"); return
        wechat_dir = os.path.join(base, 'WeChat')
        try:
            os.makedirs(wechat_dir, exist_ok=True)
            global OUT, KEY_FILE, _LOADED_KEY
            OUT = wechat_dir
            KEY_FILE = os.path.join(OUT, 'key.txt')
            self.out_dir_label.config(text=f"✅ {wechat_dir}")
            self.log(f"导出目录: {wechat_dir}")
            # 尝试在新目录加载已有密钥
            if os.path.exists(KEY_FILE):
                with open(KEY_FILE) as _f:
                    _LOADED_KEY = _f.read().strip()
                if _LOADED_KEY and len(_LOADED_KEY) == 64 and not self.key_input_var.get():
                    self.key_input_var.set(_LOADED_KEY)
                    self.key = _LOADED_KEY
                    self.key_label.config(text=f"✅ 已加载保存的密钥")
                    self.b2.config(state='normal')
        except Exception as e:
            self.log(f"创建目录失败: {e}")
            messagebox.showerror("错误", f"无法创建目录:\n{wechat_dir}\n{e}")

    def _toggle_key_show(self):
        showing = self.key_input_entry.cget('show') == '*'
        self.key_input_entry.config(show='' if showing else '*')
        self.key_toggle.config(text="隐藏密钥" if showing else "显示密钥")

    def _find_node(self):
        node = os.path.join(ROOT, 'runtime', 'node.exe')
        if os.path.exists(node):
            return node
        return shutil.which('node') or shutil.which('node.exe')

    def do_getkey(self):
        threading.Thread(target=self._getkey, daemon=True).start()

    def _getkey(self):
        self.log("[*] 先关闭微信")
        if not messagebox.askokcancel("准备", "1. 关闭微信电脑端（右键系统托盘 → 退出）\n2. 点确定后等待\n3. 看到「等待微信启动」后打开微信\n4. 微信启动过程中自动捕获密钥"):
            return

        node_exe = self._find_node()
        key_js = os.path.join(ROOT, 'scripts', 'get_key.js')
        if not node_exe or not os.path.exists(key_js):
            messagebox.showerror("错误", f"找不到运行时: node={node_exe}, js={key_js}")
            self.log("[-] 失败")
            return

        status_file = os.path.join(OUT, 'key_status.txt')
        if os.path.exists(status_file): os.remove(status_file)
        if os.path.exists(KEY_FILE): os.remove(KEY_FILE)

        self.log("[*] 提权运行...")
        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", node_exe, f'"{key_js}"', None, 1)
        if ret <= 32:
            self.log(f"[-] ShellExecuteW 失败, 返回值={ret}")
            import subprocess
            try:
                r = subprocess.run([node_exe, key_js], capture_output=True, text=True, timeout=10)
                self.log(f"[-] 非提权运行输出: {(r.stdout + r.stderr)[:150]}")
            except Exception as e2:
                self.log(f"[-] 直接运行也失败: {e2}")
            messagebox.showerror("提权失败", f"ShellExecuteW 返回 {ret}\n请手动以管理员身份运行:\n  {node_exe} \"{key_js}\"")
            return

        self.log("[*] 等待...")
        status_map = {
            'started': '脚本已启动', 'dll_found': '找到 wx_key.dll', 'dll_loaded': 'DLL 加载成功',
            'dll_not_found': '找不到 wx_key.dll', 'waiting_close': '等待微信关闭...',
            'timeout_close': '关微信超时', 'waiting_start': '等待微信启动... (请打开微信)',
            'timeout_start': '等微信启动超时', 'injecting': '正在注入 Hook...',
            'hook_ok': 'Hook 注入成功, 等登录捕获 key...', 'hook_failed': 'Hook 注入失败',
            'polling': '等待登录中捕获 key...', 'timeout_poll': '获取超时', 'captured': '✅ 已捕获!',
        }
        for i in range(150):
            if os.path.exists(KEY_FILE):
                with open(KEY_FILE) as f:
                    k = f.read().strip()
                if len(k) == 64:
                    self.key = k
                    self.key_input_var.set(k)
                    self.key_label.config(text="已获取数据库密钥")
                    self.b2.config(state='normal')
                    self.log("✅ 成功!")
                    return
            if os.path.exists(status_file):
                try:
                    st = open(status_file).read().strip()
                    self.log(f"[*] {status_map.get(st.split(':')[0], st)}")
                except: pass
            time.sleep(1)
        self.log("[-] 获取失败")

    def do_connect(self):
        if self._connecting:
            return
        if self.batch_cancel is not None:
            messagebox.showinfo("批量导出", "请等待当前批量导出结束")
            return
        # 优先从输入框取密钥
        manual_key = self.key_input_var.get().strip()
        if manual_key and len(manual_key) == 64:
            self.key = manual_key
        elif self.key and len(self.key) == 64:
            pass
        elif os.path.exists(KEY_FILE):
            with open(KEY_FILE) as f: self.key = f.read().strip()
        if not self.key or len(self.key) != 64:
            messagebox.showerror("错误", "密钥无效，请先获取密钥或手动粘贴64位密钥"); return
        self._connecting = True
        self._sync_connection_button()
        if self.b3.winfo_exists():
            self.b3.config(state='disabled')
        client = WCDBClient()
        previous = self.wcdb
        self.wcdb = client
        threading.Thread(
            target=self._connect, args=(client, previous, self.key, KEY_FILE, self.dir_var.get().strip()),
            daemon=True,
        ).start()

    def _connect(self, client, previous, key, key_file, data_dir):
        self.log("正在启动数据库服务…")
        try:
            with open(key_file, 'w') as f:
                f.write(key)
            client.start(key, data_dir, progress_callback=self.log)
            sessions = client.get_sessions()
            username = ''
            try:
                username = client.get_account_username()
            except (OSError, RuntimeError, ValueError) as error:
                log_error('账号识别', str(error))
            if previous:
                previous.stop()
            self.root.after(0, self._connection_finished, sessions, username)
        except Exception as error:
            client.stop()
            self.root.after(0, self._connection_finished, None, '', previous, str(error))

    def _connection_finished(self, sessions, username, previous=None, error=''):
        self._connecting = False
        if sessions is None:
            self.wcdb = previous
            log_error("连接", error)
        else:
            self.sessions = sessions
            self.account_username = username
            self.display_names = {}
            self.log(f"已连接 · {len(sessions)} 个会话")
        self._sync_connection_button()
        if self.b3.winfo_exists():
            self.b3.config(state='normal' if self.sessions else 'disabled')

    def show_sessions(self):
        if not self.sessions: return
        self.clear()

        top = ttk.Frame(self.view)
        top.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(top, text="浏览会话", style='Title.TLabel').pack(side=tk.LEFT)
        ttk.Button(top, text="返回首页", command=self.show_home).pack(side=tk.RIGHT)
        ttk.Button(top, text="批量导出", command=self.show_batch_export,
                   style='Accent.TButton').pack(side=tk.RIGHT, padx=8)

        search_frame = ttk.Frame(self.view, style='Card.TFrame', padding=(12, 8))
        search_frame.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(search_frame, text="搜索会话", style='Card.TLabel').pack(side=tk.LEFT, padx=(0, 10))
        search_var = tk.StringVar()
        search_entry = ttk.Entry(search_frame, textvariable=search_var, width=50)
        search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        search_entry.focus()
        pager = ttk.Frame(self.view)
        pager.pack(side=tk.BOTTOM, fill=tk.X, pady=(9, 0))
        page_state = ttk.Label(pager, style='Meta.TLabel')
        page_size = 100
        page = 0
        prev_btn = ttk.Button(pager, text="上一页", command=lambda: move_page(-1))
        next_btn = ttk.Button(pager, text="下一页", command=lambda: move_page(1))
        prev_btn.pack(side=tk.LEFT)
        page_state.pack(side=tk.LEFT, padx=10)
        next_btn.pack(side=tk.LEFT)

        table = ttk.Frame(self.view)
        table.pack(fill=tk.BOTH, expand=True)
        tree = ttk.Treeview(table, columns=('name', 'summary', 'time'), show='headings', height=7)
        tree.heading('name', text='会话', anchor=tk.W)
        tree.heading('summary', text='最后消息', anchor=tk.W)
        tree.heading('time', text='时间', anchor=tk.W)
        tree.column('name', width=220)
        tree.column('summary', width=380)
        tree.column('time', width=135, stretch=False)
        tree.tag_configure('alternate', background='#f2f7fc')
        sb = ttk.Scrollbar(table, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(fill=tk.BOTH, expand=True)

        sessions = self.sessions
        client = self.wcdb
        names = self.display_names

        def populate():
            nonlocal page
            tree.delete(*tree.get_children())
            kw = search_var.get().strip().casefold()
            matches = []
            for session in sessions:
                identifier = session.get('username') or ''
                if not identifier:
                    continue
                name = display_name(identifier, names, session)
                summary = str(session.get('summary') or '')
                if not kw or any(kw in field.casefold() for field in (name, identifier, summary)):
                    matches.append((session, name, summary))
            pages = max(1, (len(matches) + page_size - 1) // page_size)
            page = min(max(page, 0), pages - 1)
            first = page * page_size
            for index, (session, name, summary) in enumerate(matches[first:first + page_size]):
                raw_time = session.get('last_timestamp') or session.get('sort_timestamp')
                tree.insert('', tk.END, iid=session['username'], values=(
                    name, summary[:80], format_time(raw_time, '%m-%d %H:%M'),
                ), tags=('alternate',) if index % 2 else ())
            page_state.config(text=f"第 {page + 1} / {pages} 页 · {len(matches)} 个会话")
            prev_btn.config(state='normal' if page else 'disabled')
            next_btn.config(state='normal' if page + 1 < pages else 'disabled')

        def move_page(delta):
            nonlocal page
            page += delta
            populate()

        populate()

        def on_search(*args):
            nonlocal page
            page = 0
            populate()

        search_var.trace_add('write', on_search)

        view_messages = ttk.Button(pager, text="查看消息", style='Accent.TButton', state='disabled',
                                   command=lambda: self.show_chat_from_tree(tree))
        view_messages.pack(side=tk.RIGHT)
        tree.bind('<<TreeviewSelect>>', lambda event: view_messages.config(
            state='normal' if tree.selection() else 'disabled',
        ))

        def ondouble(e):
            try: self.show_chat_from_tree(tree)
            except Exception as ex: messagebox.showerror("错误", str(ex))
        tree.bind('<Double-1>', ondouble)
        tree.bind('<Return>', lambda e: ondouble(e))

        def fetch_names():
            updates = dict(names)
            try:
                load_display_names(client, (s.get('username') for s in sessions), updates,
                                   lambda error: log_error('显示名称', error))
            finally:
                self.root.after(0, lambda: apply_names(updates))

        def apply_names(updates):
            if self.wcdb is client:
                names.update(updates)
                if tree.winfo_exists():
                    populate()

        threading.Thread(target=fetch_names, daemon=True).start()

    def show_batch_export(self):
        if self.batch_cancel is not None:
            messagebox.showinfo("批量导出", "已有一个批量导出在运行")
            return
        if not self.wcdb or not os.path.isdir(OUT):
            messagebox.showerror("批量导出", "请先连接数据库并设置导出工作目录")
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("批量导出会话")
        dialog.configure(background=BG)
        dialog.transient(self.root)
        dialog.withdraw()
        frame = ttk.Frame(dialog, padding=(22, 16))
        frame.pack(fill=tk.BOTH, expand=True)
        private = tk.BooleanVar(dialog, True)
        groups = tk.BooleanVar(dialog, True)
        range_choice = tk.StringVar(dialog, '90')
        custom_days = tk.StringVar(dialog)
        own_only = tk.BooleanVar(dialog, False)
        own_id = tk.StringVar(dialog, self.account_username)
        fmt = tk.StringVar(dialog, 'TXT')
        ttk.Label(frame, text="会话类型").grid(row=0, column=0, sticky='w', pady=4)
        ttk.Checkbutton(frame, text="私聊", variable=private).grid(row=0, column=1, sticky='w')
        ttk.Checkbutton(frame, text="群聊", variable=groups).grid(row=0, column=2, sticky='w')
        ttk.Label(frame, text="消息时间").grid(row=1, column=0, sticky='nw', pady=(5, 0))
        ranges = ttk.Frame(frame)
        ranges.grid(row=1, column=1, columnspan=2, sticky='w', pady=4)
        for index, count in enumerate((90, 180, 360, 720)):
            ttk.Radiobutton(ranges, text=f"最近 {count} 天", value=str(count), variable=range_choice).grid(
                row=index // 2, column=index % 2, sticky='w', padx=(0, 14), pady=2,
            )
        custom_row = ttk.Frame(ranges)
        custom_row.grid(row=2, column=0, columnspan=2, sticky='w', pady=(4, 0))
        custom_entry = ttk.Entry(custom_row, textvariable=custom_days, width=8, state='disabled')

        def toggle_custom_days(*_):
            enabled = range_choice.get() == 'custom'
            custom_entry.config(state='normal' if enabled else 'disabled')
            if enabled:
                custom_entry.focus_set()

        ttk.Radiobutton(custom_row, text="自定义天数", value='custom',
                        variable=range_choice).pack(side=tk.LEFT, padx=(0, 7))
        custom_entry.pack(side=tk.LEFT)
        ttk.Label(custom_row, text="天").pack(side=tk.LEFT, padx=(5, 0))
        range_choice.trace_add('write', toggle_custom_days)
        own_entry = ttk.Entry(frame, textvariable=own_id, width=26, state='disabled')
        ttk.Checkbutton(
            frame, text="仅本人发送", variable=own_only,
            command=lambda: own_entry.config(state='normal' if own_only.get() else 'disabled'),
        ).grid(row=2, column=0, sticky='w', pady=4)
        ttk.Label(frame, text="本人微信 ID").grid(row=3, column=0, sticky='w', pady=4)
        own_entry.grid(row=3, column=1, columnspan=2, sticky='ew')
        ttk.Label(frame, text="导出格式").grid(row=4, column=0, sticky='w', pady=4)
        ttk.Combobox(frame, textvariable=fmt, state='readonly', values=('TXT', 'JSON'), width=8).grid(
            row=4, column=1, sticky='w',
        )

        def start():
            selected = select_sessions(self.sessions, private.get(), groups.get())
            if not selected:
                messagebox.showwarning("批量导出", "请勾选至少一种有会话的类型", parent=dialog)
                return
            if own_only.get() and not own_id.get().strip():
                messagebox.showwarning("批量导出", "请填写本人微信 ID", parent=dialog)
                own_entry.focus_set()
                return
            choice = range_choice.get()
            entered_days = custom_days.get().strip() if choice == 'custom' else choice
            try:
                day_count = int(entered_days) if entered_days.isdecimal() else 0
            except ValueError:
                day_count = 0
            if day_count < 1:
                messagebox.showwarning("批量导出", "请输入大于 0 的整数天数。", parent=dialog)
                custom_entry.focus_set()
                return
            options = day_count, fmt.get().lower(), own_only.get(), own_id.get()
            frame.destroy()
            dialog.grab_release()
            self.run_batch_export(dialog, selected, options)

        ttk.Button(frame, text="开始导出", style='Accent.TButton', command=start).grid(
            row=5, column=2, sticky='e', pady=(14, 0),
        )
        self._center_window(dialog, self.root)
        dialog.grab_set()

    def run_batch_export(self, dialog, selected, options):
        days, fmt, own_only, own_id = options
        client, output_dir, names = self.wcdb, OUT, dict(self.display_names)
        cancel = threading.Event()
        self.batch_cancel = cancel
        events = Queue()
        scope = '仅本人发送' if own_only else '全部消息'
        log_info('批量导出', f'{len(selected)} 个会话，最近 {days} 天，{scope}，{fmt.upper()}')
        status = ttk.Label(dialog, text="正在准备导出…", width=55, wraplength=410)
        status.pack(padx=16, pady=(16, 8))
        bar = ttk.Progressbar(dialog, maximum=len(selected), length=400)
        bar.pack(padx=16, pady=8)

        def request_cancel():
            cancel.set()
            log_info('批量导出', '已请求取消，等待当前数据库请求完成')
            status.config(text="正在取消，等待当前请求结束…")
            cancel_button.config(state='disabled')

        cancel_button = ttk.Button(dialog, text="取消", command=request_cancel)
        cancel_button.pack(pady=(8, 16))
        dialog.protocol("WM_DELETE_WINDOW", request_cancel)

        def worker():
            try:
                result = export_all(
                    client, selected, output_dir, days, fmt, names,
                    lambda *values: events.put(('progress', values)),
                    cancel.is_set, lambda error: log_error('批量导出', error),
                    own_only=own_only, own_id=own_id,
                )
                events.put(('done', result))
            except Exception as error:
                log_error('批量导出', str(error))
                events.put(('error', str(error)))

        def poll():
            while True:
                try:
                    kind, payload = events.get_nowait()
                except Empty:
                    dialog.after(100, poll)
                    return
                if kind == 'progress':
                    position, total, title, scanned = payload
                    bar.config(value=position - 1)
                    if not cancel.is_set():
                        status.config(text=f'正在导出 {position} / {total} · {title}\n已检查 {scanned} 条消息')
                    continue
                self.batch_cancel = None
                self.display_names.update(names)
                dialog.destroy()
                if kind == 'error':
                    messagebox.showerror("批量导出失败", payload, parent=self.root)
                else:
                    folder, exported, empty, errors, messages = payload
                    heading = '已取消' if cancel.is_set() else '导出完成'
                    summary = f'已导出 {exported} 个会话、{messages} 条消息'
                    log_info('批量导出', f'{heading} · {summary} · {folder}')
                    try:
                        files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix == f'.{fmt}')
                    except OSError as error:
                        files = []
                        log_error('批量导出', f'无法列出结果文件：{error}')
                    self._show_export_result(
                        heading, f'{summary}\n无匹配消息 {empty} 个，失败 {errors} 个', folder, files,
                    )
                return

        threading.Thread(target=worker, daemon=True).start()
        dialog.after(100, poll)

    def _show_export_result(self, title, summary, folder, files, parent=None):
        files = tuple(Path(path) for path in files)
        if files:
            self._last_export = files[0] if len(files) == 1 else folder
            if self.open_recent.winfo_exists():
                self.open_recent.config(state='normal')
        owner = parent if parent is not None and parent.winfo_exists() else self.root
        result = tk.Toplevel(owner)
        result.title(title)
        result.configure(background=BG)
        result.transient(owner)
        result.withdraw()
        result.minsize(510, 185)
        body = ttk.Frame(result, padding=(20, 15))
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=title, style='Title.TLabel').pack(anchor=tk.W)
        ttk.Label(body, text=summary, style='Meta.TLabel').pack(anchor=tk.W, pady=(4, 10))
        location = ttk.Entry(body)
        location.insert(0, str(folder))
        location.config(state='readonly')
        location.pack(fill=tk.X, pady=(0, 8))

        if files:
            file_list = ttk.Frame(body)
            file_list.pack(fill=tk.BOTH, expand=True, pady=(0, 12))
            tree = ttk.Treeview(file_list, columns=('filename',), show='headings',
                                height=min(len(files), 7), selectmode='browse')
            tree.heading('filename', text="导出文件", anchor=tk.W)
            tree.column('filename', width=480)
            scroll = ttk.Scrollbar(file_list, orient=tk.VERTICAL, command=tree.yview)
            tree.configure(yscrollcommand=scroll.set)
            for index, path in enumerate(files):
                tree.insert('', tk.END, iid=str(index), values=(path.name,))
            tree.selection_set('0')
            scroll.pack(side=tk.RIGHT, fill=tk.Y)
            tree.pack(fill=tk.BOTH, expand=True)

            def open_selected(event=None):
                selection = tree.selection()
                if selection:
                    self._open_path(files[int(selection[0])])

            tree.bind('<Double-1>', open_selected)
            tree.bind('<Return>', open_selected)

        actions = ttk.Frame(body)
        actions.pack(fill=tk.X)
        ttk.Button(actions, text="完成", command=result.destroy).pack(side=tk.RIGHT)
        if files:
            ttk.Button(actions, text="打开文件", style='Accent.TButton', command=open_selected).pack(
                side=tk.LEFT, padx=(0, 8),
            )
        ttk.Button(actions, text="打开所在文件夹", command=lambda: self._open_path(folder)).pack(
            side=tk.LEFT,
        )
        self._center_window(result, owner)
        result.lift()

    def show_chat_from_tree(self, tree):
        sel = tree.selection()
        if sel:
            self.show_chat(sel[0])

    def show_chat(self, wxid):
        client = self.wcdb
        if not client: return
        try:
            total = client.get_count(wxid)
        except (OSError, RuntimeError, ValueError):
            total = None

        win = tk.Toplevel(self.root)
        session = next((s for s in self.sessions if s.get('username') == wxid), {})
        win.title(display_name(wxid, self.display_names, session))
        win.geometry("900x650")
        win.configure(background=BG)
        if self._ico: win.iconbitmap(self._ico)

        own = self.account_username.casefold()
        data_dir = self.dir_var.get().strip()
        page, page_size, page_length = 0, 200, 0
        offsets = [0]

        top = ttk.Frame(win); top.pack(fill=tk.X, padx=14, pady=(12, 8))
        ttk.Label(top, text="每页").pack(side=tk.LEFT)
        spin = ttk.Spinbox(top, from_=50, to=1000, increment=50, width=5)
        spin.set(page_size); spin.pack(side=tk.LEFT)
        label_info = ttk.Label(top, style='Meta.TLabel')
        label_info.pack(side=tk.RIGHT)

        txt = tk.Text(win, wrap=tk.WORD, font=(FONT, 10), background=SURFACE, foreground=INK,
                      relief=tk.FLAT, padx=14, pady=10, borderwidth=0, highlightthickness=0)
        scr = ttk.Scrollbar(win, command=txt.yview)
        txt.configure(yscrollcommand=scr.set)
        txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(14, 0), pady=(0, 14))
        scr.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 14), pady=(0, 14))
        txt.config(state=tk.DISABLED)

        def do_load(new_page=0, new_size=None):
            nonlocal page, page_size, page_length
            if new_size is None:
                try:
                    new_size = max(1, min(1000, int(spin.get())))
                except ValueError:
                    new_size = 200
            new_offset = offsets[new_page] if new_page < len(offsets) else offsets[page] + page_length
            try:
                rows = client.get_messages(wxid, new_size, new_offset)
            except Exception as e:
                label_info.config(text=f"错误: {e}")
                return
            if not rows and new_offset:
                next_page.config(state='disabled')
                label_info.config(text="没有更多消息")
                return
            if new_page == 0 and page_size != new_size:
                offsets[:] = [0]
            if new_page == len(offsets):
                offsets.append(new_offset)
            page, page_size, page_length = new_page, new_size, len(rows)
            spin.set(page_size)
            senders = [wxid, *(m.get('sender_username') for m in rows)]
            nm = self.display_names
            load_display_names(client, senders, nm, lambda error: log_error('显示名称', error))
            rows.sort(key=lambda m: int(m.get('create_time','0') or '0'))
            txt.config(state=tk.NORMAL)
            txt.delete(1.0, tk.END)
            type_icons = {3:'[图片]',34:'[语音]',43:'[视频]',47:'[表情]',42:'[名片]',48:'[位置]',49:'[链接/卡片]',50:'[通话]',10000:'[系统通知]'}
            for m in rows:
                lt = int(m.get('local_type',0))
                c = m.get('message_content','') or ''
                ts = format_time(m.get('create_time'), '%m-%d %H:%M')
                sr = m.get('sender_username') or ''
                name = '我' if sr and sr.casefold() == own else display_name(sr, nm)
                if lt in (1, 244813135921):
                    txt.insert(tk.END, f"{name}  {ts}\n  {str(c)[:200]}\n\n")
                else:
                    icon = type_icons.get(lt, f'[类型{lt}]')
                    txt.insert(tk.END, f"{name}  {ts}\n  {icon}\n\n")
            txt.see(tk.END)
            txt.config(state=tk.DISABLED)
            win.title(display_name(wxid, nm, session))
            count_label = f" / 共 {total} 条" if total is not None else ""
            label_info.config(text=f"第 {page + 1} 页 · {len(rows)} 条{count_label}")
            prev_page.config(state='normal' if page else 'disabled')
            has_more = total is None or new_offset + len(rows) < total
            next_page.config(state='normal' if has_more and rows else 'disabled')

        ttk.Button(top, text="应用", command=do_load).pack(side=tk.LEFT, padx=2)
        prev_page = ttk.Button(top, text="上一页", command=lambda: do_load(page - 1, page_size))
        next_page = ttk.Button(top, text="下一页", command=lambda: do_load(page + 1, page_size))
        prev_page.pack(side=tk.LEFT, padx=2)
        next_page.pack(side=tk.LEFT)

        def do_export(fmt):
            output_dir = OUT
            if not os.path.isdir(output_dir):
                messagebox.showerror("错误", "请先在首页设置导出工作目录（选择文件夹 → 确认并创建）"); return
            limit, export_offset = page_size, offsets[page]

            # 新建进度窗口
            prog = tk.Toplevel(win)
            prog.title("导出中..."); prog.geometry("400x150")
            prog.configure(background=BG)
            if self._ico: prog.iconbitmap(self._ico)
            ttk.Label(prog, text="正在导出本页", font=(FONT, 12, 'bold')).pack(pady=(20, 10))
            bar = ttk.Progressbar(prog, mode='indeterminate', length=300)
            bar.pack(pady=5); bar.start()
            ttk.Label(prog, text=f"{fmt.upper()} · 第 {page + 1} 页", style='Meta.TLabel').pack(pady=5)
            export_button.config(state='disabled')

            def finish(message, path=None, error=False):
                if prog.winfo_exists():
                    prog.destroy()
                if export_button.winfo_exists():
                    export_button.config(state='normal')
                owner = win if win.winfo_exists() else self.root
                if path:
                    self._show_export_result("导出完成", message, Path(path).parent, (path,), parent=owner)
                elif error:
                    messagebox.showerror("导出失败", message, parent=owner)
                else:
                    messagebox.showinfo("导出结果", message, parent=owner)

            def gui_done(msg, path=None):
                self.root.after(0, finish, msg, path)

            def gui_error(msg):
                self.root.after(0, finish, msg, None, True)

            def export_task():
                try:
                    log_info("导出", f"格式={fmt}, 限制={limit}")
                    rows = client.get_messages(wxid, limit, export_offset)
                    log_info("导出", f"获取消息 {len(rows)} 条")
                except Exception as e:
                    log_error("导出", f"获取消息失败: {e}")
                    gui_error(f"获取消息失败\n{e}"); return
                if not rows:
                    gui_done("该会话没有消息数据"); return

                if any(int(m.get('local_type',0)) in (3, 47) for m in rows):
                    try:
                        from media_resolver import MediaResolver
                        resolver = MediaResolver(client, output_dir, 0, '', data_dir,
                                                 log_func=lambda m: log_info("图片", m))
                        rows = resolver.resolve_images(rows, wxid, try_native=True)
                    except Exception as e:
                        log_error("导出", f"图片解析失败: {e}")

                senders = [wxid, *(m.get('sender_username') for m in rows)]
                nm = dict(self.display_names)
                load_display_names(client, senders, nm, lambda error: log_error('显示名称', error))

                # 预处理
                export_rows = []
                for m in rows:
                    m = dict(m)
                    sr = m.get('sender_username') or ''
                    im = int(bool(sr and sr.casefold() == own))
                    display = '我' if im else display_name(sr, nm)
                    m['is_mine'] = im; m['sender_display'] = display
                    raw_ts = m.get('create_time', '')
                    if raw_ts and str(raw_ts).isdigit():
                        try: m['time_str'] = datetime.datetime.fromtimestamp(int(raw_ts)).strftime('%Y-%m-%d %H:%M:%S')
                        except: m['time_str'] = str(raw_ts)
                    else: m['time_str'] = str(raw_ts)
                    m['sender_username'] = display
                    export_rows.append(m)

                # 导出文件
                ext_map = {'html': 'html', 'pdf': 'pdf', 'txt': 'txt', 'json': 'json', 'csv': 'csv', 'excel': 'xlsx'}
                file_ext = ext_map.get(fmt, fmt)
                title = display_name(wxid, nm, session)
                safe_name = ''.join(c for c in title if c.isalnum() or c in ' _-').strip() or wxid
                ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')

                # HTML 特殊处理: 创建文件夹 + 图片子目录
                if fmt == 'html':
                    folder_name = f'{safe_name}的聊天记录-HTML文件'
                    html_dir = os.path.join(output_dir, folder_name)
                    img_dir = os.path.join(html_dir, '图片')
                    os.makedirs(img_dir, exist_ok=True)
                    path = os.path.join(html_dir, 'index.html')
                else:
                    filename = f'{safe_name}_{ts}.{file_ext}'
                    path = os.path.join(output_dir, filename)
                    os.makedirs(output_dir, exist_ok=True)
                log_info("导出", f"正在写入：{path}")

                try:
                    if fmt == 'txt':
                        with open(path, 'w', encoding='utf-8') as f:
                            for m in export_rows:
                                write_text_message(f, m)
                    elif fmt == 'json':
                        clean_rows = []
                        for m in export_rows:
                            cm = {k: v for k, v in m.items() if not callable(v)}
                            clean_rows.append(cm)
                        with open(path, 'w', encoding='utf-8') as f:
                            json.dump(clean_rows, f, ensure_ascii=False, indent=2, default=str)
                    elif fmt == 'html':
                        import html_exporter
                        html_exporter.export(export_rows, path, '我', title, img_dir=img_dir)
                    elif fmt == 'pdf':
                        import pdf_exporter
                        pdf_exporter.export(export_rows, path, '我', title)
                    elif fmt == 'csv':
                        import csv_exporter
                        csv_exporter.export(export_rows, path, '我', title)
                    elif fmt == 'excel':
                        import excel_exporter
                        excel_exporter.export(export_rows, path, '我', title)
                    log_info("导出", f"完成: {path}")
                    gui_done(f"已导出 {len(rows)} 条消息 · {fmt.upper()}", path)
                except Exception as e:
                    log_error("导出", f"写入失败: {e}")
                    gui_error(str(e))

            def run_export_task():
                try:
                    export_task()
                except Exception as error:
                    log_error("导出", str(error))
                    gui_error(str(error))

            threading.Thread(target=run_export_task, daemon=True).start()

        fmt_var = tk.StringVar(value='HTML')
        fmt_menu = ttk.Combobox(top, textvariable=fmt_var, state='readonly', width=10,
                                values=['HTML','PDF','TXT','JSON','CSV','Excel'])
        fmt_menu.pack(side=tk.LEFT, padx=2)
        export_button = ttk.Button(top, text="导出本页", style='Accent.TButton',
                                   command=lambda: do_export(fmt_var.get().lower()))
        export_button.pack(side=tk.LEFT)
        do_load()

    def run(self):
        self.root.mainloop()


if __name__ == '__main__':
    App().run()
