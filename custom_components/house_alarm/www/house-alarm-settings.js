/*
 * House Alarm settings: the page behind the integration, for administrators.
 *
 * It reads all settings at once and stores only what was changed, with one
 * button. What can be entered comes from House Alarm (the rules of its dialog),
 * the texts from translations/<language>.json.
 *
 * Every name that comes from Home Assistant is set as text, never as HTML.
 */
(() => {
  const PAGE_VERSION = "2";
  const DOMAIN = "house_alarm";
  const INTEGRATION = `/config/integrations/integration/${DOMAIN}`;
  const MODES = ["home", "night", "away", "vacation"];
  const HAZARDS = ["water", "smoke", "carbon_monoxide", "gas", "heat"];
  // Came later: only there once a sensor is picked, and without phones of their own.
  const LATER = ["carbon_monoxide", "gas", "heat"];
  const PHONES_INSTEAD = ["smoke", "intrusion"];
  const INTRUSION_ROLES = {
    entry_sensors: "role_entry",
    perimeter_sensors: "role_perimeter",
    interior_sensors: "role_interior",
  };
  const HAZARD_ROLES = HAZARDS.map((kind) => `${kind}_sensors`);
  const ROLES = [...Object.keys(INTRUSION_ROLES), ...HAZARD_ROLES];
  const TABS = ["overview", "sensors", "alarms", "arming", "people", "more"];
  // Where a step of the dialog is on the page, for an error without a field.
  const STEP_TABS = { general: "arming", sensors: "sensors", modes: "sensors", confirm: "sensors", push: "alarms" };
  const ICONS = {
    door: "🚪", garage_door: "🚪", window: "🪟", opening: "🪟", motion: "🚶", occupancy: "🚶", presence: "🚶",
    moisture: "💧", smoke: "🔥", gas: "💨", carbon_monoxide: "☠️", heat: "🌡️",
    entry_sensors: "🚪", perimeter_sensors: "🪟", interior_sensors: "🚶",
    intrusion: "🚨", water: "💧",
  };
  // More than this in a list of suggestions is folded.
  const SHOWN = 8;
  // Hits of a search.
  const HITS = 20;

  // Changes that were not stored when the page was left. Home Assistant takes a
  // page away when nobody looks at it for a while.
  let kept = null;

  /** Build an element. Children that are no elements are text. */
  function h(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (key === "class") node.className = value;
      else if (["value", "checked", "disabled"].includes(key)) node[key] = value;
      else node.setAttribute(key, value === true ? "" : String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child !== null && child !== undefined && child !== false) node.append(child);
    }
    return node;
  }

  /** Values in one form: the order of keys says nothing. */
  const plain = (value) =>
    value && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(Object.keys(value).sort().map((key) => [key, plain(value[key])]))
      : Array.isArray(value) ? value.map(plain) : value ?? null;
  const same = (a, b) => JSON.stringify(plain(a)) === JSON.stringify(plain(b));
  const without = (list, item) => list.filter((other) => other !== item);

  /** My additions and removals on top of what somebody else stored. */
  function mergeLists(base, mine, theirs) {
    const added = mine.filter((item) => !base.includes(item) && !theirs.includes(item));
    return [...theirs.filter((item) => mine.includes(item) || !base.includes(item)), ...added];
  }

  function mergeModes(base, mine, theirs) {
    const result = {};
    for (const sensor of new Set([...Object.keys(mine), ...Object.keys(theirs)])) {
      const value = same(base[sensor], mine[sensor]) ? theirs[sensor] : mine[sensor];
      if (value) result[sensor] = value;
    }
    return result;
  }

  class HouseAlarmSettings extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._tab = "overview";
      // Rows and cards that are unfolded, and texts that explain a setting.
      this._open = new Set();
      this._draft = new Map();
      // Entities that were picked here and that House Alarm has not named yet.
      this._picked = new Map();
      this._errors = [];
      // Settings that somebody else changed as well.
      this._clashes = [];
      this._message = null;
      this._warnBeforeLeaving = (event) => {
        if (this._draft.size) event.preventDefault();
      };
    }

    connectedCallback() {
      window.addEventListener("beforeunload", this._warnBeforeLeaving);
      if (this._hass && !this._data) this._load();
    }

    disconnectedCallback() {
      window.removeEventListener("beforeunload", this._warnBeforeLeaving);
      kept = this._draft.size
        ? { data: this._data, draft: this._draft, picked: this._picked, tab: this._tab }
        : null;
      this._data = null;
    }

    set narrow(narrow) {
      this._narrow = narrow;
    }

    set hass(hass) {
      const before = this._hass;
      this._hass = hass;
      if (!before) {
        if (this.isConnected) this._load();
      } else if (this._data && this._tab === "overview" && this._moved(before, hass)) {
        this._render();
      }
    }

    // Reading and storing

    async _load() {
      const left = kept;
      kept = null;
      try {
        const language = this._hass.locale?.language || this._hass.language || "en";
        const [texts, data] = await Promise.all([
          this._hass.callWS({ type: `${DOMAIN}/settings/texts`, language }),
          this._hass.callWS({ type: `${DOMAIN}/settings/get` }),
        ]);
        this._texts = texts;
        if (left) {
          this._data = left.data;
          this._draft = left.draft;
          this._picked = left.picked;
          this._tab = left.tab;
          this._rebase(data);
        } else {
          this._data = data;
        }
      } catch (err) {
        // Maybe without any text: House Alarm did not answer.
        this._broken = err?.message || String(err);
      }
      this._render();
    }

    async _save() {
      if (this._saving || !this._draft.size) return;
      this._saving = true;
      this._message = null;
      this._renderBar();
      try {
        const result = await this._hass.callWS({
          type: `${DOMAIN}/settings/save`,
          revision: this._data.revision,
          changes: Object.fromEntries(this._draft),
        });
        if (result.saved) {
          this._data = result;
          this._draft.clear();
          this._picked.clear();
          this._errors = [];
          this._clashes = [];
          this._message = { text: this._t("saved") };
        } else {
          this._errors = result.errors;
          this._message = { text: this._t("not_saved"), bad: true };
          this._show(result.errors[0]);
        }
      } catch (err) {
        const failed = (error) => {
          this._message = { text: `${this._t("not_saved")} ${error?.message || error}`, bad: true };
        };
        // Reading what is stored now can fail as well.
        if (err?.code === "changed") await this._conflict().catch(failed);
        else failed(err);
      }
      this._saving = false;
      this._render();
      this.shadowRoot.querySelector(".message.bad")?.focus();
    }

    /** Somebody else stored something: go on from there, and keep what was entered. */
    async _conflict() {
      const data = await this._hass.callWS({ type: `${DOMAIN}/settings/get` });
      this._rebase(data);
      this._message = { text: this._t(this._draft.size ? "conflict" : "conflict_same"), bad: true };
    }

    _rebase(data) {
      const base = this._data.settings;
      this._clashes = [];
      for (const [key, mine] of [...this._draft]) {
        const before = base[key];
        const theirs = data.settings[key];
        let value = mine;
        if (!same(before, theirs)) {
          // Both changed it. Lists go together, for the rest somebody has to look.
          if (key === "sensor_modes") value = mergeModes(before, mine, theirs);
          else if (this._isList(key)) value = mergeLists(before, mine, theirs);
          if (!same(value, theirs)) this._clashes.push(key);
        }
        if (same(value, theirs)) this._draft.delete(key);
        else this._draft.set(key, value);
      }
      this._data = data;
      this._errors = [];
    }

    _isList(key) {
      const value = this._data.settings[key];
      return Array.isArray(value) && key !== "confirm_groups";
    }

    _discard() {
      this._draft.clear();
      this._picked.clear();
      this._errors = [];
      this._clashes = [];
      this._message = null;
      this._render();
    }

    /** The value of a setting as it is on the page now. */
    _get(key) {
      return this._draft.has(key) ? this._draft.get(key) : this._data.settings[key];
    }

    _set(key, value) {
      const stored = this._data.settings[key];
      if (Array.isArray(value) && this._isList(key)) {
        // Taken out and put back in is no change.
        value = [...stored.filter((item) => value.includes(item)), ...value.filter((item) => !stored.includes(item))];
      }
      if (same(value, stored)) this._draft.delete(key);
      else this._draft.set(key, value);
      this._errors = this._errors.filter((error) => error.setting !== key && error.setting !== null);
      this._clashes = this._clashes.filter((other) => other !== key || this._draft.has(key));
      this._message = null;
    }

    /** Something that changes more than its own field. */
    _change(change) {
      change();
      this._render();
    }

    // Texts

    _t(key, values) {
      const text = this._texts?.text[key] ?? `⟨${key}⟩`;
      return text.replace(/\{(\w+)\}/g, (found, name) => values?.[name] ?? found);
    }

    _n(key, n) {
      return this._t(n === 1 ? `${key}_one` : key, { n });
    }

    _kind(kind) {
      return this._texts.kind[kind];
    }

    _label(key) {
      return { sensor_modes: this._t("modes"), confirm_groups: this._t("groups") }[key] || this._texts.label[key] || key;
    }

    _duration(seconds) {
      return seconds >= 60 && seconds % 60 === 0
        ? this._t("minutes", { n: seconds / 60 })
        : this._t("seconds", { n: seconds });
    }

    /** A value in words, to compare mine with the one of somebody else. */
    _words(key, value) {
      if (value === null || value === undefined || value === "") return this._t("nothing");
      if (typeof value === "boolean") return this._t(value ? "on" : "off");
      if (key === "confirm_groups") return this._n("groups_n", value.length);
      if (Array.isArray(value)) return value.map((item) => this._name(item)).join(", ") || this._t("nothing");
      if (key.endsWith("_end")) return this._t(value === "auto" ? "ends_auto_too" : "ends_button_only");
      const number = this._data.fields[key]?.number;
      if (number) return `${value} ${number.unit_of_measurement || ""}`.trim();
      return typeof value === "string" ? this._name(value) : this._t("changed");
    }

    _errorText(error) {
      const number = this._data.fields[error.setting]?.number;
      if (error.error === "invalid_value" && number) {
        return this._t("error_range", { min: number.min, max: number.max });
      }
      const text = this._texts.error[error.error] || this._t("error_value");
      return Object.entries(error.placeholders || {}).reduce((t, [key, value]) => t.replace(`{${key}}`, value), text);
    }

    // Names

    _entity(stored) {
      return (
        this._data.entities[stored] ||
        this._picked.get(stored) ||
        this._data.available.find((item) => item.id === stored) || { entity_id: stored, name: stored, room: null }
      );
    }

    _name(stored) {
      const phone = this._data.phones.find((item) => item.id === stored);
      if (phone) return phone.name || this._t("phone_gone");
      return this._entity(stored).name;
    }

    _state(stored) {
      const { entity_id: entityId } = this._entity(stored);
      return entityId ? this._hass.states[entityId] : undefined;
    }

    _control(name) {
      return this._hass.states[this._data.controls[name]];
    }

    /** What an entity is called that was just picked from all of Home Assistant. */
    _pick(entityId) {
      const state = this._hass.states[entityId];
      this._picked.set(entityId, {
        id: entityId,
        entity_id: entityId,
        name: state?.attributes.friendly_name || entityId,
        room: null,
        device_class: state?.attributes.device_class || null,
      });
    }

    /** Every sensor and its role, as on the page now. */
    _sensors(roles = ROLES) {
      return roles.flatMap((role) => this._get(role).map((id) => ({ id, role })));
    }

    /** The same for a list: what is missing in Home Assistant comes first. */
    _sorted(roles) {
      const missing = ({ id }) => Number(Boolean(this._entity(id).missing));
      return this._sensors(roles).sort((a, b) => missing(b) - missing(a));
    }

    /** The kinds of alarm that have a card: the later ones only with a sensor. */
    _kinds(get = (key) => this._get(key)) {
      return ["intrusion", ...HAZARDS].filter((kind) => !LATER.includes(kind) || get(`${kind}_sensors`).length);
    }

    /** The kind whose phones an alarm uses, or null if it reaches nobody. */
    _reaches(kind, get = (key) => this._get(key)) {
      const there = (key) => get(key).some((id) => this._data.phones.some((p) => p.id === id && !p.missing));
      const kinds = LATER.includes(kind) ? [kind, ...PHONES_INSTEAD] : [kind];
      return kinds.find((other) => there(`${other}_recipients`)) || null;
    }

    /**
     * Whether somebody has to get this kind of alarm: a sensor can raise it.
     * Break-ins always: those phones also get faults of the lock, wrong codes, and
     * the alarms of partitions without phones of their own.
     */
    _watched(kind, get = (key) => this._get(key)) {
      return kind === "intrusion" || get(`${kind}_sensors`).length > 0;
    }

    _moved(before, now) {
      const ids = [
        ...ROLES.flatMap((role) => this._data.settings[role]).map((id) => this._entity(id).entity_id),
        ...Object.values(this._data.controls),
        this._entity(this._data.settings.lock).entity_id,
      ];
      return ids.some((id) => before.states[id] !== now.states[id]);
    }

    // The page

    _show(error) {
      if (!error) return;
      const key = error.setting;
      this._tab = (key && this._tabOf(key)) || STEP_TABS[error.step] || this._tab;
      const kind = key && ["intrusion", ...HAZARDS].find((other) => key.startsWith(`${other}_`));
      if (kind && this._tab === "alarms") this._open.add(`alarm:${kind}`).add(`texts:${kind}`);
    }

    /** The tab a setting is on. A test opens every tab and looks for all of them. */
    _tabOf(key) {
      if (ROLES.includes(key) || ["sensor_modes", "confirm_groups", "outage_alarm_sensors"].includes(key)) return "sensors";
      if (/_(delay|persons)$|^(lock|persons|presence_sources|home_ssids|strict_unlock|home_window_\w+)$/.test(key) && key !== "fault_delay") return "arming";
      if (/^(intrusion|water|smoke|carbon_monoxide|gas|heat)_|^critical_alarms$/.test(key)) return "alarms";
      return "more";
    }

    _render() {
      const root = this.shadowRoot;
      this.toggleAttribute("bare", this.getBoundingClientRect().top + window.scrollY < 1);
      const active = root.activeElement;
      const focus = active?.dataset?.focus;
      const selection = active && "selectionStart" in active && active.type !== "number" ? [active.selectionStart, active.selectionEnd] : null;
      root.replaceChildren(this._style(), ...(this._data && this._texts ? this._page() : [this._waiting()]));
      if (!focus) return;
      const again = root.querySelector(`[data-focus="${CSS.escape(focus)}"]`);
      if (!again) return;
      again.focus({ preventScroll: true });
      if (selection && selection[0] !== null && again.setSelectionRange) again.setSelectionRange(...selection);
    }

    _waiting() {
      return h(
        "main", null,
        this._broken
          ? h("div", { class: "card" }, h("p", { role: "alert" }, "House Alarm: ", this._broken))
          : h("div", { class: "card" }, h("p", null, "…"))
      );
    }

    _page() {
      const tabs = TABS.map((tab) =>
        h("button", {
          role: "tab", id: `tab-${tab}`, "data-focus": `tab:${tab}`, "aria-selected": String(tab === this._tab),
          "aria-controls": "panel", tabindex: tab === this._tab ? "0" : "-1",
          class: this._errors.some((e) => (e.setting ? this._tabOf(e.setting) : STEP_TABS[e.step]) === tab) ? "wrong" : "",
          onclick: () => this._go(tab),
        }, this._t(`tab_${tab}`))
      );
      const nav = h("nav", { role: "tablist", "aria-label": this._data.title, onkeydown: (event) => this._arrow(event) }, tabs);
      this._bar = h("div", { class: "bar" });
      this._renderBar();
      return [
        h("header", null,
          this._narrow && h("button", { class: "icon", "aria-label": this._t("menu"), "data-focus": "menu", onclick: () => this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true })) }, "☰"),
          h("a", { class: "icon", href: INTEGRATION, "aria-label": this._t("back") }, "←"),
          h("h1", null, this._data.title)
        ),
        nav,
        h("main", { id: "panel", role: "tabpanel", "aria-labelledby": `tab-${this._tab}` }, this._collisions(), this[`_tab_${this._tab}`]()),
        this._bar,
      ];
    }

    _go(tab, open) {
      this._tab = tab;
      if (open) this._open.add(open);
      this._message = this._message?.bad ? this._message : null;
      this._render();
      this.shadowRoot.querySelector(`#tab-${tab}`)?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
      window.scrollTo?.(0, 0);
    }

    _arrow(event) {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const tab = TABS[(TABS.indexOf(this._tab) + step + TABS.length) % TABS.length];
      this._go(tab);
      this.shadowRoot.querySelector(`#tab-${tab}`).focus();
    }

    /** The bar with the buttons. Redrawn while somebody types, the rest is not. */
    _renderBar() {
      if (!this._bar) return;
      const n = this._draft.size;
      this._bar.replaceChildren(
        ...(this._message ? [h("div", { class: `message${this._message.bad ? " bad" : ""}`, role: this._message.bad ? "alert" : "status", tabindex: "-1" }, this._message.text)] : []),
        ...(n
          ? [
              h("span", { class: "count" }, this._n("changes", n)),
              h("button", { class: "btn", "data-focus": "discard", disabled: this._saving, onclick: () => this._discard() }, this._t("discard")),
              h("button", { class: "btn full", "data-focus": "save", disabled: this._saving, onclick: () => this._save() }, this._t(this._saving ? "saving" : "save")),
            ]
          : [])
      );
      this._bar.classList.toggle("empty", !n && !this._message);
    }

    /** What somebody else changed as well: both values, until it is decided. */
    _collisions() {
      if (!this._clashes.length) return null;
      return h("div", { class: "card warn", role: "region", "aria-label": this._t("clash_title") },
        h("h2", null, this._t("clash_title")),
        h("p", null, this._t("clash_text")),
        this._clashes.map((key) => {
          const listed = this._isList(key) || key === "sensor_modes";
          return h("div", { class: "row" },
            h("div", { class: "n" },
              h("b", null, this._label(key)),
              listed
                ? h("span", null, this._t("clash_merged"))
                : [
                    h("span", null, this._t("clash_theirs", { value: this._words(key, this._data.settings[key]) })),
                    h("span", null, this._t("clash_mine", { value: this._words(key, this._get(key)) })),
                  ]),
            h("button", { class: "btn", "data-focus": `theirs:${key}`, onclick: () => this._change(() => this._set(key, this._data.settings[key])) }, this._t("clash_take")));
        }));
    }

    // Parts

    _card(title, text, ...rows) {
      return h("div", { class: "card" }, title && h("h2", null, title), text && h("p", null, text), rows);
    }

    _row(icon, name, text, ...controls) {
      return h("div", { class: "row" }, icon && h("div", { class: "ic", "aria-hidden": "true" }, icon), h("div", { class: "n" }, h("b", null, name), text && h("span", null, text)), controls);
    }

    /** A setting with its label, what it does, and what is wrong with it. */
    _field(key, label, control, { help = key, unfold = key } = {}) {
      const id = `f-${unfold}`;
      const error = this._errors.find((other) => other.setting === key);
      const text = this._texts.help[help];
      const shown = this._open.has(`help:${unfold}`);
      const first = [control].flat(Infinity).find((node) => node instanceof Element);
      if (first && !first.hasAttribute("aria-label")) first.setAttribute("aria-labelledby", id);
      if (error) first?.setAttribute("aria-invalid", "true");
      return h("div", { class: `field${error ? " wrong" : ""}`, "data-setting": key || null },
        h("div", { class: "label" }, h("span", { id }, label),
          text && h("button", { class: "help", "aria-label": this._t("help", { name: label }), "aria-expanded": String(shown), "data-focus": `help:${unfold}`, onclick: () => this._change(() => this._toggle(`help:${unfold}`)) }, "?")),
        h("div", { class: "control" }, control,
          error && h("div", { class: "error" }, this._errorText(error)),
          text && shown && h("div", { class: "explain" }, text)));
    }

    _toggle(what) {
      if (!this._open.delete(what)) this._open.add(what);
    }

    /** Errors of several settings that do not go together. */
    _wrong(step) {
      return this._errors.filter((error) => error.setting === null && error.step === step)
        .map((error) => h("div", { class: "card wrong error", role: "alert" }, this._errorText(error)));
    }

    _switch(key, value, change, label) {
      return h("button", { class: "sw", role: "switch", "aria-checked": String(value), "aria-label": label, "data-focus": `switch:${key}`, onclick: () => this._change(change) });
    }

    _boolean(key, { invert = false } = {}) {
      const value = Boolean(this._get(key)) !== invert;
      return this._switch(key, value, () => this._set(key, invert ? value : !value));
    }

    _number(key, onchange) {
      const { min, max, unit_of_measurement: unit } = this._data.fields[key].number;
      const hint = h("span", { class: "unit" });
      const describe = (value) => {
        hint.textContent = unit === "s" && value >= 60 ? `s = ${this._duration(value)}` : unit || "";
      };
      const value = this._get(key);
      describe(value);
      return [
        h("input", {
          type: "number", inputmode: "numeric", min, max, step: 1, value: value ?? "", "data-focus": `number:${key}`,
          oninput: (event) => {
            const entered = event.target.value === "" ? null : Number(event.target.value);
            this._set(key, entered);
            describe(entered);
            onchange?.(entered);
            this._renderBar();
          },
        }),
        hint,
      ];
    }

    /** One of a few: native radio buttons, so the arrow keys work. */
    _choice(name, options, value, pick) {
      return h("div", { class: "seg", role: "radiogroup" }, options.map(([option, label]) =>
        h("label", null,
          h("input", { type: "radio", name: `${name}`, checked: option === value, "data-focus": `choice:${name}:${option}`, onchange: () => this._change(() => pick(option)) }),
          h("span", null, label))));
    }

    _select(focus, options, value, pick) {
      const node = h("select", { "data-focus": `select:${focus}`, onchange: (event) => this._change(() => pick(event.target.value)) },
        options.map(([option, label]) => h("option", { value: option }, label)));
      node.value = value;
      return node;
    }

    /** One entity of a domain, or none if that is possible. */
    _entityField(key) {
      const value = this._get(key);
      const domains = this._data.fields[key].entity.domain;
      const current = value ? this._entity(value) : null;
      const found = Object.keys(this._hass.states).filter((id) => domains.includes(id.split(".")[0]) && id !== current?.entity_id);
      const options = [
        ...(this._data.fields[key].optional ? [["", this._t("none")]] : []),
        ...(current ? [[value, current.missing ? `${current.name} (${this._t("missing")})` : current.name]] : []),
        ...found.map((id) => [id, this._hass.states[id].attributes.friendly_name || id]).sort((a, b) => a[1].localeCompare(b[1])),
      ];
      return this._select(key, options, value || "", (picked) => {
        if (picked && picked !== value) this._pick(picked);
        this._set(key, picked || null);
      });
    }

    _chip(label, remove, { missing = false, focus } = {}) {
      return h("span", { class: `chip-x${missing ? " missing" : ""}` }, label,
        h("button", { "aria-label": this._t("remove_name", { name: label }), "data-focus": focus, onclick: () => this._change(remove) }, "✕"));
    }

    /** Several entities: what is picked, and a search through Home Assistant. */
    _entitiesField(key, add) {
      const picked = this._get(key);
      return [
        h("div", { class: "chips" }, picked.map((id) => {
          const { name, missing } = this._entity(id);
          return this._chip(missing ? `${name} (${this._t("missing")})` : name, () => this._set(key, without(picked, id)), { missing, focus: `remove:${key}:${id}` });
        })),
        this._search(key, add, this._data.fields[key].entity.domain, picked.map((id) => this._entity(id).entity_id), (id) => {
          this._pick(id);
          this._set(key, [...picked, id]);
        }),
      ];
    }

    /** A button that unfolds a search for entities. */
    _search(key, label, domains, used, pick) {
      const open = `search:${key}`;
      if (!this._open.has(open)) {
        return h("button", { class: "btn", "data-focus": open, onclick: () => { this._open.add(open); this._render(); this.shadowRoot.querySelector(`[data-focus="${CSS.escape(`find:${key}`)}"]`)?.focus(); } }, `+ ${label}`);
      }
      const hits = h("div", { class: "hits", role: "group", "aria-label": label });
      const all = Object.values(this._hass.states)
        .filter(({ entity_id: id }) => domains.includes(id.split(".")[0]) && !used.includes(id) && this._hass.entities?.[id]?.platform !== DOMAIN)
        .map((state) => [state.entity_id, state.attributes.friendly_name || state.entity_id])
        .sort((a, b) => a[1].localeCompare(b[1]));
      const find = (words) => {
        const wanted = words.toLowerCase().split(/\s+/).filter(Boolean);
        const found = all.filter(([id, name]) => wanted.every((word) => `${name} ${id}`.toLowerCase().includes(word)));
        hits.replaceChildren(
          ...found.slice(0, HITS).map(([id, name]) =>
            h("button", { class: "hit", onclick: () => this._change(() => { this._open.delete(open); pick(id); }) }, h("b", null, name), h("span", null, id))),
          ...(found.length > HITS ? [h("div", { class: "more" }, this._t("more_hits", { n: found.length - HITS }))] : []),
          ...(found.length ? [] : [h("div", { class: "more" }, this._t("no_hits"))]));
      };
      find("");
      return h("div", { class: "search" },
        h("input", { type: "search", placeholder: this._t("search"), "aria-label": label, "data-focus": `find:${key}`, oninput: (event) => find(event.target.value), onkeydown: (event) => { if (event.key === "Escape") this._change(() => this._open.delete(open)); } }),
        h("button", { class: "btn", onclick: () => this._change(() => this._open.delete(open)) }, this._t("cancel")),
        hits);
    }

    // Overview

    _tab_overview() {
      const get = (key) => this._data.settings[key];
      const test = this._control("test_mode");
      const on = test?.state === "on";
      const detectors = ROLES.flatMap((role) => get(role).map((id) => ({ id, role, state: this._state(id)?.state, ...this._entity(id) })));
      const names = (list) => list.map((item) => item.name).join(", ");
      const missing = detectors.filter((item) => item.missing);
      const silent = detectors.filter((item) => !item.missing && !["on", "off"].includes(item.state));
      const open = detectors.filter((item) => item.state === "on" && item.role in INTRUSION_ROLES);
      const detecting = detectors.filter((item) => item.state === "on" && !(item.role in INTRUSION_ROLES));
      const point = (ok, title, text, ...controls) =>
        h("div", { class: "row" }, h("i", { class: `dot ${ok ? "ok" : "warn"}`, role: "img", "aria-label": this._t(ok ? "fine" : "attention") }), h("div", { class: "n" }, h("b", null, title), text && h("span", null, text)), controls);
      const choose = (tab, unfold) => h("button", { class: "btn", "data-focus": `choose:${tab}:${unfold || ""}`, onclick: () => this._go(tab, unfold) }, this._t("choose"));
      const answer = detectors.length - missing.length - silent.length;
      const lost = this._kinds(get).filter((kind) => this._watched(kind, get) && !this._reaches(kind, get));
      const siren = get("siren") && this._entity(get("siren"));
      const lock = this._entity(get("lock"));
      const lockState = this._state(get("lock"))?.state;
      const rows = [
        !detectors.length && point(false, this._t("no_sensors"), this._t("no_sensors_text"), choose("sensors")),
        detectors.length > 0 && !silent.length && !missing.length && point(true, this._n("answering", answer), open.length ? this._t("open_now", { names: names(open) }) : this._t("none_open")),
        silent.length > 0 && point(false, this._n("silent", silent.length), names(silent)),
        missing.length > 0 && point(false, this._n("missing_n", missing.length), names(missing), h("button", { class: "btn", "data-focus": "look", onclick: () => this._go("sensors") }, this._t("look"))),
        detecting.length > 0 && point(false, this._t("detecting"), names(detecting)),
        (lock.missing || !lockState || ["unavailable", "unknown"].includes(lockState)) && point(false, this._t("lock_silent"), lock.name),
        lost.map((kind) => point(false, this._t("no_phone", { kind: this._kind(kind) }), this._t("no_phone_text"), choose("alarms", `alarm:${kind}`))),
        !lost.length && point(true, this._t("phones_fine"), this._t("phones_fine_text")),
        siren ? point(!siren.missing, this._t("siren_fine"), siren.missing ? `${siren.name} (${this._t("missing")})` : siren.name) : point(false, this._t("no_siren"), this._t("no_siren_text"), choose("more")),
      ];
      const status = this._control("status");
      return [
        h("div", { class: "card" },
          h("h2", null, this._t(test ? (on ? "test_on" : "test_off") : "test_unknown")),
          h("p", null, this._t(on ? "test_on_text" : "test_off_text")),
          status && this._row("🏠", this._t("status"), this._hass.formatEntityState ? this._hass.formatEntityState(status) : status.state),
          rows,
          this._draft.size ? h("p", { class: "note" }, this._t("as_saved")) : null,
          this._ending ? this._confirmEnd(detecting) : h("div", { class: "row end" },
            h("button", { class: "btn", "data-focus": "test-alarm", "aria-expanded": String(this._open.has("test")), onclick: () => this._change(() => this._toggle("test")) }, this._t("test_alarm")),
            test && h("button", { class: "btn full", "data-focus": "test-mode", onclick: () => (on ? this._change(() => { this._ending = true; }) : this._call("switch", "turn_on", { entity_id: this._data.controls.test_mode }, "test_started")) }, this._t(on ? "test_end" : "test_start"))),
          this._open.has("test") && h("div", { class: "sub" }, this._testAlarm(this._kinds(get)))),
      ];
    }

    /** Alarms are real from then on, and some at once. */
    _confirmEnd(detecting) {
      const running = this._control("panel")?.attributes.alarms || [];
      const anywhere = this._control("alarm")?.state === "on";
      const warnings = [
        anywhere && (running.length ? this._t("end_running", { kinds: running.map((kind) => this._kind(kind)).join(", ") }) : this._t("end_running_elsewhere")),
        detecting.length > 0 && this._t("end_detecting", { names: detecting.map((item) => item.name).join(", ") }),
      ].filter(Boolean);
      const close = () => { this._ending = false; };
      return h("div", { class: `confirm${warnings.length ? " danger" : ""}`, role: "alertdialog", "aria-label": this._t("test_end") },
        warnings.map((text) => h("p", { class: "warning" }, "⚠️ ", text)),
        h("p", null, this._t("end_text")),
        h("div", { class: "row end" },
          h("button", { class: "btn", "data-focus": "end-no", onclick: () => this._change(close) }, this._t("cancel")),
          h("button", { class: `btn ${warnings.length ? "red" : "full"}`, "data-focus": "end-yes", onclick: () => { close(); this._call("switch", "turn_off", { entity_id: this._data.controls.test_mode }, "test_ended"); } }, this._t(warnings.length ? "end_anyway" : "test_end"))));
    }

    /** Raise a test alarm: with the settings as they are stored. */
    _testAlarm(kinds) {
      const options = kinds.flatMap((kind) => (kind === "intrusion" ? [["intrusion_home", this._t("intrusion_home")], ["intrusion_away", this._t("intrusion_away")]] : [[kind, this._kind(kind)]]));
      const id = kinds.length > 1 ? "any" : kinds[0];
      this._testKind = this._testKind || {};
      const kind = options.some(([option]) => option === this._testKind[id]) ? this._testKind[id] : options[0][0];
      return h("div", { class: "test" },
        options.length > 1 && this._field("", this._t("test_which"), this._select(`test:${id}`, options, kind, (picked) => { this._testKind[id] = picked; }), { help: "", unfold: `test-${id}` }),
        this._data.settings.siren !== null && this._field("", this._t("test_siren"), this._switch(`test-siren:${id}`, this._open.has(`siren:${id}`), () => this._toggle(`siren:${id}`)), { help: "", unfold: `test-siren-${id}` }),
        h("p", null, this._t("test_alarm_text"), this._draft.size ? ` ${this._t("as_saved")}` : ""),
        h("button", { class: "btn full", "data-focus": `test:${id}`, onclick: () => this._call(DOMAIN, "test_alarm", { kind, siren: this._open.has(`siren:${id}`) }, "test_sent") }, this._t("test_send")));
    }

    async _call(domain, service, data, done) {
      try {
        await this._hass.callService(domain, service, data, undefined, false);
        this._message = { text: this._t(done) };
      } catch (err) {
        this._message = { text: `${this._t("failed")} ${err?.message || err}`, bad: true };
      }
      this._render();
    }

    // Sensors

    _tab_sensors() {
      const intrusion = this._sorted(Object.keys(INTRUSION_ROLES));
      const hazards = this._sorted(HAZARD_ROLES);
      const rows = (list) => list.map(({ id, role }) => this._sensorRow(id, role));
      return [
        this._wrong("sensors"),
        this._wrong("confirm"),
        this._errors.filter((error) => error.setting && this._tabOf(error.setting) === "sensors").map((error) =>
          h("div", { class: "card error", role: "alert" }, `${this._label(error.setting)}: ${this._errorText(error)}`)),
        this._card(this._t("intrusion_sensors"), this._t(intrusion.length ? "intrusion_sensors_text" : "none_yet"), rows(intrusion)),
        this._card(this._t("hazard_sensors"), this._t(hazards.length ? "hazard_sensors_text" : "none_yet"), rows(hazards)),
        this._available(),
      ];
    }

    _modesOf(id, role) {
      return this._get("sensor_modes")[id] || this._data.fields.sensor_modes.modes[role];
    }

    _removeSensor(id) {
      for (const role of ROLES) {
        if (this._get(role).includes(id)) this._set(role, without(this._get(role), id));
      }
      // What was set for it goes as well, or storing would be refused.
      const { [id]: _gone, ...modes } = this._get("sensor_modes");
      this._set("sensor_modes", modes);
      this._set("outage_alarm_sensors", without(this._get("outage_alarm_sensors"), id));
      this._setGroup(id, null);
    }

    /** Put a sensor into a confirmation group (a number, "new") or none. */
    _setGroup(id, index) {
      const groups = this._get("confirm_groups").map((group) => ({ ...group, sensors: without(group.sensors, id) }));
      if (index === "new") {
        const { count, window } = this._data.fields.confirm_groups;
        groups.push({ sensors: [id], count: Math.max(2, count.number.min), window: Math.min(60, window.number.max) });
      } else if (index !== null) {
        groups[index].sensors.push(id);
      }
      this._set("confirm_groups", groups.filter((group) => group.sensors.length));
    }

    _setRole(id, role) {
      for (const other of ROLES) {
        if (this._get(other).includes(id)) this._set(other, without(this._get(other), id));
      }
      this._set(role, [...this._get(role), id]);
    }

    _sensorRow(id, role) {
      const entity = this._entity(id);
      const intrusion = role in INTRUSION_ROLES;
      const modes = intrusion ? this._modesOf(id, role) : MODES;
      const unfold = `sensor:${id}`;
      const open = this._open.has(unfold);
      const kind = intrusion ? null : role.replace("_sensors", "");
      const what = intrusion ? this._t(modes.length ? INTRUSION_ROLES[role] : "never") : null;
      const text = [entity.room, what].filter(Boolean).join(" · ");
      const toggleMode = (mode) => {
        const next = MODES.filter((other) => (other === mode) !== modes.includes(other));
        const all = { ...this._get("sensor_modes") };
        if (same(next, this._data.fields.sensor_modes.modes[role])) delete all[id];
        else all[id] = next;
        this._set("sensor_modes", all);
      };
      return [
        h("div", { class: `row${entity.missing ? " gone" : ""}` },
          h("button", { class: "head", "aria-expanded": String(open), "data-focus": unfold, onclick: () => this._change(() => this._toggle(unfold)) },
            h("div", { class: "ic", "aria-hidden": "true" }, ICONS[entity.device_class] || ICONS[role] || ICONS[kind]),
            h("div", { class: "n" }, h("b", null, entity.name), text && h("span", null, text),
              entity.missing && h("span", { class: "badge bad" }, this._t("missing")))),
          entity.missing
            ? h("button", { class: "btn red", "data-focus": `remove:${id}`, onclick: () => this._change(() => this._removeSensor(id)) }, this._t("remove"))
            : intrusion
              ? h("div", { class: "modes", role: "group", "aria-label": `${entity.name}: ${this._t("modes")}`, "data-setting": "sensor_modes" }, MODES.map((mode) =>
                  h("button", { class: "mode", "aria-pressed": String(modes.includes(mode)), "data-focus": `mode:${id}:${mode}`, onclick: () => this._change(() => toggleMode(mode)) }, this._t(`arm_${mode}`))))
              : h("span", { class: "badge" }, this._kind(kind))),
        open && h("div", { class: "sub" }, intrusion ? this._intrusionDetails(id, role) : this._hazardDetails(id, role),
          entity.entity_id && h("div", { class: "id" }, entity.entity_id),
          !entity.missing && h("button", { class: "btn red", "data-focus": `remove:${id}`, onclick: () => this._change(() => this._removeSensor(id)) }, this._t("remove"))),
      ];
    }

    _intrusionDetails(id, role) {
      const outage = this._get("outage_alarm_sensors");
      const groups = this._get("confirm_groups");
      const index = groups.findIndex((group) => group.sensors.includes(id));
      const choices = [
        ["none", this._t("no")],
        ...groups.map((_group, i) => [String(i), this._t("group", { n: i + 1 })]),
        // One that is only for this sensor needs no second one.
        ...(groups.length < this._data.fields.confirm_groups.groups && groups[index]?.sensors.length !== 1 ? [["new", this._t("group_new")]] : []),
      ];
      return [
        this._field(role, this._t("when_open"), this._choice(`role:${id}`, [["entry_sensors", this._t("role_entry_short")], ["perimeter_sensors", this._t("role_perimeter_short")], ["interior_sensors", this._t("role_interior_short")]], role, (picked) => this._setRole(id, picked)), { unfold: `role-${id}` }),
        this._field("outage_alarm_sensors", this._t("when_silent"), this._choice(`outage:${id}`, [["fault", this._t("silent_fault")], ["alarm", this._t("silent_alarm")]], outage.includes(id) ? "alarm" : "fault", (picked) => this._set("outage_alarm_sensors", picked === "alarm" ? [...outage, id] : without(outage, id))), { unfold: `outage-${id}` }),
        this._field("confirm_groups", this._t("together"), this._choice(`group:${id}`, choices, index < 0 ? "none" : String(index), (picked) => this._setGroup(id, picked === "none" ? null : picked === "new" ? "new" : Number(picked))), { help: "", unfold: `group-${id}` }),
        index >= 0 && this._group(index, id),
      ];
    }

    /** How many sensors of a group have to detect, and who else is in it. */
    _group(index, id) {
      const group = this._get("confirm_groups")[index];
      const { count, window } = this._data.fields.confirm_groups;
      const input = (name, { number }, label) => h("input", {
        type: "number", inputmode: "numeric", min: number.min, max: number.max, step: 1, value: group[name], "aria-label": label, "data-focus": `group:${id}:${name}`,
        oninput: (event) => {
          const groups = this._get("confirm_groups").map((other, i) => (i === index ? { ...other, [name]: Number(event.target.value) } : other));
          this._set("confirm_groups", groups);
          this._renderBar();
        },
      });
      const others = without(group.sensors, id).map((other) => this._entity(other).name).join(", ");
      return h("div", { class: "group" },
        h("span", null, this._t("group_count")), input("count", count, this._t("group_count")),
        h("span", null, this._t("group_window")), input("window", window, this._t("group_window")), h("span", { class: "unit" }, "s"),
        h("div", { class: "explain" }, others ? this._t("group_with", { names: others }) : this._t("group_alone")));
    }

    _hazardDetails(id, role) {
      return this._field(role, this._t("detects"), this._select(`kind:${id}`, HAZARDS.map((kind) => [`${kind}_sensors`, this._kind(kind)]), role, (picked) => this._setRole(id, picked)), { unfold: `kind-${id}` });
    }

    _available() {
      const used = new Set(this._sensors().map(({ id }) => this._entity(id).entity_id));
      const removed = ROLES.flatMap((role) => this._data.settings[role].map((id) => ({ id, role, ...this._entity(id) }))).filter((item) => !item.missing);
      const list = [...removed, ...this._data.available].filter((item) => !used.has(item.entity_id));
      const shown = this._open.has("available") ? list : list.slice(0, SHOWN);
      const add = (id, role) => this._change(() => {
        this._set(role, [...this._get(role), id]);
        this._open.add(`sensor:${id}`);
      });
      return this._card(this._t("available"), this._t(list.length ? "available_text" : "available_none"),
        shown.map((item) => this._row(ICONS[item.device_class] || ICONS[item.role] || "•", item.name, [item.room, item.role in INTRUSION_ROLES ? null : this._kind(item.role.replace("_sensors", ""))].filter(Boolean).join(" · "),
          h("button", { class: "btn", "aria-label": this._t("add_name", { name: item.name }), "data-focus": `add:${item.id}`, onclick: () => add(item.id, item.role) }, this._t("add")))),
        list.length > shown.length && h("div", { class: "row end" }, h("button", { class: "btn", "data-focus": "available", onclick: () => this._change(() => this._open.add("available")) }, this._t("show_all", { n: list.length }))),
        h("div", { class: "row" }, this._search("sensor", this._t("other_sensor"), ["binary_sensor"], [...used], (id) => {
          this._pick(id);
          const role = { smoke: "smoke_sensors", moisture: "water_sensors", gas: "gas_sensors", carbon_monoxide: "carbon_monoxide_sensors", heat: "heat_sensors", motion: "interior_sensors", occupancy: "interior_sensors", presence: "interior_sensors" }[this._picked.get(id).device_class] || "perimeter_sensors";
          this._set(role, [...this._get(role), id]);
          this._open.add(`sensor:${id}`);
        })));
    }

    // Alarms

    _summary(kind) {
      const phones = this._get(`${kind}_recipients`).length;
      const reaches = this._reaches(kind);
      const watched = this._watched(kind);
      const parts = watched ? [] : [this._t("no_sensor_yet")];
      if (!reaches) parts.push(this._t("no_phones"));
      else parts.push(reaches === kind ? this._n("phones", phones) : this._t("phones_like", { kind: this._kind(reaches) }));
      const time = this._duration(this._get(`${kind}_siren_duration`) ?? 0);
      if (!this._get("siren")) {
        parts.push(this._t("siren_off"));
      } else if (kind === "intrusion") {
        const [home, away] = ["siren_home", "siren_away"].map((name) => this._control(name)?.state === "on");
        parts.push(home && away ? this._t("siren_time", { time }) : away ? this._t("siren_away", { time }) : home ? this._t("siren_home", { time }) : this._t("siren_off"));
      } else {
        parts.push(this._get(`${kind}_siren`) ? this._t("siren_time", { time }) : this._t("siren_off"));
      }
      if (kind !== "intrusion") parts.push(this._t(this._get(`${kind}_end`) === "auto" ? "ends_auto" : "ends_button"));
      return h("span", { class: watched && !reaches ? "attention" : "" }, parts.join(" · "));
    }

    _tab_alarms() {
      const kinds = this._kinds();
      const absent = LATER.filter((kind) => !kinds.includes(kind));
      return [
        this._wrong("push"),
        kinds.map((kind) => {
          const unfold = `alarm:${kind}`;
          const open = this._open.has(unfold);
          return h("div", { class: "card", "data-kind": kind },
            h("button", { class: "row head top", "aria-expanded": String(open), "data-focus": unfold, onclick: () => this._change(() => this._toggle(unfold)) },
              h("div", { class: "ic", "aria-hidden": "true" }, ICONS[kind]),
              h("div", { class: "n" }, h("b", null, this._kind(kind)), this._summary(kind)),
              h("span", { class: "badge", "aria-hidden": "true" }, open ? "▴" : "▾")),
            open && h("div", { class: "form" }, this._alarm(kind)));
        }),
        absent.length ? h("p", { class: "note" }, this._t("later_kinds", { kinds: absent.map((kind) => this._kind(kind)).join(", ") })) : null,
      ];
    }

    _phoneChips(kind) {
      const key = `${kind}_recipients`;
      const picked = this._get(key);
      const free = this._data.phones.filter((phone) => !phone.missing && !picked.includes(phone.id));
      const set = (phones) => {
        this._set(key, phones);
        const allowed = this._get(`${kind}_acknowledgers`);
        this._set(`${kind}_acknowledgers`, allowed.filter((id) => phones.includes(id)));
      };
      return [
        h("div", { class: "chips" },
          picked.map((id) => this._chip(this._name(id), () => set(without(picked, id)), { missing: this._data.phones.find((p) => p.id === id)?.missing, focus: `remove:${key}:${id}` })),
          !picked.length && h("span", { class: this._watched(kind) && !this._reaches(kind) ? "attention" : "" }, this._reaches(kind) ? this._t("phones_like", { kind: this._kind(this._reaches(kind)) }) : this._t("no_phones")),
          free.length ? this._select(key, [["", `+ ${this._t("phone")}`], ...free.map((phone) => [phone.id, phone.name])], "", (id) => id && set([...picked, id])) : null),
        !this._data.phones.some((phone) => !phone.missing) && h("div", { class: "explain" }, this._t("no_app")),
      ];
    }

    _acknowledgers(kind) {
      const key = `${kind}_acknowledgers`;
      const allowed = this._get(key);
      return h("div", { class: "modes", role: "group" },
        h("button", { class: "mode", "aria-pressed": String(!allowed.length), "data-focus": `ack:${kind}:all`, onclick: () => this._change(() => this._set(key, [])) }, this._t("everybody")),
        this._get(`${kind}_recipients`).map((id) =>
          h("button", { class: "mode", "aria-pressed": String(allowed.includes(id)), "data-focus": `ack:${kind}:${id}`, onclick: () => this._change(() => this._set(key, allowed.includes(id) ? without(allowed, id) : [...allowed, id])) }, this._name(id))));
    }

    _alarm(kind) {
      const critical = this._get("critical_alarms");
      const hazard = kind !== "intrusion";
      const ends = `${kind}_end`;
      const siren = `${kind}_siren`;
      // Without a siren, its settings would look as if there was one.
      const there = this._get("siren") !== null;
      return [
        this._field(`${kind}_recipients`, this._t("who_gets"), this._phoneChips(kind)),
        this._field(`${kind}_acknowledgers`, this._t("who_stops"), this._get(`${kind}_recipients`).length ? this._acknowledgers(kind) : h("span", { class: "dim" }, this._t("who_stops_none"))),
        this._field("critical_alarms", this._t("critical"), this._switch(`critical:${kind}`, critical.includes(kind), () => this._set("critical_alarms", critical.includes(kind) ? without(critical, kind) : [...critical, kind])), { unfold: `critical-${kind}` }),
        !there && this._field("", this._t("siren"), [h("span", { class: "dim" }, this._t("no_siren")), h("button", { class: "btn", "data-focus": `choose:more:${kind}`, onclick: () => this._go("more") }, this._t("choose"))], { help: "", unfold: `no-siren-${kind}` }),
        there && hazard && this._field(siren, this._t("siren"), this._boolean(siren)),
        there && !hazard && this._field("", this._t("siren"), ["siren_home", "siren_away"].map((name) => {
          // Switches of House Alarm, not settings: they also are on the device.
          const state = this._control(name);
          return h("button", { class: "btn state", "data-focus": name, onclick: () => this.dispatchEvent(new CustomEvent("hass-more-info", { bubbles: true, composed: true, detail: { entityId: this._data.controls[name] } })) },
            `${this._t(name === "siren_home" ? "someone_home" : "nobody_home")}: ${this._t(state?.state === "on" ? "on" : "off")}`);
        }), { help: "", unfold: "siren-switches" }),
        there && this._field(`${kind}_siren_duration`, this._t("siren_for"), this._number(`${kind}_siren_duration`)),
        hazard && this._field(ends, this._t("ends"), this._choice(ends, [["button", this._t("ends_button_only")], ["auto", this._t("ends_auto_too")]], this._get(ends), (picked) => this._set(ends, picked))),
        hazard && this._get(ends) === "auto" && this._field(`${kind}_max_duration`, this._t("ends_after"), this._number(`${kind}_max_duration`)),
        this._field(`${kind}_script`, this._t("script"), this._entityField(`${kind}_script`)),
        this._alarmTexts(kind),
        h("div", { class: "field" }, h("div", { class: "label" }, this._t("test_alarm")), h("div", { class: "control" }, this._testAlarm([kind]))),
      ];
    }

    _alarmTexts(kind) {
      const unfold = `texts:${kind}`;
      const texts = kind === "intrusion" ? ["intrusion_home", "intrusion_away"] : [kind];
      const keys = texts.flatMap((text) => [`${text}_title`, `${text}_message`]);
      const own = keys.some((key) => this._get(key) !== null);
      const open = this._open.has(unfold);
      return [
        h("div", { class: "field" },
          h("div", { class: "label" }, this._t("text")),
          h("div", { class: "control" },
            h("span", { class: "dim" }, this._t(own ? "text_own" : "text_default")),
            h("button", { class: "btn", "aria-expanded": String(open), "data-focus": unfold, onclick: () => this._change(() => this._toggle(unfold)) }, this._t(open ? "close" : "change")),
            own && h("button", { class: "btn", "data-focus": `default:${kind}`, onclick: () => this._change(() => keys.forEach((key) => this._set(key, null))) }, this._t("text_reset")))),
        open && keys.map((key) => {
          const input = h(key.endsWith("_message") ? "textarea" : "input", {
            rows: key.endsWith("_message") ? 3 : null, "data-focus": `text:${key}`,
            oninput: (event) => {
              const value = event.target.value;
              this._set(key, !value.trim() || value === this._data.texts[key] ? null : value);
              this._renderBar();
            },
          });
          input.value = this._get(key) ?? this._data.texts[key];
          return this._field(key, this._label(key), input);
        }),
        open && h("p", { class: "note" }, this._t("text_names", { names: "{room}, {sensor}, {time}, {people}, {partition}" })),
      ];
    }

    // Arming

    _tab_arming() {
      const [start, end] = [this._get("home_window_start"), this._get("home_window_end")];
      const time = (key) => h("input", {
        type: "time", value: (this._get(key) || "").slice(0, 5), "aria-label": this._label(key), "data-focus": `time:${key}`,
        oninput: (event) => {
          this._set(key, event.target.value ? `${event.target.value}:00`.slice(0, 8) : null);
          this._renderBar();
        },
      });
      const delay = (key) => h("div", { class: `cell${this._errors.some((e) => e.setting === key) ? " wrong" : ""}`, "data-setting": key }, this._labelled(this._number(key), this._label(key)),
        this._errors.filter((e) => e.setting === key).map((e) => h("div", { class: "error" }, this._errorText(e))));
      const names = this._get("home_ssids");
      const addName = (event) => {
        const input = event.target.closest(".add").querySelector("input");
        const name = input.value.trim();
        if (name && !names.includes(name)) this._change(() => this._set("home_ssids", [...names, name]));
      };
      return [
        this._wrong("general"),
        this._card(this._t("lock_title"), null, h("div", { class: "form" },
          this._field("lock", this._t("lock"), this._entityField("lock")),
          this._field("persons", this._t("residents"), this._entitiesField("persons", this._t("person"))),
          this._field("strict_unlock", this._t("unlock_enough"), [this._boolean("strict_unlock", { invert: true }), h("span", { class: "dim" }, this._t(this._get("strict_unlock") ? "unlock_not_enough_text" : "unlock_enough_text"))]),
          this._field("presence_sources", this._t("presence"), this._entitiesField("presence_sources", this._t("presence_add"))),
          this._field("home_ssids", this._t("ssids"), [
            h("div", { class: "chips" }, names.map((name) => this._chip(name, () => this._set("home_ssids", without(names, name)), { focus: `remove:ssid:${name}` }))),
            h("div", { class: "add" }, h("input", { type: "text", "aria-label": this._t("ssids"), "data-focus": "ssid", onkeydown: (event) => { if (event.key === "Enter") addName(event); } }), h("button", { class: "btn", "data-focus": "ssid-add", onclick: addName }, this._t("add"))),
          ]))),
        this._card(this._t("delays"), this._t("delays_text"), h("div", { class: "grid" },
          h("b", null), h("b", null, this._t("someone_home")), h("b", null, this._t("nobody_home")),
          h("span", null, this._t("after_locking")), delay("home_exit_delay"), delay("away_exit_delay"),
          h("span", null, this._t("after_opening")), delay("home_entry_delay"), delay("away_entry_delay"))),
        this._card(this._t("window_title"), this._t(start || end ? "window_on" : "window_off"), h("div", { class: "form" },
          this._field("home_window_start", this._t("window"), [
            this._switch("home-window", Boolean(start || end), () => {
              this._set("home_window_start", start || end ? null : "22:00:00");
              this._set("home_window_end", start || end ? null : "06:00:00");
            }, this._t("window_title")),
            (start || end) && h("span", { class: "times", "data-setting": "home_window_end" }, time("home_window_start"), " – ", time("home_window_end")),
            this._errors.filter((e) => e.setting === "home_window_end").map((e) => h("div", { class: "error" }, this._errorText(e))),
          ]))),
      ];
    }

    _labelled(nodes, label) {
      nodes[0].setAttribute("aria-label", label);
      return nodes;
    }

    // Partitions and users

    _tab_people() {
      const { partitions, users } = this._data;
      const link = h("a", { class: "btn", href: INTEGRATION }, this._t("manage"));
      const where = (user) => (user.partitions.includes("all") ? this._t("everywhere") : partitions.filter((p) => user.partitions.includes(p.id)).map((p) => p.name).concat(user.partitions.includes("main") ? [this._data.title] : []).join(", "));
      return [
        this._card(this._t("partitions"), null,
          this._row("🏠", this._data.title, this._n("sensors_n", this._sensors().length)),
          partitions.map((partition) => this._row("🏘️", partition.name, `${this._n("sensors_n", partition.sensors)} · ${this._t(partition.armed_by === "hand" ? "by_hand" : "with_house")}`)),
          h("div", { class: "row end" }, link)),
        this._card(this._t("users"), users.length ? null : this._t("no_users"),
          users.map((user) => this._row("👤", user.name, user.enabled ? [["arm", "disarm", "acknowledge"].filter((right) => user.rights.includes(right)).map((right) => this._t(`right_${right}`)).join(", "), where(user)].filter(Boolean).join(" · ") : this._t("disabled"))),
          h("div", { class: "row end" }, link.cloneNode(true))),
      ];
    }

    // More

    _tab_more() {
      const siren = this._get("siren");
      const tones = siren && this._state(siren)?.attributes.available_tones;
      const known = (Array.isArray(tones) ? tones : Object.values(tones || {})).map(String);
      const tone = this._get("siren_tone");
      const volume = this._get("siren_volume");
      const toneField = known.length
        ? this._select("siren_tone", [["", this._t("siren_default")], ...[...new Set([...known, ...(tone ? [tone] : [])])].map((name) => [name, name])], tone || "", (picked) => this._set("siren_tone", picked || null))
        : h("input", { type: "text", value: tone || "", "data-focus": "siren_tone", oninput: (event) => { this._set("siren_tone", event.target.value.trim() || null); this._renderBar(); } });
      const topic = h("input", { type: "text", value: this._get("mqtt_topic"), "data-focus": "mqtt_topic", oninput: (event) => { this._set("mqtt_topic", event.target.value); this._renderBar(); } });
      return [
        this._card(this._t("siren"), null, h("div", { class: "form" },
          this._field("siren", this._t("siren_which"), this._entityField("siren")),
          this._field("siren_tone", this._t("tone"), toneField),
          this._field("siren_volume", this._t("volume"), [
            this._switch("volume", volume !== null, () => this._set("siren_volume", volume === null ? 100 : null), this._t("volume")),
            volume === null ? h("span", { class: "dim" }, this._t("siren_default")) : this._labelled(this._number("siren_volume"), this._t("volume")),
          ]))),
        this._card(this._t("rare"), null, h("div", { class: "form" },
          this._field("test_mode_duration", this._t("test_mode_ends"), [this._number("test_mode_duration"), h("span", { class: "dim" }, this._t("test_mode_zero"))]),
          this._field("fault_delay", this._t("fault_after"), this._number("fault_delay")),
          this._field("confirmation", this._t("receipts"), this._boolean("confirmation")),
          this._field("confirmation_timeout", this._t("receipts_after"), this._number("confirmation_timeout")),
          this._field("code_arm_required", this._t("code_arm"), this._boolean("code_arm_required")))),
        this._card("MQTT", null, h("div", { class: "form" },
          this._field("mqtt_state", this._label("mqtt_state"), this._boolean("mqtt_state")),
          this._field("mqtt_commands", this._label("mqtt_commands"), this._boolean("mqtt_commands")),
          this._field("mqtt_topic", this._label("mqtt_topic"), topic))),
        h("p", { class: "note" }, this._t("dialog_note")),
        h("p", { class: "note" }, `House Alarm · ${this._t("page_version", { version: PAGE_VERSION })}`),
      ];
    }

    _style() {
      const style = document.createElement("style");
      style.textContent = `
        :host {
          --line: var(--divider-color, #ccc); --card: var(--card-background-color, #fff);
          --text: var(--primary-text-color, #212121); --dim: var(--secondary-text-color, #727272);
          --pri: var(--primary-color, #03a9f4); --soft: color-mix(in srgb, var(--secondary-background-color, #e5e5e5) 50%, var(--card));
          --warn: var(--warning-color, #ffa600); --bad: var(--error-color, #db4437); --ok: var(--success-color, #43a047);
          display: flex; flex-direction: column; min-height: 100vh; box-sizing: border-box;
          background: var(--primary-background-color, #fafafa); color: var(--text);
          font-family: var(--ha-font-family-body, Roboto, "Noto Sans", sans-serif); font-size: 14px; line-height: 1.45;
        }
        *, *::before { box-sizing: border-box; }
        /* Status bar and home indicator of a phone. Older versions of Home Assistant leave no room for them. */
        :host { --top: var(--safe-area-inset-top, 0px); --bottom: var(--safe-area-inset-bottom, 0px); }
        :host([bare]) { padding-top: var(--top); padding-bottom: var(--bottom); }
        header::before, .bar::after { content: ""; position: absolute; left: 0; right: 0; background: inherit; }
        header::before { bottom: 100%; height: var(--top); } .bar::after { top: 100%; height: var(--bottom); }
        header { position: sticky; top: var(--top); z-index: 3; display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px); padding: 0 12px;
          background: var(--app-header-background-color, var(--pri)); color: var(--app-header-text-color, #fff); border-bottom: var(--app-header-border-bottom, none); }
        h1 { font-size: 20px; font-weight: 400; margin: 0 8px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .icon { all: unset; cursor: pointer; width: 44px; height: 44px; display: grid; place-items: center; font-size: 20px; border-radius: 50%; flex: none; }
        nav { position: sticky; top: calc(var(--header-height, 56px) + var(--top)); z-index: 2; display: flex; gap: 4px; padding: 0 12px; overflow-x: auto; scrollbar-width: none; background: var(--primary-background-color, #fafafa); border-bottom: 1px solid var(--line); }
        nav button { all: unset; cursor: pointer; padding: 12px 14px; color: var(--dim); white-space: nowrap; border-bottom: 2px solid transparent; }
        nav button[aria-selected="true"] { color: var(--pri); border-color: var(--pri); }
        nav button.wrong::after { content: " ●"; color: var(--bad); }
        main { flex: 1; width: 100%; max-width: 980px; margin: 0 auto; padding: 18px 16px 32px; }
        .card { background: var(--card); border: 1px solid var(--line); border-radius: var(--ha-card-border-radius, 12px); margin-bottom: 14px; overflow: hidden; }
        .card > h2 { font-size: 16px; font-weight: 500; margin: 0; padding: 14px 16px 4px; }
        .card > p { margin: 0; padding: 0 16px 12px; color: var(--dim); }
        .card.warn { border-color: var(--warn); } .card.error { border-color: var(--bad); padding: 12px 16px; }
        .row { display: flex; align-items: center; gap: 12px; padding: 11px 16px; border-top: 1px solid var(--line); }
        .row.top { border-top: 0; } .row.end { justify-content: flex-end; flex-wrap: wrap; }
        .row.gone { background: color-mix(in srgb, var(--warn) 12%, transparent); }
        .n { flex: 1; min-width: 0; } .n b { font-weight: 500; display: block; overflow-wrap: anywhere; }
        .n span { color: var(--dim); font-size: 12.5px; display: block; overflow-wrap: anywhere; } .n span.badge { display: inline-block; }
        .head { all: unset; box-sizing: border-box; cursor: pointer; display: flex; align-items: center; gap: 12px; flex: 1; min-width: 0; }
        .head.row { width: 100%; padding: 11px 16px; }
        .ic { width: 34px; height: 34px; border-radius: 50%; background: var(--soft); display: grid; place-items: center; flex: none; font-size: 16px; }
        .modes, .chips { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; } .chips:empty { display: none; }
        .mode { all: unset; cursor: pointer; font-size: 12.5px; padding: 6px 11px; border-radius: 99px; border: 1px solid var(--line); color: var(--dim); }
        .mode[aria-pressed="true"], .seg input:checked + span { background: color-mix(in srgb, var(--pri) 22%, var(--card)); color: var(--text); }
        .mode[aria-pressed="true"] { border-color: var(--pri); }
        .badge { font-size: 12px; color: var(--dim); border: 1px solid var(--line); border-radius: 99px; padding: 3px 9px; white-space: nowrap; }
        .badge.bad, .attention { color: var(--text) !important; } .badge.bad { border-color: var(--warn); background: color-mix(in srgb, var(--warn) 25%, transparent); margin-top: 4px; }
        .attention::before { content: "⚠️ "; }
        .btn { all: unset; cursor: pointer; color: var(--pri); padding: 8px 12px; border-radius: 99px; white-space: nowrap; text-align: center; }
        .btn.full { background: var(--pri); color: var(--text-primary-color, #fff); font-weight: 500; }
        .btn.red { color: var(--bad); } .confirm .btn.red { background: var(--bad); color: #fff; font-weight: 500; }
        .btn.state { border: 1px solid var(--line); margin-inline-end: 6px; }
        .btn:disabled { opacity: .5; cursor: default; }
        .sub { background: var(--soft); border-top: 1px solid var(--line); padding: 8px 16px 12px 62px; }
        .sub .btn.red { padding-inline-start: 0; } .id { color: var(--dim); font-size: 12px; padding: 6px 0; overflow-wrap: anywhere; }
        .form { border-top: 1px solid var(--line); padding: 8px 16px 14px; }
        .field { display: grid; grid-template-columns: 210px 1fr; gap: 4px 16px; padding: 8px 0; align-items: start; }
        .sub .field { grid-template-columns: 1fr auto; }
        .label { display: flex; align-items: center; gap: 6px; min-height: 36px; color: var(--dim); } .sub .label { color: var(--text); }
        .control { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-height: 36px; min-width: 0; }
        .help { all: unset; cursor: pointer; width: 20px; height: 20px; border-radius: 50%; border: 1px solid var(--line); display: grid; place-items: center; font-size: 12px; color: var(--dim); flex: none; }
        .explain { flex-basis: 100%; color: var(--dim); font-size: 12.5px; max-width: 62ch; }
        .error { flex-basis: 100%; color: var(--bad); } .field.wrong input, .cell.wrong input { border-color: var(--bad); }
        .dim, .unit { color: var(--dim); } .note { color: var(--dim); font-size: 12.5px; margin: 4px 4px 14px; }
        input, select, textarea { font: inherit; color: var(--text); background: var(--soft); border: 1px solid transparent; border-radius: 8px; padding: 8px 11px; min-height: 38px; max-width: 100%; }
        .sub input, .sub select { background: var(--card); } option { background: var(--card); color: var(--text); }
        input[type="number"] { width: 92px; } textarea { width: 100%; resize: vertical; } .field input[type="text"], .field input:not([type]) { width: min(420px, 100%); }
        .seg { display: inline-flex; flex-wrap: wrap; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; background: var(--card); }
        .seg label { cursor: pointer; position: relative; } .seg input { position: absolute; opacity: 0; inset: 0; min-height: 0; margin: 0; width: 100%; }
        .seg span { display: block; padding: 8px 11px; font-size: 13px; color: var(--dim); }
        .sw { all: unset; cursor: pointer; width: 40px; height: 24px; border-radius: 99px; background: var(--disabled-color, #9e9e9e); position: relative; flex: none; }
        .sw::before { content: ""; position: absolute; width: 18px; height: 18px; border-radius: 50%; background: #fff; top: 3px; left: 3px; transition: left .15s; }
        .sw[aria-checked="true"] { background: var(--pri); } .sw[aria-checked="true"]::before { left: 19px; }
        .chip-x { display: inline-flex; align-items: center; background: var(--soft); border-radius: 8px; padding-inline-start: 11px; overflow-wrap: anywhere; } .chip-x.missing { outline: 1px solid var(--warn); }
        .chip-x button { all: unset; cursor: pointer; padding: 8px 10px; color: var(--dim); }
        .search { display: flex; flex-wrap: wrap; gap: 8px; width: 100%; } .search input { flex: 1; min-width: 160px; }
        .hits { flex-basis: 100%; max-height: 300px; overflow: auto; border: 1px solid var(--line); border-radius: 8px; }
        .hit { all: unset; box-sizing: border-box; display: block; width: 100%; cursor: pointer; padding: 8px 12px; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
        .hit b { font-weight: 500; display: block; } .hit span, .more { color: var(--dim); font-size: 12px; } .more { padding: 8px 12px; }
        .add { display: flex; gap: 6px; flex: 1 1 240px; max-width: 420px; } .add input { flex: 1; min-width: 0; } .group { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 4px 0 8px; }
        .grid { display: grid; grid-template-columns: 1fr 150px 150px; gap: 8px 14px; padding: 12px 16px; border-top: 1px solid var(--line); align-items: center; } .grid b { font-weight: 500; color: var(--dim); font-size: 12.5px; }
        .grid .unit { display: inline-block; margin-inline-start: 6px; } .times { white-space: nowrap; }
        .dot { width: 10px; height: 10px; border-radius: 50%; flex: none; } .dot.ok { background: var(--ok); } .dot.warn { background: var(--warn); }
        .test p { margin: 4px 0 10px; color: var(--dim); } .confirm { border-top: 1px solid var(--line); padding: 12px 16px 4px; } .confirm p { margin: 0 0 8px; } .confirm .row { border: 0; padding: 4px 0 8px; } .confirm.danger { background: color-mix(in srgb, var(--bad) 10%, transparent); } .warning { font-weight: 500; }
        .bar { position: sticky; bottom: var(--bottom); z-index: 3; display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; padding: 10px 16px; background: var(--card); border-top: 1px solid var(--line); } .bar.empty { display: none; }
        .message { flex: 1 1 260px; outline: none; } .message.bad { color: var(--bad); font-weight: 500; } .count { color: var(--dim); }
        button:focus-visible, a:focus-visible, input:focus-visible, select:focus-visible, textarea:focus-visible, .seg input:focus-visible + span { outline: 2px solid var(--pri); outline-offset: 1px; } header :focus-visible { outline-color: currentColor; }
        @media (max-width: 640px) {
          main { padding: 12px 8px 24px; } .row { flex-wrap: wrap; } .row > .modes { width: 100%; } .sub { padding-inline-start: 16px; }
          .field, .sub .field { grid-template-columns: 1fr; gap: 0; } .grid { grid-template-columns: 1fr 1fr; } .grid > span { grid-column: 1 / -1; } .grid > b:first-child { display: none; }
          .row > .modes .mode { flex: 1; text-align: center; padding: 8px 4px; font-size: 12px; } .head:not(.row) { flex-basis: 60%; } .row.end .btn { flex: 1; } h1 { font-size: 18px; }
        }
      `;
      return style;
    }
  }

  if (!customElements.get("house-alarm-settings")) customElements.define("house-alarm-settings", HouseAlarmSettings);
})();
