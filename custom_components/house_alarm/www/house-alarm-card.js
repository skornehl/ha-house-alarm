/*
 * House Alarm card: status, arming and disarming, the countdown of a delay,
 * open sensors, acknowledging, and the partitions of the house.
 *
 * Every text that comes from Home Assistant (names of partitions, sensors,
 * users, error messages) is set as text, never as HTML. A code is never shown,
 * not even its length, and is forgotten after every try.
 */
(() => {
  const CARD_VERSION = "2";
  const DOMAIN = "house_alarm";
  // A code that is typed but not used is forgotten after this time.
  const CODE_TIMEOUT = 30000;

  // House Alarm sends the texts in the language of the user, from its file
  // translations/<language>.json. These are for when it does not answer; a test
  // compares them with translations/en.json.
  const ENGLISH = {
    name: "House Alarm",
    description: "Arm, disarm and acknowledge, with the partitions of the house.",
    arm_home: "Home",
    arm_night: "Night",
    arm_away: "Away",
    arm_vacation: "Vacation",
    disarm: "Disarm",
    acknowledge: "Alarm off",
    exit: "Armed in",
    entry: "Alarm in",
    open: "Open",
    by: "By",
    code: "Code",
    code_entered: "Code entered",
    code_empty: "Enter the code",
    clear: "Clear",
    missing: "No House Alarm panel found.",
    alarm: "Alarm",
    intrusion: "break-in",
    water: "water",
    smoke: "smoke",
    carbon_monoxide: "carbon monoxide",
    gas: "gas",
    heat: "heat",
    entity: "Panel of the house",
    title: "Title",
    show_partitions: "Show partitions",
    show_open_sensors: "Show open doors and windows",
  };
  // Without an answer in this time, the card comes in English.
  const TEXTS_TIMEOUT = 3000;
  // Ask again after this time when House Alarm did not answer.
  const TEXTS_RETRY = 60000;

  const ARM_ACTIONS = [
    ["arm_home", "alarm_arm_home", 1],
    ["arm_night", "alarm_arm_night", 4],
    ["arm_away", "alarm_arm_away", 2],
    ["arm_vacation", "alarm_arm_vacation", 32],
  ];

  // By language, for every card on the page.
  const loadedTexts = new Map();
  const requestedTexts = new Map();

  function language(hass) {
    return hass?.locale?.language || hass?.language || "en";
  }

  /** The texts in the language of the user; nothing while they are on their way. */
  function texts(hass) {
    return loadedTexts.get(language(hass));
  }

  /** Have the texts ready. Never fails: without an answer they are English. */
  function loadTexts(hass) {
    const code = language(hass);
    if (!requestedTexts.has(code)) {
      const answer = Promise.resolve()
        .then(() => hass.callWS({ type: `${DOMAIN}/card_texts`, language: code }))
        .then((own) => loadedTexts.set(code, { ...ENGLISH, ...own }))
        .catch(() => setTimeout(() => requestedTexts.delete(code), TEXTS_RETRY));
      const late = new Promise((resolve) => setTimeout(resolve, TEXTS_TIMEOUT));
      requestedTexts.set(
        code,
        Promise.race([answer, late]).then(() => {
          if (!loadedTexts.has(code)) loadedTexts.set(code, ENGLISH);
        })
      );
    }
    return requestedTexts.get(code);
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  /** The partitions of House Alarm, the house first: panel and its entities. */
  function partitions(hass) {
    const entities = Object.values(hass?.entities || {}).filter((e) => e.platform === DOMAIN);
    const devices = new Map();
    for (const entry of entities) {
      if (!entry.device_id) continue;
      const found = devices.get(entry.device_id) || {};
      const domain = entry.entity_id.split(".")[0];
      if (domain === "alarm_control_panel") found.panel = entry.entity_id;
      else if (domain === "sensor" && entry.translation_key === "status") found.status = entry.entity_id;
      else if (domain === "binary_sensor" && entry.translation_key === "open_sensors") {
        found.open = entry.entity_id;
      }
      devices.set(entry.device_id, found);
    }
    const result = [];
    for (const [deviceId, found] of devices) {
      if (!found.panel || !hass.states[found.panel]) continue;
      const device = hass.devices?.[deviceId] || {};
      result.push({
        ...found,
        device: deviceId,
        name: device.name_by_user || device.name || hass.states[found.panel].attributes.friendly_name,
        main: !device.via_device_id,
      });
    }
    result.sort((a, b) => (b.main - a.main) || String(a.name).localeCompare(String(b.name)));
    return result;
  }

  class HouseAlarmCard extends HTMLElement {
    static getConfigElement() {
      return document.createElement("house-alarm-card-editor");
    }

    static getStubConfig(hass) {
      const main = partitions(hass).find((partition) => partition.main);
      return main ? { entity: main.panel } : {};
    }

    constructor() {
      super();
      this._code = "";
      this._selected = null;
      this._message = "";
      this._busy = false;
      this._timer = null;
      this.attachShadow({ mode: "open" });
    }

    setConfig(config) {
      this._config = { show_partitions: true, show_open_sensors: true, ...config };
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      const waiting = !texts(hass);
      const ready = loadTexts(hass);
      if (waiting) ready.then(() => this._update());
      else this._update();
    }

    _update() {
      // Comes with every change in the whole house. Drawing only what changed
      // here keeps a tap or a code that is being typed.
      const shown = this._shownStates();
      if (this._drawn && shown.length === this._drawn.length && shown.every((s, i) => s === this._drawn[i])) {
        return;
      }
      this._render();
    }

    /** Everything the card shows; Home Assistant replaces an object that changed. */
    _shownStates() {
      const hass = this._hass;
      // The formatter is a new one once the translations are loaded, a moment
      // after the first drawing.
      const result = [hass.entities, hass.devices, hass.locale, texts(hass), hass.formatEntityState];
      for (const partition of partitions(hass)) {
        for (const entityId of [partition.panel, partition.status, partition.open]) {
          result.push(hass.states[entityId]);
        }
        for (const entityId of hass.states[partition.open]?.attributes.sensors || []) {
          result.push(hass.states[entityId]);
        }
      }
      return result;
    }

    getCardSize() {
      return 4;
    }

    getGridOptions() {
      return { columns: 12, min_columns: 6 };
    }

    connectedCallback() {
      this._render();
    }

    disconnectedCallback() {
      // A code does not stay behind on a page that is left.
      this._setCode("");
      this._stopTimer();
    }

    _partitions() {
      const all = partitions(this._hass);
      const main = this._config?.entity;
      if (main) {
        all.sort((a, b) => (b.panel === main) - (a.panel === main));
      }
      return this._config?.show_partitions === false ? all.slice(0, 1) : all;
    }

    _render() {
      const t = texts(this._hass);
      if (!t || !this._hass || !this._config) return;
      const shown = this._partitions();
      this._drawn = this._shownStates();
      const root = this.shadowRoot;
      const typing = this._input && root.activeElement === this._input;
      root.replaceChildren(this._style());
      const card = element("ha-card");
      root.append(card);
      if (!shown.length) {
        card.append(element("div", "missing", t.missing));
        return;
      }
      if (!shown.some((partition) => partition.panel === this._selected)) {
        this._selected = shown[0].panel;
      }
      const header = element("div", "header");
      header.append(element("div", "title", this._config.title || shown[0].name || t.name));
      card.append(header);

      if (shown.length > 1) {
        const tabs = element("div", "tabs");
        for (const partition of shown) {
          const tab = element("button", "tab");
          tab.type = "button";
          tab.dataset.panel = partition.panel;
          if (partition.panel === this._selected) tab.classList.add("selected");
          tab.append(element("span", "tab-name", partition.name));
          tab.append(element("span", `chip ${this._tone(partition)}`, this._statusText(partition)));
          tab.addEventListener("click", () => {
            if (this._selected !== partition.panel) this._setCode("");
            this._selected = partition.panel;
            this._render();
          });
          tabs.append(tab);
        }
        card.append(tabs);
      }

      const partition = shown.find((p) => p.panel === this._selected);
      card.append(this._details(partition, t));
      card.append(this._actions(partition, t));
      if (this._message) card.append(element("div", "message", this._message));
      const keypad = this._keypad(partition, t);
      if (keypad) card.append(keypad);
      if (typing && this._input?.isConnected) this._input.focus();
      this._syncTimer(shown);
    }

    _state(entityId) {
      return entityId ? this._hass.states[entityId] : undefined;
    }

    _statusText(partition) {
      const status = this._state(partition.status) || this._state(partition.panel);
      if (!status) return "";
      return this._hass.formatEntityState ? this._hass.formatEntityState(status) : status.state;
    }

    _tone(partition) {
      const state = this._state(partition.panel)?.state || "";
      if (state === "triggered" || this._alarmOn(partition)) return "alarm";
      if (state === "pending" || state === "arming") return "warn";
      if (state.startsWith("armed")) return "armed";
      return "off";
    }

    /** The kinds of alarm in this partition; the sensors cover the whole house. */
    _alarms(partition) {
      return this._state(partition.panel)?.attributes.alarms || [];
    }

    _alarmOn(partition) {
      return this._alarms(partition).length > 0;
    }

    _details(partition, t) {
      const panel = this._state(partition.panel);
      const box = element("div", `status ${this._tone(partition)}`);
      const line = element("div", "status-line");
      line.append(element("ha-icon", "status-icon"));
      line.lastChild.setAttribute("icon", this._icon(panel.state, partition));
      line.append(element("span", "status-text", this._statusText(partition)));
      box.append(line);

      const alarms = this._alarms(partition);
      if (alarms.length) {
        const kinds = alarms.map((kind) => t[kind] || kind).join(", ");
        box.append(element("div", "alarms", `${t.alarm}: ${kinds}`));
      }
      const delay = panel.attributes.delay;
      const ends = panel.attributes.delay_ends;
      if (delay && ends) {
        const countdown = element("div", "countdown");
        countdown.dataset.ends = ends;
        countdown.dataset.label = t[delay] || delay;
        countdown.textContent = this._countdownText(countdown.dataset.label, ends);
        box.append(countdown);
      }
      if (panel.attributes.changed_by) {
        box.append(element("div", "by", `${t.by}: ${panel.attributes.changed_by}`));
      }
      const open = this._state(partition.open);
      if (this._config.show_open_sensors !== false && open?.state === "on") {
        const list = element("div", "open");
        list.append(element("span", "open-label", `${t.open}:`));
        for (const entityId of open.attributes.sensors || []) {
          const name = this._state(entityId)?.attributes.friendly_name || entityId;
          list.append(element("span", "sensor", name));
        }
        box.append(list);
      }
      return box;
    }

    _icon(state, partition) {
      if (state === "triggered" || this._alarmOn(partition)) return "mdi:alarm-light";
      if (state === "disarmed") return "mdi:shield-off-outline";
      if (state === "arming" || state === "pending") return "mdi:shield-sync";
      if (state === "armed_night") return "mdi:shield-moon";
      if (state === "armed_home") return "mdi:shield-home";
      return "mdi:shield-lock";
    }

    _actions(partition, t) {
      const panel = this._state(partition.panel);
      const features = panel.attributes.supported_features || 0;
      const row = element("div", "actions");
      if (this._alarmOn(partition)) {
        row.append(this._button(t.acknowledge, "primary alarm", () => this._acknowledge(partition)));
      }
      if (panel.state !== "disarmed") {
        row.append(this._button(t.disarm, "primary", () => this._call(partition, "alarm_disarm", true)));
      }
      // While a break-in alarm is on, only what ends it. A water or smoke alarm
      // is no reason not to arm: somebody may have to leave.
      for (const [key, service, feature] of panel.state === "triggered" ? [] : ARM_ACTIONS) {
        if (!(features & feature) || panel.state === key.replace("arm_", "armed_")) continue;
        const needsCode = Boolean(panel.attributes.code_arm_required && panel.attributes.code_format);
        row.append(this._button(t[key], "", () => this._call(partition, service, needsCode)));
      }
      return row;
    }

    _button(label, className, action) {
      const button = element("button", `action ${className}`.trim(), label);
      button.type = "button";
      button.disabled = this._busy;
      button.addEventListener("click", action);
      return button;
    }

    _keypad(partition, t) {
      const format = this._state(partition.panel).attributes.code_format;
      if (!format) return null;
      const box = element("div", "keypad");
      box.append(element("div", "code-state", this._code ? t.code_entered : t.code_empty));
      if (format === "number") {
        const keys = element("div", "keys");
        for (const key of ["1", "2", "3", "4", "5", "6", "7", "8", "9", "", "0", "clear"]) {
          if (!key) {
            keys.append(element("span"));
            continue;
          }
          const button = element("button", "key", key === "clear" ? t.clear : key);
          button.type = "button";
          button.addEventListener("click", () => {
            this._setCode(key === "clear" ? "" : this._code + key);
            box.querySelector(".code-state").textContent = this._code ? t.code_entered : t.code_empty;
          });
          keys.append(button);
        }
        box.append(keys);
      } else {
        // The same field every time, or it would lose the focus while typing.
        const input = this._input || element("input", "code-input");
        if (input.value !== this._code) input.value = this._code;
        // A password field keeps the keyboard from learning it; it is drawn
        // without dots and caret, so not even the length shows.
        input.type = "password";
        input.autocomplete = "off";
        input.setAttribute("aria-label", t.code);
        if (!this._input) {
          this._input = input;
          input.addEventListener("input", () => {
            this._setCode(input.value);
            const state = this.shadowRoot.querySelector(".code-state");
            const now = texts(this._hass);
            if (state) state.textContent = this._code ? now.code_entered : now.code_empty;
          });
        }
        box.append(input);
      }
      return box;
    }

    async _call(partition, service, withCode) {
      const data = { entity_id: partition.panel };
      if (withCode && this._code) data.code = this._code;
      await this._run("alarm_control_panel", service, data);
    }

    async _acknowledge(partition) {
      const data = { panel: partition.panel };
      if (this._state(partition.panel).attributes.code_format && this._code) data.code = this._code;
      await this._run(DOMAIN, "acknowledge", data);
    }

    /** The error in the language of the user; Home Assistant sends it in English. */
    async _errorText(err) {
      const { translation_domain: domain, translation_key: key } = err || {};
      if (domain && key && this._hass.loadBackendTranslation) {
        const localize = await this._hass.loadBackendTranslation("exceptions", domain);
        const text = localize?.(
          `component.${domain}.exceptions.${key}.message`,
          err.translation_placeholders
        );
        if (text) return text;
      }
      return String(err?.message || err).replace(/^Validation error: /, "");
    }

    /** Keep a code for a moment only: nobody has to clear it on a wall tablet. */
    _setCode(code) {
      this._code = code;
      if (this._codeTimer) clearTimeout(this._codeTimer);
      this._codeTimer = code
        ? setTimeout(() => {
            this._codeTimer = null;
            this._code = "";
            this._render();
          }, CODE_TIMEOUT)
        : null;
    }

    async _run(domain, service, data) {
      this._busy = true;
      this._message = "";
      try {
        // The card shows what went wrong, so Home Assistant need not (last one).
        await this._hass.callService(domain, service, data, undefined, false);
      } catch (err) {
        this._message = await this._errorText(err);
      } finally {
        // Forgotten after every try, right or wrong.
        this._setCode("");
        this._busy = false;
        this._render();
      }
    }

    _countdownText(label, ends) {
      const seconds = Math.max(0, Math.ceil((Date.parse(ends) - Date.now()) / 1000));
      const minutes = Math.floor(seconds / 60);
      return `${label} ${minutes}:${String(seconds % 60).padStart(2, "0")}`;
    }

    _syncTimer(shown) {
      const running = shown.some((p) => this._state(p.panel)?.attributes.delay_ends);
      if (running && !this._timer) {
        this._timer = setInterval(() => {
          for (const node of this.shadowRoot.querySelectorAll(".countdown")) {
            node.textContent = this._countdownText(node.dataset.label, node.dataset.ends);
          }
        }, 1000);
      } else if (!running) {
        this._stopTimer();
      }
    }

    _stopTimer() {
      if (this._timer) clearInterval(this._timer);
      this._timer = null;
    }

    _style() {
      const style = document.createElement("style");
      style.textContent = `
        ha-card { padding: 16px; display: block; }
        .header { display: flex; align-items: center; margin-bottom: 12px; }
        .title { font-size: 1.25em; font-weight: 500; color: var(--primary-text-color); }
        .missing { color: var(--secondary-text-color); }
        .tabs { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
        .tab {
          display: flex; flex-direction: column; align-items: flex-start; gap: 4px;
          padding: 8px 12px; border-radius: 12px; cursor: pointer; font: inherit;
          border: 1px solid var(--divider-color, #ccc); background: none;
          color: var(--primary-text-color); min-width: 0; max-width: 100%;
        }
        .tab.selected { border-color: var(--primary-color); box-shadow: 0 0 0 1px var(--primary-color); }
        .tab-name { font-weight: 500; overflow-wrap: anywhere; }
        .chip { font-size: 0.8em; padding: 1px 8px; border-radius: 8px; }
        .chip.off { background: var(--secondary-background-color, #eee); color: var(--secondary-text-color); }
        .chip.armed { background: var(--success-color, #43a047); color: #fff; }
        .chip.warn { background: var(--warning-color, #ffa600); color: #000; }
        .chip.alarm { background: var(--error-color, #db4437); color: #fff; }
        .status { border-radius: 12px; padding: 12px; margin-bottom: 12px;
          background: var(--secondary-background-color, #f5f5f5); color: var(--primary-text-color); }
        .status.alarm { background: var(--error-color, #db4437); color: #fff; }
        .status-line { display: flex; align-items: center; gap: 8px; font-size: 1.1em; font-weight: 500; }
        .status.armed .status-icon { color: var(--success-color, #43a047); }
        .status.warn .status-icon { color: var(--warning-color, #ffa600); }
        .alarms { margin-top: 6px; }
        .countdown { margin-top: 6px; font-variant-numeric: tabular-nums; }
        .by { margin-top: 6px; font-size: 0.9em; opacity: 0.85; overflow-wrap: anywhere; }
        .open { margin-top: 8px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
        .sensor { padding: 2px 8px; border-radius: 8px; overflow-wrap: anywhere;
          background: var(--card-background-color, #fff); color: var(--primary-text-color); }
        .actions { display: flex; flex-wrap: wrap; gap: 8px; }
        .action {
          flex: 1 1 calc(50% - 8px); min-height: 44px; border-radius: 12px; cursor: pointer;
          font: inherit; font-weight: 500; border: 1px solid var(--primary-color);
          background: none; color: var(--primary-color);
        }
        .action.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); }
        .action.alarm { background: var(--error-color, #db4437); border-color: var(--error-color, #db4437); }
        .action:disabled { opacity: 0.5; cursor: default; }
        .keypad { margin-top: 12px; }
        .code-state { text-align: center; color: var(--secondary-text-color); margin-bottom: 8px; }
        .keys { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; max-width: 320px; margin: 0 auto; }
        .key {
          min-height: 48px; border-radius: 12px; font: inherit; font-size: 1.2em; cursor: pointer;
          border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color, #fff);
          color: var(--primary-text-color);
        }
        .key:active { background: var(--secondary-background-color, #eee); }
        .code-input {
          display: block; width: 100%; box-sizing: border-box; min-height: 44px; border-radius: 12px;
          border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color, #fff);
          color: transparent; caret-color: transparent; font: inherit; padding: 0 12px;
        }
        /* Marked text would show how long the code is. */
        .code-input::selection { background: transparent; color: transparent; }
        .code-input:focus { outline: 2px solid var(--primary-color); }
        .message { margin-top: 12px; text-align: center; color: var(--error-color, #db4437); overflow-wrap: anywhere; }
      `;
      return style;
    }
  }

  class HouseAlarmCardEditor extends HTMLElement {
    setConfig(config) {
      this._config = config;
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      loadTexts(hass).then(() => this._render());
    }

    _render() {
      const t = texts(this._hass);
      if (!t || !this._hass || !this._config) return;
      if (!this._form) {
        this._form = document.createElement("ha-form");
        this._form.addEventListener("value-changed", (event) => {
          this._config = event.detail.value;
          this.dispatchEvent(
            new CustomEvent("config-changed", { detail: { config: this._config }, bubbles: true, composed: true })
          );
        });
        this.append(this._form);
      }
      this._form.hass = this._hass;
      this._form.data = { show_partitions: true, show_open_sensors: true, ...this._config };
      this._form.schema = [
        { name: "entity", selector: { entity: { filter: { domain: "alarm_control_panel", integration: DOMAIN } } } },
        { name: "title", selector: { text: {} } },
        { name: "show_partitions", selector: { boolean: {} } },
        { name: "show_open_sensors", selector: { boolean: {} } },
      ];
      this._form.computeLabel = (schema) => t[schema.name] || schema.name;
    }
  }

  if (!customElements.get("house-alarm-card")) {
    customElements.define("house-alarm-card", HouseAlarmCard);
    customElements.define("house-alarm-card-editor", HouseAlarmCardEditor);
    window.customCards = window.customCards || [];
    // Read when the card picker opens, long after this.
    const inPicker = (key) => (texts(document.querySelector("home-assistant")?.hass) || ENGLISH)[key];
    window.customCards.push({
      type: "house-alarm-card",
      get name() {
        return inPicker("name");
      },
      get description() {
        return inPicker("description");
      },
      preview: true,
      documentationURL: "https://github.com/skornehl/ha-house-alarm",
    });
    // Home Assistant learns the language of the user a moment after the start.
    let tries = 30;
    const prepare = () => {
      const hass = document.querySelector("home-assistant")?.hass;
      if (hass?.callWS) loadTexts(hass);
      if (tries-- > 0) setTimeout(prepare, 1000);
    };
    prepare();
    console.info(`%cHOUSE-ALARM-CARD ${CARD_VERSION}`, "color: #fff; background: #4b6584; padding: 2px 6px");
  }
})();
