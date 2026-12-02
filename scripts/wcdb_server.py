"""WCDB 服务客户端 - 自动检测路径"""
import subprocess, json, os, socket, time, http.client, shutil, threading, queue
from collections import deque
from urllib.parse import quote

def _script_dir():
    return os.path.dirname(os.path.abspath(__file__))

class WCDBClient:
    def __init__(self):
        self.proc = None
        self.port = None
        self._reader = None
        self._staging_dir = ''

    def _find_runtime(self, base):
        candidates = [
            os.path.join(base, 'electron', 'electron.exe'),
            os.path.join(base, 'runtime', 'node.exe'),
            os.path.join(base, 'APP', 'WeChatExport', 'electron', 'electron.exe'),
            os.path.join(base, 'APP', 'WeChatExport', 'runtime', 'node.exe'),
        ]
        for c in candidates:
            if os.path.exists(c): return c
        return shutil.which('node') or shutil.which('node.exe') or ''

    def start(self, key, data_dir='', timeout=180, progress_callback=None):
        """启动 WCDB 服务。

        ``timeout`` 是无进度超时，而不是整个复制过程的总时限。大数据库只要持续
        上报复制进度就会继续等待，避免 15GB 等数据库被固定时限误杀。
        """
        base = os.path.dirname(_script_dir())
        server = os.path.join(_script_dir(), 'wcdb_server.js')
        runtime = self._find_runtime(base)
        if not runtime:
            raise RuntimeError('Electron/Node.js 运行时未找到')

        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        self.port = s.getsockname()[1]
        s.close()

        args = [runtime, server, key, str(self.port)]
        if data_dir:
            args.append(data_dir)

        proc = subprocess.Popen(
            args, cwd=_script_dir(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        self.proc = proc

        output_queue = queue.Queue()
        recent_output = deque(maxlen=40)

        def read_output():
            try:
                for raw in iter(proc.stdout.readline, b''):
                    output_queue.put(raw.decode('utf-8', errors='replace').strip())
            except (OSError, ValueError):
                pass

        self._reader = threading.Thread(target=read_output, daemon=True)
        self._reader.start()

        idle_timeout = max(1.0, float(timeout))
        deadline = time.monotonic() + idle_timeout
        last_report = 0.0

        def drain_output():
            nonlocal deadline, last_report
            while True:
                try:
                    line = output_queue.get_nowait()
                except queue.Empty:
                    break
                if not line:
                    continue
                recent_output.append(line)
                now = time.monotonic()
                if line.startswith('STAGING_DIR:'):
                    self._staging_dir = line.split(':', 1)[1]
                elif line.startswith('STAGING_PLAN:'):
                    try:
                        total = int(line.split(':', 1)[1])
                        if progress_callback:
                            try:
                                progress_callback(f'[*] 准备复制数据库：{self._format_bytes(total)}')
                            except Exception:
                                pass
                    except (ValueError, TypeError):
                        pass
                    deadline = now + idle_timeout
                elif line.startswith('STAGING_PROGRESS:'):
                    try:
                        _, done, total = line.split(':', 2)
                        done, total = int(done), int(total)
                        deadline = now + idle_timeout
                        if progress_callback and (now - last_report >= 1 or done >= total):
                            percent = done * 100 / total if total else 100
                            try:
                                progress_callback(
                                    f'[*] 正在复制数据库：{percent:.1f}% '
                                    f'({self._format_bytes(done)}/{self._format_bytes(total)})'
                                )
                            except Exception:
                                pass
                            last_report = now
                    except (ValueError, TypeError):
                        pass

        while True:
            drain_output()
            if proc.poll() is not None:
                if self._reader:
                    self._reader.join(timeout=1)
                drain_output()
                out = '\n'.join(recent_output) or '(无输出)'
                self._terminate_process()
                self._cleanup_staging_dir()
                raise RuntimeError(f'WCDB 服务异常退出:\n{out[-1000:]}')
            now = time.monotonic()
            if now >= deadline:
                break
            try:
                ping_timeout = min(1.0, max(0.1, deadline - now))
                c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=ping_timeout)
                try:
                    c.request('GET', '/ping')
                    r = c.getresponse()
                    if r.read().decode() == 'pong':
                        return True
                finally:
                    c.close()
            except Exception:
                pass
            time.sleep(0.25)

        drain_output()
        out = '\n'.join(recent_output)
        self._terminate_process()
        self._cleanup_staging_dir()
        detail = f'\n{out[-1000:]}' if out else ''
        raise RuntimeError(f'WCDB 启动停滞超过 {int(idle_timeout)} 秒{detail}')

    @staticmethod
    def _format_bytes(size):
        value = float(size)
        for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
            if value < 1024 or unit == 'TB':
                return f'{value:.2f} {unit}'
            value /= 1024

    def _terminate_process(self):
        proc = self.proc
        if not proc:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
            except Exception:
                pass
        if self._reader:
            self._reader.join(timeout=1)
        if proc.stdout:
            try:
                proc.stdout.close()
            except Exception:
                pass
        self.proc = None

    def _cleanup_staging_dir(self):
        path = self._staging_dir
        self._staging_dir = ''
        if not path:
            return
        # 只清理由本工具报告的、名称严格匹配的临时目录。
        name = os.path.basename(os.path.normpath(path))
        if os.path.isabs(path) and name.startswith('wx_export_flat_'):
            try:
                shutil.rmtree(path, ignore_errors=True)
            except Exception:
                pass

    def _get(self, path):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=120)
        try:
            c.request('GET', '/' + path)
            r = c.getresponse()
            data = r.read().decode('utf-8')
            if r.status != 200:
                raise RuntimeError(f'WCDB 请求失败 (HTTP {r.status}): {data}')
            return data
        finally:
            c.close()

    def get_sessions(self):
        return json.loads(self._get('sessions'))
    def get_account_username(self):
        return json.loads(self._get('account')).get('username', '')
    def get_messages(self, wxid, limit=500, offset=0):
        rows = json.loads(self._get(f'messages/{quote(wxid, safe="")}/{limit}/{offset}'))
        if not isinstance(rows, list):
            raise RuntimeError('WCDB 返回了无效的消息列表')
        return rows
    def get_count(self, wxid):
        return int(self._get(f'count/{quote(wxid, safe="")}'))
    def get_display_names(self, wxids):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
        try:
            c.request('POST', '/displaynames', json.dumps(wxids), {'Content-Type': 'application/json'})
            r = c.getresponse()
            data = r.read().decode('utf-8')
            if r.status != 200:
                raise RuntimeError(f'WCDB 名称查询失败 (HTTP {r.status}): {data}')
            names = json.loads(data)
            if not isinstance(names, dict):
                raise RuntimeError('WCDB 返回了无效的名称映射')
            return names
        finally:
            c.close()

    # v1.2: 媒体 API
    def scan_media(self, session_id, media_type=1, begin=0, end=4102444800, limit=200, offset=0):
        return json.loads(self._get(f'scan_media/{session_id}/{media_type}/{begin}/{end}/{limit}/{offset}'))

    def resolve_image(self, md5):
        return json.loads(self._get(f'resolve_image/{md5}'))

    def resolve_image_batch(self, requests):
        import http.client as hc
        c = hc.HTTPConnection('127.0.0.1', self.port, timeout=60)
        c.request('POST', '/resolve_image_batch', json.dumps(requests), {'Content-Type': 'application/json'})
        r = c.getresponse(); d = r.read().decode('utf-8'); c.close()
        return json.loads(d)

    def stop(self):
        self._terminate_process()
        self._cleanup_staging_dir()
