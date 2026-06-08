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


def test_duplicate_message_is_skipped_after_initial_create(tmp_path) -> None:
    requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path.endswith('/posts') and request.method == 'POST':
            return httpx.Response(201, json={'id': 701, 'link': 'https://wp.local/post/launch-day', 'title': {'rendered': 'Launch day'}, 'content': {'rendered': '<p>Body line</p>'}})
        raise AssertionError(f'unexpected request: {request.method} {request.url.path}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'publish_status': 'publish',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(tmp_path / 'wp-state.db'),
        },
    )

    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 11,
                'message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'text': '#blog Launch day\nBody line',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 100,
        },
    )

    first = registry.actions['wordpress.mirror_telegram_message'](action, object())
    second = registry.actions['wordpress.mirror_telegram_message'](action, object())

    assert first.code == 'wordpress.post.created'
    assert second.code == 'wordpress.skipped'
    assert second.outputs['reason'] == 'already_mirrored'
    assert len(requests) == 1


def test_edited_message_updates_existing_post(tmp_path) -> None:
    requests: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode('utf-8')
        requests.append((request.method, request.url.path, body))
        if request.url.path.endswith('/posts') and request.method == 'POST':
            return httpx.Response(201, json={'id': 701, 'link': 'https://wp.local/post/launch-day', 'title': {'rendered': 'Launch day'}, 'content': {'rendered': '<p>Body line</p>'}})
        if request.url.path.endswith('/posts/701') and request.method == 'PATCH':
            assert 'Updated body line' in body
            return httpx.Response(200, json={'id': 701, 'link': 'https://wp.local/post/launch-day', 'title': {'rendered': 'Launch day edited'}, 'content': {'rendered': body}})
        raise AssertionError(f'unexpected request: {request.method} {request.url.path}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'publish_status': 'publish',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(tmp_path / 'wp-state.db'),
        },
    )

    create_action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 11,
                'message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'text': '#blog Launch day\nBody line',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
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
                'update_id': 12,
                'edited_message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'edit_date': 1710000300,
                    'text': '#blog Launch day edited\nUpdated body line',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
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
    assert updated.outputs['post_id'] == 701
    assert [req[0] for req in requests] == ['POST', 'PATCH']
