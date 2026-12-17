/*
 * House Alarm settings: the page behind the integration, for administrators.
 *
 * It reads all settings at once and stores only what was changed: those of the
 * house with one button, every further partition and every user with their own.
 * What can be entered comes from House Alarm (the rules of its dialogs), the
 * texts from translations/<language>.json.
 *
 * A code is never read, only sent. What was typed in is forgotten as soon as its
 * card is folded, the tab is left or it was stored.
 *
 * Every name that comes from Home Assistant is set as text, never as HTML.
 */
(() => {
  const PAGE_VERSION = "6";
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
  // What a sensor that was searched for is probably for.
  const SUGGESTED_ROLES = {
    smoke: "smoke_sensors", moisture: "water_sensors", gas: "gas_sensors", carbon_monoxide: "carbon_monoxide_sensors", heat: "heat_sensors",
    motion: "interior_sensors", occupancy: "interior_sensors", presence: "interior_sensors",
  };
  const RIGHTS = ["arm", "disarm", "acknowledge"];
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
  // So long a code can be read after "Show".
  const READABLE = 5000;

  // Where the changes are that were not stored when the page was left. Home
  // Assistant takes a page away when nobody looks at it for a while, and puts
  // another version there after an update: that one has to find them, too.
  const KEPT = Symbol.for("house_alarm.settings.kept");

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

  /**
   * The settings of the house, of a partition or of a user: what is stored, and
   * what was changed on the page. Each of them is stored on its own.
   */
  class Form {
    constructor(kind, id, stored) {
      this.kind = kind;
      // None for the house, nor for what does not exist yet.
      this.id = id;
      this.stored = stored;
      this.draft = new Map();
      // A new code. It is not in the draft, which is kept when the page is left.
      this.code = "";
      this.errors = [];
      // Settings that somebody else changed as well.
      this.clashes = [];
      this.message = null;
      this.saving = false;
      // Whether it is asked if this is to be deleted.
      this.asking = false;
    }

    /** A form that was kept, maybe by another version of the page. */
    static from(form) {
      return form instanceof Form ? form : Object.assign(new Form(), form, { saving: false });
    }

    get house() {
      return this.kind === "house";
    }

    get isNew() {
      return !this.house && this.id === null;
    }

    get changes() {
      return this.draft.size + (this.code ? 1 : 0);
    }

    /** A name of something on the page: those of the house are as they are. */
    at(name) {
      return this.house ? name : `${this.kind}:${this.id ?? "new"}/${name}`;
    }

    /** The value of a setting as it is on the page now. */
    get(key) {
      return this.draft.has(key) ? this.draft.get(key) : this.stored.settings[key];
    }

    isList(key) {
      return Array.isArray(this.stored.settings[key]) && key !== "confirm_groups";
    }

    set(key, value) {
      const stored = this.stored.settings[key];
      if (Array.isArray(value) && this.isList(key)) {
        // Taken out and put back in is no change.
        value = [...stored.filter((item) => value.includes(item)), ...value.filter((item) => !stored.includes(item))];
      }
      if (same(value, stored)) this.draft.delete(key);
      else this.draft.set(key, value);
      this.touched(key);
    }

    setCode(code) {
      this.code = code;
      this.touched("code");
    }

    /** What was wrong with it is not known any more. */
    touched(key) {
      this.errors = this.errors.filter((error) => error.setting !== key && error.setting !== null);
      this.clashes = this.clashes.filter((other) => other !== key || this.draft.has(key));
      this.message = null;
    }

    discard() {
      this.draft.clear();
      this.code = "";
      this.errors = [];
      this.clashes = [];
      this.message = null;
    }

    /** Go on from what is stored now, and keep what was entered. */
    rebase(stored) {
      const clashes = new Set(this.clashes);
      for (const [key, mine] of [...this.draft]) {
        if (!(key in stored.settings)) {
          // Another version of the page had it.
          this.draft.delete(key);
          continue;
        }
        const before = this.stored.settings[key];
        const theirs = stored.settings[key];
        let value = mine;
        if (!same(before, theirs)) {
          // Both changed it. Lists go together, for the rest somebody has to look.
          if (key === "sensor_modes") value = mergeModes(before, mine, theirs);
          else if (this.isList(key)) value = mergeLists(before, mine, theirs);
          if (!same(value, theirs)) clashes.add(key);
        }
        if (same(value, theirs)) this.draft.delete(key);
        else this.draft.set(key, value);
      }
      this.stored = stored;
      this._withoutGoneSensors();
      this.clashes = [...clashes].filter((key) => this.draft.has(key));
    }

    /** A sensor can be in another partition now. What was changed for it here goes as well. */
    _withoutGoneSensors() {
      if (this.kind === "user") return;
      const here = new Set(Object.keys(INTRUSION_ROLES).flatMap((role) => this.get(role)));
      const only = (list) => list.filter((id) => here.has(id));
      const rest = {
        sensor_modes: (modes) => Object.fromEntries(only(Object.keys(modes)).map((id) => [id, modes[id]])),
        outage_alarm_sensors: only,
        confirm_groups: (groups) => groups.map((group) => ({ ...group, sensors: only(group.sensors) })).filter((group) => group.sensors.length),
      };
      for (const [key, left] of Object.entries(rest)) {
        if (!this.draft.has(key)) continue;
        const value = left(this.draft.get(key));
        if (same(value, this.stored.settings[key])) this.draft.delete(key);
        else this.draft.set(key, value);
      }
    }
  }

  class HouseAlarmSettings extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._tab = "overview";
      // Rows and cards that are unfolded, and texts that explain a setting.
      this._open = new Set();
      this._house = new Form("house", null, null);
      // Partitions and users that were unfolded, by the name of their card.
      this._forms = new Map();
      // Entities that were picked here and that House Alarm has not named yet.
      this._picked = new Map();
      this._warnBeforeLeaving = (event) => {
        if (this._unsaved()) event.preventDefault();
      };
    }

    _everyForm() {
      return [this._house, ...this._forms.values()];
    }

    _unsaved() {
      return this._everyForm().some((form) => form.changes);
    }

    connectedCallback() {
      window.addEventListener("beforeunload", this._warnBeforeLeaving);
      if (this._hass && !this._data) this._load();
    }

    disconnectedCallback() {
      window.removeEventListener("beforeunload", this._warnBeforeLeaving);
      this._forgetCodes();
      if (this._unsaved()) window[KEPT] = { house: this._house, forms: this._forms, picked: this._picked, tab: this._tab, open: this._open };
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
      try {
        const language = this._hass.locale?.language || this._hass.language || "en";
        const [texts, data] = await Promise.all([
          this._hass.callWS({ type: `${DOMAIN}/settings/texts`, language }),
          this._hass.callWS({ type: `${DOMAIN}/settings/get` }),
        ]);
        // Taken away in the meantime: what was kept is for the one that comes next.
        if (!this.isConnected) return;
        this._texts = texts;
        const left = window[KEPT];
        if (left) {
          window[KEPT] = null;
          this._house = Form.from(left.house);
          this._forms = new Map([...left.forms].map(([card, form]) => [card, Form.from(form)]));
          this._picked = left.picked;
          this._tab = TABS.includes(left.tab) ? left.tab : this._tab;
          this._open = left.open;
        }
        this._accept(data);
      } catch (err) {
        // Maybe without any text: House Alarm did not answer.
        this._broken = err?.message || String(err);
      }
      this._render();
    }

    /** Take over what is stored now, and keep what was entered. */
    _accept(data) {
      this._data = data;
      this._house.rebase(data);
      for (const [card, form] of this._forms) {
        const stored = this._stored(form);
        if (stored) form.rebase(stored);
        else this._forms.delete(card);
      }
    }

    /** What is stored of a partition or a user; a new one starts with the defaults. */
    _stored({ kind, id }) {
      if (id === null) return { settings: this._data[`new_${kind}`] };
      return this._data[`${kind}s`].find((item) => item.id === id);
    }

    /** The form of a partition or a user, or of a new one. */
    _form(kind, id) {
      const card = `${kind}:${id ?? "new"}`;
      if (!this._forms.has(card)) this._forms.set(card, new Form(kind, id, this._stored({ kind, id })));
      return this._forms.get(card);
    }

    async _save(form = this._house) {
      if (form.saving || !form.changes) return;
      form.saving = true;
      form.message = null;
      this._renderBar(form);
      try {
        const result = await this._send(form);
        if (result.saved) {
          form.discard();
          if (form.isNew) {
            this._forget(form);
            this._open.add(`${form.kind}:${result.id}`);
          }
          this._accept(result);
          if (form.isNew) form = this._form(form.kind, result.id);
          form.message = { text: this._t("saved") };
        } else {
          form.errors = result.errors;
          form.message = { text: this._t("not_saved"), bad: true };
          if (form.house) this._show(result.errors[0]);
        }
      } catch (err) {
        await this._failed(form, err);
      }
      form.saving = false;
      this._render();
      this._lookAt(form);
    }

    /**
     * Go to the first thing that is wrong, or that somebody else changed as well:
     * a form can be longer than the window, with its message at the other end.
     */
    _lookAt(form) {
      if (!form.message?.bad) return;
      const bar = this._bars.get(form);
      const within = form.house ? this.shadowRoot.querySelector("main") : bar?.closest(".item");
      const reason = [...(within?.querySelectorAll(".wrong, .card.error, .card.warn") || [])].find((node) => !form.house || !node.closest(".item"));
      const control = (reason?.querySelector(".control") || reason)?.querySelector("input, select, textarea, button");
      const target = reason?.matches(".card") ? reason : control || bar?.querySelector(".message.bad");
      if (!target) return;
      if (target === reason) target.setAttribute("tabindex", "-1");
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "center" });
    }

    /** Store the changes of a form. */
    _send(form) {
      const changes = Object.fromEntries(form.draft);
      const { revision } = form.stored;
      const known = form.isNew ? {} : { [form.kind]: form.id, revision };
      if (form.kind === "user") {
        // As the dialog does it: what is sent with callWS can end up in a log.
        if (form.code) changes.code = form.code;
        return this._hass.callApi("POST", `${DOMAIN}/settings/user`, { ...known, changes });
      }
      const take = this._taken(form);
      const command = form.house ? { type: `${DOMAIN}/settings/save`, revision } : { type: `${DOMAIN}/settings/save_partition`, ...known };
      return this._hass.callWS({ ...command, changes, ...(Object.keys(take).length ? { take } : {}) });
    }

    /** Nothing was stored. Maybe somebody else was faster: then go on from there. */
    async _failed(form, err) {
      const failed = (error) => {
        form.message = { text: `${this._t("not_saved")} ${error?.message || error?.body?.message || error?.error || error}`, bad: true };
      };
      const code = err?.code || err?.body?.code;
      if (code !== "changed" && code !== "not_found") return failed(err);
      const name = form.house ? "" : form.stored.settings.name;
      try {
        // Reading what is stored now can fail as well.
        this._accept(await this._hass.callWS({ type: `${DOMAIN}/settings/get` }));
      } catch (error) {
        return failed(error);
      }
      form.errors = [];
      if (!form.house && !form.isNew && !this._stored(form)) {
        this._house.message = { text: this._t("gone", { name }), bad: true };
      } else if (code === "changed") {
        form.message = { text: this._t(form.changes ? "conflict" : "conflict_same"), bad: true };
      } else {
        failed(err);
      }
    }

    _discard(form = this._house) {
      form.discard();
      if (form.isNew) this._forget(form);
      this._render();
    }

    /** Close the form of something new. */
    _forget({ kind }) {
      this._forms.delete(`${kind}:new`);
      this._open.delete(`${kind}:new`);
    }

    /** A code stays only as long as somebody looks at its card. The same goes for a question. */
    _forgetCodes() {
      for (const form of this._forms.values()) Object.assign(form, { code: "", asking: false });
    }

    /** A setting of the house as it is on the page now. */
    _get(key) {
      return this._house.get(key);
    }

    _set(key, value) {
      this._house.set(key, value);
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

    /** What the dialog of the house, a partition or a user says about its settings. */
    _textsOf(form) {
      return form.house ? this._texts : this._texts[form.kind === "user" && form.isNew ? "new_user" : form.kind];
    }

    _label(key, form = this._house) {
      return { sensor_modes: this._t("modes"), confirm_groups: this._t("groups") }[key] || this._textsOf(form).label[key] || key;
    }

    _duration(seconds) {
      return seconds >= 60 && seconds % 60 === 0
        ? this._t("minutes", { n: seconds / 60 })
        : this._t("seconds", { n: seconds });
    }

    /** A value in words, to compare mine with the one of somebody else. */
    _words(key, value, form = this._house) {
      if (value === null || value === undefined || value === "") return this._t("nothing");
      if (typeof value === "boolean") return this._t(value ? "on" : "off");
      if (key === "confirm_groups") return this._n("groups_n", value.length);
      if (key === "rights") return value.map((right) => this._t(`right_${right}`)).join(", ") || this._t("nothing");
      if (key === "partitions") return this._where(value) || this._t("nothing");
      if (key === "armed_by") return this._t(value === "hand" ? "by_hand" : "with_house");
      if (Array.isArray(value)) return value.map((item) => this._name(item)).join(", ") || this._t("nothing");
      if (key.endsWith("_end")) return this._t(value === "auto" ? "ends_auto_too" : "ends_button_only");
      const number = this._fields(form)[key]?.number;
      if (number) return `${value} ${number.unit_of_measurement || ""}`.trim();
      return typeof value === "string" ? this._name(value) : this._t("changed");
    }

    /** What can be entered where. */
    _fields(form) {
      return this._data[{ house: "fields", partition: "partition_fields", user: "user_fields" }[form.kind]];
    }

    _errorText(error, form = this._house) {
      const number = this._fields(form)[error.setting]?.number;
      if (error.error === "invalid_value" && number) {
        return this._t("error_range", { min: number.min, max: number.max });
      }
      const text = this._textsOf(form).error[error.error] || this._t(error.error === "last_sensor" ? "error_last_sensor" : "error_value");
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
    _sensors(roles = ROLES, form = this._house) {
      return roles.flatMap((role) => form.get(role).map((id) => ({ id, role })));
    }

    /** The same for a list: what is missing in Home Assistant comes first. */
    _sorted(roles, form = this._house) {
      const missing = ({ id }) => Number(Boolean(this._entity(id).missing));
      return this._sensors(roles, form).sort((a, b) => missing(b) - missing(a));
    }

    /** Where a sensor is stored now: in the house, in a partition, or nowhere. */
    _owner(entityId) {
      const places = [
        { id: "main", name: this._data.title, settings: this._data.settings },
        ...this._data.partitions.map(({ id, settings }) => ({ id, name: settings.name, settings })),
      ];
      for (const place of entityId ? places : []) {
        for (const role of ROLES) {
          const stored = (place.settings[role] || []).find((item) => this._entity(item).entity_id === entityId);
          if (stored) return { ...place, role, stored };
        }
      }
      return null;
    }

    /** The other partition a sensor of a form is in now. Storing the form moves it. */
    _movesFrom(id, form) {
      const owner = this._owner(this._entity(id).entity_id);
      return owner && owner.id !== (form.house ? "main" : form.id) ? owner : null;
    }

    _taken(form) {
      const moving = this._sensors(form.house ? ROLES : Object.keys(INTRUSION_ROLES), form).map(({ id }) => [id, this._movesFrom(id, form)?.id]);
      return Object.fromEntries(moving.filter(([, owner]) => owner));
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
      if (/_(delay|persons)$|^(lock|persons|presence_sources|home_ssids|strict_unlock|lock_when_arming|home_window_\w+)$/.test(key) && key !== "fault_delay") return "arming";
      if (/^(intrusion|water|smoke|carbon_monoxide|gas|heat)_|^critical_alarms$/.test(key)) return "alarms";
      return "more";
    }

    _render() {
      const root = this.shadowRoot;
      this.toggleAttribute("bare", this.getBoundingClientRect().top + window.scrollY < 1);
      const active = root.activeElement;
      const focus = active?.dataset?.focus;
      const selection = active && "selectionStart" in active && active.type !== "number" ? [active.selectionStart, active.selectionEnd] : null;
      const scrolled = root.querySelector("nav")?.scrollLeft;
      root.replaceChildren(this._style(), ...(this._data && this._texts ? this._page() : [this._waiting()]));
      // On a phone not every tab fits.
      if (scrolled) root.querySelector("nav").scrollLeft = scrolled;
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
          class: this._wrongTabs().includes(tab) ? "wrong" : "",
          onclick: () => this._go(tab),
        }, this._t(`tab_${tab}`))
      );
      const nav = h("nav", { role: "tablist", "aria-label": this._data.title, onkeydown: (event) => this._arrow(event) }, tabs);
      this._bars = new Map([[this._house, h("div", { class: "bar" })]]);
      this._renderBar();
      return [
        h("header", null,
          this._narrow && h("button", { class: "icon", "aria-label": this._t("menu"), "data-focus": "menu", onclick: () => this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true })) }, "☰"),
          h("a", { class: "icon", href: INTEGRATION, "aria-label": this._t("back") }, "←"),
          h("h1", null, this._data.title)
        ),
        ...(this._data.page_version === PAGE_VERSION ? [] : [this._outdated()]),
        nav,
        h("main", { id: "panel", role: "tabpanel", "aria-labelledby": `tab-${this._tab}` }, this._collisions(), this[`_tab_${this._tab}`]()),
        this._bars.get(this._house),
      ];
    }

    /**
     * The page and House Alarm are not the same version: something in between has
     * kept an old page, or Home Assistant has not been restarted after an update.
     */
    _outdated() {
      const unsaved = this._held && this._unsaved();
      return h("div", { class: "outdated" },
        h("p", null, this._t("outdated")),
        unsaved && h("p", { role: "alert" }, this._t("save_first")),
        h("button", { class: "btn full", "data-focus": "reload", onclick: () => this._change(() => {
          this._held = this._unsaved();
          if (!this._held) this._reload();
        }) }, this._t("reload")));
    }

    _reload() {
      window.location.reload();
    }

    _wrongTabs() {
      const tabs = this._house.errors.map((error) => (error.setting ? this._tabOf(error.setting) : STEP_TABS[error.step]));
      return [...this._forms.values()].some((form) => form.errors.length) ? [...tabs, "people"] : tabs;
    }

    _go(tab, open) {
      this._tab = tab;
      this._forgetCodes();
      if (open) this._open.add(open);
      for (const form of this._everyForm()) form.message = form.message?.bad ? form.message : null;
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

    /** The bar with the buttons of a form. Redrawn while somebody types, the rest is not. */
    _renderBar(form = this._house) {
      const bar = this._bars?.get(form);
      if (!bar) return;
      const { changes: n, message, saving } = form;
      const focus = (name) => ({ "data-focus": form.at(name), disabled: saving });
      const changes = this._n("changes", n);
      bar.replaceChildren(
        ...(message ? [h("div", { class: `message${message.bad ? " bad" : ""}`, role: message.bad ? "alert" : "status", tabindex: "-1" }, message.text)] : []),
        ...(form.house || form.isNew ? [] : [h("button", { class: "btn red", ...focus("delete"), onclick: () => this._ask(form) }, this._t(`${form.kind}_delete`))]),
        ...(n || form.isNew
          ? [
              // Next to the button of a card, it has to be clear which changes these are.
              n ? h("span", { class: "count" }, form.house && this._tab === "people" ? this._t("changes_elsewhere", { changes }) : changes) : "",
              h("button", { class: "btn", ...focus("discard"), onclick: () => this._discard(form) }, this._t(form.isNew ? "cancel" : "discard")),
              h("button", { class: "btn full", ...focus("save"), disabled: saving || !n, onclick: () => this._save(form) }, this._t(saving ? "saving" : form.isNew ? "create" : "save")),
            ]
          : [])
      );
      bar.classList.toggle("empty", form.house && !n && !message);
    }

    /** What somebody else changed as well: both values, until it is decided. */
    _collisions(form = this._house) {
      if (!form.clashes.length) return null;
      const stored = form.stored.settings;
      return h("div", { class: "card warn", role: "region", "aria-label": this._t("clash_title") },
        h("h2", null, this._t("clash_title")),
        h("p", null, this._t("clash_text")),
        form.clashes.map((key) => {
          const listed = form.isList(key) || key === "sensor_modes";
          return h("div", { class: "row" },
            h("div", { class: "n" },
              h("b", null, this._label(key, form)),
              listed
                ? h("span", null, this._t("clash_merged"))
                : [
                    h("span", null, this._t("clash_theirs", { value: this._words(key, stored[key], form) })),
                    h("span", null, this._t("clash_mine", { value: this._words(key, form.get(key), form) })),
                  ]),
            h("button", { class: "btn", "data-focus": form.at(`theirs:${key}`), onclick: () => this._change(() => form.set(key, stored[key])) }, this._t("clash_take")));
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
    _field(key, label, control, { help = key, unfold = key, form = this._house } = {}) {
      unfold = form.at(unfold);
      const id = `f-${unfold}`;
      const error = form.errors.find((other) => other.setting === key);
      const text = this._textsOf(form).help[help]?.replace("{min_length}", this._data.user_fields.code.min_length);
      const shown = this._open.has(`help:${unfold}`);
      const first = [control].flat(Infinity).find((node) => node instanceof Element);
      if (first && !first.hasAttribute("aria-label")) first.setAttribute("aria-labelledby", id);
      if (error) first?.setAttribute("aria-invalid", "true");
      if (error) first?.setAttribute("aria-describedby", `e-${unfold}`);
      return h("div", { class: `field${error ? " wrong" : ""}`, "data-setting": key ? form.at(key) : null },
        h("div", { class: "label" }, h("span", { id }, label),
          text && h("button", { class: "help", "aria-label": this._t("help", { name: label }), "aria-expanded": String(shown), "data-focus": `help:${unfold}`, onclick: () => this._change(() => this._toggle(`help:${unfold}`)) }, "?")),
        h("div", { class: "control" }, control,
          error && h("div", { class: "error", id: `e-${unfold}` }, this._errorText(error, form)),
          text && shown && h("div", { class: "explain" }, text)));
    }

    _toggle(what) {
      if (!this._open.delete(what)) this._open.add(what);
    }

    /** Errors of several settings that do not go together. */
    _wrong(step, form = this._house) {
      return form.errors.filter((error) => error.setting === null && error.step === step)
        .map((error) => h("div", { class: "card wrong error", role: "alert" }, this._errorText(error, form)));
    }

    /** Errors of settings that have no field of their own: which sensors there are, and what is set for them. */
    _wrongSensors(form = this._house) {
      return [
        this._wrong("sensors", form),
        this._wrong("confirm", form),
        form.errors.filter((error) => error.setting && this._tabOf(error.setting) === "sensors").map((error) =>
          h("div", { class: "card error", role: "alert" }, `${this._label(error.setting, form)}: ${this._errorText(error, form)}`)),
      ];
    }

    _switch(key, value, change, label) {
      return h("button", { class: "sw", role: "switch", "aria-checked": String(value), "aria-label": label, "data-focus": `switch:${key}`, onclick: () => this._change(change) });
    }

    _boolean(key, { invert = false } = {}) {
      const value = Boolean(this._get(key)) !== invert;
      return this._switch(key, value, () => this._set(key, invert ? value : !value));
    }

    _number(key, form = this._house) {
      const { min, max, unit_of_measurement: unit } = this._fields(form)[key].number;
      const hint = h("span", { class: "unit" });
      const describe = (value) => {
        hint.textContent = unit === "s" && value >= 60 ? `s = ${this._duration(value)}` : unit || "";
      };
      const value = form.get(key);
      describe(value);
      return [
        h("input", {
          type: "number", inputmode: "numeric", min, max, step: 1, value: value ?? "", "data-focus": form.at(`number:${key}`),
          oninput: (event) => {
            const entered = event.target.value === "" ? null : Number(event.target.value);
            form.set(key, entered);
            describe(entered);
            this._renderBar(form);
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

    /** A button that unfolds a search for entities. Hits can have a note, and some come first. */
    _search(key, label, domains, used, pick, { note = () => null, rank = () => 0 } = {}) {
      const open = `search:${key}`;
      if (!this._open.has(open)) {
        return h("button", { class: "btn", "data-focus": open, onclick: () => { this._open.add(open); this._render(); this.shadowRoot.querySelector(`[data-focus="${CSS.escape(`find:${key}`)}"]`)?.focus(); } }, `+ ${label}`);
      }
      const hits = h("div", { class: "hits", role: "group", "aria-label": label });
      const all = Object.values(this._hass.states)
        .filter(({ entity_id: id }) => domains.includes(id.split(".")[0]) && !used.includes(id) && this._hass.entities?.[id]?.platform !== DOMAIN)
        .map((state) => [state.entity_id, state.attributes.friendly_name || state.entity_id])
        .sort((a, b) => rank(a[0]) - rank(b[0]) || a[1].localeCompare(b[1]));
      const find = (words) => {
        const wanted = words.toLowerCase().split(/\s+/).filter(Boolean);
        const found = all.filter(([id, name]) => wanted.every((word) => `${name} ${id}`.toLowerCase().includes(word)));
        hits.replaceChildren(
          ...found.slice(0, HITS).map(([id, name]) =>
            h("button", { class: "hit", onclick: () => this._change(() => { this._open.delete(open); pick(id); }) }, h("b", null, name), h("span", null, id), note(id) && h("span", null, ` · ${note(id)}`))),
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
          this._house.changes ? h("p", { class: "note" }, this._t("as_saved")) : null,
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
        h("p", null, this._t("test_alarm_text"), this._house.changes ? ` ${this._t("as_saved")}` : ""),
        h("button", { class: "btn full", "data-focus": `test:${id}`, onclick: () => this._call(DOMAIN, "test_alarm", { kind, siren: this._open.has(`siren:${id}`) }, "test_sent") }, this._t("test_send")));
    }

    async _call(domain, service, data, done) {
      try {
        await this._hass.callService(domain, service, data, undefined, false);
        this._house.message = { text: this._t(done) };
      } catch (err) {
        this._house.message = { text: `${this._t("failed")} ${err?.message || err}`, bad: true };
      }
      this._render();
    }

    // Sensors

    _tab_sensors() {
      const intrusion = this._sorted(Object.keys(INTRUSION_ROLES));
      const hazards = this._sorted(HAZARD_ROLES);
      const rows = (list) => list.map(({ id, role }) => this._sensorRow(id, role));
      return [
        this._wrongSensors(),
        this._card(this._t("intrusion_sensors"), this._t(intrusion.length ? "intrusion_sensors_text" : "none_yet"), rows(intrusion)),
        this._card(this._t("hazard_sensors"), this._t(hazards.length ? "hazard_sensors_text" : "none_yet"), rows(hazards)),
        this._available(),
      ];
    }

    _modesOf(id, role, form) {
      return form.get("sensor_modes")[id] || this._data.fields.sensor_modes.modes[role];
    }

    _removeSensor(id, form) {
      const roles = form.house ? ROLES : Object.keys(INTRUSION_ROLES);
      for (const role of roles) {
        if (form.get(role).includes(id)) form.set(role, without(form.get(role), id));
      }
      // What was set for it goes as well, or storing would be refused.
      const { [id]: _gone, ...modes } = form.get("sensor_modes");
      form.set("sensor_modes", modes);
      form.set("outage_alarm_sensors", without(form.get("outage_alarm_sensors"), id));
      this._setGroup(id, null, form);
    }

    /** Add a sensor that was searched for, with what is set for it where it is now. */
    _addSensor(id, form) {
      this._pick(id);
      const owner = this._movesFrom(id, form);
      if (owner) this._picked.set(id, { ...this._entity(owner.stored), id });
      const suggested = SUGGESTED_ROLES[this._picked.get(id).device_class];
      const fits = (role) => role && (form.house || role in INTRUSION_ROLES);
      const role = [owner?.role, suggested].find(fits) || "perimeter_sensors";
      form.set(role, [...form.get(role), id]);
      if (owner) {
        const modes = owner.settings.sensor_modes[owner.stored];
        if (modes) form.set("sensor_modes", { ...form.get("sensor_modes"), [id]: modes });
        if (owner.settings.outage_alarm_sensors.includes(owner.stored)) form.set("outage_alarm_sensors", [...form.get("outage_alarm_sensors"), id]);
      }
      this._open.add(form.at(`sensor:${id}`));
    }

    /** The search for a sensor. One of another partition moves, but not a detector of water, smoke and so on. */
    _searchSensor(form, label) {
      const key = form.at("sensor");
      if (!this._open.has(`search:${key}`)) return this._search(key, label);
      const owners = new Map(Object.keys(this._hass.states).filter((id) => id.startsWith("binary_sensor.")).map((id) => [id, this._owner(id)]));
      const here = form.house ? "main" : form.id;
      const elsewhere = (id) => owners.get(id) && owners.get(id).id !== here && owners.get(id);
      const used = new Set(this._sensors(form.house ? ROLES : Object.keys(INTRUSION_ROLES), form).map(({ id }) => this._entity(id).entity_id));
      const stays = [...owners.keys()].filter((id) => elsewhere(id) && !(elsewhere(id).role in INTRUSION_ROLES));
      const free = new Set(this._data.available.filter((item) => form.house || item.role in INTRUSION_ROLES).map((item) => item.entity_id));
      return this._search(key, label, ["binary_sensor"], [...used, ...stays], (id) => this._addSensor(id, form), {
        note: (id) => elsewhere(id) && this._t("now_in", { name: elsewhere(id).name }),
        rank: (id) => (free.has(id) ? 0 : elsewhere(id) ? 1 : 2),
      });
    }

    /** Put a sensor into a confirmation group (a number, "new") or none. */
    _setGroup(id, index, form) {
      const groups = form.get("confirm_groups").map((group) => ({ ...group, sensors: without(group.sensors, id) }));
      if (index === "new") {
        const { count, window } = this._data.fields.confirm_groups;
        groups.push({ sensors: [id], count: Math.max(2, count.number.min), window: Math.min(60, window.number.max) });
      } else if (index !== null) {
        groups[index].sensors.push(id);
      }
      form.set("confirm_groups", groups.filter((group) => group.sensors.length));
    }

    _setRole(id, role, form) {
      for (const other of form.house ? ROLES : Object.keys(INTRUSION_ROLES)) {
        if (form.get(other).includes(id)) form.set(other, without(form.get(other), id));
      }
      form.set(role, [...form.get(role), id]);
    }

    _sensorRow(id, role, form = this._house) {
      const entity = this._entity(id);
      const intrusion = role in INTRUSION_ROLES;
      const modes = intrusion ? this._modesOf(id, role, form) : MODES;
      const unfold = form.at(`sensor:${id}`);
      const open = this._open.has(unfold);
      const kind = intrusion ? null : role.replace("_sensors", "");
      const what = intrusion ? this._t(modes.length ? INTRUSION_ROLES[role] : "never") : null;
      const text = [entity.room, what].filter(Boolean).join(" · ");
      const moves = this._movesFrom(id, form);
      const toggleMode = (mode) => {
        const next = MODES.filter((other) => (other === mode) !== modes.includes(other));
        const all = { ...form.get("sensor_modes") };
        if (same(next, this._data.fields.sensor_modes.modes[role])) delete all[id];
        else all[id] = next;
        form.set("sensor_modes", all);
      };
      const remove = () => h("button", { class: "btn red", "data-focus": form.at(`remove:${id}`), onclick: () => this._change(() => this._removeSensor(id, form)) }, this._t("remove"));
      return [
        h("div", { class: `row${entity.missing ? " gone" : ""}` },
          h("button", { class: "head", "aria-expanded": String(open), "data-focus": unfold, onclick: () => this._change(() => this._toggle(unfold)) },
            h("div", { class: "ic", "aria-hidden": "true" }, ICONS[entity.device_class] || ICONS[role] || ICONS[kind]),
            h("div", { class: "n" }, h("b", null, entity.name), text && h("span", null, text),
              moves && h("span", { class: "attention" }, this._t("moves", { name: moves.name })),
              entity.missing && h("span", { class: "badge bad" }, this._t("missing")))),
          entity.missing
            ? remove()
            : intrusion
              ? h("div", { class: "modes", role: "group", "aria-label": `${entity.name}: ${this._t("modes")}`, "data-setting": form.at("sensor_modes") }, MODES.map((mode) =>
                  h("button", { class: "mode", "aria-pressed": String(modes.includes(mode)), "data-focus": form.at(`mode:${id}:${mode}`), onclick: () => this._change(() => toggleMode(mode)) }, this._t(`arm_${mode}`))))
              : h("span", { class: "badge" }, this._kind(kind))),
        open && h("div", { class: "sub" }, intrusion ? this._intrusionDetails(id, role, form) : this._hazardDetails(id, role),
          entity.entity_id && h("div", { class: "id" }, entity.entity_id),
          !entity.missing && remove()),
      ];
    }

    _intrusionDetails(id, role, form) {
      const outage = form.get("outage_alarm_sensors");
      const groups = form.get("confirm_groups");
      const index = groups.findIndex((group) => group.sensors.includes(id));
      const choices = [
        ["none", this._t("no")],
        ...groups.map((_group, i) => [String(i), this._t("group", { n: i + 1 })]),
        // One that is only for this sensor needs no second one.
        ...(groups.length < this._data.fields.confirm_groups.groups && groups[index]?.sensors.length !== 1 ? [["new", this._t("group_new")]] : []),
      ];
      return [
        this._field(role, this._t("when_open"), this._choice(form.at(`role:${id}`), [["entry_sensors", this._t("role_entry_short")], ["perimeter_sensors", this._t("role_perimeter_short")], ["interior_sensors", this._t("role_interior_short")]], role, (picked) => this._setRole(id, picked, form)), { unfold: `role-${id}`, form }),
        this._field("outage_alarm_sensors", this._t("when_silent"), this._choice(form.at(`outage:${id}`), [["fault", this._t("silent_fault")], ["alarm", this._t("silent_alarm")]], outage.includes(id) ? "alarm" : "fault", (picked) => form.set("outage_alarm_sensors", picked === "alarm" ? [...outage, id] : without(outage, id))), { unfold: `outage-${id}`, form }),
        this._field("confirm_groups", this._t("together"), this._choice(form.at(`group:${id}`), choices, index < 0 ? "none" : String(index), (picked) => this._setGroup(id, picked === "none" ? null : picked === "new" ? "new" : Number(picked), form)), { help: "", unfold: `group-${id}`, form }),
        index >= 0 && this._group(index, id, form),
      ];
    }

    /** How many sensors of a group have to detect, and who else is in it. */
    _group(index, id, form) {
      const group = form.get("confirm_groups")[index];
      const { count, window } = this._data.fields.confirm_groups;
      const input = (name, { number }, label) => h("input", {
        type: "number", inputmode: "numeric", min: number.min, max: number.max, step: 1, value: group[name], "aria-label": label, "data-focus": form.at(`group:${id}:${name}`),
        oninput: (event) => {
          const groups = form.get("confirm_groups").map((other, i) => (i === index ? { ...other, [name]: Number(event.target.value) } : other));
          form.set("confirm_groups", groups);
          this._renderBar(form);
        },
      });
      const others = without(group.sensors, id).map((other) => this._entity(other).name).join(", ");
      return h("div", { class: "group" },
        h("span", null, this._t("group_count")), input("count", count, this._t("group_count")),
        h("span", null, this._t("group_window")), input("window", window, this._t("group_window")), h("span", { class: "unit" }, "s"),
        h("div", { class: "explain" }, others ? this._t("group_with", { names: others }) : this._t("group_alone")));
    }

    _hazardDetails(id, role) {
      return this._field(role, this._t("detects"), this._select(`kind:${id}`, HAZARDS.map((kind) => [`${kind}_sensors`, this._kind(kind)]), role, (picked) => this._setRole(id, picked, this._house)), { unfold: `kind-${id}` });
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
        h("div", { class: "row" }, this._searchSensor(this._house, this._t("other_sensor"))));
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

    _phoneChips(kind, form = this._house) {
      const key = `${kind}_recipients`;
      const picked = form.get(key);
      const free = this._data.phones.filter((phone) => !phone.missing && !picked.includes(phone.id));
      const set = (phones) => {
        form.set(key, phones);
        const allowed = form.get(`${kind}_acknowledgers`);
        form.set(`${kind}_acknowledgers`, allowed.filter((id) => phones.includes(id)));
      };
      const nobody = () => {
        // A partition without phones of its own uses the ones of the house.
        if (!form.house) return h("span", { class: "dim" }, this._t("as_house"));
        const reaches = this._reaches(kind);
        return h("span", { class: this._watched(kind) && !reaches ? "attention" : "" }, reaches ? this._t("phones_like", { kind: this._kind(reaches) }) : this._t("no_phones"));
      };
      return [
        h("div", { class: "chips" },
          picked.map((id) => this._chip(this._name(id), () => set(without(picked, id)), { missing: this._data.phones.find((p) => p.id === id)?.missing, focus: form.at(`remove:${key}:${id}`) })),
          !picked.length && nobody(),
          free.length ? this._select(form.at(key), [["", `+ ${this._t("phone")}`], ...free.map((phone) => [phone.id, phone.name])], "", (id) => id && set([...picked, id])) : null),
        !this._data.phones.some((phone) => !phone.missing) && h("div", { class: "explain" }, this._t("no_app")),
      ];
    }

    /** Buttons that can be pressed at the same time. */
    _pills(form, name, options, pressed, toggle) {
      return h("div", { class: "modes", role: "group" }, options.map(([option, label]) =>
        h("button", { class: "mode", "aria-pressed": String(pressed(option)), "data-focus": form.at(`${name}:${option}`), onclick: () => this._change(() => toggle(option)) }, label)));
    }

    _acknowledgers(kind, form = this._house) {
      const key = `${kind}_acknowledgers`;
      const allowed = form.get(key);
      const options = [["all", this._t("everybody")], ...form.get(`${kind}_recipients`).map((id) => [id, this._name(id)])];
      return this._pills(form, `ack:${kind}`, options, (id) => (id === "all" ? !allowed.length : allowed.includes(id)),
        (id) => form.set(key, id === "all" ? [] : allowed.includes(id) ? without(allowed, id) : [...allowed, id]));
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
          this._field("lock_when_arming", this._label("lock_when_arming"), this._boolean("lock_when_arming")),
          this._field("presence_sources", this._t("presence"), this._entitiesField("presence_sources", this._t("presence_add"))),
          this._field("home_ssids", this._t("ssids"), [
            h("div", { class: "chips" }, names.map((name) => this._chip(name, () => this._set("home_ssids", without(names, name)), { focus: `remove:ssid:${name}` }))),
            h("div", { class: "add" }, h("input", { type: "text", "aria-label": this._t("ssids"), "data-focus": "ssid", onkeydown: (event) => { if (event.key === "Enter") addName(event); } }), h("button", { class: "btn", "data-focus": "ssid-add", onclick: addName }, this._t("add"))),
          ]))),
        this._card(this._t("delays"), this._t("delays_text"), this._delays(this._house, this._t("after_locking"), this._t("after_opening"))),
        this._card(this._t("window_title"), this._t(start || end ? "window_on" : "window_off"), h("div", { class: "form" },
          this._field("home_window_start", this._t("window"), [
            this._switch("home-window", Boolean(start || end), () => {
              this._set("home_window_start", start || end ? null : "22:00:00");
              this._set("home_window_end", start || end ? null : "06:00:00");
            }, this._t("window_title")),
            (start || end) && h("span", { class: "times", "data-setting": "home_window_end" }, time("home_window_start"), " – ", time("home_window_end")),
            this._house.errors.filter((e) => e.setting === "home_window_end").map((e) => h("div", { class: "error" }, this._errorText(e))),
          ]),
          // Does nothing without the times.
          (start || end) && this._field("home_window_lock", this._label("home_window_lock"), this._boolean("home_window_lock")))),
      ];
    }

    /** The four delays: after arming, and after somebody came in. */
    _delays(form, arming, opening) {
      const delay = (key) => {
        const wrong = form.errors.filter((error) => error.setting === key);
        return h("div", { class: `cell${wrong.length ? " wrong" : ""}`, "data-setting": form.at(key) }, this._labelled(this._number(key, form), this._label(key, form)),
          wrong.map((error) => h("div", { class: "error" }, this._errorText(error, form))));
      };
      return h("div", { class: "grid" },
        h("b", null), h("b", null, this._t("someone_home")), h("b", null, this._t("nobody_home")),
        h("span", null, arming), delay("home_exit_delay"), delay("away_exit_delay"),
        h("span", null, opening), delay("home_entry_delay"), delay("away_entry_delay"));
    }

    _labelled(nodes, label) {
      nodes[0].setAttribute("aria-label", label);
      return nodes;
    }

    // Partitions and users

    _tab_people() {
      const { partitions, users } = this._data;
      const house = this._sensors().length;
      return [
        this._card(this._t("partitions"), null,
          this._row("🏠", this._data.title, `${this._n("sensors_n", house)} · ${this._t("on_sensors")}`,
            h("button", { class: "btn", "data-focus": "choose:sensors", onclick: () => this._go("sensors") }, this._t("change"))),
          partitions.map(({ id, settings }) => {
            const sensors = Object.keys(INTRUSION_ROLES).flatMap((role) => settings[role]).length;
            return this._folded("partition", id, "🏘️", settings.name, `${this._n("sensors_n", sensors)} · ${this._t(settings.armed_by === "hand" ? "by_hand" : "with_house")}`);
          }),
          this._another("partition", "🏘️")),
        this._card(this._t("users"), users.length ? null : this._t("no_users"),
          users.map(({ id, settings }) => this._folded("user", id, "👤", settings.name, settings.enabled ? [this._words("rights", settings.rights), this._where(settings.partitions)].filter(Boolean).join(" · ") : this._t("disabled"))),
          this._another("user", "👤")),
      ];
    }

    /** Where a code can be used, in words. */
    _where(partitions) {
      if (partitions.includes("all")) return this._t("everywhere");
      const places = [["main", this._data.title], ...this._data.partitions.map(({ id, settings }) => [id, settings.name])];
      return places.filter(([id]) => partitions.includes(id)).map(([, name]) => name).join(", ");
    }

    /** A partition or a user: a row, and a form when it is unfolded. */
    _folded(kind, id, icon, name, text) {
      const card = `${kind}:${id ?? "new"}`;
      const open = this._open.has(card);
      const known = this._forms.get(card);
      const fold = () => {
        this._toggle(card);
        if (known) Object.assign(known, { code: "", asking: false });
      };
      return [
        h("button", { class: "row head", "aria-expanded": String(open), "data-focus": card, onclick: () => this._change(fold) },
          h("div", { class: "ic", "aria-hidden": "true" }, icon),
          h("div", { class: "n" }, h("b", null, name), text && h("span", null, text),
            !open && known?.changes > 0 && h("span", { class: "badge bad" }, this._t("unsaved"))),
          h("span", { class: "badge", "aria-hidden": "true" }, open ? "▴" : "▾")),
        open && this._item(this._form(kind, id)),
      ];
    }

    /** The button for a new partition or user, or its form. */
    _another(kind, icon) {
      const card = `${kind}:new`;
      if (this._open.has(card)) return this._folded(kind, null, icon, this._t(`${kind}_new`));
      const add = () => {
        this._change(() => this._open.add(card));
        this.shadowRoot.querySelector(`[data-focus="${card}/name"]`)?.focus();
      };
      return h("div", { class: "row end" }, h("button", { class: "btn", "aria-expanded": "false", "data-focus": card, onclick: add }, `+ ${this._t(`${kind}_add`)}`));
    }

    _item(form) {
      const bar = h("div", { class: "row end foot" });
      this._bars.set(form, bar);
      this._renderBar(form);
      return h("div", { class: "form item" }, this._collisions(form),
        form.kind === "partition" ? this._partition(form) : this._user(form),
        form.asking ? this._confirmDelete(form) : bar);
    }

    /** A setting that is typed in. */
    _input(form, key, attributes = {}) {
      return h("input", {
        type: "text", value: form.get(key) ?? "", autocomplete: "off", "data-focus": form.at(key), ...attributes,
        oninput: (event) => {
          // Empty in a new one is as it was: House Alarm says if something is needed.
          form.set(key, event.target.value || (form.isNew ? null : ""));
          this._renderBar(form);
        },
      });
    }

    _partition(form) {
      const field = (key, control) => this._field(key, this._label(key, form), control, { form });
      const sensors = this._sorted(Object.keys(INTRUSION_ROLES), form);
      const phones = form.get("intrusion_recipients").length > 0;
      return [
        field("name", this._input(form, "name")),
        field("armed_by", this._choice(form.at("armed_by"), [["main", this._t("armed_main")], ["hand", this._t("armed_hand")]], form.get("armed_by"), (picked) => form.set("armed_by", picked))),
        h("div", { class: "label" }, this._t("sensors")),
        this._wrongSensors(form),
        h("div", { class: "box" },
          sensors.map(({ id, role }) => this._sensorRow(id, role, form)),
          h("div", { class: "row" }, this._searchSensor(form, this._t("sensor")))),
        h("div", { class: "label" }, this._t("delays")),
        this._delays(form, this._t("after_arming"), this._t("after_entrance")),
        this._wrong("push", form),
        field("intrusion_recipients", this._phoneChips("intrusion", form)),
        phones && field("intrusion_acknowledgers", this._acknowledgers("intrusion", form)),
        field("mqtt_name", [h("span", { class: "dim" }, `${this._data.settings.mqtt_topic}/`), this._input(form, "mqtt_name", { "aria-label": this._label("mqtt_name", form), placeholder: form.isNew ? this._t("from_name") : null })]),
      ];
    }

    _user(form) {
      const field = (key, control) => this._field(key, this._label(key, form), control, { form });
      const rights = form.get("rights");
      const where = form.get("partitions");
      const places = [["all", this._t("everywhere")], ["main", this._data.title], ...this._data.partitions.map(({ id, settings }) => [id, settings.name])];
      const toggle = (list, item) => (list.includes(item) ? without(list, item) : [...list, item]);
      return [
        field("name", this._input(form, "name")),
        field("code", this._code(form)),
        field("enabled", this._switch(form.at("enabled"), form.get("enabled"), () => form.set("enabled", !form.get("enabled")))),
        field("rights", this._pills(form, "right", RIGHTS.map((right) => [right, this._t(`right_${right}`)]), (right) => rights.includes(right), (right) => form.set("rights", toggle(rights, right)))),
        // "Everywhere" is everything else as well, so it is one or the other.
        field("partitions", this._pills(form, "in", places, (id) => where.includes(id), (id) => form.set("partitions", id === "all" ? (where.includes(id) ? [] : [id]) : toggle(without(where, "all"), id)))),
      ];
    }

    /** A new code: hidden, readable for a moment, and nothing a browser fills in or keeps. */
    _code(form) {
      const input = h("input", {
        type: "password", class: "code", autocomplete: "new-password", autocapitalize: "off", spellcheck: "false",
        "data-1p-ignore": true, "data-lpignore": "true", "data-bwignore": true, "data-form-type": "other",
        value: form.code, "data-focus": form.at("code"),
        oninput: (event) => {
          form.setCode(event.target.value);
          this._renderBar(form);
        },
      });
      // Both labels are there, so the button is as wide with one as with the other.
      const labels = ["show", "hide"].map((name) => h("span", null, this._t(name)));
      const show = h("button", { class: "btn swap", "data-focus": form.at("show"), onclick: () => read(input.type === "password") }, labels);
      let hiding;
      const read = (readable) => {
        clearTimeout(hiding);
        input.type = readable ? "text" : "password";
        labels.forEach((label, i) => label.classList.toggle("away", readable !== Boolean(i)));
        if (readable) hiding = setTimeout(() => read(false), READABLE);
      };
      read(false);
      const least = this._data.user_fields.code.min_length;
      return [input, show, h("div", { class: "explain" }, this._t(form.isNew ? "code_new" : "code_keeps", { n: least }))];
    }

    /** Ask before something is deleted. What goes with it can have changed, so look first. */
    async _ask(form) {
      const { name } = form.stored.settings;
      try {
        this._accept(await this._hass.callWS({ type: `${DOMAIN}/settings/get` }));
      } catch (_err) {
        // Then it is asked with what is known. Deleting says what is wrong.
      }
      if (this._stored(form)) form.asking = true;
      else this._house.message = { text: this._t("gone", { name }), bad: true };
      this._render();
      this.shadowRoot.querySelector(`[data-focus="${form.at("delete-no")}"]`)?.focus();
    }

    _confirmDelete(form) {
      const { name, ...settings } = form.stored.settings;
      const texts = form.kind === "partition" ? this._goesWithPartition(form, settings) : this._goesWithUser();
      return h("div", { class: "confirm danger", role: "alertdialog", "aria-label": this._t(`${form.kind}_delete`) },
        h("p", null, h("b", null, this._t("delete_name", { name }))),
        texts.filter(Boolean).map((text) => h("p", null, text)),
        h("div", { class: "row end" },
          h("button", { class: "btn", "data-focus": form.at("delete-no"), onclick: () => this._change(() => { form.asking = false; }) }, this._t("cancel")),
          h("button", { class: "btn red", "data-focus": form.at("delete-yes"), disabled: form.saving, onclick: () => this._delete(form) }, this._t("delete"))));
    }

    _goesWithPartition(form, settings) {
      const sensors = Object.keys(INTRUSION_ROLES).flatMap((role) => settings[role]).length;
      const limited = this._data.users.filter(({ settings: { partitions } }) => same(partitions, [form.id])).map((user) => user.settings.name);
      return [
        this._hass.states[form.stored.controls.alarm]?.state === "on" && `⚠️ ${this._t("delete_alarm")}`,
        this._t("delete_partition_text"),
        sensors > 0 && this._n("delete_sensors", sensors),
        limited.length > 0 && this._t("delete_limited", { names: limited.join(", ") }),
      ];
    }

    _goesWithUser() {
      return [this._data.users.length === 1 && `⚠️ ${this._t("delete_last")}`, this._t("delete_user_text")];
    }

    async _delete(form) {
      if (form.saving) return;
      form.saving = true;
      this._render();
      try {
        const { id, kind, stored } = form;
        this._accept(await this._hass.callWS({ type: `${DOMAIN}/settings/delete_${kind}`, [kind]: id, revision: stored.revision }));
        this._open.delete(`${kind}:${id}`);
        this._house.message = { text: this._t("deleted") };
      } catch (err) {
        await this._failed(form, err);
      }
      form.saving = false;
      form.asking = false;
      this._render();
      this._lookAt(form);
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
        .outdated { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; padding: 10px 16px; border-bottom: 1px solid var(--warn); background: color-mix(in srgb, var(--warn) 18%, var(--card)); }
        .outdated p { margin: 0; flex: 1 1 260px; max-width: 80ch; } .outdated p + p { order: 1; flex-basis: 100%; font-weight: 500; }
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
        .field input.code { width: min(220px, 100%); } .swap { display: inline-grid; } .swap > span { grid-area: 1 / 1; } .away { visibility: hidden; }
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
        .head.row:not(.top) { border-top: 1px solid var(--line); } .item { background: color-mix(in srgb, var(--soft) 45%, var(--card)); padding-bottom: 8px; }
        .item input { background: var(--card); border-color: var(--line); } .item > .label { margin-top: 6px; } .item > .grid { border-top: 0; padding: 0 0 12px; }
        .box { border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: var(--card); margin: 4px 0 10px; } .box > .row:first-child { border-top: 0; }
        .row.foot { padding: 10px 0 2px; } .foot > .btn.red { margin-inline-end: auto; padding-inline-start: 0; } .item > .confirm { border: 1px solid var(--bad); border-radius: 10px; margin: 8px 0; padding: 12px 16px; }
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

  // A name stays with its page until the browser loads everything again. So every
  // version has its own: the one that Home Assistant asks for with the address of
  // this file, even if it got another version. Up to 1.1.0 it was without one.
  const asked = new URL(import.meta.url).searchParams.get("v") || PAGE_VERSION;
  for (const name of ["house-alarm-settings", `house-alarm-settings-${asked}`]) {
    if (!customElements.get(name)) customElements.define(name, class extends HouseAlarmSettings {});
  }
})();
