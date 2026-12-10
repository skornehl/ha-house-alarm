"""Actions, the code, the test alarm button and the repair issues."""
from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.house_alarm.code import check_code, hash_code
from custom_components.house_alarm.const import (
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_INTRUSION_RECIPIENTS,
    CONF_TEST_MODE_DURATION,
    DOMAIN,
)
from custom_components.house_alarm.engine import Kind, Status
from homeassistant.components.alarm_control_panel import DOMAIN as PANEL_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_ALARM_DISARM
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .conftest import (
    WATER,
    TestPhone,
    entity,
    later,
    make_options,
    set_state,
    setup_alarm,
)

CODE = hash_code("4711")


def test_code_hash() -> None:
    assert check_code("4711", CODE)
    assert not check_code("4712", CODE)
    assert hash_code("4711") != CODE
    assert not check_code("4711", "md5$1$00$00")
    assert not check_code("4711", "broken")


async def test_test_alarm_action_and_button(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    engine = entry.runtime_data.engine
    await hass.services.async_call(
        DOMAIN, "test_alarm", {"kind": "intrusion_away", "siren": True}, blocking=True
    )
    incident = next(iter(engine.incidents.values()))
    assert (incident.kind, incident.mode, incident.test, incident.siren) == (
        Kind.INTRUSION,
        "away",
        True,
        True,
    )
    # A test alarm does not change the alarm state.
    assert engine.status is Status.DISARMED

    await hass.services.async_call(
        "button", SERVICE_PRESS, {ATTR_ENTITY_ID: entity(hass, "button", "test_alarm")},
        blocking=True,
    )
    assert len(engine.incidents) == 2

    await hass.services.async_call(DOMAIN, "test_alarm", {"kind": "water"}, blocking=True)
    assert engine.active(Kind.WATER) is None
    assert len(engine.incidents) == 3


async def test_acknowledge_action(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    entry = await setup_alarm(
        hass, make_options(house, **{CONF_INTRUSION_RECIPIENTS: [phones["a"].device_id]})
    )
    entry.runtime_data.trigger()
    await set_state(hass, WATER, "on")
    await hass.services.async_call(
        DOMAIN, "acknowledge", {}, blocking=True, context=Context(user_id=phones["a"].user_id)
    )
    assert entry.runtime_data.engine.incidents == {}
    assert phones["a"].calls[-1].data["message"] == "Person A acknowledged: 🚔 BREAK-IN: unknown"
    # Without a user.
    entry.runtime_data.trigger()
    await hass.services.async_call(DOMAIN, "acknowledge", {}, blocking=True)
    assert phones["a"].calls[-1].data["message"] == "someone acknowledged: 🚔 BREAK-IN: unknown"


async def test_actions_need_the_entry(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "acknowledge", {}, blocking=True)
    assert err.value.translation_key == "not_loaded"


async def _disarm(hass: HomeAssistant, code: str | None = None) -> None:
    data = {ATTR_ENTITY_ID: entity(hass, "alarm_control_panel", "panel")}
    if code is not None:
        data["code"] = code
    await hass.services.async_call(PANEL_DOMAIN, SERVICE_ALARM_DISARM, data, blocking=True)


async def test_code(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(
        hass,
        make_options(
            house,
            **{
                CONF_CODE_HASH: CODE,
                CONF_CODE_FORMAT: "number",
                CONF_INTRUSION_RECIPIENTS: [phones["a"].device_id],
            },
        ),
    )
    alarm = entry.runtime_data
    panel = hass.states.get(entity(hass, "alarm_control_panel", "panel"))
    assert panel is not None
    assert panel.attributes["code_format"] == "number"
    alarm.trigger()

    for code, key in ((None, "code_required"), ("1234", "invalid_code")):
        with pytest.raises(ServiceValidationError) as err:
            await _disarm(hass, code)
        assert err.value.translation_key == key
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "acknowledge", {"code": "1"}, blocking=True)
    assert err.value.translation_key == "invalid_code"
    # The third wrong code locks it and tells the phones.
    with pytest.raises(ServiceValidationError):
        await _disarm(hass, "0000")
    await hass.async_block_till_done()
    assert phones["a"].calls[-1].data["title"] == "🔐 Wrong code"
    with pytest.raises(ServiceValidationError) as err:
        await _disarm(hass, "4711")
    assert err.value.translation_key == "code_locked"

    await later(hass, freezer, 61)
    await _disarm(hass, "4711")
    assert alarm.engine.status is Status.DISARMED

    # The acknowledge action needs it too.
    alarm.trigger()
    await hass.services.async_call(DOMAIN, "acknowledge", {"code": "4711"}, blocking=True)
    assert alarm.engine.incidents == {}


async def test_text_code(hass: HomeAssistant, house: dict[str, str]) -> None:
    await setup_alarm(
        hass, make_options(house, **{CONF_CODE_HASH: hash_code("secret"), CONF_CODE_FORMAT: "text"})
    )
    panel = hass.states.get(entity(hass, "alarm_control_panel", "panel"))
    assert panel is not None
    assert panel.attributes["code_format"] == "text"
    await _disarm(hass, "secret")


async def test_default_code_issue(hass: HomeAssistant, house: dict[str, str]) -> None:
    await setup_alarm(
        hass, make_options(house, **{CONF_CODE_HASH: CODE, CONF_CODE_FORMAT: "number"})
    )
    registry = er.async_get(hass)
    panel = entity(hass, "alarm_control_panel", "panel")
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, "default_code") is None

    registry.async_update_entity_options(panel, "alarm_control_panel", {"default_code": "4711"})
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, "default_code")
    assert issue is not None
    assert issue.translation_placeholders == {"entity_id": panel}

    registry.async_update_entity_options(panel, "alarm_control_panel", {})
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, "default_code") is None


async def test_default_code_without_a_code_is_fine(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    await setup_alarm(hass, make_options(house))
    panel = entity(hass, "alarm_control_panel", "panel")
    er.async_get(hass).async_update_entity_options(
        panel, "alarm_control_panel", {"default_code": "4711"}
    )
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, "default_code") is None
    await _disarm(hass)


async def test_test_mode_issue(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, "test_mode") is None
    entry.runtime_data.set_test_mode(True)
    issue = issues.async_get_issue(DOMAIN, "test_mode")
    assert issue is not None
    first = issue.translation_placeholders
    # Switched on again later: the new end is shown.
    await later(hass, freezer, 120)
    entry.runtime_data.set_test_mode(True)
    issue = issues.async_get_issue(DOMAIN, "test_mode")
    assert issue is not None
    assert issue.translation_placeholders != first
    # It ends by itself.
    await later(hass, freezer, 60 * 60 + 1)
    assert issues.async_get_issue(DOMAIN, "test_mode") is None

    entry.runtime_data.set_test_mode(True)
    await hass.config_entries.async_unload(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, "test_mode") is None


async def test_test_mode_without_an_end(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_alarm(hass, make_options(house, **{CONF_TEST_MODE_DURATION: 0}))
    issues = ir.async_get(hass)
    entry.runtime_data.set_test_mode(True)
    switch = entity(hass, "switch", "test_mode")

    def check() -> None:
        issue = issues.async_get_issue(DOMAIN, "test_mode")
        assert issue is not None
        assert issue.translation_key == "test_mode_permanent"
        assert not issue.translation_placeholders
        state = hass.states.get(switch)
        assert state is not None
        assert state.state == "on"
        assert state.attributes["ends"] is None

    await later(hass, freezer, 8 * 60 * 60 + 1)
    check()
    # Not after a restart either.
    await entry.runtime_data.async_save_now()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await later(hass, freezer, 24 * 60 * 60)
    check()

    # With a time again, it ends that long after the change.
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_TEST_MODE_DURATION: 30}
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, "test_mode")
    assert issue is not None
    assert issue.translation_key == "test_mode"
    await later(hass, freezer, 30 * 60 + 1)
    assert issues.async_get_issue(DOMAIN, "test_mode") is None
    state = hass.states.get(switch)
    assert state is not None
    assert state.state == "off"
