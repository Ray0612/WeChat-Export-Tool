"""会话名称查询与按页批量导出。"""
import datetime
import hashlib
import json
from pathlib import Path
import tempfile
import time


def display_name(identifier, names, session=None):
    value = names.get(identifier)
    if isinstance(value, str) and value.strip() and value != identifier:
        return value
    for fields in (value, session):
        if isinstance(fields, dict):
            for field in ('remark', 'nickname', 'nick_name', 'display_name', 'session_title'):
                name = fields.get(field)
                if isinstance(name, str) and name.strip() and name != identifier:
                    return name
    return identifier


def load_display_names(client, identifiers, cache, on_error, cancelled=None):
    pending = list(dict.fromkeys(i for i in identifiers if i and i not in cache))
    for start in range(0, len(pending), 200):
        if cancelled is not None and cancelled():
            return
        batch = pending[start:start + 200]
        try:
            names = client.get_display_names(batch)
        except (OSError, RuntimeError, ValueError) as error:
            on_error(str(error))
            continue
        cache.update({identifier: names.get(identifier) for identifier in batch})


def select_sessions(sessions, private, groups):
    seen = set()
    selected = []
    service_ids = {'filehelper', 'weixin', 'fmessage', 'newsapp', 'floatbottle',
                   'medianote', 'notifymessage', 'brandsessionholder'}
    for session in sessions:
        identifier = session.get('username') or ''
        if not identifier or identifier in seen:
            continue
        seen.add(identifier)
        key = identifier.lower()
        if key.endswith('@chatroom'):
            include = groups
        else:
            include = private and key not in service_ids and not key.startswith(('gh_', 'brand'))
        if include:
            selected.append(session)
    return selected


def format_time(timestamp, fmt='%Y-%m-%d %H:%M:%S'):
    try:
        return datetime.datetime.fromtimestamp(int(timestamp)).strftime(fmt)
    except (TypeError, ValueError, OSError, OverflowError):
        return str(timestamp or '')


def write_text_message(file, row):
    kind = int(row.get('local_type') or 0)
    content = row.get('message_content') or ''
    if kind not in (1, 244813135921):
        content = '[图片]' if kind == 3 else f'[类型{kind}]'
    file.write(f"[{row.get('time_str', '')}] {row.get('sender_display') or '?'}\n{content}\n\n")


def _message_pages(client, identifier, page_size, cancelled):
    offset = 0
    previous = None
    while not cancelled():
        rows = client.get_messages(identifier, page_size, offset)
        if not rows:
            return
        if rows == previous:
            raise RuntimeError(f'服务器重复返回同一页，偏移量为 {offset}')
        yield rows
        previous = rows
        offset += len(rows)


def export_all(client, sessions, output_dir, days, fmt, names, progress, cancelled, on_error,
               *, own_only=False, own_id='', now=None, page_size=500):
    """在一个独立目录中写出每个有匹配消息的会话，导出期间只保留少量页面。"""
    if type(days) is not int or days < 1 or fmt not in ('txt', 'json'):
        raise ValueError('不支持的批量导出时间范围或格式')
    own_id = own_id.strip().casefold()
    if own_only and not own_id:
        raise ValueError('仅导出本人发送的消息需要填写本人微信 ID')
    end = int(time.time()) if now is None else now
    start = end - days * 86400
    scope = '本人发送' if own_only else '全部消息'
    folder = Path(tempfile.mkdtemp(prefix=f'批量导出_{days}天_{scope}_', dir=output_dir))
    load_display_names(client, (s['username'] for s in sessions), names, on_error, cancelled)
    exported = empty = errors = messages = 0
    for position, session in enumerate(sessions, 1):
        if cancelled():
            break
        identifier = session['username']
        title = display_name(identifier, names, session)
        progress(position, len(sessions), title, 0)
        safe_title = ''.join(c if c.isalnum() or c in ' _-' else '_' for c in title).strip()[:42]
        suffix = hashlib.sha256(identifier.encode('utf-8')).hexdigest()[:12]
        path = folder / f'会话_{safe_title or "未命名"}_{suffix}.{fmt}'
        partial = path.with_suffix(f'.{fmt}.partial')
        count = 0
        scanned = 0
        last_update = time.monotonic()
        try:
            with partial.open('x', encoding='utf-8') as file:
                if fmt == 'json':
                    file.write('[\n')
                else:
                    file.write(f'{title}\n最近 {days} 天 · {scope}\n\n')
                for page in _message_pages(client, identifier, page_size, cancelled):
                    scanned += len(page)
                    if time.monotonic() - last_update >= 1:
                        progress(position, len(sessions), title, scanned)
                        last_update = time.monotonic()
                    matching = []
                    for row in page:
                        sender = row.get('sender_username') or ''
                        if own_only and sender.casefold() != own_id:
                            continue
                        try:
                            timestamp = int(row.get('create_time'))
                        except (TypeError, ValueError):
                            continue
                        if start <= timestamp <= end:
                            matching.append(row)
                    load_display_names(
                        client, (r.get('sender_username') for r in matching), names, on_error
                    )
                    for row in matching:
                        sender = row.get('sender_username') or ''
                        is_mine = bool(sender and sender.casefold() == own_id)
                        row = dict(row, is_mine=is_mine,
                                   sender_display='我' if is_mine else display_name(sender, names),
                                   time_str=format_time(row['create_time']))
                        if fmt == 'json':
                            if count:
                                file.write(',\n')
                            json.dump(row, file, ensure_ascii=False)
                        else:
                            write_text_message(file, row)
                        count += 1
                if fmt == 'json':
                    file.write('\n]\n')
            if cancelled():
                break
            if count:
                partial.replace(path)
                exported += 1
                messages += count
            else:
                empty += 1
        except (OSError, RuntimeError, ValueError) as error:
            errors += 1
            on_error(f'{title}: {error}')
        finally:
            partial.unlink(missing_ok=True)
    return folder, exported, empty, errors, messages
