from __future__ import annotations

import base64
import json
from typing import Any

import httpx

from call_baxter.models import ActionInvocation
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


class FakeTelegramGatewayWithVideo(FakeTelegramGateway):
    def get_file(self, file_id: str) -> dict[str, Any]:
        suffix = 'mp4' if file_id.startswith('vid-') else 'jpg'
        return {'file_path': f'files/{file_id}.{suffix}'}


def test_media_group_messages_are_staged_then_flushed_as_one_post(tmp_path) -> None:
    requests: list[httpx.Request] = []
    upload_ids = iter([501, 502])

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith('/media'):
            media_id = next(upload_ids)
            return httpx.Response(201, json={'id': media_id, 'source_url': f'https://wp.local/uploads/{media_id}.jpg'})
        if request.url.path.endswith('/posts'):
            payload = request.read().decode('utf-8')
            assert 'Launch day' in payload
            assert 'Body line' in payload
            assert 'featured_media' in payload
            assert '501.jpg' not in payload
            assert '502.jpg' in payload
            return httpx.Response(201, json={'id': 701, 'link': 'https://wp.local/post/launch-day', 'title': {'rendered': 'Launch day'}, 'content': {'rendered': payload}})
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
            'state_db_path': str(tmp_path / 'wp-stage.db'),
            'media_group_wait_seconds': 30,
        },
    )

    first = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 11,
                'message': {
                    'message_id': 99,
                    'media_group_id': 'mg-1',
                    'date': 1710000000,
                    'text': '#blog Launch day\nBody line',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                    'photo': [
                        {'file_id': 'photo-a', 'file_unique_id': 'a', 'width': 50, 'height': 50, 'file_size': 100},
                    ],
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
                'update_id': 12,
                'message': {
                    'message_id': 100,
                    'media_group_id': 'mg-1',
                    'date': 1710000001,
                    'caption': 'Continuation caption',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                    'photo': [
                        {'file_id': 'photo-b', 'file_unique_id': 'b', 'width': 60, 'height': 60, 'file_size': 200},
                    ],
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 110,
        },
    )

    first_result = registry.actions['wordpress.mirror_telegram_message'](first, object())
    second_result = registry.actions['wordpress.mirror_telegram_message'](second, object())

    assert first_result.ok is True
    assert first_result.code == 'wordpress.deferred'
    assert second_result.code == 'wordpress.deferred'
    assert requests == []

    flush = ActionInvocation(
        kind='wordpress.flush_due_media_groups',
        args={'now_epoch': 200},
    )
    flush_result = registry.actions['wordpress.flush_due_media_groups'](flush, object())

    assert flush_result.ok is True
    assert flush_result.code == 'wordpress.flush.complete'
    assert flush_result.outputs['created_count'] == 1
    assert flush_result.outputs['post_ids'] == [701]
    assert len(requests) == 3
    auth_header = requests[0].headers['authorization']
    assert auth_header == 'Basic ' + base64.b64encode(b'bot:app-pass').decode('ascii')


def test_media_group_out_of_order_parts_are_sorted_before_flush(tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith('/posts'):
            payload = request.read().decode('utf-8')
            assert 'Launch day' in payload
            assert 'Body first' in payload
            assert 'Continuation second' in payload
            assert payload.index('Launch day') < payload.index('Continuation second')
            return httpx.Response(201, json={'id': 902, 'link': 'https://wp.local/post/launch-day', 'title': {'rendered': 'Launch day'}, 'content': {'rendered': payload}})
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
            'state_db_path': str(tmp_path / 'wp-stage.db'),
            'media_group_wait_seconds': 30,
        },
    )

    continuation = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 72,
                'message': {
                    'message_id': 201,
                    'media_group_id': 'mg-order',
                    'date': 1710000010,
                    'caption': 'Continuation title\nContinuation second',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 100,
        },
    )
    primary = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 71,
                'message': {
                    'message_id': 200,
                    'media_group_id': 'mg-order',
                    'date': 1710000000,
                    'text': '#blog Launch day\nBody first',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 101,
        },
    )

    first_result = registry.actions['wordpress.mirror_telegram_message'](continuation, object())
    second_result = registry.actions['wordpress.mirror_telegram_message'](primary, object())
    assert first_result.code == 'wordpress.deferred'
    assert second_result.code == 'wordpress.deferred'

    flush = ActionInvocation(kind='wordpress.flush_due_media_groups', args={'now_epoch': 200})
    flush_result = registry.actions['wordpress.flush_due_media_groups'](flush, object())

    assert flush_result.code == 'wordpress.flush.complete'
    assert flush_result.outputs['post_ids'] == [902]
    assert len(requests) == 1


def test_media_group_gallery_renders_video_after_featured_image(tmp_path) -> None:
    requests: list[httpx.Request] = []
    upload_ids = iter([611, 612])

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith('/media'):
            media_id = next(upload_ids)
            ext = 'mp4' if media_id == 612 else 'jpg'
            if media_id == 612:
                assert request.headers['content-type'] == 'video/mp4'
                disposition = request.headers['content-disposition']
                assert 'filename="vid-1-1710000001.mp4"' in disposition
                assert 'video.bin' not in disposition
            return httpx.Response(201, json={'id': media_id, 'source_url': f'https://wp.local/uploads/{media_id}.{ext}'})
        if request.url.path.endswith('/posts'):
            payload = json.loads(request.read().decode('utf-8'))
            content = str(payload.get('content') or '')
            assert 'featured_media' in payload
            assert '611.jpg' not in content
            assert '<video controls preload="metadata"' in content
            assert '612.mp4' in content
            return httpx.Response(201, json={'id': 903, 'link': 'https://wp.local/post/video-gallery', 'title': {'rendered': 'Video gallery'}, 'content': {'rendered': payload}})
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
            'telegram_gateway_factory': lambda _config: FakeTelegramGatewayWithVideo(),
            'state_db_path': str(tmp_path / 'wp-stage.db'),
            'media_group_wait_seconds': 30,
        },
    )

    first = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 81,
                'message': {
                    'message_id': 301,
                    'media_group_id': 'mg-video',
                    'date': 1710000000,
                    'text': '#blog Video gallery\nBody',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                    'photo': [{'file_id': 'img-a', 'file_unique_id': 'img-a', 'width': 50, 'height': 50, 'file_size': 100}],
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
                'update_id': 82,
                'message': {
                    'message_id': 302,
                    'media_group_id': 'mg-video',
                    'date': 1710000001,
                    'caption': 'Continuation title\nVideo part',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                    'video': {'file_id': 'vid-1', 'file_unique_id': 'vid-1', 'mime_type': 'video/mp4'},
                },
            },
            'required_hashtag': '#blog',
            'now_epoch': 101,
        },
    )

    assert registry.actions['wordpress.mirror_telegram_message'](first, object()).code == 'wordpress.deferred'
    assert registry.actions['wordpress.mirror_telegram_message'](second, object()).code == 'wordpress.deferred'

    flush_result = registry.actions['wordpress.flush_due_media_groups'](
        ActionInvocation(kind='wordpress.flush_due_media_groups', args={'now_epoch': 200}),
        object(),
    )
    assert flush_result.code == 'wordpress.flush.complete'
    assert flush_result.outputs['post_ids'] == [903]


def test_named_video_preserves_telegram_filename() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith('/media'):
            assert request.headers['content-type'] == 'video/mp4'
            disposition = request.headers['content-disposition']
            assert 'filename="camera-original.mp4"' in disposition
            assert '1710000012' not in disposition
            return httpx.Response(
                201,
                json={'id': 613, 'source_url': 'https://wp.local/uploads/camera-original.mp4'},
            )
        if request.url.path.endswith('/posts'):
            payload = json.loads(request.read().decode('utf-8'))
            assert '<video controls preload="metadata"' in str(payload.get('content') or '')
            return httpx.Response(
                201,
                json={
                    'id': 904,
                    'link': 'https://wp.local/post/named-video',
                    'title': {'rendered': 'Named video'},
                    'content': {'rendered': payload},
                },
            )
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
            'telegram_gateway_factory': lambda _config: FakeTelegramGatewayWithVideo(),
        },
    )

    result = registry.actions['wordpress.mirror_telegram_message'](
        ActionInvocation(
            kind='wordpress.mirror_telegram_message',
            args={
                'update': {
                    'update_id': 83,
                    'message': {
                        'message_id': 303,
                        'date': 1710000012,
                        'caption': 'Named video\nBody',
                        'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                        'video': {
                            'file_id': 'vid-named',
                            'file_unique_id': 'vid-named',
                            'file_name': 'camera-original.mp4',
                            'mime_type': 'video/mp4',
                        },
                    },
                },
            },
        ),
        object(),
    )

    assert result.code == 'wordpress.post.created'
    assert result.outputs['post_id'] == 904
    assert len(requests) == 2


def test_dry_run_flush_does_not_consume_staged_media_group(tmp_path) -> None:
    post_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_requests
        if request.url.path.endswith('/posts') and request.method == 'POST':
            post_requests += 1
            return httpx.Response(
                201,
                json={
                    'id': 904,
                    'link': 'https://wp.local/post/dry-run-survived',
                    'title': {'rendered': 'Dry run survived'},
                    'content': {'rendered': '<p>Body</p>'},
                },
            )
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    state_path = tmp_path / 'wp-stage.db'
    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(state_path),
            'media_group_wait_seconds': 30,
        },
    )
    message = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'message': {
                'message_id': 401,
                'media_group_id': 'mg-dry-run',
                'date': 1710000000,
                'text': 'Dry run survived',
                'chat': {'id': -1001, 'type': 'channel'},
            },
            'now_epoch': 100,
        },
    )
    assert registry.actions['wordpress.mirror_telegram_message'](message, object()).code == 'wordpress.deferred'

    dry_run = registry.actions['wordpress.flush_due_media_groups'](
        ActionInvocation(
            kind='wordpress.flush_due_media_groups',
            args={'now_epoch': 200, 'dry_run': True},
        ),
        object(),
    )
    real_run = registry.actions['wordpress.flush_due_media_groups'](
        ActionInvocation(kind='wordpress.flush_due_media_groups', args={'now_epoch': 201}),
        object(),
    )

    assert dry_run.outputs['dry_run_count'] == 1
    assert real_run.outputs['post_ids'] == [904]
    assert post_requests == 1
