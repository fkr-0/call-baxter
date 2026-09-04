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
        content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        return content_type == "application/json" or content_type.endswith("+json")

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
            primary_needs_fallback = response.status_code in {404, 405} or (
                response.is_success and not self._is_json_response(response)
            )
            if primary_needs_fallback:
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
            if not self._is_json_response(response):
                raise ValueError(
                    f"WordPress REST endpoint returned non-JSON content type "
                    f"{response.headers.get('content-type', '')!r}"
                )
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

    def delete_media(self, media_id: int, *, force: bool = True) -> dict[str, Any]:
        """Permanently remove a media item created by an incomplete publication."""
        body = self._request_json(
            "DELETE",
            f"wp/v2/media/{int(media_id)}",
            headers=self._auth_header(),
            params={"force": "true" if force else "false"},
            timeout=30.0,
        )
        if not isinstance(body, dict):
            raise TypeError(
                f"WordPress media deletion expected object, got {type(body).__name__}"
            )
        return body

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

    def list_posts_by_slug(
        self,
        slug: str,
        *,
        post_type: str = "post",
    ) -> list[WPPostResponse]:
        """Find posts by an exact stable slug, including non-public statuses."""
        endpoint = self._post_endpoint(post_type)
        params = {"slug": slug, "status": "any", "context": "edit", "per_page": 10}
        try:
            body = self._request_json(
                "GET",
                f"wp/v2/{endpoint}",
                headers=self._auth_header(),
                params=params,
                timeout=15.0,
            )
        except httpx.HTTPStatusError as exc:
            if not self._is_invalid_any_status_response(exc.response):
                raise
            fallback_params = {key: value for key, value in params.items() if key != "status"}
            body = self._list_posts_by_slug_with_context_fallback(endpoint, fallback_params)
        if not isinstance(body, list):
            raise TypeError(f"WordPress post lookup expected list, got {type(body).__name__}")
        return [WPPostResponse.model_validate(item) for item in body]

    def _list_posts_by_slug_with_context_fallback(
        self, endpoint: str, params: dict[str, Any]
    ) -> Any:
        try:
            return self._request_json(
                "GET",
                f"wp/v2/{endpoint}",
                headers=self._auth_header(),
                params=params,
                timeout=15.0,
            )
        except httpx.HTTPStatusError as exc:
            if not self._is_forbidden_edit_context_response(exc.response):
                raise
            fallback_params = {key: value for key, value in params.items() if key != "context"}
            return self._request_json(
                "GET",
                f"wp/v2/{endpoint}",
                headers=self._auth_header(),
                params=fallback_params,
                timeout=15.0,
            )

    def _is_invalid_any_status_response(self, response: httpx.Response) -> bool:
        if response.status_code != 400 or not self._is_json_response(response):
            return False
        try:
            body = response.json()
        except ValueError:
            return False
        if not isinstance(body, dict):
            return False
        if body.get("code") != "rest_invalid_param":
            return False
        params = body.get("data", {}).get("params", {})
        return isinstance(params, dict) and "status" in params

    def _is_forbidden_edit_context_response(self, response: httpx.Response) -> bool:
        if response.status_code not in {401, 403} or not self._is_json_response(response):
            return False
        try:
            body = response.json()
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("code") == "rest_forbidden_context"

    def list_tags_by_slug(self, slug: str) -> list[WPTermResponse]:
        headers = self._auth_header()
        body = self._request_json(
            "GET", "wp/v2/tags", headers=headers, params={"slug": slug}, timeout=15.0
        )
        return [WPTermResponse.model_validate(item) for item in body]

    def get_current_user(self) -> dict[str, Any]:
        """Return the authenticated WordPress user, proving the configured credentials work."""
        body = self._request_json(
            "GET",
            "wp/v2/users/me",
            headers=self._auth_header(),
            params={"context": "edit"},
            timeout=15.0,
        )
        if not isinstance(body, dict):
            raise TypeError(
                f"WordPress current-user lookup expected object, got {type(body).__name__}"
            )
        return body

    def list_categories(self, *, offset: int = 0, per_page: int = 100) -> list[WPTermResponse]:
        """List a deterministic slice of categories ordered by integer term id."""
        body = self._request_json(
            "GET",
            "wp/v2/categories",
            headers=self._auth_header(),
            params={
                "per_page": per_page,
                "offset": offset,
                "orderby": "id",
                "order": "asc",
            },
            timeout=15.0,
        )
        if not isinstance(body, list):
            raise TypeError(
                f"WordPress category lookup expected list, got {type(body).__name__}"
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
