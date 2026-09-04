from __future__ import annotations

import json

import httpx
import pytest

from cb_wordpress_plugin.wordpress_client import WordPressClient


def test_upload_media_sends_content_headers_and_parses_response() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == 'POST'
        assert request.url.path == '/wp-json/wp/v2/media'
        assert request.headers['content-type'] == 'image/jpeg'
        assert 'filename="photo.jpg"' in request.headers['content-disposition']
        assert request.content == b'jpeg-bytes'
        return httpx.Response(201, headers={'content-type': 'application/json'}, json={'id': 501, 'source_url': 'https://wp.local/photo.jpg'})

    client = WordPressClient(base_url='https://wp.local/', username='bot', app_password='pass', transport=httpx.MockTransport(handler))

    result = client.upload_media(filename='photo.jpg', content_type='image/jpeg', data=b'jpeg-bytes')

    assert result.id == 501
    assert str(result.source_url) == 'https://wp.local/photo.jpg'
    assert len(seen) == 1


def test_delete_media_uses_force_delete_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == 'DELETE'
        assert request.url.path == '/wp-json/wp/v2/media/501'
        assert request.url.params['force'] == 'true'
        return httpx.Response(
            200,
            headers={'content-type': 'application/json'},
            json={'deleted': True, 'previous': {'id': 501}},
        )

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    assert client.delete_media(501)['deleted'] is True


def test_create_post_falls_back_to_index_php_when_primary_response_is_not_json() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(200, headers={'content-type': 'text/html'}, text='<html>blocked</html>')
        assert request.url.path == '/index.php'
        assert request.url.params['rest_route'] == '/wp/v2/posts'
        payload = json.loads(request.content.decode('utf-8'))
        assert payload['title'] == 'Hello'
        assert payload['content'] == '<p>Body</p>'
        return httpx.Response(201, headers={'content-type': 'application/json'}, json={'id': 701, 'link': 'https://wp.local/hello', 'title': {'rendered': 'Hello'}, 'content': {'rendered': '<p>Body</p>'}})

    client = WordPressClient(base_url='https://wp.local', username='bot', app_password='pass', transport=httpx.MockTransport(handler))

    result = client.create_post(title='Hello', content_html='<p>Body</p>', status='publish')

    assert result.id == 701
    assert str(result.link) == 'https://wp.local/hello'
    assert [request.url.path for request in seen] == ['/wp-json/wp/v2/posts', '/index.php']


def test_create_post_falls_back_when_pretty_rest_route_returns_html_404() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == '/wp-json/wp/v2/posts':
            return httpx.Response(
                404,
                headers={'content-type': 'text/html; charset=UTF-8'},
                text='<html>Not found</html>',
            )
        assert request.url.path == '/index.php'
        assert request.url.params['rest_route'] == '/wp/v2/posts'
        return httpx.Response(
            201,
            headers={'content-type': 'application/hal+json'},
            json={
                'id': 702,
                'link': 'https://wp.local/fallback',
                'title': {'rendered': 'Fallback'},
                'content': {'rendered': '<p>Body</p>'},
            },
        )

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    result = client.create_post(title='Fallback', content_html='<p>Body</p>')

    assert result.id == 702
    assert [request.url.path for request in seen] == ['/wp-json/wp/v2/posts', '/index.php']


def test_update_post_and_tag_helpers_use_expected_rest_endpoints() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == '/wp-json/wp/v2/posts/701':
            payload = json.loads(request.content.decode('utf-8'))
            assert payload == {'title': 'Updated'}
            return httpx.Response(200, headers={'content-type': 'application/json'}, json={'id': 701, 'link': 'https://wp.local/updated', 'title': {'rendered': 'Updated'}, 'content': {}})
        if request.url.path == '/wp-json/wp/v2/tags' and request.method == 'GET':
            assert request.url.params['slug'] == 'hello'
            return httpx.Response(200, headers={'content-type': 'application/json'}, json=[{'id': 9, 'name': 'Hello', 'slug': 'hello'}])
        if request.url.path == '/wp-json/wp/v2/tags' and request.method == 'POST':
            payload = json.loads(request.content.decode('utf-8'))
            assert payload == {'name': 'World', 'slug': 'world'}
            return httpx.Response(201, headers={'content-type': 'application/json'}, json={'id': 10, 'name': 'World', 'slug': 'world'})
        raise AssertionError(f'unexpected request {request.method} {request.url}')

    client = WordPressClient(base_url='https://wp.local', username='bot', app_password='pass', transport=httpx.MockTransport(handler))

    assert client.update_post(post_id=701, title='Updated').id == 701
    assert client.list_tags_by_slug('hello')[0].id == 9
    assert client.create_tag(name='World', slug='world').id == 10
    assert seen == [('PATCH', '/wp-json/wp/v2/posts/701'), ('GET', '/wp-json/wp/v2/tags'), ('POST', '/wp-json/wp/v2/tags')]


def test_list_posts_by_slug_includes_private_statuses_and_edit_context() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == 'GET'
        assert request.url.path == '/wp-json/wp/v2/posts'
        assert request.url.params['slug'] == 'tg-message-1-cb-deadbeef'
        assert request.url.params['status'] == 'any'
        assert request.url.params['context'] == 'edit'
        assert request.url.params['per_page'] == '10'
        return httpx.Response(
            200,
            headers={'content-type': 'application/json'},
            json=[
                {
                    'id': 704,
                    'link': 'https://wp.local/recovered',
                    'title': {'rendered': 'Recovered'},
                    'content': {'rendered': '<p>Recovered</p>'},
                }
            ],
        )

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    posts = client.list_posts_by_slug('tg-message-1-cb-deadbeef')

    assert [post.id for post in posts] == [704]


def test_list_posts_by_slug_retries_without_any_status_when_rejected() -> None:
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        assert request.method == 'GET'
        assert request.url.path == '/wp-json/wp/v2/news'
        assert request.url.params['slug'] == 'tg-message-1-cb-deadbeef'
        assert request.url.params['context'] == 'edit'
        assert request.url.params['per_page'] == '10'
        if len(seen) == 1:
            assert request.url.params['status'] == 'any'
            return httpx.Response(
                400,
                headers={'content-type': 'application/json'},
                json={
                    'code': 'rest_invalid_param',
                    'message': 'Invalid parameter: status',
                    'data': {'status': 400, 'params': {'status': 'Status is invalid.'}},
                },
            )
        assert 'status' not in request.url.params
        return httpx.Response(
            200,
            headers={'content-type': 'application/json'},
            json=[{'id': 705, 'link': 'https://wp.local/recovered'}],
        )

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    posts = client.list_posts_by_slug('tg-message-1-cb-deadbeef', post_type='news')

    assert [post.id for post in posts] == [705]
    assert len(seen) == 2


def test_list_posts_by_slug_retries_without_edit_context_when_forbidden() -> None:
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        assert request.method == 'GET'
        assert request.url.path == '/wp-json/wp/v2/news'
        assert request.url.params['slug'] == 'tg-message-1-cb-deadbeef'
        assert request.url.params['per_page'] == '10'
        if len(seen) == 1:
            assert request.url.params['status'] == 'any'
            return httpx.Response(
                400,
                headers={'content-type': 'application/json'},
                json={
                    'code': 'rest_invalid_param',
                    'message': 'Invalid parameter: status',
                    'data': {'status': 400, 'params': {'status': 'Status is invalid.'}},
                },
            )
        if len(seen) == 2:
            assert 'status' not in request.url.params
            assert request.url.params['context'] == 'edit'
            return httpx.Response(
                403,
                headers={'content-type': 'application/json'},
                json={
                    'code': 'rest_forbidden_context',
                    'message': 'Cannot edit this post type.',
                    'data': {'status': 403},
                },
            )
        assert 'status' not in request.url.params
        assert 'context' not in request.url.params
        return httpx.Response(
            200,
            headers={'content-type': 'application/json'},
            json=[],
        )

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    assert client.list_posts_by_slug('tg-message-1-cb-deadbeef', post_type='news') == []
    assert len(seen) == 3


def test_current_user_and_category_helpers_use_authenticated_rest_endpoints() -> None:
    seen: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params)))
        assert request.headers['authorization'].startswith('Basic ')
        if request.url.path == '/wp-json/wp/v2/users/me':
            return httpx.Response(
                200,
                headers={'content-type': 'application/json'},
                json={'id': 7, 'name': 'WP Bot', 'slug': 'wp-bot'},
            )
        if request.url.path == '/wp-json/wp/v2/categories':
            return httpx.Response(
                200,
                headers={'content-type': 'application/json'},
                json=[
                    {'id': 1, 'name': 'Uncategorized', 'slug': 'uncategorized'},
                    {'id': 12, 'name': 'News', 'slug': 'news'},
                ],
            )
        raise AssertionError(f'unexpected request {request.method} {request.url}')

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    assert client.get_current_user()['id'] == 7
    assert [term.id for term in client.list_categories(offset=100, per_page=50)] == [1, 12]
    assert seen == [
        ('GET', '/wp-json/wp/v2/users/me', {'context': 'edit'}),
        (
            'GET',
            '/wp-json/wp/v2/categories',
            {'per_page': '50', 'offset': '100', 'orderby': 'id', 'order': 'asc'},
        ),
    ]


def test_current_user_rejects_non_object_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={'content-type': 'application/json'}, json=[])

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(TypeError, match='current-user lookup expected object'):
        client.get_current_user()


def test_category_lookup_rejects_non_list_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={'content-type': 'application/json'}, json={})

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(TypeError, match='category lookup expected list'):
        client.list_categories()


def test_delete_media_rejects_non_object_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={'content-type': 'application/json'}, json=[])

    client = WordPressClient(
        base_url='https://wp.local',
        username='bot',
        app_password='pass',
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(TypeError, match='media deletion expected object'):
        client.delete_media(501)
