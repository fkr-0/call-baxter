from __future__ import annotations

import html
import re
import unicodedata
from typing import Any

_EMOJI_PATTERN = re.compile(
    "["
    "\U0001f600-\U0001f64f"
    "\U0001f300-\U0001f5ff"
    "\U0001f680-\U0001f6ff"
    "\U0001f1e0-\U0001f1ff"
    "\U00002600-\U000027bf"
    "\U0001f900-\U0001f9ff"
    "\U0001fa70-\U0001faff"
    "\U0000fe0f"
    "\u200d"
    "]+",
    flags=re.UNICODE,
)


def strip_emojis(text: str) -> str:
    return _EMOJI_PATTERN.sub('', text).strip()


def extract_hashtags(text: str) -> list[str]:
    hashtags: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r'#[\w-]+', text, flags=re.UNICODE):
        token = match.group(0)
        if token not in seen:
            seen.add(token)
            hashtags.append(token)
    return hashtags


def build_title_from_text(text: str, max_length: int | None = None) -> str:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        words = line.split()
        filtered: list[str] = []
        dropping_hashtags = True
        for word in words:
            if dropping_hashtags and word.startswith('#'):
                continue
            dropping_hashtags = False
            filtered.append(word)
        candidate = ' '.join(filtered) if filtered else line
        candidate = strip_emojis(candidate).strip()
        if not candidate:
            continue
        if max_length is not None and max_length > 0 and len(candidate) > max_length:
            candidate = candidate[:max_length]
        return candidate
    return '(no title)'


def strip_title_line_from_text(text: str) -> str:
    lines = text.splitlines()
    first_nonempty_index: int | None = None
    for idx, raw_line in enumerate(lines):
        if raw_line.strip():
            first_nonempty_index = idx
            break
    if first_nonempty_index is None:
        return ''
    remainder = lines[first_nonempty_index + 1 :]
    return '\n'.join(remainder).strip()


def build_slug_from_text(text: str, max_length: int = 60) -> str:
    title = build_title_from_text(text, max_length=max_length)
    if not title or title == '(no title)':
        return 'untitled'
    normalized = unicodedata.normalize('NFKD', title)
    ascii_title = ''.join(c for c in normalized if (not unicodedata.combining(c)) and (c.isalnum() or c.isspace()))
    slug = ascii_title.lower().strip()
    slug = re.sub(r'[^a-z0-9]+', '-', slug)
    slug = slug.strip('-')
    return slug if slug else 'untitled'


def text_to_html(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return '<p></p>'
    paragraphs = stripped.split('\n\n')
    html_paragraphs: list[str] = []
    for para in paragraphs:
        lines = para.split('\n')
        joined = '<br>'.join(html.escape(line) for line in lines)
        html_paragraphs.append(f'<p>{joined}</p>')
    return ''.join(html_paragraphs)


def extract_message_text(update_or_message: dict[str, Any]) -> str:
    message = resolve_message(update_or_message)
    parts = []
    if message.get('text'):
        parts.append(str(message['text']))
    elif message.get('caption'):
        parts.append(str(message['caption']))
    return '\n'.join(parts).strip()


def resolve_message(update_or_message: dict[str, Any]) -> dict[str, Any]:
    for key in ('message', 'edited_message', 'channel_post', 'edited_channel_post'):
        if isinstance(update_or_message.get(key), dict):
            return update_or_message[key]
    return update_or_message


def extract_media_group_id(update_or_message: dict[str, Any]) -> str | None:
    message = resolve_message(update_or_message)
    media_group_id = message.get('media_group_id')
    return str(media_group_id) if media_group_id is not None else None


def combine_texts(parts: list[dict[str, Any]]) -> str:
    seen: set[str] = set()
    chunks: list[str] = []
    for part in parts:
        text = extract_message_text(part)
        if text and text not in seen:
            seen.add(text)
            chunks.append(text)
    return '\n\n'.join(chunks).strip()


def combine_media(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for part in parts:
        for media in collect_supported_media(resolve_message(part)):
            key = (str(media.get('media_type') or ''), str(media.get('file_unique_id') or media.get('file_id') or ''))
            if key in seen:
                continue
            seen.add(key)
            entries.append(media)
    return entries


def collect_supported_media(message: dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(message.get('photo'), list) and message['photo']:
        best = max(message['photo'], key=lambda item: (int(item.get('file_size', 0)), int(item.get('width', 0)) * int(item.get('height', 0))))
        return [{
            'media_type': 'photo',
            'file_id': best.get('file_id'),
            'file_unique_id': best.get('file_unique_id'),
            'file_name': None,
            'content_type': 'image/jpeg',
            'source_timestamp': message.get('date'),
        }]
    for media_type, content_type in (
        ('video', 'video/mp4'),
        ('animation', 'video/mp4'),
        ('document', None),
    ):
        if isinstance(message.get(media_type), dict):
            entry = dict(message[media_type])
            return [{
                'media_type': media_type,
                'file_id': entry.get('file_id'),
                'file_unique_id': entry.get('file_unique_id'),
                'file_name': entry.get('file_name'),
                'content_type': entry.get('mime_type') or content_type or 'application/octet-stream',
                'source_timestamp': message.get('date'),
            }]
    return []


def render_body_html_from_payload(update_or_message: dict[str, Any]) -> str:
    message = resolve_message(update_or_message)
    raw_text, entities = _extract_text_and_entities(message)
    body_text, body_offset = _extract_body_segment(raw_text)
    if not body_text.strip():
        return '<p></p>'
    adjusted_entities = _adjust_entities_for_body(entities, body_offset, len(body_text))
    return _render_text_with_entities_to_html(body_text, adjusted_entities)


def _extract_text_and_entities(message: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    if message.get('text'):
        return str(message['text']), list(message.get('entities') or [])
    if message.get('caption'):
        return str(message['caption']), list(message.get('caption_entities') or [])
    return '', []


def _extract_body_segment(text: str) -> tuple[str, int]:
    if not text:
        return '', 0
    lines = text.splitlines(keepends=True)
    first_nonempty_index: int | None = None
    cursor = 0
    for line in lines:
        if line.strip():
            first_nonempty_index = cursor + len(line)
            break
        cursor += len(line)
    if first_nonempty_index is None:
        return '', len(text)
    body = text[first_nonempty_index:]
    while body.startswith('\n'):
        body = body[1:]
        first_nonempty_index += 1
    stripped_body = body.lstrip()
    first_nonempty_index += len(body) - len(stripped_body)
    return stripped_body.strip(), first_nonempty_index


def _adjust_entities_for_body(entities: list[dict[str, Any]], body_offset: int, body_length: int) -> list[dict[str, Any]]:
    adjusted: list[dict[str, Any]] = []
    body_end = body_offset + body_length
    for entity in entities:
        offset = int(entity.get('offset', 0))
        length = int(entity.get('length', 0))
        end = offset + length
        if offset < body_offset or end > body_end:
            continue
        updated = dict(entity)
        updated['offset'] = offset - body_offset
        adjusted.append(updated)
    return adjusted


def _render_text_with_entities_to_html(text: str, entities: list[dict[str, Any]]) -> str:
    if not entities:
        return text_to_html(text)
    markers_open: dict[int, list[str]] = {}
    markers_close: dict[int, list[str]] = {}
    for entity in sorted(entities, key=lambda item: (int(item.get('offset', 0)), -int(item.get('length', 0)))):
        opening, closing = _entity_tags(entity, text)
        if opening is None or closing is None:
            continue
        offset = int(entity['offset'])
        end = offset + int(entity['length'])
        markers_open.setdefault(offset, []).append(opening)
        markers_close.setdefault(end, []).insert(0, closing)
    rendered: list[str] = []
    for idx, ch in enumerate(text):
        if idx in markers_close:
            rendered.extend(markers_close[idx])
        if idx in markers_open:
            rendered.extend(markers_open[idx])
        if ch == '\n':
            rendered.append('\n')
        else:
            rendered.append(html.escape(ch))
    if len(text) in markers_close:
        rendered.extend(markers_close[len(text)])
    return _wrap_html_paragraphs(''.join(rendered))



def _wrap_html_paragraphs(rendered_html: str) -> str:
    stripped = rendered_html.strip()
    if not stripped:
        return '<p></p>'
    paragraphs = stripped.split('\n\n')
    wrapped: list[str] = []
    for para in paragraphs:
        para_html = para.replace('\n', '<br>')
        wrapped.append(f"<p>{para_html}</p>")
    return ''.join(wrapped)

def _entity_tags(entity: dict[str, Any], text: str) -> tuple[str | None, str | None]:
    entity_type = str(entity.get('type') or '')
    if entity_type == 'bold':
        return '<strong>', '</strong>'
    if entity_type == 'italic':
        return '<em>', '</em>'
    if entity_type == 'underline':
        return '<u>', '</u>'
    if entity_type == 'strikethrough':
        return '<s>', '</s>'
    if entity_type == 'code':
        return '<code>', '</code>'
    if entity_type == 'pre':
        return '<pre><code>', '</code></pre>'
    if entity_type == 'text_link':
        url = html.escape(str(entity.get('url') or ''), quote=True)
        return f'<a href="{url}">', '</a>'
    if entity_type == 'url':
        offset = int(entity.get('offset', 0))
        length = int(entity.get('length', 0))
        url = html.escape(text[offset: offset + length], quote=True)
        return f'<a href="{url}">', '</a>'
    return None, None
