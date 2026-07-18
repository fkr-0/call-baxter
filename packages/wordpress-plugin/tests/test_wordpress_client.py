from __future__ import annotations

import json

import httpx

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
