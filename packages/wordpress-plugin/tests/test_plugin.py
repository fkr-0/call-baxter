from __future__ import annotations

import base64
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
        assert file_path == 'files/photo-big.jpg'
        return b'jpeg-bytes'


def test_register_exposes_expected_actions() -> None:
    registry = FakeRegistry()
    register(registry, {'base_url': 'https://example.com', 'username': 'bot', 'app_password': 'secret'})

    assert 'wordpress.create_post' in registry.actions
    assert 'wordpress.upload_media' in registry.actions
    assert 'wordpress.mirror_telegram_message' in registry.actions


def test_mirror_telegram_message_creates_post_and_uploads_media() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith('/media'):
            assert request.headers['content-disposition'].startswith('attachment; filename=')
            return httpx.Response(201, json={'id': 501, 'source_url': 'https://wp.local/uploads/photo-big.jpg'})
        if request.url.path.endswith('/posts'):
            payload = request.read().decode('utf-8')
            assert 'Launch day' in payload
            assert 'featured_media' in payload
            return httpx.Response(201, json={'id': 701, 'link': 'https://wp.local/post/launch-day', 'title': {'rendered': 'Launch day'}, 'content': {'rendered': '<p>Body line</p><figure><img src="https://wp.local/uploads/photo-big.jpg" alt="" /></figure>'}})
        raise AssertionError(f'unexpected path: {request.url.path}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'publish_status': 'publish',
            'http_transport': httpx.MockTransport(handler),
            'telegram_gateway_factory': lambda _config: FakeTelegramGateway(),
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
                    'photo': [
                        {'file_id': 'photo-small', 'file_unique_id': 'small', 'width': 50, 'height': 50, 'file_size': 100},
                        {'file_id': 'photo-big', 'file_unique_id': 'big', 'width': 100, 'height': 100, 'file_size': 300},
                    ],
                },
            },
            'required_hashtag': '#blog',
        },
    )

    result = registry.actions['wordpress.mirror_telegram_message'](action, object())

    assert result.ok is True
    assert result.outputs['post_id'] == 701
    assert result.outputs['featured_media_id'] == 501
    auth_header = requests[0].headers['authorization']
    assert auth_header == 'Basic ' + base64.b64encode(b'bot:app-pass').decode('ascii')


def test_mirror_telegram_message_skips_when_required_hashtag_missing() -> None:
    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(lambda request: (_ for _ in ()).throw(AssertionError('no requests expected'))),
        },
    )

    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'message': {
                'message_id': 100,
                'text': 'No matching hashtag here',
                'chat': {'id': -1001, 'type': 'channel'},
            },
            'required_hashtag': '#blog',
        },
    )

    result = registry.actions['wordpress.mirror_telegram_message'](action, object())

    assert result.ok is True
    assert result.code == 'wordpress.skipped'
    assert result.outputs['reason'] == 'required_hashtag_missing'
