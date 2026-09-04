from __future__ import annotations

from types import SimpleNamespace

import pytest

from cb_wordpress_plugin import helper_cli


class FakeWordPressClient:
    created: list[dict[str, str]] = []

    def __init__(self, *, base_url: str, username: str, app_password: str):
        self.created.append(
            {"base_url": base_url, "username": username, "app_password": app_password}
        )

    def get_current_user(self) -> dict[str, object]:
        return {"id": 7, "name": "WP Bot"}

    def list_categories(self, *, offset: int = 0, per_page: int = 100):
        if offset == 0:
            return [
                SimpleNamespace(id=2, name="Blog"),
                SimpleNamespace(id=9, name="News & Notes"),
            ]
        return []


def _set_env(monkeypatch) -> None:
    monkeypatch.setenv("WP_BASE_URL", "https://wp.local")
    monkeypatch.setenv("WP_USERNAME", "wp-bot")
    monkeypatch.setenv("WP_APP_PASSWORD", "secret-app-password")


def test_verify_uses_existing_wp_environment_and_does_not_print_secret(
    monkeypatch, capsys
) -> None:
    FakeWordPressClient.created.clear()
    _set_env(monkeypatch)
    monkeypatch.setattr(helper_cli, "WordPressClient", FakeWordPressClient)

    assert helper_cli.main(["verify"]) == 0

    captured = capsys.readouterr()
    assert captured.out == "OK 7 : WP Bot\n"
    assert "secret-app-password" not in captured.out + captured.err
    assert FakeWordPressClient.created == [
        {
            "base_url": "https://wp.local",
            "username": "wp-bot",
            "app_password": "secret-app-password",
        }
    ]


def test_categories_prints_id_colon_name(monkeypatch, capsys) -> None:
    _set_env(monkeypatch)
    monkeypatch.setattr(helper_cli, "WordPressClient", FakeWordPressClient)

    assert helper_cli.main(["categories", "--per-page", "100"]) == 0

    captured = capsys.readouterr()
    assert captured.out == "2 : Blog\n9 : News & Notes\n"
    assert captured.err == ""


def test_missing_credentials_use_normal_argparse_error(monkeypatch, capsys) -> None:
    monkeypatch.delenv("WP_BASE_URL", raising=False)
    monkeypatch.delenv("WP_USERNAME", raising=False)
    monkeypatch.delenv("WP_APP_PASSWORD", raising=False)

    with pytest.raises(SystemExit) as exc_info:
        helper_cli.main(["verify"])

    captured = capsys.readouterr()
    assert exc_info.value.code == 2
    assert "missing WordPress credentials" in captured.err


def test_verify_invalid_user_payload_returns_compact_error(monkeypatch, capsys) -> None:
    class InvalidUserClient(FakeWordPressClient):
        def get_current_user(self) -> dict[str, object]:
            return {"name": "WP Bot"}

    _set_env(monkeypatch)
    monkeypatch.setattr(helper_cli, "WordPressClient", InvalidUserClient)

    assert helper_cli.main(["verify"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "did not contain an integer id" in captured.err


def test_categories_fail_closed_when_batch_bound_is_exhausted(monkeypatch, capsys) -> None:
    class EndlessCategoriesClient(FakeWordPressClient):
        def list_categories(self, *, offset: int = 0, per_page: int = 100):
            return [SimpleNamespace(id=offset + 1, name="Category")]

    _set_env(monkeypatch)
    monkeypatch.setattr(helper_cli, "WordPressClient", EndlessCategoriesClient)

    assert helper_cli.main(["categories", "--per-page", "1", "--max-batches", "1"]) == 1

    captured = capsys.readouterr()
    assert captured.out == "1 : Category\n"
    assert "exceeded --max-batches=1" in captured.err
