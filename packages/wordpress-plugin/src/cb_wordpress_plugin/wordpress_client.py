from __future__ import annotations

import base64
from typing import Any
from urllib.parse import quote

import httpx

from .models import WPMediaResponse, WPPostResponse, WPTermResponse


class WordPressClient:
    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        app_password: str,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.app_password = app_password
        self.transport = transport

    def _auth_header(self) -> dict[str, str]:
        token = f"{self.username}:{self.app_password}".encode("utf-8")
        return {"Authorization": "Basic " + base64.b64encode(token).decode("ascii")}

    def _content_disposition(self, filename: str) -> str:
        fallback = (
            "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in filename).replace('"', "_")
            or "upload.bin"
        )
        encoded = quote(filename, safe="")
        return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"

    def _is_json_response(self, response: httpx.Response) -> bool:
        content_type = response.headers.get("content-type", "").lower()
        return "application/json" in content_type

    def _post_endpoint(self, post_type: str) -> str:
        return {"post": "posts", "page": "pages"}.get(post_type, post_type)

    def _request_json(
        self,
        method: str,
        rest_path: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None = None,
        json_payload: dict[str, Any] | None = None,
        content: bytes | None = None,
        timeout: float = 30.0,
    ) -> Any:
        clean_path = rest_path.strip("/")
        primary_url = f"{self.base_url}/wp-json/{clean_path}"
        fallback_url = f"{self.base_url}/index.php"
        fallback_params: dict[str, Any] = {"rest_route": f"/{clean_path}"}
        if params:
            fallback_params.update(params)
        with httpx.Client(transport=self.transport, follow_redirects=True) as client:
            response = client.request(
                method,
                primary_url,
                headers=headers,
                params=params,
                json=json_payload,
                content=content,
                timeout=timeout,
            )
            response.raise_for_status()
            if not self._is_json_response(response):
                response = client.request(
                    method,
                    fallback_url,
                    headers=headers,
                    params=fallback_params,
                    json=json_payload,
                    content=content,
                    timeout=timeout,
                )
                response.raise_for_status()
            return response.json()

    def upload_media(self, *, filename: str, content_type: str, data: bytes) -> WPMediaResponse:
        headers = {
            **self._auth_header(),
            "Content-Disposition": self._content_disposition(filename),
            "Content-Type": content_type,
        }
        payload = self._request_json(
            "POST", "wp/v2/media", headers=headers, content=data, timeout=60.0
        )
        return WPMediaResponse.model_validate(payload)

    def create_post(
        self,
        *,
        title: str,
        content_html: str,
        slug: str | None = None,
        status: str = "draft",
        featured_media_id: int | None = None,
        categories: list[int] | None = None,
        tags: list[int] | None = None,
        author_id: int | None = None,
        post_type: str = "post",
    ) -> WPPostResponse:
        payload: dict[str, Any] = {"title": title, "content": content_html, "status": status}
        if slug:
            payload["slug"] = slug
        if featured_media_id is not None:
            payload["featured_media"] = featured_media_id
        if categories:
            payload["categories"] = categories
        if tags:
            payload["tags"] = tags
        if author_id is not None:
            payload["author"] = author_id
        endpoint = self._post_endpoint(post_type)
        headers = {**self._auth_header(), "Content-Type": "application/json"}
        body = self._request_json(
            "POST", f"wp/v2/{endpoint}", headers=headers, json_payload=payload, timeout=30.0
        )
        return WPPostResponse.model_validate(body)

    def update_post(
        self,
        *,
        post_id: int,
        title: str | None = None,
        content_html: str | None = None,
        slug: str | None = None,
        status: str | None = None,
        featured_media_id: int | None = None,
        categories: list[int] | None = None,
        tags: list[int] | None = None,
        author_id: int | None = None,
        post_type: str = "post",
    ) -> WPPostResponse:
        payload: dict[str, Any] = {}
        if title is not None:
            payload["title"] = title
        if content_html is not None:
            payload["content"] = content_html
        if slug is not None:
            payload["slug"] = slug
        if status is not None:
            payload["status"] = status
        if featured_media_id is not None:
            payload["featured_media"] = featured_media_id
        if categories is not None:
            payload["categories"] = categories
        if tags is not None:
            payload["tags"] = tags
        if author_id is not None:
            payload["author"] = author_id
        endpoint = self._post_endpoint(post_type)
        headers = {**self._auth_header(), "Content-Type": "application/json"}
        body = self._request_json(
            "PATCH",
            f"wp/v2/{endpoint}/{post_id}",
            headers=headers,
            json_payload=payload,
            timeout=30.0,
        )
        return WPPostResponse.model_validate(body)

    def list_tags_by_slug(self, slug: str) -> list[WPTermResponse]:
        headers = self._auth_header()
        body = self._request_json(
            "GET", "wp/v2/tags", headers=headers, params={"slug": slug}, timeout=15.0
        )
        return [WPTermResponse.model_validate(item) for item in body]

    def create_tag(self, *, name: str, slug: str) -> WPTermResponse:
        headers = {**self._auth_header(), "Content-Type": "application/json"}
        body = self._request_json(
            "POST",
            "wp/v2/tags",
            headers=headers,
            json_payload={"name": name, "slug": slug},
            timeout=15.0,
        )
        return WPTermResponse.model_validate(body)
