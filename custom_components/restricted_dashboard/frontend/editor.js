// Loaded only by the Home Assistant admin panel. No HA authentication in the guest app.
const API = "/api/restricted_dashboard/";
const ALIAS = "[a-z0-9][a-z0-9_\\-]{0,63}";
const PERMISSIONS = {
  lights: ["turn_on", "turn_off", "set_brightness"],
  covers: ["open_cover", "stop_cover", "close_cover", "set_cover_position"],
  players: ["play", "pause", "stop", "previous_track", "next_track", "volume_set"],
};
const NAMES = {
  turn_on: ["On", "Ein"], turn_off: ["Off", "Aus"], set_brightness: ["Brightness", "Helligkeit"],
  open_cover: ["Open", "Öffnen"], stop_cover: ["Stop", "Stopp"], close_cover: ["Close", "Schließen"],
  set_cover_position: ["Position", "Position"], play: ["Play", "Wiedergabe"], pause: ["Pause", "Pause"],
  stop: ["Stop", "Stopp"], previous_track: ["Previous", "Zurück"], next_track: ["Next", "Weiter"],
  volume_set: ["Volume", "Lautstärke"],
};

function el(tag, ...children) {
  const node = document.createElement(tag);
  node.append(...children);
  return node;
}

function box(style, ...children) {
  const node = el("div", ...children);
  node.className = style;
  return node;
}

function button(label, fn, style = "") {
  const node = el("button", label);
  node.className = style;
  node.type = "button";
  node.onclick = fn;
  return node;
}

function input(value = "", props = {}) {
  return Object.assign(el("input"), { required: true, maxLength: 120, value }, props);
}

function select(entries, selected, placeholder) {
  const node = el("select");
  node.required = true;
  if (placeholder) node.add(new Option(placeholder, ""));
  for (const [value, name] of entries) node.add(new Option(name, value));
  node.value = selected;
  return node;
}

function message(role) {
  const node = el("div");
  node.setAttribute("role", role);
  return node;
}

function slug(title) {
  return title.normalize("NFKD").toLowerCase().replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 64);
}

function suggest(source, destination, derive) {
  let auto = !destination.value;
  destination.oninput = () => { auto = !destination.value; };
  source.addEventListener("input", () => {
    if (auto) destination.value = slug(derive(source.value));
  });
}

function collect(container, duplicate) {
  const entries = Array.from(container.children, row => row.read());
  if (new Set(entries.map(([id]) => id)).size !== entries.length) throw Error(duplicate);
  return Object.fromEntries(entries);
}

class RestrictedDashboardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
  }

  set hass(value) {
    this._hass = value;
    if (this.main) return; // Entity state updates must preserve in-progress edits.
    this.t = (en, de) => value.language?.startsWith("de") ? de : en;
    const style = el("link");
    style.rel = "stylesheet";
    style.href = new URL("editor.css", import.meta.url).href;
    const menu = el("ha-menu-button");
    menu.hass = value;
    this.main = el("main");
    this.shadowRoot.append(style, el("header", menu, "Restricted Dashboard"), this.main);
    this.load();
  }

  disconnectedCallback() {
    this.hideCode();
  }

  async request(path, data) {
    const t = this.t;
    let response;
    try {
      response = await this._hass.fetchWithAuth(API + path, {
        method: data ? "POST" : "GET",
        ...(data && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }),
        cache: "no-store",
        referrerPolicy: "origin",
        redirect: "error",
      });
    } catch {
      throw Error(t("Cannot reach Home Assistant.", "Home Assistant ist nicht erreichbar."));
    }
    if (response.ok) return response.json();
    const errors = {
      400: t("Check the permissions, preset IDs and account settings.", "Berechtigungen, Favoriten-IDs und Kontoeinstellungen prüfen."),
      409: t("This dashboard changed. Reload the editor before saving.", "Dieses Dashboard wurde geändert. Editor vor dem Speichern neu laden."),
      429: t("Too many requests. Wait one minute.", "Zu viele Anfragen. Bitte eine Minute warten."),
      503: t("Could not save. Check the Home Assistant log.", "Speichern fehlgeschlagen. Home Assistant-Protokoll prüfen."),
    };
    throw Error(errors[response.status] || t(
      "Open Home Assistant directly as an administrator at an allowed HTTPS address on the local network.",
      "Home Assistant im lokalen Netzwerk direkt als Administrator über eine erlaubte HTTPS-Adresse öffnen."
    ));
  }

  async load() {
    const t = this.t;
    this.main.replaceChildren(el("p", t("Loading…", "Wird geladen…")));
    try {
      this.data = await this.request("admin/config");
      this.list();
    } catch (error) {
      this.main.replaceChildren(el("p", error.message), button(t("Retry", "Erneut versuchen"), () => this.load()));
    }
  }

  hideCode() {
    clearTimeout(this.timer);
    this.code?.replaceChildren();
  }

  list(notice = "") {
    this.hideCode();
    const t = this.t;
    const status = message("status");
    status.textContent = notice;
    this.main.replaceChildren(box("bar", el("h1", "Dashboards"),
      box("buttons", button(t("Refresh", "Aktualisieren"), () => this.load()),
        button(t("New dashboard", "Neues Dashboard"), () => this.edit(), "primary"))), status);
    if (!Object.keys(this.data.dashboards).length) {
      this.main.append(el("section", el("p", t("Create a room and choose the controls its guests can use.",
        "Erstelle einen Raum und wähle die erlaubten Bedienelemente für Gäste."))));
    }
    for (const [id, dashboard] of Object.entries(this.data.dashboards)) {
      const link = el("a", "/restricted-dashboard/" + id);
      Object.assign(link, { href: link.textContent, target: "_blank", rel: "noopener noreferrer" });
      const detail = message("status");
      const buttons = box("buttons", button(t("Edit", "Bearbeiten"), () => this.edit(id)));
      if (dashboard.access_mode === "paired") {
        const run = async action => {
          if (action === "revoke" && !confirm(t("Sign out all paired browsers for this dashboard?", "Alle gekoppelten Browser dieses Dashboards abmelden?"))) return;
          this.hideCode();
          this.main.inert = true;
          try {
            const result = await this.request(id + "/admin/" + action, {});
            if (action === "pair") {
              detail.replaceChildren(el("output", result.code), el("p", t(
                "Enter this code on the guest device within five minutes.",
                "Diesen Code innerhalb von fünf Minuten am Gastgerät eingeben.")));
              this.code = detail;
              this.timer = setTimeout(() => this.hideCode(), result.expires_in * 1000);
            } else {
              detail.textContent = t("Access revoked.", "Zugriff widerrufen.");
            }
          } catch (error) {
            detail.textContent = error.message;
          } finally {
            this.main.inert = false;
          }
        };
        buttons.append(button(t("Pair device", "Gerät koppeln"), () => run("pair"), "primary"),
          button(t("Revoke access", "Zugriff widerrufen"), () => run("revoke"), "danger"));
      } else {
        buttons.append(el("small", t("Local network · No pairing", "Lokales Netzwerk · Ohne Kopplung")));
      }
      this.main.append(el("section", box("bar", el("h2", dashboard.title), buttons), link, detail));
    }
    this.scrollTop = 0;
  }

  edit(id) {
    this.hideCode();
    const t = this.t;
    const source = id ? this.data.dashboards[id] : {};
    const title = input(source.title, { placeholder: t("Guest room", "Gästezimmer") });
    const key = input(id, { pattern: ALIAS, maxLength: 64, disabled: !!id, placeholder: "guest_room" });
    if (!id) suggest(title, key, value => value);
    const language = select([["en", "English"], ["de", "Deutsch"]], source.language || t("en", "de"));
    const access = select([["paired", t("Paired devices", "Gekoppelte Geräte")],
      ["local_only", t("All allowed local clients", "Alle erlaubten lokalen Geräte")]], source.access_mode || "paired");
    const warning = el("p", t("Anyone on the allowed networks can use this room without a code.",
      "Alle Geräte in den erlaubten Netzwerken können diesen Raum ohne Code bedienen."));
    access.onchange = () => { warning.hidden = access.value !== "local_only"; };
    access.onchange();
    const form = el("form", el("section",
      box("grid", el("label", t("Dashboard title", "Dashboard-Titel"), title), el("label", t("URL slug", "URL-Kürzel"), key)),
      box("grid", el("label", t("Guest language", "Sprache für Gäste"), language), el("label", t("Access", "Zugriff"), access)), warning));
    const groups = {};
    const duplicate = t("Use a unique alias for each control or preset.", "Für jedes Bedienelement und jeden Favoriten ein eigenes Kürzel wählen.");
    for (const [group, heading, adds] of [
      ["lights", t("Lights", "Lichter"), [["lights", t("Add light", "Licht hinzufügen")]]],
      ["players", t("Players", "Lautsprecher"), [["sonos", "+ Sonos"], ["music_assistant", "+ Music Assistant"]]],
      ["covers", t("Overkiz sun shades", "Overkiz-Sonnenschutz"), [["covers", t("Add shade", "Sonnenschutz hinzufügen")]]],
      ["scripts", t("Scripts", "Skripte"), [["scripts", t("Add script", "Skript hinzufügen")]]],
    ]) {
      const rows = groups[group] = box("stack");
      const buttons = box("buttons");
      const section = el("section", box("bar", el("h2", heading), buttons));
      if (group === "scripts") section.append(el("p", t("Guests can run the entire script. Review every action first.",
        "Gäste können das gesamte Skript ausführen. Vorher alle Aktionen prüfen.")));
      if (group === "players") section.append(el("p", t("For Spotify, add the Music Assistant entity for the speaker.",
        "Für Spotify die Music Assistant-Entität des Lautsprechers hinzufügen.")));
      for (const [provider, text] of adds) {
        const add = button(text, () => {
          const row = this.target(group, provider);
          rows.append(row);
          row.querySelector("select").focus();
        });
        if (!this.data.choices[provider].length) {
          add.disabled = true;
          add.title = t("No matching entities", "Keine passenden Entitäten");
        }
        buttons.append(add);
      }
      for (const [alias, item] of Object.entries(source[group] || {})) {
        rows.append(this.target(group, item.provider || group, alias, item,
          source.spotify?.player === alias ? source.spotify : null,
          source.music_library?.player === alias ? source.music_library : null));
      }
      section.append(rows);
      form.append(section);
    }
    const readKids = this.kids(form, groups, title, source.kids);
    const error = message("alert");
    const save = button(t("Save dashboard", "Dashboard speichern"), null, "primary");
    save.type = "submit";
    const controls = box("buttons", button(t("Cancel", "Abbrechen"), () => this.list()), save);
    const submit = async operation => {
      error.textContent = "";
      try {
        const data = { dashboard_id: key.value, operation, revision: this.data.revision };
        if (operation !== "delete") {
          const dashboard = data.dashboard = { title: title.value.trim(), language: language.value, access_mode: access.value };
          const aliases = new Set();
          for (const [group, rows] of Object.entries(groups)) {
            dashboard[group] = collect(rows, duplicate);
            for (const alias of Object.keys(dashboard[group])) {
              if (aliases.has(alias)) throw Error(duplicate);
              aliases.add(alias);
            }
          }
          const kids = readKids();
          if (kids) dashboard.kids = kids;
          if (!aliases.size) throw Error(t("Add at least one control.", "Mindestens ein Bedienelement hinzufügen."));
          for (const row of groups.players.children) {
            const library = row.musicLibrary?.();
            if (library) {
              if (dashboard.music_library) throw Error(t("Choose one player for music search.", "Nur einen Lautsprecher für die Musiksuche auswählen."));
              dashboard.music_library = library;
            }
            const account = row.spotify?.();
            if (!account) continue;
            if (dashboard.spotify) throw Error(t("Choose one default Spotify player per dashboard.", "Nur einen Spotify-Standardlautsprecher pro Dashboard wählen."));
            if (!Object.keys(account.presets).length && !Object.keys(dashboard.players[account.player].favorites).length) {
              throw Error(t("Add a Spotify preset or library favorite to this player.", "Einen Spotify- oder Bibliotheksfavoriten für diesen Lautsprecher hinzufügen."));
            }
            dashboard.spotify = account;
          }
          if (dashboard.spotify && dashboard.music_library &&
              (dashboard.spotify.player !== dashboard.music_library.player ||
               dashboard.spotify.username !== dashboard.music_library.username)) {
            throw Error(t("Spotify presets and music search must use the same player and account.",
              "Für Spotify-Favoritentasten und die Musiksuche denselben Lautsprecher und dasselbe Konto auswählen."));
          }
        }
        form.inert = true;
        this.data = await this.request("admin/config", data);
        this.list(operation === "delete" ? t("Dashboard deleted.", "Dashboard gelöscht.") : t("Dashboard saved.", "Dashboard gespeichert."));
      } catch (reason) {
        error.textContent = reason.message;
      } finally {
        form.inert = false;
      }
    };
    if (id) controls.prepend(button(t("Delete", "Löschen"), () => {
      if (confirm(t("Delete this dashboard and revoke access?", "Dashboard löschen und Zugriff widerrufen?"))) submit("delete");
    }, "danger"));
    const footer = el("footer", error, box("bar", el("small", id ? t("Changes sign out this room’s paired devices.",
      "Änderungen melden gekoppelte Geräte dieses Raums ab.") : ""), controls));
    form.append(footer);
    form.onsubmit = event => { event.preventDefault(); submit(id ? "update" : "create"); };
    this.main.replaceChildren(el("h1", id ? t("Edit dashboard", "Dashboard bearbeiten") : t("New dashboard", "Neues Dashboard")), form);
    this.scrollTop = 0;
    title.focus({ preventScroll: true });
  }

  kids(form, groups, title, initial) {
    const t = this.t;
    const cfg = initial ?? {};
    const field = (name, control) => el("label", name, control);
    const check = checked => input("", { type: "checkbox", checked, required: false });
    const toggle = (control, name) => Object.assign(el("label", control, name), { className: "toggle" });
    const enabled = check(!!initial);
    form.firstElementChild.append(toggle(enabled, t("Kids · Tablet", "Kinder · Tablet")),
      el("small", t("Configure the shelf, routines and tablet preview below the devices.",
        "Favoriten, Routinen und Tablet-Vorschau unter den Geräten einrichten.")));
    const theme = select([["orbit", t("Space", "Weltraum")], ["wald", t("Forest", "Wald")],
      ["beere", t("Berry", "Beere")]], cfg.theme ?? "orbit");
    const art = [["fox", "🦊 " + t("Fox", "Fuchs")], ["disco", "🎧 Disco"], ["whale", "🐳 " + t("Whale", "Wal")],
      ["moon", "🌙 " + t("Moon", "Mond")], ["space", "🪐 " + t("Space", "Weltraum")], ["mountains", "⛰️ " + t("Mountains", "Berge")]];
    const avatar = select([["planet", "🪐 Planet"], art[0], art[2], art[3]], cfg.avatar ?? "planet");
    const sleep = check(!!cfg.sleep_timer), tidy = check(!!cfg.tidy_timer);
    const bedtime = input(cfg.bedtime, { type: "time", required: false });
    const note = input(cfg.family_note, { required: false });
    const tasks = Object.assign(el("textarea"), { rows: 3, maxLength: 328, value: (cfg.checklist ?? []).join("\n") });
    const info = {};
    for (const key of ["weather", "temperature", "calendar"]) {
      const entries = (this.data.choices[key] ?? []).map(item => [item.id, item.name + " · " + item.id]);
      if (cfg[key] && !entries.some(([id]) => id === cfg[key])) entries.unshift([cfg[key], cfg[key]]);
      info[key] = select(entries, cfg[key] ?? "", t("Off", "Aus"));
      info[key].required = false;
    }
    const names = { players: t("Music", "Musik"), lights: t("Lights", "Lichter"),
      covers: t("Shades", "Sonnenschutz"), scripts: t("Routines", "Routinen") };
    const order = [...(cfg.order ?? Object.keys(names))];
    const blocks = box("buttons");
    const musicFirst = check(order[0] === "players");
    musicFirst.onchange = () => {
      order.splice(order.indexOf("players"), 1);
      if (musicFirst.checked) order.unshift("players");
      else order.push("players");
      drawOrder();
    };
    const orientation = select([["wide", t("Landscape", "Querformat")], ["tall", t("Portrait", "Hochformat")]], "wide");
    const preview = box("kids-preview");
    const panel = el("section", el("h2", t("Tablet settings", "Tablet-Einstellungen")),
      box("grid", field(t("Theme", "Farben"), theme), field(t("Avatar", "Symbol"), avatar),
        field(t("Bedtime dimming", "Abendmodus ab"), bedtime)),
      box("options", toggle(sleep, t("Sleep timer for players with Pause", "Schlaftimer für Lautsprecher mit Pause")),
        toggle(tidy, t("Tidy-up timer", "Aufräum-Timer"))),
      box("grid", field(t("Weather", "Wetter"), info.weather), field(t("Room temperature", "Raumtemperatur"), info.temperature),
        field(t("Family calendar", "Familienkalender"), info.calendar)),
      el("small", t("Every guest can see the selected calendar’s current or next event title and start. Choose a child-friendly calendar.",
        "Alle Gäste sehen Titel und Beginn des aktuellen oder nächsten Termins. Nur einen kindgerechten Kalender auswählen.")),
      box("grid", field(t("Family note", "Familiennotiz"), note),
        field(t("Checklist · one per line, up to 8, 40 characters each", "Checkliste · bis zu 8 Zeilen mit je 40 Zeichen"), tasks)),
      el("h3", t("Section order", "Reihenfolge der Bereiche")),
      toggle(musicFirst, t("Show music before room controls", "Musik vor den Raumfunktionen anzeigen")), blocks,
      box("bar", el("h3", t("Layout preview", "Layout-Vorschau")), field(t("Orientation", "Ausrichtung"), orientation)),
      el("small", t("This sketch sends no commands. Set short labels, pin favorites and choose routine icons on the devices above.",
        "Diese Skizze sendet keine Befehle. Kurznamen, Favoriten und Routinen-Symbole oben bei den Geräten einstellen.")), preview);
    form.append(panel);
    const drawOrder = () => {
      const room = order.filter(key => key !== "players");
      blocks.replaceChildren(...room.map((key, index) => {
        const move = button("↑ " + names[key], () => {
          const before = order.indexOf(room[index - 1]);
          const current = order.indexOf(key);
          [order[before], order[current]] = [key, room[index - 1]];
          drawOrder();
          refresh();
          blocks.children[Math.max(1, index - 1)].focus();
        });
        move.disabled = !index;
        move.title = t("Move earlier", "Nach vorne verschieben");
        return move;
      }));
    };
    drawOrder();

    // Keep references on the device and preset rows so renaming an alias,
    // reordering a pin or removing a target also updates the draft.
    function device(row, group) {
      const key = row.aliasField.value;
      const label = input(Object.hasOwn(cfg.labels ?? {}, key) ? cfg.labels[key] : "", { required: false, maxLength: 40 });
      const node = el("fieldset", field(t("Short name on tablet", "Kurzname am Tablet"), label));
      node.className = "grid";
      const fields = { node, label };
      if (group === "scripts") {
        const routine = cfg.routines?.[key];
        const icon = select([["book", "📖 " + t("Book", "Buch")], ["bed", "🛏️ " + t("Bed", "Bett")],
          ["box", "🧸 " + t("Toys", "Spielzeug")]], routine?.art ?? "", t("Default", "Standard"));
        icon.required = false;
        const description = input(routine?.description, { required: false });
        node.append(field(t("Routine icon", "Routinen-Symbol"), icon), field(t("What will happen?", "Was passiert?"), description));
        Object.assign(fields, { icon, description });
      }
      row.append(node);
      return fields;
    }

    function preset(row, player) {
      const { source, key } = row.media;
      const index = (cfg.pins ?? []).findIndex(p => p.player === player && p.source === source && p.key === key.value);
      const old = cfg.pins?.[index];
      const pinned = check(!!old);
      const rank = select([], "");
      rank.dataset.rank = old ? String(index) : "24";
      const picture = select(art, old?.art ?? "fox");
      const kind = select([["music", t("Music", "Musik")], ["story", t("Story", "Hörspiel")]], old?.kind ?? "music");
      const details = el("fieldset", field(t("Shelf position", "Position im Regal"), rank),
        field(t("Cover", "Bild"), picture), field(t("Category", "Kategorie"), kind));
      details.className = "grid compact";
      const node = el("fieldset", toggle(pinned, t("Pin to tablet", "Am Tablet anheften")), details);
      node.className = "tablet-pin";
      row.append(node);
      return { node, pinned, rank, picture, kind, details };
    }

    function refresh(event) {
      panel.hidden = !enabled.checked;
      for (const item of panel.querySelectorAll("input,textarea,select")) item.disabled = !enabled.checked;
      const labels = {}, routines = {}, pins = [], available = [];
      const rooms = box("stack"), music = box("kids-group");
      const icons = { lights: "💡", covers: "🪟", players: "🔊", scripts: "✨" };
      for (const group of order) {
        const tiles = box("kids-tiles");
        for (const row of groups[group].children) {
          const key = row.aliasField.value;
          const fields = row.kidsFields ??= device(row, group);
          fields.node.disabled = fields.node.hidden = !enabled.checked;
          const name = fields.label.value.trim();
          if (name) labels[key] = name;
          const description = fields.description?.value.trim();
          if (fields.icon?.value || description) routines[key] = { art: fields.icon.value || "book", description };
          const icon = fields.icon?.value ? fields.icon.selectedOptions[0].text.split(" ")[0] : icons[group];
          tiles.append(el("span", icon + " " + (name || key.replace(/[_-]/g, " "))));
          for (const choice of row.querySelectorAll(".preset")) {
            const { source, key: alias, title } = choice.media;
            const f = choice.kidsFields ??= preset(choice, key);
            f.node.disabled = f.node.hidden = !enabled.checked;
            f.details.disabled = f.details.hidden = !f.pinned.checked;
            if (choice.closest("fieldset:disabled")) continue;
            const symbol = art[available.length % art.length][1].split(" ")[0];
            available.push({ label: symbol + " " + title.value });
            if (!f.pinned.checked) continue;
            const pin = { player: key, key: alias.value, source, art: f.picture.value, kind: f.kind.value };
            pins.push({ rank: f.rank, pin, label: f.picture.selectedOptions[0].text.split(" ")[0] + " " + title.value });
          }
        }
        if (group === "players") {
          pins.sort((a, b) => +a.rank.dataset.rank - +b.rank.dataset.rank);
          const changed = pins.findIndex(item => item.rank === event?.target);
          if (changed >= 0) {
            const [moved] = pins.splice(changed, 1);
            pins.splice(+moved.rank.value, 0, moved);
          }
          pins.forEach(({ rank }, i) => {
            if (rank.length !== pins.length) {
              rank.replaceChildren(...pins.map((_, j) => new Option(String(j + 1), String(j))));
            }
            rank.dataset.rank = rank.value = String(i);
          });
          const visible = pins.length ? pins : available;
          if (visible.length) tiles.replaceChildren(...visible.slice(0, 4).map(pin => el("span", pin.label)));
          if (tiles.childElementCount) music.append(el("strong", names[group]), tiles);
          continue;
        }
        if (group === "scripts" && tidy.checked) {
          tiles.insertBefore(el("span", "🧸 " + t("Tidy up", "Aufräumen")), tiles.children[1] ?? null);
        }
        if (tiles.childElementCount) rooms.append(box("kids-group", el("strong", names[group]), tiles));
      }
      preview.dataset.theme = theme.value;
      preview.dataset.orientation = orientation.value;
      const cards = musicFirst.checked ? [music, rooms] : [rooms, music];
      preview.replaceChildren(el("h3", avatar.selectedOptions[0].text.split(" ")[0] + " " + title.value),
        ...cards.filter(node => node.childElementCount));
      if (music.childElementCount) preview.append(box("kids-player", "▶     ━━━━ ● ─────     🔊" + (sleep.checked ? "    💤" : "")));
      if (note.value) preview.append(el("div", note.value));
      return { theme: theme.value, avatar: avatar.value, sleep_timer: sleep.checked, tidy_timer: tidy.checked,
        bedtime: bedtime.value, family_note: note.value.trim(), checklist: tasks.value.split("\n").map(v => v.trim()).filter(Boolean),
        weather: info.weather.value, temperature: info.temperature.value, calendar: info.calendar.value,
        labels, routines, order, pins: pins.map(item => item.pin) };
    }
    form.addEventListener("input", refresh);
    form.addEventListener("change", refresh);
    form.addEventListener("click", event => { if (event.target.closest("button")) refresh(); });
    refresh();
    return () => {
      if (!enabled.checked) return;
      const data = refresh();
      if (data.checklist.length > 8 || data.checklist.some(v => v.length > 40)) {
        throw Error(t("Use at most 8 tasks of 40 characters each.", "Bis zu 8 Aufgaben mit je 40 Zeichen eintragen."));
      }
      if (data.pins.length > 24) throw Error(t("Choose up to 24 pins.", "Bis zu 24 Favoriten anheften."));
      return data;
    };
  }

  target(group, provider, alias = "", config = {}, spotify = null, library = null) {
    const t = this.t;
    const entityId = group === "scripts" ? (alias ? config : "") : config.entity_id || "";
    const entries = this.data.choices[provider].map(item => [item.id, item.name + " · " + item.id]);
    if (entityId && !entries.some(([id]) => id === entityId)) {
      entries.unshift([entityId, entityId + t(" (unavailable)", " (nicht verfügbar)")]);
    }
    const entity = select(entries, entityId, t("Select an entity", "Entität auswählen"));
    const name = input(alias, { maxLength: 64, pattern: ALIAS });
    suggest(entity, name, id => id.split(".")[1] || "");
    const label = { sonos: "Sonos", music_assistant: "Music Assistant", covers: "Overkiz",
      scripts: t("Script", "Skript"), lights: t("Light", "Licht") }[provider];
    const row = el("article", box("grid compact",
      el("label", label, entity), el("label", t("Display alias", "Anzeigekürzel"), name),
      button(t("Remove", "Entfernen"), () => row.remove(), "danger")));
    row.aliasField = name;
    if (group === "scripts") {
      row.read = () => [name.value, entity.value];
      return row;
    }
    const options = box("options");
    const permissions = {};
    for (const action of PERMISSIONS[group]) {
      const byDefault = ["turn_on", "turn_off", "play", "pause", "open_cover", "stop_cover", "close_cover"];
      const field = input("", { type: "checkbox", required: false, checked: (config.actions || byDefault).includes(action) });
      const toggle = el("label", field, t(...NAMES[action]));
      toggle.className = "toggle";
      permissions[action] = field;
      options.append(toggle);
    }
    row.append(options);
    let volume, favorites, sonosCard;
    if (group === "players") {
      volume = input(Math.round(100 * (config.max_volume ?? 0.30)), { type: "number", min: 0, max: 100, step: 1 });
      const limit = el("label", t("Maximum volume (%)", "Maximale Lautstärke (%)"), volume);
      permissions.volume_set.onchange = () => {
        limit.hidden = volume.disabled = !permissions.volume_set.checked;
      };
      permissions.volume_set.onchange();
      favorites = this.presets(provider, config.favorites);
      row.append(limit, favorites);
      if (provider === "sonos") {
        sonosCard = input("", { type: "checkbox", required: false, checked: config.sonos_card === true });
        const toggle = el("label", sonosCard, t("Show Sonos Card", "Sonos Card anzeigen"));
        toggle.className = "toggle";
        row.append(toggle);
      }
      if (provider === "music_assistant") {
        this.spotify(row, entity, name, spotify);
        this.musicLibrary(row, entity, name, library);
      }
    }
    row.read = () => {
      const actions = Object.keys(permissions).filter(action => permissions[action].checked);
      const target = { entity_id: entity.value, actions };
      if (group === "players") {
        target.provider = provider;
        if (sonosCard?.checked) target.sonos_card = true;
        target.max_volume = volume.value === "" ? 0.30 : Number(volume.value) / 100;
        target.favorites = favorites.read();
        if (Object.keys(target.favorites).length) actions.push("play_favorite");
        if (row.hasSpotifyPresets?.()) actions.push("play_spotify");
      }
      if (!actions.length) throw Error(t("Select an action for ", "Eine Aktion auswählen für ") + name.value);
      // Preserve the administrator's original order on a no-op YAML edit.
      const prior = config.actions || [];
      target.actions = [...prior.filter(action => actions.includes(action)), ...actions.filter(action => !prior.includes(action))];
      return [name.value, target];
    };
    return row;
  }

  presets(provider, values = {}) {
    const t = this.t;
    const spotify = provider === "spotify";
    const sonos = provider === "sonos";
    const rows = box("stack");
    const add = (alias, preset = {}) => {
      const title = input(preset.title);
      const name = input(alias, { maxLength: 64, pattern: ALIAS });
      if (!alias) suggest(title, name, value => value);
      const row = box("grid compact", el("label", t("Button title", "Tastenbeschriftung"), title),
        el("label", t("Preset alias", "Kürzel"), name));
      let kind;
      if (!spotify && !sonos) {
        kind = select([["playlist", "Playlist"], ["album", "Album"], ["track", t("Track", "Titel")],
          ["artist", t("Artist", "Künstler")], ["radio", "Radio"]], preset.media_content_type || "playlist");
        row.append(el("label", t("Type", "Typ"), kind));
      }
      const media = input(spotify ? preset.uri : preset.media_content_id,
        { maxLength: 256, placeholder: spotify ? "spotify:playlist:…" : sonos ? "FV:2/31" : "123" });
      if (!spotify) media.pattern = sonos ? "FV:[0-9]{1,10}/[0-9]{1,10}" : "[1-9][0-9]{0,17}";
      const caption = spotify ? t("Spotify URI or link", "Spotify-URI oder Link") : sonos ? "Sonos ID" : t("Library ID", "Bibliotheks-ID");
      row.append(el("label", caption, media), button(t("Remove preset", "Favorit entfernen"), () => row.remove(), "danger"));
      row.classList.add("preset");
      row.media = { key: name, title, source: spotify ? "spotify_presets" : "favorites" };
      row.read = () => [name.value, { title: title.value.trim(), ...(spotify
        ? { uri: media.value.trim() } : { media_content_id: media.value.trim(), media_content_type: kind?.value || "favorite_item_id" }) }];
      rows.append(row);
      return row;
    };
    for (const [alias, item] of Object.entries(values)) add(alias, item);
    const addLabel = spotify ? t("Add Spotify preset", "Spotify-Favorit hinzufügen") : t("Add favorite", "Favorit hinzufügen");
    const block = box("stack", rows, button(addLabel, () => add("").querySelector("input").focus()));
    block.read = () => collect(rows, t("Preset aliases must be unique.", "Kürzel für Favoriten müssen eindeutig sein."));
    block.hasItems = () => rows.childElementCount > 0;
    return block;
  }

  accountPicker(entity, { username, title, enabled, payload, refreshLabel, suggested }) {
    const t = this.t;
    const prompt = t("Select an account", "Konto auswählen");
    const user = select(username ? [[username, username]] : [], username || "", prompt);
    const helper = message("status");
    let generation = 0;
    const discover = async () => {
      const current = ++generation;
      const previous = user.value || suggested?.();
      user.replaceChildren(new Option(prompt, ""));
      if (!entity.value) {
        helper.textContent = t("Choose a Music Assistant player first.", "Zuerst einen Music Assistant-Lautsprecher auswählen.");
        return;
      }
      helper.textContent = t("Checking accounts…", "Konten werden geprüft…");
      try {
        const { accounts } = await this.request("admin/config", { entity_id: entity.value, ...payload() });
        if (generation !== current || !enabled.checked) return;
        for (const [name, source] of Object.entries(accounts)) {
          user.add(new Option(name + " · " + source, name));
        }
        if (Object.hasOwn(accounts, previous)) user.value = previous;
        helper.textContent = user.options.length > 1 ? "" : t(
          "No eligible account. Check the standalone player and Music Assistant user and source permissions.",
          "Kein geeignetes Konto. Einzelnen Lautsprecher sowie Benutzer- und Quellenrechte in Music Assistant prüfen.");
      } catch (reason) {
        if (generation === current && enabled.checked) helper.textContent = reason.message;
      }
    };
    entity.addEventListener("change", () => {
      generation++;
      user.replaceChildren(new Option(prompt, ""));
      if (enabled.checked) discover();
    });
    const node = box("stack", box("grid compact", el("label", title, user),
      button(refreshLabel, discover)), helper);
    return { node, user, discover };
  }

  spotify(row, entity, name, config) {
    const t = this.t;
    const enabled = input("", { type: "checkbox", required: false, checked: !!config });
    const label = el("label", enabled, t("Use this player for the default Spotify account", "Diesen Lautsprecher für das Spotify-Standardkonto verwenden"));
    label.className = "toggle";
    const accounts = this.accountPicker(entity, {
      username: config?.username,
      title: t("Default Spotify account", "Spotify-Standardkonto"),
      enabled,
      payload: () => ({ operation: "accounts" }),
      refreshLabel: t("Refresh accounts", "Konten aktualisieren"),
    });
    const presets = this.presets("spotify", config?.presets);
    const panel = el("fieldset",
      el("p", t("Choose a Music Assistant user with access to one Spotify source. Add a Spotify preset or a library favorite above.",
        "Music Assistant-Benutzer mit Zugriff auf eine Spotify-Quelle wählen. Spotify-Favorit oder oben Bibliotheksfavorit hinzufügen.")),
      accounts.node, presets);
    panel.className = "stack";
    const show = () => { panel.disabled = panel.hidden = !enabled.checked; };
    show();
    enabled.onchange = () => {
      show();
      if (enabled.checked) accounts.discover();
    };
    row.append(label, panel);
    row.hasSpotifyPresets = () => enabled.checked && presets.hasItems();
    row.spotifyUsername = () => enabled.checked ? accounts.user.value : "";
    row.spotify = () => enabled.checked ? { username: accounts.user.value, player: name.value, presets: presets.read() } : null;
  }

  musicLibrary(row, entity, name, config) {
    const t = this.t;
    const enabled = input("", { type: "checkbox", required: false, checked: !!config });
    const label = el("label", enabled, t("Enable music search and favorites", "Musiksuche und Favoriten freigeben"));
    label.className = "toggle";
    const source = select([
      ["library", t("Music Assistant profile", "Music-Assistant-Profil")],
      ["spotify", t("Spotify only", "Nur Spotify")],
    ], config?.spotify ? "spotify" : "library");
    const accounts = this.accountPicker(entity, {
      username: config?.username,
      title: t("Account for search and favorites", "Konto für Suche und Favoriten"),
      enabled,
      payload: () => ({ operation: "music_accounts", spotify: source.value === "spotify" }),
      refreshLabel: t("Refresh library accounts", "Bibliothekskonten aktualisieren"),
      suggested: row.spotifyUsername,
    });
    const panel = el("fieldset",
      el("p", t("Guests can search and browse this profile’s favorites. Playback from these results requires a compatible Music Assistant version. Restrict the profile to this speaker and the chosen sources.",
        "Gäste können suchen und die Favoriten des Profils sehen. Die Wiedergabe dieser Ergebnisse erfordert eine kompatible Music-Assistant-Version. Beschränke das Profil auf diesen Lautsprecher und die gewünschten Quellen.")),
      el("label", t("Music source", "Musikquelle"), source), accounts.node);
    panel.className = "stack";
    const show = () => { panel.disabled = panel.hidden = !enabled.checked; };
    show();
    enabled.onchange = () => {
      show();
      if (enabled.checked) accounts.discover();
    };
    source.onchange = accounts.discover;
    row.append(label, panel);
    row.musicLibrary = () => enabled.checked ? {
      player: name.value, username: accounts.user.value, spotify: source.value === "spotify",
    } : null;
  }

}

if (!customElements.get("restricted-dashboard-editor")) {
  customElements.define("restricted-dashboard-editor", RestrictedDashboardEditor);
}
