from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
from typing import Any

import httpx
import pytest

from call_baxter.models import ActionInvocation
from cb_wordpress_plugin.plugin import register
from cb_wordpress_plugin.state import PublicationStateStore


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


def test_stale_telegram_edit_does_not_roll_back_wordpress_post(tmp_path) -> None:
    patched_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith('/posts') and request.method == 'POST':
            return httpx.Response(
                201,
                json={
                    'id': 701,
                    'link': 'https://wp.local/post/launch-day',
                    'title': {'rendered': 'Launch day'},
                    'content': {'rendered': '<p>Body</p>'},
                },
            )
        if request.url.path.endswith('/posts/701') and request.method == 'PATCH':
            body = request.read().decode('utf-8')
            patched_bodies.append(body)
            return httpx.Response(
                200,
                json={
                    'id': 701,
                    'link': 'https://wp.local/post/launch-day',
                    'title': {'rendered': 'Edited'},
                    'content': {'rendered': body},
                },
            )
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

    def action(update: dict[str, Any], now_epoch: int) -> ActionInvocation:
        return ActionInvocation(
            kind='wordpress.mirror_telegram_message',
            args={'update': update, 'now_epoch': now_epoch},
        )

    create = {
        'update_id': 11,
        'message': {
            'message_id': 99,
            'date': 1710000000,
            'text': 'Original body',
            'chat': {'id': -1001, 'type': 'channel'},
        },
    }
    newest_edit = {
        'update_id': 13,
        'edited_message': {
            'message_id': 99,
            'date': 1710000000,
            'edit_date': 1710000400,
            'text': 'Newest body',
            'chat': {'id': -1001, 'type': 'channel'},
        },
    }
    stale_edit = {
        'update_id': 12,
        'edited_message': {
            'message_id': 99,
            'date': 1710000000,
            'edit_date': 1710000300,
            'text': 'Stale body',
            'chat': {'id': -1001, 'type': 'channel'},
        },
    }

    created = registry.actions['wordpress.mirror_telegram_message'](action(create, 100), object())
    updated = registry.actions['wordpress.mirror_telegram_message'](
        action(newest_edit, 200), object()
    )
    stale = registry.actions['wordpress.mirror_telegram_message'](
        action(stale_edit, 300), object()
    )

    assert created.code == 'wordpress.post.created'
    assert updated.code == 'wordpress.post.updated'
    assert stale.code == 'wordpress.skipped'
    assert stale.outputs['reason'] == 'stale_edit'
    assert len(patched_bodies) == 1
    assert 'Newest body' in patched_bodies[0]
    assert 'Stale body' not in patched_bodies[0]


def test_concurrent_edits_serialize_and_keep_newest_version(tmp_path) -> None:
    patch_started = threading.Event()
    patched_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST' and request.url.path.endswith('/posts'):
            return httpx.Response(
                201,
                json={
                    'id': 701,
                    'link': 'https://wp.local/post/concurrent',
                    'title': {'rendered': 'Original'},
                    'content': {'rendered': '<p>Original</p>'},
                },
            )
        if request.method == 'PATCH' and request.url.path.endswith('/posts/701'):
            body = request.read().decode('utf-8')
            patched_bodies.append(body)
            patch_started.set()
            time.sleep(0.1)
            return httpx.Response(
                200,
                json={
                    'id': 701,
                    'link': 'https://wp.local/post/concurrent',
                    'title': {'rendered': 'Updated'},
                    'content': {'rendered': body},
                },
            )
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
            'publication_wait_seconds': 1,
        },
    )

    create = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 20,
                'message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'text': 'Original',
                    'chat': {'id': -1001, 'type': 'channel'},
                },
            },
            'now_epoch': 100,
        },
    )
    newest = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 22,
                'edited_message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'edit_date': 1710000200,
                    'text': 'Newest concurrent edit',
                    'chat': {'id': -1001, 'type': 'channel'},
                },
            },
            'now_epoch': 200,
        },
    )
    stale = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 21,
                'edited_message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'edit_date': 1710000100,
                    'text': 'Stale concurrent edit',
                    'chat': {'id': -1001, 'type': 'channel'},
                },
            },
            'now_epoch': 201,
        },
    )

    assert registry.actions['wordpress.mirror_telegram_message'](create, object()).code == 'wordpress.post.created'
    with ThreadPoolExecutor(max_workers=2) as pool:
        newest_future = pool.submit(
            registry.actions['wordpress.mirror_telegram_message'], newest, object()
        )
        assert patch_started.wait(timeout=1)
        stale_future = pool.submit(
            registry.actions['wordpress.mirror_telegram_message'], stale, object()
        )
        newest_result = newest_future.result()
        stale_result = stale_future.result()

    assert newest_result.code == 'wordpress.post.updated'
    assert stale_result.code == 'wordpress.skipped'
    assert stale_result.outputs['reason'] == 'stale_edit'
    assert len(patched_bodies) == 1
    assert 'Newest concurrent edit' in patched_bodies[0]


def test_crash_after_remote_create_is_reconciled_without_duplicate_post(
    tmp_path, monkeypatch
) -> None:
    requests: list[tuple[str, str]] = []
    created_slug: str | None = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal created_slug
        requests.append((request.method, request.url.path))
        if request.method == 'POST' and request.url.path.endswith('/posts'):
            payload = json.loads(request.read())
            created_slug = str(payload['slug'])
            return httpx.Response(
                201,
                json={
                    'id': 701,
                    'link': 'https://wp.local/post/recovered',
                    'title': {'rendered': 'Recovered'},
                    'content': {'rendered': '<p>Body</p>'},
                },
            )
        if request.method == 'GET' and request.url.path.endswith('/posts'):
            assert created_slug is not None
            assert request.url.params['slug'] == created_slug
            return httpx.Response(
                200,
                json=[
                    {
                        'id': 701,
                        'link': 'https://wp.local/post/recovered',
                        'title': {'rendered': 'Recovered'},
                        'content': {'rendered': '<p>Body</p>'},
                    }
                ],
            )
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    registry = FakeRegistry()
    state_path = tmp_path / 'wp-state.db'
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(state_path),
            'publication_lease_seconds': 10,
        },
    )
    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'message': {
                'message_id': 99,
                'date': 1710000000,
                'text': 'Crash recovery',
                'chat': {'id': -1001, 'type': 'channel'},
            },
            'now_epoch': 100,
        },
    )

    real_mark_remote_created = PublicationStateStore.mark_remote_created
    failed_once = False

    def fail_before_remote_state(self, *args: Any, **kwargs: Any) -> None:
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise RuntimeError('simulated process exit before local remote-created record')
        real_mark_remote_created(self, *args, **kwargs)

    monkeypatch.setattr(PublicationStateStore, 'mark_remote_created', fail_before_remote_state)

    with pytest.raises(RuntimeError, match='simulated process exit'):
        registry.actions['wordpress.mirror_telegram_message'](action, object())

    retry = action.model_copy(update={'args': {**action.args, 'now_epoch': 111}})
    recovered = registry.actions['wordpress.mirror_telegram_message'](retry, object())

    assert recovered.code == 'wordpress.skipped'
    assert recovered.outputs['post_id'] == 701
    assert recovered.outputs['recovered_remote'] is True
    assert requests.count(('POST', '/wp-json/wp/v2/posts')) == 1
    assert requests.count(('GET', '/wp-json/wp/v2/posts')) == 1
    assert PublicationStateStore(state_path).get_mapping('tg-message:-1001:99') == 701


def test_concurrent_duplicate_delivery_creates_exactly_one_post(tmp_path) -> None:
    post_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_requests
        if request.method == 'POST' and request.url.path.endswith('/posts'):
            post_requests += 1
            time.sleep(0.1)
            return httpx.Response(
                201,
                json={
                    'id': 702,
                    'link': 'https://wp.local/post/once',
                    'title': {'rendered': 'Once'},
                    'content': {'rendered': '<p>Once</p>'},
                },
            )
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(tmp_path / 'wp-state.db'),
            'publication_wait_seconds': 1,
        },
    )
    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'message': {
                'message_id': 100,
                'date': 1710000000,
                'text': 'Only once',
                'chat': {'id': -1001, 'type': 'channel'},
            },
            'now_epoch': 100,
        },
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: registry.actions['wordpress.mirror_telegram_message'](
                    action, object()
                ),
                range(2),
            )
        )

    assert post_requests == 1
    assert sorted(result.code for result in results) == [
        'wordpress.post.created',
        'wordpress.skipped',
    ]


def test_recovery_lookup_failure_releases_publication_lease(tmp_path) -> None:
    state_path = tmp_path / 'wp-state.db'
    store = PublicationStateStore(state_path)
    publication_key = 'tg-message:-1001:103'
    claim = store.claim_publication(
        publication_key,
        'persisted-recovery-slug',
        now_epoch=100,
        lease_seconds=30,
    )
    assert claim.owner_token is not None
    store.mark_publication_failed(
        publication_key,
        claim.owner_token,
        'simulated first failure',
        now_epoch=101,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError('wordpress unavailable', request=request)

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(state_path),
        },
    )
    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'message': {
                'message_id': 103,
                'date': 1710000000,
                'text': 'Recovery lookup',
                'chat': {'id': -1001, 'type': 'channel'},
            },
            'now_epoch': 102,
        },
    )

    with pytest.raises(httpx.ConnectError, match='wordpress unavailable'):
        registry.actions['wordpress.mirror_telegram_message'](action, object())

    attempt = store.get_publication_attempt(publication_key)
    assert attempt is not None
    assert attempt['status'] == 'failed'
    assert attempt['lease_expires_at'] is None


def test_interrupted_create_reconciles_and_deletes_unattached_media_before_retry(
    tmp_path,
) -> None:
    state_path = tmp_path / 'wp-state.db'
    calls: list[tuple[str, str]] = []
    upload_ids = iter([501, 502])
    post_attempt = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_attempt
        calls.append((request.method, request.url.path))
        if request.method == 'POST' and request.url.path.endswith('/media'):
            media_id = next(upload_ids)
            return httpx.Response(
                201,
                json={
                    'id': media_id,
                    'source_url': f'https://wp.local/uploads/{media_id}.jpg',
                },
            )
        if request.method == 'GET' and request.url.path.endswith('/posts'):
            return httpx.Response(200, json=[])
        if request.method == 'DELETE' and request.url.path.endswith('/media/501'):
            assert request.url.params['force'] == 'true'
            return httpx.Response(200, json={'deleted': True, 'previous': {'id': 501}})
        if request.method == 'POST' and request.url.path.endswith('/posts'):
            post_attempt += 1
            if post_attempt == 1:
                raise httpx.ConnectError('connection lost after upload', request=request)
            return httpx.Response(
                201,
                json={
                    'id': 701,
                    'link': 'https://wp.local/post/recovered-media',
                    'title': {'rendered': 'Recovered media'},
                    'content': {'rendered': '<p>Recovered media</p>'},
                },
            )
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'telegram_gateway_factory': lambda _config: FakeTelegramGateway(),
            'state_db_path': str(state_path),
        },
    )
    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 30,
                'message': {
                    'message_id': 104,
                    'date': 1710000000,
                    'caption': 'Recovered media',
                    'chat': {'id': -1001, 'type': 'channel'},
                    'photo': [
                        {
                            'file_id': 'photo-recovery',
                            'file_unique_id': 'photo-recovery-unique',
                            'width': 100,
                            'height': 100,
                            'file_size': 1000,
                        }
                    ],
                },
            },
            'now_epoch': 100,
        },
    )

    with pytest.raises(httpx.ConnectError, match='connection lost after upload'):
        registry.actions['wordpress.mirror_telegram_message'](action, object())

    store = PublicationStateStore(state_path)
    publication_key = 'tg-message:-1001:104'
    assert store.pending_media_ids(publication_key, create_only=True) == [501]

    retry = action.model_copy(update={'args': {**action.args, 'now_epoch': 200}})
    result = registry.actions['wordpress.mirror_telegram_message'](retry, object())

    assert result.code == 'wordpress.post.created'
    assert result.outputs['post_id'] == 701
    assert store.pending_media_ids(publication_key, create_only=True) == []
    assert ('DELETE', '/wp-json/wp/v2/media/501') in calls
    assert [call for call in calls if call == ('POST', '/wp-json/wp/v2/media')] == [
        ('POST', '/wp-json/wp/v2/media'),
        ('POST', '/wp-json/wp/v2/media'),
    ]


def test_media_ledger_failure_does_not_retry_remote_upload(tmp_path, monkeypatch) -> None:
    upload_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal upload_count
        if request.method == 'POST' and request.url.path.endswith('/media'):
            upload_count += 1
            return httpx.Response(
                201,
                json={'id': 801, 'source_url': 'https://wp.local/uploads/801.jpg'},
            )
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    def fail_ledger(*args: object, **kwargs: object) -> None:
        raise RuntimeError('ledger unavailable')

    monkeypatch.setattr(PublicationStateStore, 'record_uploaded_media', fail_ledger)
    state_path = tmp_path / 'wp-state.db'
    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'telegram_gateway_factory': lambda _config: FakeTelegramGateway(),
            'state_db_path': str(state_path),
            'media_retry_attempts': 3,
        },
    )
    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'message': {
                'message_id': 106,
                'date': 1710000000,
                'caption': 'ledger failure',
                'chat': {'id': -1001, 'type': 'channel'},
                'photo': [
                    {
                        'file_id': 'photo-ledger',
                        'file_unique_id': 'photo-ledger-unique',
                        'width': 100,
                        'height': 100,
                        'file_size': 1000,
                    }
                ],
            },
            'now_epoch': 100,
        },
    )

    with pytest.raises(RuntimeError, match='failed to record it'):
        registry.actions['wordpress.mirror_telegram_message'](action, object())

    assert upload_count == 1
    attempt = PublicationStateStore(state_path).get_publication_attempt(
        'tg-message:-1001:106'
    )
    assert attempt is not None
    assert attempt['status'] == 'failed'
    assert attempt['lease_expires_at'] is None


def test_failed_orphan_cleanup_releases_recovery_lease(tmp_path) -> None:
    state_path = tmp_path / 'wp-state.db'
    store = PublicationStateStore(state_path)
    publication_key = 'tg-message:-1001:107'
    claim = store.claim_publication(
        publication_key,
        'cleanup-failure-slug',
        now_epoch=100,
        lease_seconds=30,
    )
    assert claim.owner_token is not None
    store.record_uploaded_media(
        publication_key,
        901,
        target_post_id=None,
        now_epoch=101,
    )
    store.mark_publication_failed(
        publication_key,
        claim.owner_token,
        'initial failure',
        now_epoch=102,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'GET' and request.url.path.endswith('/posts'):
            return httpx.Response(200, json=[])
        if request.method == 'DELETE' and request.url.path.endswith('/media/901'):
            return httpx.Response(500, json={'message': 'delete unavailable'})
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(state_path),
        },
    )
    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'message': {
                'message_id': 107,
                'date': 1710000000,
                'text': 'cleanup retry',
                'chat': {'id': -1001, 'type': 'channel'},
            },
            'now_epoch': 200,
        },
    )

    with pytest.raises(RuntimeError, match='unable to clean media'):
        registry.actions['wordpress.mirror_telegram_message'](action, object())

    attempt = store.get_publication_attempt(publication_key)
    assert attempt is not None
    assert attempt['status'] == 'failed'
    assert attempt['lease_expires_at'] is None
    assert store.pending_media_ids(publication_key, create_only=True) == [901]


def test_cleanup_action_reconciles_existing_remote_post_without_deleting_media(
    tmp_path,
) -> None:
    state_path = tmp_path / 'wp-state.db'
    store = PublicationStateStore(state_path)
    publication_key = 'tg-message:-1001:105'
    claim = store.claim_publication(
        publication_key,
        'stable-cleanup-slug',
        now_epoch=100,
        lease_seconds=30,
    )
    assert claim.owner_token is not None
    store.record_uploaded_media(
        publication_key,
        601,
        target_post_id=None,
        now_epoch=101,
    )
    store.mark_publication_failed(
        publication_key,
        claim.owner_token,
        'simulated crash',
        now_epoch=102,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == 'GET'
        assert request.url.path.endswith('/posts')
        assert request.url.params['slug'] == 'stable-cleanup-slug'
        return httpx.Response(
            200,
            json=[
                {
                    'id': 705,
                    'link': 'https://wp.local/existing',
                    'title': {'rendered': 'Existing'},
                    'content': {'rendered': '<p>Existing</p>'},
                }
            ],
        )

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(state_path),
        },
    )

    result = registry.actions['wordpress.cleanup_orphan_media'](
        ActionInvocation(
            kind='wordpress.cleanup_orphan_media',
            args={'now_epoch': 200, 'older_than_seconds': 0},
        ),
        object(),
    )

    assert result.code == 'wordpress.media_cleanup.complete'
    assert result.outputs['reconciled_post_ids'] == [705]
    assert result.outputs['deleted_media_ids'] == []
    assert store.get_mapping(publication_key) == 705
    assert store.pending_media_ids(publication_key, create_only=True) == []


def test_cleanup_action_skips_media_protected_by_active_publication_lease(tmp_path) -> None:
    state_path = tmp_path / 'wp-state.db'
    store = PublicationStateStore(state_path)
    publication_key = 'tg-message:-1001:108'
    claim = store.claim_publication(
        publication_key,
        'active-publication-slug',
        now_epoch=100,
        lease_seconds=100,
    )
    assert claim.owner is True
    store.record_uploaded_media(
        publication_key,
        902,
        target_post_id=None,
        now_epoch=101,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f'cleanup must not contact WordPress: {request.method} {request.url}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(state_path),
        },
    )

    result = registry.actions['wordpress.cleanup_orphan_media'](
        ActionInvocation(
            kind='wordpress.cleanup_orphan_media',
            args={'now_epoch': 150, 'older_than_seconds': 0},
        ),
        object(),
    )

    assert result.outputs['candidate_count'] == 0
    assert result.outputs['deleted_count'] == 0
    assert store.pending_media_ids(publication_key, create_only=True) == [902]


def test_cleanup_action_finalizes_durable_remote_created_attempt(tmp_path) -> None:
    state_path = tmp_path / 'wp-state.db'
    store = PublicationStateStore(state_path)
    publication_key = 'tg-message:-1001:remote-cleanup'
    claim = store.claim_publication(
        publication_key,
        'remote-cleanup-slug',
        now_epoch=100,
        lease_seconds=30,
    )
    assert claim.owner_token is not None
    store.record_uploaded_media(
        publication_key,
        903,
        target_post_id=None,
        now_epoch=101,
    )
    store.mark_remote_created(
        publication_key,
        claim.owner_token,
        707,
        now_epoch=102,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f'durable remote state needs no lookup: {request.method} {request.url}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(state_path),
        },
    )

    result = registry.actions['wordpress.cleanup_orphan_media'](
        ActionInvocation(
            kind='wordpress.cleanup_orphan_media',
            args={'now_epoch': 200, 'older_than_seconds': 0},
        ),
        object(),
    )

    assert result.outputs['reconciled_post_ids'] == [707]
    assert result.outputs['deleted_media_ids'] == []
    assert store.get_mapping(publication_key) == 707
    assert store.pending_media_ids(publication_key, create_only=True) == []


def test_cleanup_action_deletes_proven_unattached_create_media(tmp_path) -> None:
    state_path = tmp_path / 'wp-state.db'
    store = PublicationStateStore(state_path)
    publication_key = 'tg-message:-1001:delete-orphan'
    claim = store.claim_publication(
        publication_key,
        'delete-orphan-slug',
        now_epoch=100,
        lease_seconds=30,
    )
    assert claim.owner_token is not None
    store.record_uploaded_media(
        publication_key,
        904,
        target_post_id=None,
        now_epoch=101,
    )
    store.mark_publication_failed(
        publication_key,
        claim.owner_token,
        'simulated interrupted create',
        now_epoch=102,
    )
    requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.method == 'GET' and request.url.path.endswith('/posts'):
            return httpx.Response(200, json=[])
        if request.method == 'DELETE' and request.url.path.endswith('/media/904'):
            return httpx.Response(200, json={'deleted': True, 'previous': {'id': 904}})
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(state_path),
        },
    )

    result = registry.actions['wordpress.cleanup_orphan_media'](
        ActionInvocation(
            kind='wordpress.cleanup_orphan_media',
            args={'now_epoch': 200, 'older_than_seconds': 0},
        ),
        object(),
    )

    assert result.outputs['deleted_media_ids'] == [904]
    assert result.outputs['failures'] == []
    assert requests == [
        ('GET', '/wp-json/wp/v2/posts'),
        ('DELETE', '/wp-json/wp/v2/media/904'),
    ]
    assert store.pending_media_ids(publication_key, create_only=True) == []
    attempt = store.get_publication_attempt(publication_key)
    assert attempt is not None
    assert attempt['status'] == 'failed'
    assert 'ready for retry' in str(attempt['last_error'])


def test_slow_publication_renews_lease_and_suppresses_duplicate_create(tmp_path) -> None:
    post_started = threading.Event()
    post_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_requests
        if request.method == 'POST' and request.url.path.endswith('/posts'):
            post_requests += 1
            post_started.set()
            time.sleep(1.2)
            return httpx.Response(
                201,
                json={
                    'id': 706,
                    'link': 'https://wp.local/slow',
                    'title': {'rendered': 'Slow'},
                    'content': {'rendered': '<p>Slow</p>'},
                },
            )
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    registry = FakeRegistry()
    register(
        registry,
        {
            'base_url': 'https://wp.local',
            'username': 'bot',
            'app_password': 'app-pass',
            'http_transport': httpx.MockTransport(handler),
            'state_db_path': str(tmp_path / 'wp-state.db'),
            'publication_lease_seconds': 1,
            'publication_heartbeat_seconds': 0.1,
            'publication_wait_seconds': 0,
        },
    )
    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'message': {
                'message_id': 109,
                'date': 1710000000,
                'text': 'Slow publication',
                'chat': {'id': -1001, 'type': 'channel'},
            },
        },
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(
            registry.actions['wordpress.mirror_telegram_message'], action, object()
        )
        assert post_started.wait(timeout=1)
        time.sleep(1.05)
        second_future = pool.submit(
            registry.actions['wordpress.mirror_telegram_message'], action, object()
        )
        first = first_future.result()
        second = second_future.result()

    assert first.code == 'wordpress.post.created'
    assert second.code in {'wordpress.deferred', 'wordpress.skipped'}
    assert post_requests == 1
