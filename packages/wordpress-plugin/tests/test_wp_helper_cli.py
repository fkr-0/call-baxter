from __future__ import annotations

from types import SimpleNamespace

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
