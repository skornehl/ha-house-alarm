"""Every kind of alarm on its whole way, and what is special about the later ones.

Carbon monoxide, gas and heat came after 0.4.0: their settings and entities
only show up once a sensor is picked, and without phones of their own they use
the ones of smoke, else of break-ins.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    flush_store,
)

from custom_components.house_alarm.const import (
    ACKNOWLEDGERS,
    DOMAIN,
    ENDS,
    EVENT_TRIGGERED,
    HAZARDS,
    LATER_KINDS,
    RECIPIENTS,
    SCRIPTS,
    SIRENS,
    CONF_SIREN,
)
from custom_components.house_alarm.diagnostics import async_get_config_entry_diagnostics
from custom_components.house_alarm.engine import Kind, Status
from custom_components.house_alarm.push import ACK_PREFIX, EVENT_ACTION, EVENT_CLEARED
from custom_components.house_alarm.runtime import ISSUE_NO_PHONE
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, EventOrigin, HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.util import dt as dt_util

from .conftest import (
    HOOK,
    SIREN,
    SMOKE,
    WATER,
    WINDOW_B,
    TestPhone,
    arm_away,
    entity,
    later,
    make_options,
    set_state,
    setup_alarm,
)

STORE_KEY = f"{DOMAIN}.alarm"
SENSORS = {
    Kind.INTRUSION: WINDOW_B,
    Kind.WATER: WATER,
    Kind.SMOKE: SMOKE,
    Kind.CARBON_MONOXIDE: "binary_sensor.test_co",
    Kind.GAS: "binary_sensor.test_gas",
    Kind.HEAT: "binary_sensor.test_heat",
}
TITLES = {
    Kind.INTRUSION: "🚔 BREAK-IN: Kitchen",
    Kind.WATER: "🌊 Water detected: Utility room",
    Kind.SMOKE: "🧯 SMOKE ALARM: unknown",
    Kind.CARBON_MONOXIDE: "☠️ CARBON MONOXIDE: unknown",
    Kind.GAS: "💥 GAS ALARM: unknown",
    Kind.HEAT: "🔥 HEAT ALARM: unknown",
}


@pytest.fixture(autouse=True)
def detectors(hass: HomeAssistant, house: dict[str, str]) -> None:
    """The detectors of the later kinds."""
    for kind in LATER_KINDS:
        hass.states.async_set(SENSORS[kind], "off", {"device_class": kind.value})


def _later(*kinds: Kind) -> dict[str, Any]:
    return {f"{kind.value}_sensors": [SENSORS[kind]] for kind in kinds}


def _state(hass: HomeAssistant, kind: Kind) -> str:
    state = hass.states.get(entity(hass, "binary_sensor", f"{kind.value}_alarm"))
    assert state is not None
    return state.state


def _issue(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_NO_PHONE)


@pytest.mark.parametrize("kind", list(Kind))
async def test_every_kind_on_its_whole_way(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
    kind: Kind,
) -> None:
    phone = phones["a"]
    options = make_options(
        house,
        **{
            **_later(*LATER_KINDS),
            RECIPIENTS[kind]: [phone.device_id],
            CONF_SIREN: SIREN,
            SCRIPTS[kind]: HOOK,
        },
    )
    entry = await setup_alarm(hass, options)
    triggered = async_capture_events(hass, EVENT_TRIGGERED)
    if kind is Kind.INTRUSION:
        await arm_away(hass, freezer)
    await set_state(hass, SENSORS[kind], "on")

    push = phone.calls[-1].data
    assert push["title"] == TITLES[kind]
    assert push["data"]["channel"] == "alarm_stream"
    assert len(siren["turn_on"]) == 1
    assert siren["turn_on"][0].data["duration"] == (
        180 if kind in (Kind.INTRUSION, Kind.WATER) else 900
    )
    assert siren["script"][0].data["variables"]["kind"] == kind.value
    assert triggered[-1].data["kind"] == kind.value
    event = hass.states.get(entity(hass, "event", "alarm"))
    assert event is not None
    assert event.attributes["event_type"] == kind.value
    assert [other for other in Kind if _state(hass, other) == "on"] == [kind]

    # Swiped away: it comes back. The button ends it, siren off.
    hass.bus.async_fire(
        EVENT_CLEARED, {"tag": push["data"]["tag"], "device_id": phone.device_id}, EventOrigin.remote
    )
    await hass.async_block_till_done()
    assert phone.calls[-1].data == push
    hass.bus.async_fire(
        EVENT_ACTION,
        {"action": push["data"]["actions"][0]["action"], "device_id": phone.device_id},
        EventOrigin.remote,
    )
    await hass.async_block_till_done()
    assert _state(hass, kind) == "off"
    assert len(siren["turn_off"]) == 1

    # The test alarm of the kind.
    entry.runtime_data.disarm()
    service_kind = "intrusion_away" if kind is Kind.INTRUSION else kind.value
    await hass.services.async_call(DOMAIN, "test_alarm", {"kind": service_kind}, blocking=True)
    await hass.async_block_till_done()
    assert phone.calls[-1].data["message"].startswith("TEST – not a real alarm. ")
    assert _state(hass, kind) == "on"


@pytest.mark.parametrize("kind", LATER_KINDS)
async def test_test_alarm_without_a_sensor_of_the_kind(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], kind: Kind
) -> None:
    options = make_options(house, **{RECIPIENTS[Kind.SMOKE]: [phones["a"].device_id]})
    entry = await setup_alarm(hass, options)
    await hass.services.async_call(DOMAIN, "test_alarm", {"kind": kind.value}, blocking=True)
    await hass.async_block_till_done()
    assert phones["a"].calls[-1].data["title"] == TITLES[kind]
    # There is no binary sensor of the kind, the one for any alarm is on.
    alarm = hass.states.get(entity(hass, "binary_sensor", "alarm"))
    assert alarm is not None
    assert alarm.state == "on"
    entry.runtime_data.acknowledge(None, None)
    assert entry.runtime_data.engine.incidents == {}


@pytest.mark.parametrize("kind", LATER_KINDS)
async def test_only_the_button_ends_the_later_kinds(
    hass: HomeAssistant,
    house: dict[str, str],
    freezer: FrozenDateTimeFactory,
    kind: Kind,
) -> None:
    entry = await setup_alarm(hass, make_options(house, **_later(kind)))
    engine = entry.runtime_data.engine
    await set_state(hass, SENSORS[kind], "on")
    await set_state(hass, SENSORS[kind], "off")
    await later(hass, freezer, 3600)
    assert engine.active(kind) is not None
    # Also while armed and when disarming.
    entry.runtime_data.disarm()
    assert engine.active(kind) is not None
    assert engine.status is Status.DISARMED

    entry.runtime_data.acknowledge(None, None)
    options = {**entry.options, ENDS[kind]: "auto", SIRENS[kind]: False}
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await set_state(hass, SENSORS[kind], "on")
    incident = entry.runtime_data.engine.active(kind)
    assert incident is not None
    assert incident.siren is False
    await set_state(hass, SENSORS[kind], "off")
    assert entry.runtime_data.engine.active(kind) is None


async def test_the_texts_say_what_to_do(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    options = make_options(
        house,
        **_later(*LATER_KINDS),
        **{RECIPIENTS[Kind.SMOKE]: [phones["a"].device_id], "heat_message": "Kitchen too hot"},
    )
    await setup_alarm(hass, options)
    messages = []
    for kind in LATER_KINDS:
        await set_state(hass, SENSORS[kind], "on")
        messages.append(phones["a"].calls[-1].data["message"])
    assert "Everybody out into fresh air now" in messages[0]
    assert "do not touch switches or plugs" in messages[1]
    assert messages[2] == "Kitchen too hot"


async def test_phones_of_smoke_and_then_of_break_ins(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    a, b = phones["a"], phones["b"]
    smoke = {
        RECIPIENTS[Kind.SMOKE]: [a.device_id, b.device_id],
        ACKNOWLEDGERS[Kind.SMOKE]: [b.device_id],
        RECIPIENTS[Kind.INTRUSION]: [a.device_id],
    }
    entry = await setup_alarm(hass, make_options(house, **_later(Kind.GAS), **smoke))
    push = entry.runtime_data.push

    def ids(kind: Kind) -> tuple[list[str], list[str]]:
        return (
            [phone.device_id for phone in push.recipients(kind)],
            [phone.device_id for phone in push.acknowledgers(kind)],
        )

    # Nothing picked for gas: as for smoke, also who may acknowledge.
    assert ids(Kind.GAS) == ([a.device_id, b.device_id], [b.device_id])
    assert _issue(hass) is None
    await set_state(hass, SENSORS[Kind.GAS], "on")
    action = b.calls[-1].data["data"]["actions"][0]["action"]
    assert action.startswith(ACK_PREFIX)
    for device_id, active in ((a.device_id, True), (b.device_id, False)):
        hass.bus.async_fire(
            EVENT_ACTION, {"action": action, "device_id": device_id}, EventOrigin.remote
        )
        await hass.async_block_till_done()
        assert (entry.runtime_data.engine.active(Kind.GAS) is not None) is active

    async def change(**changes: Any) -> None:
        nonlocal push
        hass.config_entries.async_update_entry(entry, options={**entry.options, **changes})
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        push = entry.runtime_data.push

    # Phones of its own win.
    await change(gas_recipients=[a.device_id])
    assert ids(Kind.GAS) == ([a.device_id], [a.device_id])
    # Its phone was replaced and no longer exists: as if none was picked.
    await change(gas_recipients=["gone"])
    assert ids(Kind.GAS) == ([a.device_id, b.device_id], [b.device_id])
    # No smoke phones either: the ones of break-ins.
    await change(smoke_recipients=["gone"], smoke_acknowledgers=[])
    assert ids(Kind.GAS) == ([a.device_id], [a.device_id])
    await change(gas_recipients=[], smoke_recipients=[])
    assert ids(Kind.GAS) == ([a.device_id], [a.device_id])
    # Water and smoke are as they always were.
    assert ids(Kind.SMOKE) == ids(Kind.WATER) == ([], [])


async def test_no_phone_at_all_raises_an_issue(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Water and smoke without phones: as before, no issue.
    entry = await setup_alarm(hass, make_options(house))
    assert _issue(hass) is None

    options = make_options(house, **_later(Kind.CARBON_MONOXIDE, Kind.HEAT))
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    issue = _issue(hass)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_placeholders == {"kinds": "carbon monoxide, heat"}
    assert "No phone gets these alarms: carbon monoxide, heat" in caplog.text

    # A phone that no longer exists is none.
    options[RECIPIENTS[Kind.SMOKE]] = ["gone"]
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _issue(hass) is not None
    options = {**options, RECIPIENTS[Kind.SMOKE]: [phones["a"].device_id]}
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _issue(hass) is None


@pytest.mark.parametrize("kind", [Kind.INTRUSION, Kind.WATER, Kind.SMOKE])
async def test_picked_phones_that_are_gone(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    kind: Kind,
) -> None:
    """An empty list reaches nobody on purpose; a picked one that is gone does not."""
    picked = {RECIPIENTS[kind]: [phones["a"].device_id]}
    await setup_alarm(hass, make_options(house, **picked))
    assert _issue(hass) is None
    # The phone was replaced and the old one deleted: at once, not at the next start.
    dr.async_get(hass).async_remove_device(phones["a"].device_id)
    await hass.async_block_till_done()
    issue = _issue(hass)
    assert issue is not None
    names = {Kind.INTRUSION: "break-in", Kind.WATER: "water", Kind.SMOKE: "smoke"}
    assert issue.translation_placeholders == {"kinds": names[kind]}


async def test_picked_phones_that_come_back(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    entry = await setup_alarm(hass, make_options(house, **{RECIPIENTS[Kind.WATER]: ["gone"]}))
    assert _issue(hass) is not None
    options = {**entry.options, RECIPIENTS[Kind.WATER]: [phones["b"].device_id]}
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _issue(hass) is None


async def test_removing_the_entry_removes_the_issue(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_alarm(hass, make_options(house, **_later(Kind.GAS)))
    assert _issue(hass) is not None
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _issue(hass) is None


async def _form(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> tuple[str, list[str]]:
    flow = hass.config_entries.options
    result = await flow.async_init(entry.entry_id)
    result = await flow.async_configure(result["flow_id"], {"next_step_id": step})
    assert result["type"] is FlowResultType.FORM
    return result["flow_id"], [str(key) for key in result["data_schema"].schema]


async def test_nothing_new_without_such_a_sensor(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    registry = er.async_get(hass)
    unique_ids = {
        item.unique_id.removeprefix("alarm_")
        for item in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    new = [kind.value for kind in LATER_KINDS]
    assert not [unique_id for unique_id in unique_ids if unique_id.startswith(tuple(new))]
    for step in ("alarms", "push", "siren", "texts"):
        _, fields = await _form(hass, entry, step)
        assert not [field for field in fields if field.startswith(tuple(new))]


async def test_settings_and_entity_come_and_go_with_the_sensors(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    flow = hass.config_entries.options
    registry = er.async_get(hass)
    flow_id, fields = await _form(hass, entry, "sensors")
    assert fields[-3:] == ["carbon_monoxide_sensors", "gas_sensors", "heat_sensors"]
    await flow.async_configure(flow_id, _later(Kind.GAS))
    await hass.async_block_till_done()
    assert _state(hass, Kind.GAS) == "off"
    expected = {
        "alarms": ["gas_end", "gas_max_duration"],
        "push": ["gas_recipients", "gas_acknowledgers"],
        "siren": ["gas_siren_duration", "gas_siren", "gas_script"],
        "texts": ["gas_title", "gas_message"],
    }
    for step, names in expected.items():
        _, fields = await _form(hass, entry, step)
        assert [field for field in fields if field.startswith("gas")] == names
        assert not [field for field in fields if field.startswith(("heat", "carbon"))]

    # The sensor is taken out: the entity goes, the settings wait for the next one.
    flow_id, fields = await _form(hass, entry, "push")
    device_id = phones["a"].device_id
    await flow.async_configure(
        flow_id, {"gas_recipients": [device_id], "confirmation": False, "confirmation_timeout": 60}
    )
    await hass.async_block_till_done()
    flow_id, _ = await _form(hass, entry, "sensors")
    await flow.async_configure(flow_id, {"gas_sensors": []})
    await hass.async_block_till_done()
    assert registry.async_get_entity_id("binary_sensor", DOMAIN, "alarm_gas_alarm") is None
    flow_id, fields = await _form(hass, entry, "push")
    await flow.async_configure(flow_id, {"confirmation": True, "confirmation_timeout": 60})
    await hass.async_block_till_done()
    assert entry.options["gas_recipients"] == [device_id]
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["entry"]["options"]["gas_recipients"] == 1


async def test_missing_detector_is_told_to_the_phones_of_the_kind(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    registry = er.async_get(hass)
    detector = registry.async_get_or_create("binary_sensor", "test", "co")
    hass.states.async_set(detector.entity_id, "off")
    options = make_options(
        house,
        carbon_monoxide_sensors=[detector.id],
        **{RECIPIENTS[Kind.SMOKE]: [phones["b"].device_id]},
    )
    await setup_alarm(hass, options)
    hass.states.async_remove(detector.entity_id)
    registry.async_remove(detector.entity_id)
    await hass.async_block_till_done()
    await later(hass, freezer, 61)
    assert phones["b"].calls[-1].data["title"] == "⚠️ Missing in Home Assistant"
    assert phones["a"].calls == []


def test_hazards_are_everything_but_break_ins() -> None:
    assert set(HAZARDS) == set(Kind) - {Kind.INTRUSION}


@pytest.mark.parametrize("kind", list(Kind))
async def test_after_test_mode_alarms_are_real_again(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
    kind: Kind,
) -> None:
    """An alarm of test mode that nobody acknowledged would swallow them."""
    a = phones["a"]
    phone_options = {f"{k.value}_recipients": [a.device_id] for k in Kind}
    hooks = {f"{k.value}_script": HOOK for k in Kind}
    entry = await setup_alarm(
        hass,
        make_options(house, **_later(*LATER_KINDS), siren=SIREN, **phone_options, **hooks),
    )
    alarm = entry.runtime_data
    await arm_away(hass, freezer)
    triggered = async_capture_events(hass, "house_alarm_triggered")
    ended = async_capture_events(hass, "house_alarm_ended")
    alarm.set_test_mode(True)
    await set_state(hass, SENSORS[kind], "on")
    await set_state(hass, SENSORS[kind], "off")
    assert [e.data["test"] for e in triggered] == [True]
    alarm.set_test_mode(False)
    await hass.async_block_till_done()
    if kind is Kind.SMOKE:
        # Ends on its own once it is clear.
        assert [e.data["reason"] for e in ended] == ["cleared"]
    else:
        assert [e.data["reason"] for e in ended] == ["test_over"]
        assert a.calls[-1].data["message"].startswith("Test mode is over: ")
    assert alarm.house.incidents == {}
    assert alarm.engine.status is Status.ARMED_AWAY
    event = hass.states.get(entity(hass, "event", "alarm"))
    assert event is not None and event.attributes["event_type"] == "ended"

    await set_state(hass, SENSORS[kind], "on")
    assert [e.data["test"] for e in triggered] == [True, False]
    push = a.calls[-1].data
    assert push["title"] == TITLES[kind]
    assert (push["data"]["channel"], push["message"].startswith("TEST")) == ("alarm_stream", False)
    assert len(siren["turn_on"]) == 1
    assert len(siren["script"]) == 2
    assert _state(hass, kind) == "on"


@pytest.mark.parametrize(("off", "alarms"), [(600, 0), (960, 1)])
async def test_an_acknowledged_leak_after_home_assistant_was_off(
    hass: HomeAssistant,
    house: dict[str, str],
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    off: int,
    alarms: int,
) -> None:
    """The sensor is back a minute after the start. What Home Assistant was off counts."""
    entry = await setup_alarm(hass, make_options(house))
    await set_state(hass, WATER, "on")
    entry.runtime_data.acknowledge(None, None)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["state"]["handled"] == {WATER: [None, False]}
    # Nothing happens for hours, then Home Assistant stops.
    await flush_store(entry.runtime_data._store)
    await later(hass, freezer, 5000)
    hass.set_state(CoreState.stopping)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    hass.set_state(CoreState.running)
    stored = deepcopy(hass_storage[STORE_KEY])
    assert dt_util.parse_datetime(stored["data"]["last_heard"]) == dt_util.utcnow()

    assert await hass.config_entries.async_unload(entry.entry_id)
    hass_storage[STORE_KEY] = stored
    await set_state(hass, WATER, "unavailable")
    freezer.tick(off)
    assert await hass.config_entries.async_setup(entry.entry_id)
    triggered = async_capture_events(hass, EVENT_TRIGGERED)
    await later(hass, freezer, 60)
    await set_state(hass, WATER, "on")
    assert [event.data["kind"] for event in triggered] == ["water"] * alarms
    # Clear once: the next leak is a new one either way.
    entry.runtime_data.acknowledge(None, None)
    await set_state(hass, WATER, "off")
    await set_state(hass, WATER, "on")
    assert len(triggered) == alarms + 1
    entry.runtime_data.acknowledge(None, None)
    await set_state(hass, WATER, "off")
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert "last_heard" not in hass_storage[STORE_KEY]["data"]
