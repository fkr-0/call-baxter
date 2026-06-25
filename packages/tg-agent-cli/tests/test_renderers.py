from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel

from tg_agent_cli.renderers import render_auto, render_json, render_short_chats, render_short_messages, render_yaml


class MessageRow(BaseModel):
    ref: str
    date: str
    text_preview: str | None = None
    text: str | None = None
    caption: str | None = None


class ChatRow(BaseModel):
    ref: str
    type: str
    chat_id: int
    title: str | None = None
    username: str | None = None
    first_name: str | None = None


class StatusRow(BaseModel):
    ok: bool
    when: datetime


@dataclass
class DataclassRow:
    name: str
    when: datetime


def test_render_json_and_yaml_normalize_pydantic_dataclasses_and_datetimes() -> None:
    payload = {
        'model': StatusRow(ok=True, when=datetime(2026, 1, 2, 3, 4, 5)),
        'dataclass': DataclassRow(name='row', when=datetime(2026, 1, 2, 3, 4, 5)),
    }

    rendered_json = render_json(payload)
    rendered_yaml = render_yaml(payload)

    assert '"ok": true' in rendered_json
    assert '2026-01-02T03:04:05' in rendered_json
    assert 'name: row' in rendered_yaml
    assert '2026-01-02' in rendered_yaml


def test_short_message_renderer_prefers_preview_text_caption_and_strips_empty_tail() -> None:
    rows = [
        MessageRow(ref='msg:1/1', date='2026-01-02', text_preview='preview', text='text'),
        MessageRow(ref='msg:1/2', date='2026-01-03', text='body'),
        MessageRow(ref='msg:1/3', date='', caption='caption'),
        MessageRow(ref='msg:1/4', date=''),
    ]

    assert render_short_messages(rows).splitlines() == [
        'msg:1/1\t2026-01-02\tpreview',
        'msg:1/2\t2026-01-03\tbody',
        'msg:1/3\t\tcaption',
        'msg:1/4',
    ]


def test_short_chat_renderer_uses_best_available_label() -> None:
    rows = [
        ChatRow(ref='chat:1', type='group', chat_id=1, title='Group title'),
        ChatRow(ref='chat:2', type='private', chat_id=2, username='alice'),
        ChatRow(ref='chat:3', type='private', chat_id=3, first_name='Bob'),
    ]

    assert render_short_chats(rows).splitlines() == [
        'chat:1\tgroup\tGroup title',
        'chat:2\tprivate\talice',
        'chat:3\tprivate\tBob',
    ]


def test_render_auto_selects_format_specific_and_shape_specific_renderers() -> None:
    message_rows = [MessageRow(ref='msg:1/1', date='2026-01-02', text_preview='preview')]
    chat_rows = [ChatRow(ref='chat:1', type='group', chat_id=1, title='Group title')]

    assert render_auto({'b': 1, 'a': 2}, 'json').startswith('{')
    assert render_auto({'b': 1, 'a': 2}, 'yaml').startswith('b: 1')
    assert render_auto(message_rows, 'short') == 'msg:1/1\t2026-01-02\tpreview'
    assert render_auto(chat_rows, 'short') == 'chat:1\tgroup\tGroup title'
    assert render_auto(['a', 'b'], 'short') == 'a\nb'
    assert render_auto(StatusRow(ok=True, when=datetime(2026, 1, 2)), 'short').startswith('{')
    assert render_auto(123, 'short') == '123'
