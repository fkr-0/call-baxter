from call_baxter.plugins.home_control import parse_command


def test_parse_command_accepts_only_fixed_operations():
    assert parse_command("/status") == "status"
    assert parse_command("/lights on") == "lights_on"
    assert parse_command("/lights off") == "lights_off"
    assert parse_command("/scene evening") == "scene:evening"
    assert parse_command("/restart-ha") == "restart_ha"
    assert parse_command("/reboot-router") == "reboot_router"
    assert parse_command("/service light.turn_on") is None
