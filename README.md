# House Alarm

An alarm system for Home Assistant that is armed by the door lock.

- **Lock the door** and it arms; **unlock it** and it disarms.
- **Someone at home** (any of the configured persons): a silent alarm, push only.
  **Nobody at home**: a loud alarm, push plus siren.
- **Water and smoke** sensors are always armed and use the same push and siren logic.
- The alarm push is persistent and comes back when it is swiped away. Only its
  "Alarm off" button ends the alarm, and that button only acknowledges: it never
  disarms the house.

> **Status:** work in progress, not released yet. The state machine, the
> entities, push, siren and hooks work; diagnostics and the full docs follow.

## How it decides

| Event | Result |
|---|---|
| Door locked | Exit delay, then armed *home* or *away* depending on presence |
| Presence changes while armed | Switches between *home* and *away* |
| Entry route (front door) opens | Entry delay; unlocking within it disarms |
| Any other sensor opens | Alarm |
| Door unlocked during an alarm | The alarm stays on |
| "Alarm off" on the push | Acknowledged: siren off, push cleared, still armed |

Windows that are open when the door is locked are reported and skipped until
they close.

## Installation

Not released yet. Once it is: add this repository as a custom repository in
HACS (category *Integration*), install **House Alarm** and restart Home
Assistant. Home Assistant 2026.1 or newer.

## Development

```bash
pip install "pytest-homeassistant-custom-component==0.13.308" mypy==2.4.1
pytest tests --cov=custom_components.house_alarm
mypy
```

## License

MIT
