from __future__ import annotations

import json
from typing import Any

import httpx

from call_baxter.models import ActionInvocation
from cb_wordpress_plugin.parser import render_body_html_from_payload
from cb_wordpress_plugin.plugin import _resolve_category_ids, register


class FakeRegistry:
    def __init__(self) -> None:
        self.actions: dict[str, Any] = {}

    def add_action_type(self, definition: Any, executor: Any = None) -> None:
        self.actions[definition.kind] = executor


def test_render_body_html_from_payload_supports_telegram_entities() -> None:
    payload = {
        'message': {
            'message_id': 1,
            'text': '#blog Launch day\nVisit example and strong',
            'entities': [
                {'offset': 23, 'length': 7, 'type': 'text_link', 'url': 'https://example.com/post'},
                {'offset': 35, 'length': 6, 'type': 'bold'},
            ],
        }
    }

    assert render_body_html_from_payload(payload) == (
        '<p>Visit <a href="https://example.com/post">example</a> '
        'and <strong>strong</strong></p>'
    )


def test_mirror_telegram_message_routes_status_categories_and_syncs_tags(tmp_path) -> None:
    requests: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode('utf-8') if request.method != 'GET' else ''
        requests.append((request.method, request.url.path, body or request.url.query.decode('utf-8')))
        if request.method == 'GET' and request.url.path.endswith('/tags'):
            slug = request.url.params.get('slug')
            if slug == 'news':
                return httpx.Response(200, json=[{'id': 41, 'name': 'news', 'slug': 'news'}])
            return httpx.Response(200, json=[])
        if request.method == 'POST' and request.url.path.endswith('/tags'):
            payload = json.loads(body)
            return httpx.Response(201, json={'id': 42, 'name': payload['name'], 'slug': payload['slug']})
        if request.method == 'POST' and request.url.path.endswith('/posts'):
            payload = json.loads(body)
            assert payload['status'] == 'draft'
            assert payload['categories'] == [5, 8]
            assert payload['tags'] == [41, 42]
            return httpx.Response(201, json={'id': 801, 'link': 'https://wp.local/post/launch-day', 'title': {'rendered': 'Launch day'}, 'content': {'rendered': payload['content']}})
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
            'status_by_hashtag': {'#draft': 'draft'},
            'category_ids_by_hashtag': {'#news': 5, '#blog': 8},
            'sync_tags_from_hashtags': True,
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
                    'text': '#draft #news #blog Launch day\nBody line',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                },
            },
        },
    )

    result = registry.actions['wordpress.mirror_telegram_message'](action, object())

    assert result.ok is True
    assert result.code == 'wordpress.post.created'
    assert result.outputs['post_id'] == 801


def test_category_config_rejects_names_with_actionable_error() -> None:
    try:
        _resolve_category_ids([], {}, {'categories': 'News'})
    except ValueError as exc:
        assert 'numeric term IDs' in str(exc)
        assert 'not names' in str(exc)
    else:
        raise AssertionError('category names must not be accepted as WordPress term IDs')


def test_mirror_telegram_message_accepts_csv_category_config_and_empty_tags() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST' and request.url.path.endswith('/posts'):
            payload = json.loads(request.read().decode('utf-8'))
            assert payload['categories'] == [4, 9]
            assert 'tags' not in payload
            return httpx.Response(
                201,
                json={
                    'id': 802,
                    'link': 'https://wp.local/post/no-hashtags',
                    'title': {'rendered': 'No hashtags'},
                    'content': {'rendered': payload['content']},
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
            'publish_status': 'publish',
            'http_transport': httpx.MockTransport(handler),
            'categories': '4,9',
            'tags': '',
        },
    )

    action = ActionInvocation(
        kind='wordpress.mirror_telegram_message',
        args={
            'update': {
                'update_id': 12,
                'message': {
                    'message_id': 100,
                    'date': 1710000001,
                    'text': 'No hashtags\nBody line',
                    'chat': {'id': -1001, 'type': 'channel', 'title': 'Channel'},
                },
            },
        },
    )

    result = registry.actions['wordpress.mirror_telegram_message'](action, object())

    assert result.ok is True
    assert result.outputs['post_id'] == 802
