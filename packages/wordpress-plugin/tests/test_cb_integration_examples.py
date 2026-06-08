from __future__ import annotations

from typing import Any

import httpx

from cb_wordpress_plugin.models import ActionInvocation
from cb_wordpress_plugin.plugin import register


class FakeRegistry:
    def __init__(self) -> None:
        self.actions: dict[str, Any] = {}

    def add_action_type(self, definition: Any, executor: Any = None) -> None:
        self.actions[definition.kind] = executor


class FakeTelegramGateway:
    def get_file(self, file_id: str) -> dict[str, Any]:
        return {'file_path': f'files/{file_id}.jpg'}

    def download_file_bytes(self, file_path: str) -> bytes:
        return f'bytes:{file_path}'.encode('utf-8')


def test_edited_channel_post_updates_existing_post(tmp_path) -> None:
    requests: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode('utf-8')
        requests.append((request.method, request.url.path, body))
        if request.url.path.endswith('/posts') and request.method == 'POST':
            return httpx.Response(201, json={'id': 901, 'link': 'https://wp.local/post/original', 'title': {'rendered': 'Original'}, 'content': {'rendered': '<p>Body</p>'}})
        if request.url.path.endswith('/posts/901') and request.method == 'PATCH':
            assert 'Edited body line' in body
            return httpx.Response(200, json={'id': 901, 'link': 'https://wp.local/post/original', 'title': {'rendered': 'Original edited'}, 'content': {'rendered': body}})
        raise AssertionError(f'unexpected request: {request.method} {request.url.path}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(tmp_path / 'wp-state.db'),
        },
    )

    create_action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 21,
                'channel_post': {
                    'message_id': 301,
                    'date': 1710000000,
                    'text': '#blog Original\nBody',
                    'chat': {'id': -2001, 'type': 'channel', 'title': 'Chan'},
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 100,
        },
    )
    edit_action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 22,
                'edited_channel_post': {
                    'message_id': 301,
                    'date': 1710000000,
                    'edit_date': 1710000300,
                    'text': '#blog Original edited\nEdited body line',
                    'chat': {'id': -2001, 'type': 'channel', 'title': 'Chan'},
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 200,
        },
    )

    created = registry.actions['wordpress.mirror_telegram_message'](create_action, object())
    updated = registry.actions['wordpress.mirror_telegram_message'](edit_action, object())

    assert created.code == 'wordpress.post.created'
    assert updated.code == 'wordpress.post.updated'
    assert updated.outputs['post_id'] == 901
    assert [req[0] for req in requests] == ['POST', 'PATCH']


def test_media_group_filtering_happens_on_flush_not_on_each_fragment(tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith('/posts'):
            payload = request.read().decode('utf-8')
            assert 'Launch day' in payload
            return httpx.Response(201, json={'id': 777, 'link': 'https://wp.local/post/launch-day', 'title': {'rendered': 'Launch day'}, 'content': {'rendered': payload}})
        raise AssertionError(f'unexpected request: {request.method} {request.url.path}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(tmp_path / 'wp-stage.db'),
            'media_group_wait_seconds': 30,
            'telegram_gateway_factory': lambda _config: FakeTelegramGateway(),
        },
    )

    first = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 31,
                'message': {
                    'message_id': 401,
                    'media_group_id': 'mg-2',
                    'date': 1710000000,
                    'text': '#blog Launch day\nBody line',
                    'chat': {'id': -3001, 'type': 'channel', 'title': 'Chan'},
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 100,
        },
    )
    second = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 32,
                'message': {
                    'message_id': 402,
                    'media_group_id': 'mg-2',
                    'date': 1710000001,
                    'caption': 'Continuation only',
                    'chat': {'id': -3001, 'type': 'channel', 'title': 'Chan'},
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 110,
        },
    )

    first_result = registry.actions['wordpress.mirror_telegram_message'](first, object())
    second_result = registry.actions['wordpress.mirror_telegram_message'](second, object())
    assert first_result.code == 'wordpress.deferred'
    assert second_result.code == 'wordpress.deferred'

    flush = ActionInvocation(kind='wordpress.flush_due_media_groups', args={'now_epoch': 200})
    flush_result = registry.actions['wordpress.flush_due_media_groups'](flush, object())

    assert flush_result.code == 'wordpress.flush.complete'
    assert flush_result.outputs['created_count'] == 1
    assert flush_result.outputs['post_ids'] == [777]
    assert len(requests) == 1
