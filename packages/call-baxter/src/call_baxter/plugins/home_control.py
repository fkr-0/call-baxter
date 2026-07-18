"""Strict parser for the Telegram home-control command allowlist."""

from __future__ import annotations


def parse_command(text: str) -> str | None:
    normalized = " ".join(text.strip().split())
    fixed = {
        "/status": "status",
        "/lights on": "lights_on",
        "/lights off": "lights_off",
        "/restart-ha": "restart_ha",
        "/reboot-router": "reboot_router",
    }
    if normalized in fixed:
        return fixed[normalized]
    prefix = "/scene "
    if normalized.startswith(prefix):
        scene = normalized[len(prefix):]
        if scene and all(character.isalnum() or character in "_-" for character in scene):
            return f"scene:{scene}"
    return None
