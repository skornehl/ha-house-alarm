# House Alarm

[![Marketplace: custom repository](https://img.shields.io/badge/Marketplace-Custom-41BDF5?style=for-the-badge&logo=homeassistant&logoColor=white)](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)
[![Release](https://img.shields.io/github/v/release/skornehl/ha-house-alarm?style=for-the-badge&color=6366F1)](https://github.com/skornehl/ha-house-alarm/releases)
[![Home Assistant 2026.1+](https://img.shields.io/badge/Home%20Assistant-2026.1%2B-18BCF2?style=for-the-badge&logo=homeassistant&logoColor=white)](https://www.home-assistant.io/)
[![Checks](https://img.shields.io/github/actions/workflow/status/skornehl/ha-house-alarm/validate.yml?branch=main&style=for-the-badge&label=checks)](https://github.com/skornehl/ha-house-alarm/actions/workflows/validate.yml)
[![License](https://img.shields.io/github/license/skornehl/ha-house-alarm?style=for-the-badge&color=9333EA)](LICENSE)
![AI assisted](https://img.shields.io/badge/AI-assisted-8B5CF6?style=for-the-badge)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-yellow?style=for-the-badge&logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/skornehl)
[![PayPal](https://img.shields.io/badge/PayPal-support-blue?style=for-the-badge&logo=paypal&logoColor=white)](https://paypal.me/Kornehl)

**English** | [Deutsch](README.de.md)

An alarm system for Home Assistant that is armed by the door lock.

- **Lock the door** and it arms; **unlock it** and it disarms.
- **Someone at home**: a silent alarm (push only). **Nobody at home**: a loud
  alarm (push and siren).
- **Water, smoke, carbon monoxide, gas and heat** are always armed and share
  the push, siren and acknowledge logic.
- The alarm push stays on the phone and comes back when it is swiped away
  (Android). Its **Alarm off** button acknowledges the alarm (siren off, push
  gone) but never disarms the house.

House Alarm works on entities you already have (a lock, persons, door and
window contacts, water, smoke and other detectors, a siren, phones with the
companion app) and adds no hardware of its own.

## Use cases

- The door lock is how everyone arms the house anyway; nobody has to remember
  a panel or a code.
- Someone asleep upstairs should get a push when a window opens at night, not
  a siren. With nobody at home, the siren should go off.
- A water or smoke alarm should reach the right phones, keep coming back until
  someone acts, and run a script (announcements, lights).
- Testing all of this without scaring the neighbours: test mode and test
  alarms.

## How it decides

| Event | Result |
|---|---|
| Door locked | Exit delay, then armed *home* or *away* depending on presence |
| Presence changes while armed | Switches between *home* and *away* |
| Entry route (front door) opens | Entry delay; unlocking within it disarms |
| Door or window opens | Alarm |
| Motion inside | Alarm, only when armed *away* or on *vacation* (see *Sensors per mode*) |
| Door unlocked during an alarm | The alarm stays on; the push says the door was unlocked |
| **Alarm off** on the push | Acknowledged: siren off, push gone, still armed |
| Water, smoke, carbon monoxide, gas or heat detected | Alarm, armed or not |

- Doors and windows that are open when the door is locked are named in a push
  and left out until they close. One that opens during the exit delay and is
  still open at its end is named then. So is a sensor that is added while armed
  and open.
- Presence: someone is at home when a configured person is `home` or an extra
  presence source says so. `unknown` and `unavailable` count as away, so an
  unclear situation gives the loud alarm.
- After **Alarm off** the house stays armed. Whatever is still open stays out
  until it closes, and a push names it if none did before; anything else raises
  a new alarm.
- An alarm raised by hand (action `alarm_control_panel.alarm_trigger`) while the
  house was disarmed leaves it disarmed after **Alarm off**, also behind a locked
  door. Locking the door during the alarm arms it afterwards, as always.
- A water, smoke, carbon monoxide, gas or heat detector that still detects after
  **Alarm off** raises no new alarm until it was clear once, also when it stops
  answering in between, for example during a restart. Only after more than 15
  minutes without an answer does it raise one again: nobody knows then whether
  it is the same leak or fire. The time Home Assistant was off counts. Other
  detectors of the kind raise an alarm at once. **Alarm off** in test mode only
  counts until test mode is over.
- One device raises an alarm once: two sensors of the same water sensor count
  once, and when the same device detects again, only the push may change.
- **Another device during an alarm nobody acknowledged** joins it, and the push
  is sent again. Once the siren time of the alarm is over, the siren, the script
  and `house_alarm_triggered` start again as well: a false alarm in the morning
  does not silence the break-in in the evening. Without a siren the same time
  counts. Not while test mode is on.
- **Coming home to such an alarm**, you have the entry delay as always: the front
  door starts that first, and motion waits with it. If somebody unlocks in that
  time or is at home, the siren stays silent, whatever reports first. Otherwise
  the alarm starts again. A window always starts it again at once, and so does
  motion without the front door.
- As long as somebody is at home or the door is unlocked after that, the front
  door and motion start nothing again. After locking, the exit delay still
  counts, then they can do it again, once per coming home. With *Unlocking needs
  someone at home*, unlocking alone is not enough.
- So press **Alarm off** after a false alarm: unlocking does not end an alarm.
  Otherwise the siren stays silent if a break-in comes through that very window,
  or through the front door while somebody is at home.
- A lock that is briefly unavailable or jammed neither arms nor disarms: only
  a change between locked and unlocked counts.

### Night and vacation

The lock and presence only choose between *home* and *away*. *Night* and
*vacation* are armed on the panel or by an automation with the actions
`alarm_control_panel.alarm_arm_night` and `alarm_arm_vacation`.

| Mode | Like | Difference |
|---|---|---|
| Night | *home*: delays, siren switch, texts | Its own choice of sensors |
| Vacation | *away*: delays, siren switch, texts, *Unlocking needs someone at home* | Its own choice of sensors |

- They stay until the door is unlocked or the panel disarms: presence and the
  home window do not change them. Locking the door again arms *home* or *away*.

### Sensors per mode

Every door, window and motion sensor can be left out in some modes, for
example the bedroom window at home and at night. Without a setting, doors and
windows count in every mode, motion only *away* and on *vacation*.

- A sensor that does not count raises no alarm, is not named when arming and is
  not reported as a fault.
- When the mode changes (the last person leaves with the door locked) and a
  sensor starts to count that is already open, it is left out until it closes.
  A push names it, like when arming. Not for sensors that go off on their own:
  device class motion, moving, occupancy, presence, sound or vibration.

### Confirmation by several sensors (optional)

The sensors of a group only raise a break-in alarm when several of them detect
within a time, for example two motion sensors within a minute.

- One alone raises no alarm and sends no push. It is listed under *Activity*
  (event entity, type `unconfirmed`), fires `house_alarm_unconfirmed` and stays
  out until it closes. Nothing on the phone tells that.
- Detections further apart than the time never confirm each other, also when
  both windows are still open.
- Devices count, not entities: two contacts of one window count once.
- If too few sensors of a group can detect, those that are left are enough:
  a sensor that does not count in the mode, was open when arming (the push
  names it) or does not answer cannot confirm.
- Entry route and motion confirm each other with the entry delay; with a door
  or window in it the alarm goes off at once.
- Once an alarm is on, sensors of a group join it without confirmation. They
  start the siren again only when several confirm it.
- Only for doors, windows and motion, never for water, smoke and the other
  detectors.

### Sensors that stop answering (optional)

Normally a sensor that does not answer is a fault: a push, no alarm. Sensors
picked for **Alarm when they stop answering** raise a break-in alarm instead,
after the same time, when they go away while armed.

- The push says that the sensor stopped answering. Its text is built in, also
  when the break-in text was changed.
- Still only a fault: after a restart or reload of Home Assistant, House Alarm
  or the sensor's integration, when the sensor was already gone or open when
  arming, and alone in a confirmation group.

### Home window (optional)

With **Armed at home from** and **Armed at home until** set, for example 22:00
to 06:00, the house is only armed *home* within that time. Nobody at home: the
lock alone decides, at any time.

| Event | Result |
|---|---|
| Door locked, someone at home, outside the window | Not armed: *standby* (status sensor), the panel shows disarmed |
| Window starts, door locked, someone at home | Home exit delay, then armed *home* |
| Window ends | Armed *home* is disarmed without a push. Not when armed by the panel or an action, not during an alarm |
| Standby and nobody at home any more (locked from outside, phone was still on the Wi-Fi) | Away exit delay, then armed *away* |
| Armed *away*, someone comes home, outside the window | Standby. With **Unlocking needs someone at home**, presence alone does not disarm: armed *home* until unlocked, as without a window |
| Restart over a window start or end | Caught up at the start, like the delays |

The times are local times and follow summer and winter time. An alarm that is
acknowledged after the window ended leaves the house in standby. Test mode is
not affected by the window.

### Locking the door (optional)

House Alarm can have the lock lock the door. There are two switches for it, both
off by default:

| Option | What it does |
|---|---|
| Lock the door when arming | Armed by hand (panel, card, action or MQTT), in any mode: the lock locks at the end of the exit delay |
| Lock the door at the start time | The home window starts, someone is at home and the door is not locked: the lock locks, and that arms *home* as always. Armed by hand already, it only locks |

- It is told once, and only when it says `unlocked`. House Alarm never unlocks.
  One that is moving at that moment (latch, unlocking, locking) is told once it
  says `unlocked`, within 30 seconds.
- Its `locked` arms nothing, also when somebody disarmed while it was still
  turning. That holds for 2 minutes, or until it goes from `locking` back to
  `unlocked`; after that, locking counts like a key.
- Not while a sensor of the entry route is open, whichever door that is. Closing
  the door afterwards does not lock it. Without such a sensor, House Alarm does
  not know whether the door is open, and has it locked.
- If the door is open or the lock is jammed, does not answer, reports an error or
  does not say `locked` within 30 seconds, one push says so, and
  `house_alarm_not_locked` is fired. Nothing is tried again. Armed by hand, the
  house stays armed; at the start time it stays as it was.
- If the lock says `unlocked` again in these 30 seconds, that disarms like any
  unlocking, and a push says so as well: it may have been the lock itself.
- Behind a door that is not locked, unlocking cannot disarm, and opening the door
  starts the entry delay or the alarm. Disarm on the panel or the card then.
- Never after a restart or a reload, not even when the exit delay was still
  running or the window has just started. A push says so for the exit delay.
- Not when an armed house changes its mode, not after **Alarm off**, and not when
  a further partition is armed on its own panel.
- **The door is also locked in test mode:** that is no alarm.
- House Alarm keeps no code for the lock. If yours needs one, set it as the
  *default code* of the lock in Home Assistant.
- Whoever is outside at that moment needs a key.

### Partitions (optional)

A part of the property with a panel of its own, for example the garage, a shed
or a flat. Without one nothing changes: House Alarm is the **main partition**
then, with the door lock, presence and all detectors.

Every further partition has its own doors, windows and motion sensors and is
armed in one of two ways:

| Arming | What happens |
|---|---|
| Together with the house | Locking the door, the main panel, presence and the home window arm and disarm it too, with its own delays. Its own panel can still disarm or arm it alone |
| Only by hand or by an automation | Only its own panel. The door, presence and the home window have no say |

- **Break-in alarms are per partition**: an alarm in the garage has its own
  push, and **Alarm off** there leaves one in the house alone. Other partitions
  stay armed as they are.
- **Water, smoke and the other detectors, the siren, scripts, test mode and
  the code belong to the whole house.** The siren stops once no partition
  needs it any more.
- When the house arms *away*, the push names every partition armed by hand
  that is still off. It is not armed.
- **Unlocking needs someone at home** concerns the main partition only: it
  alone has the entry delay and the alarm for the door. A partition that
  follows stays armed until someone is at home or the main panel is disarmed.
- Everything told when arming comes in one push per phone, also for several
  partitions.

## Supported devices

Anything Home Assistant shows as one of these:

| Role | Entities |
|---|---|
| Door lock | `lock` (`locked`, `unlocked`, `open`, `jammed`) |
| Presence | `person`; extra sources: `device_tracker`, `binary_sensor`, the companion app's Wi-Fi sensor |
| Doors, windows, motion | `binary_sensor` |
| Water | `binary_sensor` with device class `moisture` or `safety` |
| Smoke | `binary_sensor` with device class `smoke` |
| Carbon monoxide, gas, heat | `binary_sensor` with device class `carbon_monoxide`, `gas`, `heat` |
| Siren | `siren` (tone, duration and volume are used when it supports them) |
| Phones | Devices of the **Mobile App** integration (Home Assistant companion app, Android or iOS) |

## Installation

1. Add the repository and install **House Alarm**:
   - **Home Assistant 2026.11 and later (Marketplace):** **Settings →
     Marketplace → Add from link**, enter `skornehl/ha-house-alarm`, select
     **Add**, then open the repository and select **Install**. Repositories
     added from a link need a GitHub connection, also for finding updates.
   - **Before 2026.11 (HACS):** add
     `https://github.com/skornehl/ha-house-alarm` as a custom repository
     (category *Integration*) and install it.
2. Restart Home Assistant if it asks for it (always with HACS).
3. **Settings → Devices & services → Add integration → House Alarm.**

Home Assistant 2026.1 or newer. One House Alarm per Home Assistant.

### Setup

| Field | Meaning |
|---|---|
| Door lock | Locked means armed, unlocked means disarmed |
| Persons | If one of them is at home, the alarm is silent |
| Entry route | Usually the front door; opening it starts the entry delay |
| Doors and windows | Raise the alarm at once |

Everything else is in the settings. To change these four later, use them or
**⋮ → Reconfigure**.

## Configuration

**Settings → Devices & services → House Alarm → Configure** (the gear) opens the
settings page, for administrators only. Saving a change reloads the integration;
its state is kept.

The tables below use the names of the dialog that the gear opened before. The
page has the same options, some with shorter names.

### Settings page

- *Overview* says what to look at before test mode ends: phones, the siren and
  sensors that do not answer. Ending test mode asks first, and warns when an
  alarm is on or a detector reports.
- *Sensors*, *Alarms*, *Arming* and *More* have all options. Nothing is stored
  before **Save**, and then only what was changed. What is not saved yet is still
  there when you leave the page and come back, until the browser reloads.
- When somebody else saved in the meantime, nothing is overwritten: the page says
  so, keeps your changes and shows what both of you changed.
- A sensor that is missing in Home Assistant is marked, and stays until you
  remove it.
- *Partitions & users* adds, changes and deletes them. Each has a card with a
  **Save** of its own. Deleting asks first and says what goes with it.
- A code is hidden while you type it and is never shown again. What you typed is
  forgotten when it is saved, the card is folded or you go somewhere else.
- **⋮ → Reconfigure** has a switch, *The gear opens the settings page*. Switched
  off, the gear opens the dialog with its menu, as before. It also does when the
  page could not be set up.

### Lock, presence and delays

| Option | Default | Meaning |
|---|---|---|
| Door lock, persons | – | As in the setup |
| More presence sources | – | Also count as someone at home: a device tracker at `home`, a binary sensor that is `on`, or a companion app Wi-Fi sensor on one of the home Wi-Fi names. A router tracker attached to a person already works without this |
| Home Wi-Fi names | – | For Wi-Fi sensors among the presence sources |
| Exit delay (someone / nobody at home) | 0 s / 30 s | After locking, before it is armed |
| Entry delay (someone / nobody at home) | 0 s / 30 s | How long the entry route may be open |
| Unlocking needs someone at home | off | When nobody is at home, unlocking only starts the entry delay, or keeps the one the door started; it disarms once someone is at home or with the code. Guards against unlocking from inside after breaking in, at the cost of an alarm when someone comes home whose phone is not seen |
| Lock the door when arming | off | See *Locking the door (optional)* |
| Armed at home from / until | – | Home window, see *How it decides*. Both or neither; empty arms at every locking as before |
| Lock the door at the start time | off | Only with the two times, see *Locking the door (optional)* |

### Sensors

Entry route, doors and windows, inside (motion), water, smoke, carbon
monoxide, gas and heat. A sensor can be in one list only.

### Sensors per mode

On the settings page, every sensor has a button per mode. The dialog has four
lists: the sensors that do **not** count when armed at home, at night, away and
on vacation. A sensor that is added later counts as usual for its list
(*Inside* only away and on vacation).

### Confirmation by several sensors

Up to three groups: the sensors, how many devices have to detect (2 or more)
and within how many seconds. A sensor can be in one group only.

### Carbon monoxide, gas and heat

Each is a kind of its own, because what to do differs: carbon monoxide means
out into fresh air, gas means no flames and no switches, heat may be a fire.
So each has its own text, script, phones, siren and end.

- Their settings and the binary sensor only show up once a sensor is picked.
- **No phones picked** for them: the phones for smoke alarms are used, and who
  may acknowledge there; without those the ones for break-in alarms. The same
  when the picked phones no longer exist. If there is none at all, a repair
  issue says so.
- Only the button ends them, unless the settings say otherwise. Siren on, 900 s.
- A script for gas alarms should not switch anything, not even a light.
- Once no sensor of a kind is picked any more, its binary sensor is removed;
  its settings are kept for the next one.

### Alarms, faults and test mode

| Option | Default | Meaning |
|---|---|---|
| Water alarm ends | only with the button | Or also on its own when no sensor detects any more |
| Smoke alarm ends | also on its own | Or only with the button |
| Carbon monoxide, gas, heat alarm ends | only with the button | Or also on its own |
| Lasts at most | 15 min | For alarms that also end on their own |
| Report a sensor that does not answer after | 5 min | Short outages are not reported |
| Alarm when they stop answering | – | Doors, windows and motion sensors that raise an alarm instead of a fault (see *How it decides*) |
| Test mode switches itself off after | 60 min | 0 keeps it on until it is switched off (see *Test mode*) |

A detector that stops answering after it detected counts as detecting until it
reports clear again: one that burnt or lost its hub does not end the alarm.

### Push notifications

| Option | Default | Meaning |
|---|---|---|
| Phones per kind | – | Who gets break-in, water, smoke and the other alarms |
| May acknowledge, per kind | every phone that gets it | Who may press **Alarm off** |
| Critical pushes on iPhones, per kind | none | The push sounds at full volume even when the iPhone is muted or in a focus: when the alarm starts and when it starts again, not for a change in between. Never in test mode or for a test alarm. iOS has to allow critical alerts for the app |
| Delivery receipts (Android) | off | A push without a receipt is sent again, at most twice |
| Send again without a receipt after | 60 s | |

### Siren and scripts

| Option | Default | Meaning |
|---|---|---|
| Siren, tone, volume | – | Tone and volume only if the siren supports them |
| Duration per kind | 180 s break-in and water, 900 s the others | A siren without a duration is turned off by House Alarm, also after a restart. Until it reports off, House Alarm tries again, with longer pauses, and once more when it answers again |
| Siren per kind | on | For break-in alarms, the siren switches decide per mode |
| Script per kind | – | Started when the alarm goes off (see *Hook scripts*) |

With several alarms the siren runs until the time of the last one is over.
Another device can start it again after that (see *How it decides*). A test alarm
leaves a siren alone that sounds for a real alarm.

### Partitions

On the settings page under *Partitions & users*, or with **Settings → Devices &
services → House Alarm → Add partition**, then **⋮ → Change partition** for the
rest.

| Section | Meaning |
|---|---|
| Name, arming and sensors | Entry route, doors and windows, inside (motion). At least one; a sensor can be in one partition only |
| Delays and outages | As for the house; the time until a sensor counts as not answering is the one of the house |
| Sensors per mode, Confirmation by several sensors | As for the house, with the sensors of the partition |
| Phones | Who gets its break-in alarms and may acknowledge them. Empty, or when none of them exists any more: the ones of the house |

- To move a sensor, pick it where it is to go: the settings page says where it
  is now and moves it in one step, with its modes. The dialog cannot, so take it
  out of the other partition there first.
- Moving a sensor raises no alarm, armed or not; when it is open, it is left out
  until it closes and a push names it. An entry delay it already started goes
  on: disarm first. The last sensor of a partition cannot move: delete the
  partition instead.
- A new partition that follows arms at once when the house is armed.
- Deleting a partition ends its alarm and removes its device, its entities and
  its state. The rest of the house goes on.

### Push texts

Title and text per kind (break-in with someone / nobody at home, water,
smoke and the other detectors). Placeholders: `{room}`, `{sensor}`, `{time}`,
`{people}`, `{partition}`, each on its own; anything else in curly brackets is
refused when saving. A text left as it is follows the built-in one in the
language of Home Assistant (see *Languages*). A changed break-in text is used in
every partition; the built-in one leaves out the door of the house in further
partitions.

`{room}` is the area of the sensor, else the one of its device. `{sensor}` is
the device name, else the entity name.

### Users and codes

Optional. Everybody can have a code of their own: on the settings page under
*Partitions & users*, or with **Settings → Devices & services → House Alarm → Add
user.** With at least one user, disarming on a panel and the acknowledge action
need a code. Locking and unlocking the door and the push button do not.

| Field | Default | Meaning |
|---|---|---|
| Name | – | Shown on the panel (`changed_by`) and in events (`by`) |
| Code | – | 4 characters or more. Two users cannot have the same one. The panels show a keypad when all codes are digits |
| Code works | on | Off: the code counts as wrong, the user stays |
| May | everything | Arm, disarm, acknowledge alarms |
| In these partitions | all | Who may disarm the main partition also disarms the ones armed together with it. Water, smoke and the other detectors belong to the main partition |

| Option (*More*, in the dialog *Code*) | Default | Meaning |
|---|---|---|
| Arming on a panel needs a code | off | Only users who may arm can then do it, automations included. Locking the door needs none |

- **After 3 wrong codes every code is locked** for a minute, on all panels and
  for the action, and the break-in phones get a push. Every further lock in a
  row doubles the time, up to an hour. A day without a lock starts again at a
  minute. The lock survives restarts.
- **Only the code of a user without limits sets the counter back to zero.**
  Somebody with a limited code could otherwise enter it in between and guess
  the others without end. So wrong entries add up until then, over days and
  from everybody.
- When all users are switched off, a code is still needed and none works: use
  the door, or switch one on. Only deleting the last user ends the codes.
- A user who is limited to a partition that was deleted can do nothing any
  more; a repair issue says so.
- Codes are stored as salted PBKDF2 hashes, never as they are.

The one code that older versions had becomes the first user, **House code**, by
itself.

### MQTT (optional)

For keypads and other systems. Off by default; it needs the MQTT integration.
Each partition has its topic: the one of the settings for the main partition
(default `house_alarm`), with a level of its own below it for every further
partition. That level is set once from its name and stays when it is renamed.

| Topic | What |
|---|---|
| `<topic>/state` | The state of the panel, retained: `disarmed`, `arming`, `armed_home`, `armed_night`, `armed_away`, `armed_vacation`, `pending`, `triggered` |
| `<topic>/command` | `ARM_HOME`, `ARM_NIGHT`, `ARM_AWAY`, `ARM_VACATION`, `DISARM`, `ACKNOWLEDGE`, as text or as JSON: `{"command": "DISARM", "code": "1234"}` |
| `<topic>/command/result` | The answer, for example `{"command": "DISARM", "result": "invalid_code"}`. Results: `ok`, `code_required`, `invalid_code`, `code_locked`, `not_allowed`, `no_codes`, `not_now` (arming during an entry delay or an alarm), `not_loaded` (House Alarm was just reloaded: send it again), `unknown_command` |

- **Disarming and acknowledging always need a code** here, also without
  *Arming on a panel needs a code*. Without users they are refused (`no_codes`).
- Arming needs a code only if that option asks for one. Without it, anybody
  who may send to the broker can arm.
- **Another mode while armed counts as disarming:** home leaves the motion
  sensors out. So `ARM_*` on a partition that is not disarmed needs a code that
  may disarm, and on the main partition also when one that follows it is armed.
- The codes count for the same lock as on the panels.
- **Never send a command retained.** A running House Alarm gets it like any
  other and carries it out once, but the broker keeps it, code and all, for
  everybody who subscribes to the topic. House Alarm clears the command topic
  after every command, so it is gone afterwards; one that arrives later as
  retained, for example at a connection, is ignored and cleared. An empty
  message on the command topic is ignored.
- Nothing sent names a person or repeats a code, also not a command that was
  not understood.
- After every connection, also after a restart of the broker, the states are
  sent again. A topic that is no longer used, or the state when it is switched
  off, is cleared. So is everything when House Alarm is removed.
- ACKNOWLEDGE on a topic acknowledges the alarms of that partition. Water,
  smoke and the other detectors belong to the main partition.

### Languages

House Alarm speaks English and German.

| What | Language |
|---|---|
| Pushes, names of the entities | The one of Home Assistant, set in its system settings, for everybody |
| Settings page, forms, states, messages, the card | The one in the profile of each user |

Pushes, the card and the settings page look up each text on its own: for `pt-BR`
there, then in `pt`, then in English. So a push never fails for a text that is missing or
wrong; the log names it. For the rest, Home Assistant goes straight to English.

**Adding a language** takes one file and no code: copy `translations/en.json` in
`custom_components/house_alarm` to the code of the language in Home Assistant,
for example `fr.json`, and translate the texts in it. Names in curly brackets
such as `{room}` stay as they are. The section `common` at the end has the texts
of the pushes, with `card_` in front those of the card, and with `page_` those of
the settings page. The file has to be valid JSON: with a broken one, Home
Assistant does not load House Alarm at all. A test checks that, and that nothing
is missing.

The alarm texts tell people what to do in an emergency. Please have somebody
check them whose language it is. A language nobody has checked is marked so here.

## Test mode

Alarms in test mode do not use the siren, their pushes are marked as test and
`house_alarm_triggered` has `test: true`. Hook scripts still run. A repair
issue shows that test mode is on.

While test mode is on, every push of House Alarm is quiet: no sound and no
vibration, on Android through a channel of its own (**House Alarm Test**,
importance low), on iOS as a passive push without sound. The pushes stay on
the phone with their **Alarm off** button. Real alarms keep the loud alarm
channel, and with test mode off a **Test alarm** is loud too, so the real way
can be tried.

It switches itself off after the configured time. With **Test mode switches
itself off after** set to 0 it stays on, also across restarts, until it is
switched off. Changing the duration while it is on: 0 keeps it on, a time ends
it that long after the change.

When test mode is over, so are the alarms raised in it: their pushes go away,
and a partition in a break-in alarm is armed again. If the door was unlocked
meanwhile, that counts now. Whatever still detects raises a real alarm.
**Test alarms** are not affected.

To run House Alarm next to existing alarm automations for a while:

1. Set the duration to 0 and switch **Test mode** on.
2. Pick only your own phone for every kind and leave the scripts empty.
3. Compare its pushes with those of the old automations; try **Test alarm**.
4. When it is right, switch the old automations off, pick the phones, the
   siren and the scripts, and end test mode on the *Overview* of the settings page.

## Dashboard card

House Alarm brings its own card. In a browser it loads by itself: edit a
dashboard, **Add card → By card → House Alarm**. It shows

- the status, who armed or disarmed it, and while a delay runs, the time left,
- the open doors and windows,
- buttons to arm and disarm, and **Alarm off** while an alarm is on (no arming
  during a break-in alarm),
- every partition as a tab, once there is one. The alarm is shown where it is.

If a user has a code, the card asks for it: with a keypad when all codes are
digits, else with a text field. It shows only that a code was entered, never
the code or its length, and forgets it after every try, when you leave the
page, and after 30 seconds.

| Option | Default | Meaning |
|---|---|---|
| Panel of the house | found by itself | Which partition comes first |
| Title | the name of the device | |
| Show partitions | on | Off: only the one that comes first |
| Show open doors and windows | on | |

### The card in the Companion App

The app does not load the card by itself; it would show a "Configuration
error" instead. Add it once as a dashboard resource:

1. **Settings → Dashboards → ⋮ → Resources → Add resource**
2. URL `/house_alarm_static/house-alarm-card.js`, type **JavaScript module**.

At every start House Alarm puts the current version of the card at the end of
that URL (`?v=...`), so the app does not keep an old card. Resources written in
YAML stay as they are: change the number there after an update.

## Entities

The device **House Alarm**:

| Entity | What it does |
|---|---|
| Alarm control panel | `disarmed`, `arming`, `armed_home`, `armed_night`, `armed_away`, `armed_vacation`, `pending`, `triggered`; arm home/night/away/vacation, disarm, trigger. Attributes: `changed_by`, the user whose code armed or disarmed it last, nobody for the door; `delay` (`exit` or `entry`) and `delay_ends` while a delay runs; `alarms`, the kinds of alarm in this partition |
| Status | Like the panel plus `acknowledged` (armed again after **Alarm off**) and `standby` (door locked, someone at home outside the home window) |
| Last trigger, Last alarm | Room and name of the sensor, and when |
| Alarm, Intrusion alarm, Water alarm, Smoke alarm | On while such an alarm is active (test alarms included) |
| Carbon monoxide alarm, Gas alarm, Heat alarm | The same, only with such a sensor picked |
| Open doors and windows | On while one is open; attribute `sensors` |
| Siren when someone / nobody is at home | Whether a break-in alarm uses the siren in that mode (default off / on); also for night / vacation |
| Test mode | No siren, pushes marked as test; switches itself off unless its duration is 0 |
| Test alarm | A test break-in alarm without siren |
| Alarm (event) | `intrusion`, `water`, `smoke`, `carbon_monoxide`, `gas`, `heat`, `unconfirmed`, `test`, `acknowledged`, `ended` |

Every further partition is a device of its own with a panel, *Status*, *Last
trigger*, *Last alarm*, *Intrusion alarm*, *Open doors and windows* and the two
siren switches. *Alarm* and *Intrusion alarm* of **House Alarm** are on for an
alarm in any partition, its other entities show the main partition.

Home Assistant forms entity IDs from the names in its own language when the
entities are created: the smoke alarm is `binary_sensor.house_alarm_smoke_alarm`
in English and `binary_sensor.alarmanlage_rauchalarm` in German. This README,
its examples included, names the English ones; yours are on the page of the
device. They stay when the language, a name or House Alarm itself changes.

## Actions

| Action | Fields | What it does |
|---|---|---|
| `house_alarm.acknowledge` | `code` (if there are users), `panel` | Acknowledges every active alarm the code may acknowledge, or with the `panel` of a partition only its own |
| `house_alarm.test_alarm` | `kind`: `intrusion_home`, `intrusion_away`, `water`, `smoke`, `carbon_monoxide`, `gas`, `heat`; `siren` (default off); `panel` | A test alarm (a break-in in the partition of `panel`): push marked as test, hook script, and with `siren` 15 s of siren. The alarm state does not change |

## Events

| Event | Data |
|---|---|
| `house_alarm_triggered` | `incident`, `kind`, `mode`, `test`, `manual`, `repeated`, `entity_id`, `sensor`, `room`, `sensors`, `unavailable` (those of `sensors` that stopped answering), `people`, `started` |
| `house_alarm_acknowledged` | `incident`, `kind`, `by`, `user_id`, `device_id` |
| `house_alarm_ended` | `incident`, `kind`, `reason` (`disarmed`, `cleared`, `timeout`, `test_over`), `by` (the user whose code disarmed), `still_active` |
| `house_alarm_open_sensors` | `open`, `unavailable` (when arming, at the end of the exit delay what was opened since, and when a change of the mode makes open sensors count) |
| `house_alarm_fault` | `entity_id`, `reason` (`unavailable`, `jammed`) |
| `house_alarm_unconfirmed` | `entity_id`, `sensor`, `room`, `mode`, `reason` (`open`, `unavailable`) |
| `house_alarm_not_locked` | `entity_id` (the lock), `reason` (`door_open`, `jammed`, `unavailable`, `failed`, `timeout`, `unlocked_again`, `restarted`), `open` (the open sensors), `armed` |

Every event and hook script also has `partition_id` (`main`, or a fixed key for
a further partition) and `partition` (its name; the main partition has the one of
the device).

`mode` is `home`, `night`, `away` or `vacation` (break-in alarms only).
`repeated` is true when another device starts an alarm again (see *How it
decides*). `incident` and `started` are those of the alarm then, `entity_id`,
`sensor` and `room` those of the device that detects now.
`house_alarm_fault` also has the `reason` `missing`, see *When an entity is
deleted*.

`house_alarm_triggered` comes for every kind, **gas too**. When gas leaks,
nothing should be switched, not even a light: a spark is enough. An automation
that switches something has to leave gas out (see *Examples*).

### Hook scripts

The script of the alarm's kind is started with the data of
`house_alarm_triggered` as variables, and again when another device starts the
alarm again (`repeated`). It should stop when the alarm's binary sensor turns
off. Use a script of its own for gas alarms, one that switches
nothing.

## Examples

Both ask the panel which alarms are on. Put in the entity ID of your panel if it
differs (see *Entities*).

A smoke hook that announces until the alarm is over:

```yaml
script:
  smoke_hook:
    mode: single
    sequence:
      - repeat:
          sequence:
            - action: tts.speak
              target:
                entity_id: tts.example
              data:
                media_player_entity_id: media_player.example
                message: "Smoke in {{ room or 'the house' }}! Please leave the house."
            - delay: 30
          until:
            - condition: template
              value_template: >-
                {{ 'smoke' not in (state_attr('alarm_control_panel.house_alarm', 'alarms') or []) }}
```

Turn on the lights on any real alarm, but never when gas leaks: a light switch
can make the spark that ignites it. The condition leaves out the gas alarm and
every other alarm while a gas alarm is on.

```yaml
automation:
  - alias: Lights on at an alarm
    triggers:
      - trigger: event
        event_type: house_alarm_triggered
        event_data:
          test: false
    conditions:
      - condition: template
        value_template: >-
          {{ trigger.event.data.kind != 'gas'
             and 'gas' not in state_attr('alarm_control_panel.house_alarm', 'alarms') }}
    actions:
      - action: light.turn_on
        target:
          entity_id: all
```

## How data updates

Nothing is polled. House Alarm follows the state changes of the configured
entities once Home Assistant has started, and wakes itself up for its delays.
Its state (armed, active alarms) survives restarts. What changed while Home
Assistant was down is taken in the milder order: unlocking and coming home
before the sensors, locking and leaving after them. So coming home through
the door does not raise an alarm, and windows left open when locking are left
out as usual.

Renaming an entity is fine: entities are stored by their registry ID.
Phones are stored by their device ID. Newer versions of Home Assistant split up
devices that several integrations share, which gives such a phone another ID;
House Alarm takes it over at the next start.

### When an entity is deleted

Deleting a device, or moving it to another integration, takes its entities out
of Home Assistant, and House Alarm cannot follow them any more. Without the
lock, locking no longer arms and unlocking no longer disarms.

- A repair issue names what is missing until it is picked again in the settings.
- One push, a minute after the last deletion: water, smoke and the other
  detectors to the phones of their kind, the lock, the other sensors, persons,
  presence sources and the siren to the ones of break-in alarms. It comes again
  only when something new is missing, and then names everything. A missing
  script is in the repair issue and the log only.
- Until then a missing person counts as away, and a missing sensor as not
  answering: it raises no alarm and is named when arming.
- `house_alarm_fault` with the reason `missing` and a warning in the log.
- A new entity with the old entity ID is not the same one: pick it again. The
  same entity that comes back is followed again by itself.
- Entities without a registry entry may be late after a start. They get the
  time of *Report a sensor that does not answer after*.

## Security notes

- **Alarm off only acknowledges.** A lost or unlocked phone can stop the siren
  but not disarm the house; the next sensor raises a new alarm.
- The button carries a token of the active alarm. Old buttons do nothing, and
  only phones allowed for that kind can use it. Which phone it is the app says
  itself, so its user has to fit as well. Phones of the same user cannot be told
  apart for sure.
- Swiping the push away is not acknowledging: the push comes back, at most every
  2 seconds.
- A short code of digits only slows somebody down who can read the files of
  Home Assistant. Against guessing on a panel there is the lock.
- Names of users are visible to everybody who can open Home Assistant, on the
  panel and in events. They are not in logs, repair issues or diagnostics.
- Codes sent over MQTT cross the network as they are: use a broker with a
  password, and TLS if the keypad is not in your own network. With debug logging
  switched on for MQTT, its log shows every message, codes included.
- House Alarm never logs or stores a code as it is. But Home Assistant puts the
  data of every action on its event bus and into its database, for any alarm
  panel, with the code that was entered. To keep codes out of the database,
  exclude `call_service` under `event_types` in the settings of the recorder.
  *Activity* then no longer shows which action was behind a change.
- The settings page and its commands are for administrators. They get neither the
  codes nor their hashes; a new code is sent the way the dialog sends it.
- A **default code** in the panel's entity settings would let anyone disarm
  without a code. House Alarm raises a repair issue when one is set.
- **Test mode** and the siren switches need no code, also while armed: anybody
  who can open Home Assistant can switch them. Test mode makes every alarm quiet
  and without siren, smoke, gas and water too.

## Known limitations

- Delivery receipts work on Android only; iPhones send none.
- On iPhones an alarm push is time-sensitive: it gets through a focus, but not
  through the silent switch, and it does not come back when it is swiped away.
  *Critical pushes on iPhones* sound then, too. They follow the documentation and
  the code of the app; nobody has tried them on a real iPhone yet. iOS replaces no
  critical push: an older one of the same alarm can stay after **Alarm off**.
  The alarm channel, staying on the phone and coming back are Android only.
- Home Assistant only logs failed cloud pushes (timeouts, rate limits). House
  Alarm notices them only with delivery receipts.
- Locks that do not report who unlocked cannot tell the inside knob from a key.
  Someone who gets in without a sensor (a window without a contact) can unlock
  from inside; *Unlocking needs someone at home* narrows this.
- The retained state on the broker stays as it was while Home Assistant or
  House Alarm is not running, and after going back to a version without MQTT.
- Further partitions are for doors, windows and motion only, and only the main
  one has a door lock. There is no panel that arms all of them.
- After going back to a version without partitions, **further partitions are
  not watched any more, and nothing says so**. The house itself
  goes on. With this version again they are back.
- Older versions know one code only. After going back to one, the code of one
  user opens everything there: of one without limits, else of the first who may
  disarm, else of the first one. That can be a user who is limited or, when all
  are switched off, one who is switched off: without it, no code would be
  needed at all. With this version again everything is as before.
- Night and vacation have no delays, texts or siren switch of their own.
- House Alarm cannot tell a jammed or stolen sensor from a hub that fails: with
  **Alarm when they stop answering** a hub outage longer than the fault delay
  raises an alarm. An outage that started before a restart is only a fault.
- House Alarm passes on what detectors report. It does not replace their own
  sounder: without power, network or Home Assistant only that one is left.
- A detector for smoke and heat in one device raises two alarms when both of
  its sensors are picked: pick smoke only. Smoke and carbon monoxide are two
  alarms on purpose.
- One siren. One House Alarm per Home Assistant.
- Pushes are in one language for all phones, the one of Home Assistant. Where
  House Alarm does not have it, they are in English.

## Troubleshooting

| Problem | Check |
|---|---|
| No push | The phone is a Mobile App device and is picked for that kind. Its notify action `notify.mobile_app_<name>` must exist. Failed calls are logged |
| **Alarm off** does nothing | The log says why: an alarm that is over, a phone that may not acknowledge that kind, or an event that did not come from a phone |
| A sensor or the lock does not answer | After the fault delay (a jammed lock at once): a warning in the log, a push and `house_alarm_fault`; an info line when it is back. The alarm keeps working |
| Push "The door is not locked" | It says why. For an error of the lock, the log has its message, for example that it needs a code (see *Locking the door (optional)*) |
| Push "Missing in Home Assistant", repair issue "misses entities" | Pick the entity again in the settings, for example after moving a device to another integration (see *When an entity is deleted*) |
| The settings page does not load | Switch off *The gear opens the settings page* under **⋮ → Reconfigure**: the gear opens the dialog again. When the page could not be set up, the log says why |
| Siren silent | Test mode is off and the siren switch of the mode is on. A tone the siren rejects is left out (see the log) |
| Repair issue "reaches no phone" | Pick phones for carbon monoxide, gas or heat, or for smoke; for a partition, phones for break-in alarms. For break-in, water and smoke it comes when the picked phones are all gone, for example replaced |
| "The code was wrong too often" with the right code | Every code is locked for a while after 3 wrong ones, see *Users and codes* |
| "This code may not do that" | The user may not do it, or not in this partition |
| Repair issue "A code of House Alarm opens nothing" | The partitions of a user were deleted: pick others, switch the user off, or delete it |
| The card shows "Configuration error" in the app | Add it as a dashboard resource, see *The card in the Companion App* |
| Repair issue "House Alarm misses MQTT" | MQTT is switched on in the settings, but the MQTT integration is not set up |
| A keypad gets `no_codes` | Disarming over MQTT needs a user with a code |
| A command does nothing | Not retained, and on `<topic>/command` of the right partition; the answer is on `<topic>/command/result` |
| "Already in another partition" | A sensor can be in one partition only: take it out of the other one first, or move it on the settings page |
| Anything else | Download the diagnostics (House Alarm → ⋮ → Download diagnostics). They leave out codes, the names of users and partitions, texts, Wi-Fi names, people and phones |

## Removal

**Settings → Devices & services → House Alarm → ⋮ → Delete.** Its stored state
is deleted with it. Then uninstall it in the Marketplace (or in HACS). Scripts
and automations that use its entities or events need to be changed by hand.

## Development

```bash
pip install "pytest-homeassistant-custom-component==0.13.308" mypy==2.4.1
pytest tests --cov=custom_components.house_alarm
mypy
```

The state machine (`engine.py`) and the house above it (`house.py`: lock,
presence, test mode and siren for everything in it) have no Home Assistant
imports and are tested on their own. Tests use made-up entities only. The card
(`www/house-alarm-card.js`) has no build step; its tests in `tests/card` run in
headless Chromium or Chrome and are skipped without one. Every change of it
needs a new `CARD_VERSION`, which a test checks. The same goes for the settings
page: `www/house-alarm-settings.js`, `tests/page` and `PAGE_VERSION`. What can be
set and how it is checked is in `settings.py`, and in `subentries.py` for
partitions and users, for the page and the dialog. Changes to this README belong
in both languages, `README.md` and `README.de.md`; a test compares them.

## License

MIT
