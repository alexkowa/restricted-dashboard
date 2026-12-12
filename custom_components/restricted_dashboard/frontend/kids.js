"use strict";

// All guest actions use the same permission-filtered state and request path
// as the standard layout. Only local artwork identifiers are used in <use>.
function createKidsDashboard(snapshot, root) {
  const config = snapshot.kids;
  const t = (de, en) => language === "de" ? de : en;
  const name = alias => Object.hasOwn(config.labels, alias)
    ? config.labels[alias] : alias.replace(/[_-]+/g, " ");
  const el = textElement;
  const button = (caption, run, cls) => {
    const node = el("button", caption, cls);
    node.type = "button";
    node.addEventListener("click", run);
    return node;
  };
  function art(id, cls = "") {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#kd-" + id);
    svg.append(use);
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    if (["sun", "volume", "up", "down", "home", "theme"].includes(id)) svg.classList.add("k-icon");
    if (["fox", "whale", "disco", "moon", "mountains", "space"].includes(id)) {
      svg.setAttribute("viewBox", "0 0 200 120");
      svg.setAttribute("preserveAspectRatio", "xMidYMid slice");
    }
    return svg;
  }

  let state = snapshot;
  let alive = true;
  let afterClose, noticeTimeout, updateDialog;
  const dialog = el("dialog", "", "k-dialog");
  const dialogHeading = el("div", "", "k-heading");
  const title = el("h2", "");
  title.id = "kids-dialog-title";
  dialog.setAttribute("aria-labelledby", title.id);
  const dismiss = button("×", close, "k-dismiss");
  dismiss.setAttribute("aria-label", t("Zurück", "Back"));
  dialogHeading.append(title, dismiss);
  const error = el("p", "", "notice");
  error.hidden = true;
  error.setAttribute("role", "alert");
  const mirrorError = new MutationObserver(() => {
    if (dialog.open) setNotice(error, actionError.textContent);
  });
  const content = el("div", "", "k-content");
  dialog.append(dialogHeading, error, content);
  const notice = el("div", "", "k-toast");
  notice.setAttribute("role", "status");
  notice.hidden = true;
  function toast(text) {
    if (!alive) return;
    clearTimeout(noticeTimeout);
    setNotice(notice, text);
    noticeTimeout = setTimeout(() => setNotice(notice), 2700);
  }
  function close() {
    const cleanup = afterClose;
    afterClose = updateDialog = undefined;
    dialog.close();
    content.replaceChildren();
    cleanup?.();
  }
  function modal(caption, body, cleanup) {
    if (!alive) return;
    if (dialog.open) close();
    setNotice(error);
    setNotice(notice);
    title.textContent = caption;
    content.replaceChildren(body);
    afterClose = cleanup;
    dialog.showModal();
    dismiss.focus({ preventScroll: true });
  }
  dialog.addEventListener("cancel", event => { event.preventDefault(); close(); });

  function confirmAction(caption, details, run, label = t("Starten", "Start")) {
    const box = el("div", "");
    const choices = el("div", "", "k-options");
    choices.append(button(t("Zurück", "Back"), close), button(label, () => {
      close();
      void run();
    }, "k-yes"));
    box.append(el("p", details), choices);
    modal(caption, box);
  }

  // Sleep is scheduled on the server. The tidy clock is deliberately local
  // and cannot trigger a device command when it reaches zero.
  let tidyEnd = 0, tidyLength = 0, timerBusy = false;
  function remaining(end) {
    const seconds = Math.max(0, Math.ceil((end - Date.now()) / 1000));
    return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
  }
  async function changeSleep(target, minutes) {
    if (timerBusy || !session || signingOut || !alive) return;
    timerBusy = true;
    setNotice(actionError);
    try {
      await request("timer", { body: { target, minutes }, token: session.csrf_token });
      toast(minutes ? t("Schlaftimer läuft", "Sleep timer started") : t("Timer beendet", "Timer cancelled"));
    } catch (reason) {
      if (alive) setNotice(actionError, requestMessage(reason));
    } finally {
      timerBusy = false;
      if (alive) await refresh();
    }
  }
  function openTimer(alias) {
    const sleep = Boolean(alias);
    const active = sleep && state.sleep_timer;
    const end = sleep ? (active?.ends_at || 0) * 1000 : tidyEnd;
    const box = el("div", "");
    const label = sleep ? t("Schlaftimer", "Sleep timer") : t("Aufräumen", "Tidy up");
    if (end) {
      const current = el("b", remaining(end), "k-countdown");
      box.append(current);
      if (active) box.append(el("p", name(active.target)));
    }
    const choices = el("div", "", "k-options");
    const explain = sleep
      ? t("Musik pausieren auf ", "Pause music on ") + name(alias)
      : t("Wie lange möchtest du aufräumen? Die Musik bleibt an.", "How long do you need? Your music stays on.");
    const canStart = !sleep || state.players[alias]?.actions.includes("pause");
    if (canStart) {
      box.append(el("p", explain));
      for (const n of sleep ? [15, 30, 45, 60] : [5, 10, 15]) {
        choices.append(button(n + " min", () => {
          close();
          if (!sleep) {
            tidyLength = n * 60000;
            tidyEnd = Date.now() + tidyLength;
            tick();
          } else if (active) {
            confirmAction(label, t("Laufenden Timer ersetzen?", "Replace the running timer?"),
              () => changeSleep(alias, n), t("Ersetzen", "Replace"));
          } else void changeSleep(alias, n);
        }));
      }
    }
    if (end) choices.append(button(t("Timer beenden", "Cancel timer"), () => {
      close();
      if (sleep) void changeSleep(active.target, 0);
      else { tidyEnd = 0; tick(); }
    }, "k-yes"));
    box.append(choices);
    modal(label, box);
    updateDialog = () => {
      if (sleep && state.sleep_timer?.ends_at !== active?.ends_at) return close();
      if (!sleep && end !== tidyEnd) return close();
      if (end) box.querySelector("b").textContent = remaining(end);
    };
  }

  function lamp(alias, index) {
    const device = snapshot.lights[alias];
    const actions = device.configured_actions ?? device.actions;
    const box = el("article", "", "k-card k-lamp");
    const lightName = name(alias);
    const level = actions.includes("set_brightness") ? slider("lights", alias, lightName, device) : undefined;
    let next;
    const toggle = actionButton(lightName, message("lights"), () => {
      level?.cancel();
      if (next) return sendAction(alias, next);
    });
    const text = el("span", lightName);
    const status = el("small", "", "k-tag");
    text.append(status);
    toggle.element.replaceChildren(art(index % 2 ? "night" : "desk"), text);
    box.append(toggle.element);
    if (level) {
      level.element.classList.add("k-level");
      level.element.prepend(art("sun"));
      box.append(level.element);
    }
    return {
      element: box,
      update({ lights }) {
        const light = lights[alias];
        next = light.on ? "turn_off" : "turn_on";
        toggle.update(light.available && light.actions.includes(next));
        toggle.element.setAttribute("aria-pressed", String(Boolean(light.on)));
        status.textContent = message(!light.available ? "unavailable" : light.on ? "lightOn" : "lightOff");
        box.style.setProperty("--glow", light.on ? (light.brightness ?? 100) / 100 : 0);
        box.classList.toggle("k-offline", !light.available);
        level?.update(light);
      },
    };
  }

  function blind(alias) {
    const device = snapshot.covers[alias];
    const actions = device.configured_actions ?? device.actions;
    const box = el("article", "", "k-card k-blind");
    const windowArt = el("div", "", "k-window");
    const fabric = el("div", "", "k-fabric");
    windowArt.append(art("mountains"), fabric);
    const controls = el("div", "", "k-shade");
    const heading = el("div", "", "k-row");
    const status = el("small", "");
    heading.append(el("h3", name(alias)), status);
    const row = el("div", "", "k-shade-buttons");
    const level = actions.includes("set_cover_position") ? slider("covers", alias, name(alias), device) : undefined;
    const buttons = new Map();
    for (const [action, icon] of [["open_cover", "up"], ["stop_cover", "stop"], ["close_cover", "down"]]) {
      if (!actions.includes(action)) continue;
      const control = actionButton(message(action), name(alias), () => {
        level?.cancel();
        return sendAction(alias, action);
      });
      control.element.prepend(art(icon));
      control.element.className = "k-" + icon;
      row.append(control.element);
      buttons.set(action, control);
    }
    controls.append(heading);
    if (buttons.size) controls.append(row);
    if (level) {
      level.element.className = "k-level";
      controls.append(level.element);
      box.classList.add("k-position");
    }
    box.append(windowArt, controls);
    return {
      element: box,
      update({ covers }) {
        const shade = covers[alias];
        const position = shade.position ?? (shade.state === "closed" ? 0 : null);
        const moving = shade.state === "closing" || shade.state === "opening";
        const known = position != null && shade.available;
        fabric.hidden = !known || position === 100;
        windowArt.classList.toggle("k-unknown", !known);
        fabric.style.height = known ? (100 - position) + "%" : "0";
        status.textContent = !shade.available ? message("unavailable")
          : moving || !known ? message("cover_" + shade.state)
          : position === 0 ? message("cover_closed") : percent(position) + t(" offen", " open");
        for (const [action, control] of buttons) control.update(shade.available && shade.actions.includes(action));
        level?.update(shade);
      },
    };
  }

  function routine(alias, index) {
    const info = config.routines[alias];
    let running = false;
    const control = button("", () => {
      const description = info?.description || t("Diese Aktion ausführen?", "Run this routine?");
      confirmAction(name(alias), description, async () => {
        if (running || !state.scripts[alias]?.actions.includes("run")) return;
        running = control.disabled = true;
        const success = await sendAction(alias, "run");
        running = false;
        if (success) toast(name(alias) + t(" gestartet", " started"));
        update(state);
      });
    }, "k-card k-scene");
    control.append(art(info?.art || ["book", "bed", "box"][index % 3]), el("span", name(alias)));
    function update({ scripts }) {
      control.disabled = running || signingOut || !scripts[alias].available || !scripts[alias].actions.includes("run");
    }
    return { element: control, update };
  }

  const room = el("section", "", "k-section k-room");
  const heading = el("div", "", "k-heading");
  const headingText = el("h2", t("Mein Zimmer", "My room"), "k-row");
  headingText.prepend(art("home"));
  heading.append(headingText);
  const stack = el("div", "", "k-stack");
  room.append(heading, stack);
  const parts = [];
  const tidy = button("", () => openTimer(), "k-card k-scene k-tidy");
  const tidyLabel = el("span", t("Aufräumen", "Tidy up"));
  tidy.append(art("box"), tidyLabel);
  const rowTemplate = [];
  for (const group of config.order) {
    if (group === "players") continue;
    const items = Object.keys(snapshot[group]).map((alias, index) => {
      const control = { lights: lamp, covers: blind, scripts: routine }[group](alias, index);
      parts.push(control);
      return control.element;
    });
    if (group === "scripts" && config.tidy_timer) items.splice(1, 0, tidy);
    const perRow = { lights: 2, covers: 1, scripts: 3 }[group];
    while (items.length) {
      const row = el("div", "", "k-group k-" + group);
      row.append(...items.splice(0, perRow));
      stack.append(row);
      const hasPosition = row.querySelector(".k-position");
      rowTemplate.push({
        lights: "minmax(116px, 1.22fr)",
        covers: hasPosition ? "minmax(165px, 1.2fr)" : "minmax(105px, 1.1fr)",
        scripts: "minmax(88px, .82fr)",
      }[group]);
    }
  }
  stack.style.gridTemplateRows = rowTemplate.join(" ");
  const header = el("header", "", "k-header");
  const identity = el("div", "", "k-row k-identity");
  identity.append(art(config.avatar, "k-avatar"), el("h1", snapshot.title));
  const tools = el("div", "", "k-row k-tools");
  const date = el("span", "", "k-date");
  const clock = el("time", "", "k-clock");
  let dimOverride;
  let bedtimePeriod;
  function settings() {
    const box = el("div", "");
    const choices = el("div", "", "k-options");
    for (const [theme, label] of [["orbit", t("Weltraum", "Space")], ["wald", t("Wald", "Forest")], ["beere", t("Beere", "Berry")]]) {
      const option = button(label, () => { root.dataset.theme = theme; close(); });
      option.setAttribute("aria-pressed", String(root.dataset.theme === theme));
      choices.append(option);
    }
    const dim = button(t("Nachtansicht", "Night view"), () => {
      dimOverride = !root.classList.contains("k-dim");
      tick();
      close();
    });
    dim.setAttribute("aria-pressed", String(root.classList.contains("k-dim")));
    choices.append(dim);
    if (snapshot.access_mode === "paired") {
      choices.append(button(message("logout"), () => confirmAction(message("logout"),
        t("Zum Verbinden brauchst du dann einen neuen Code.", "You will need a new code to reconnect."),
        () => logoutButton.click(), message("logout"))));
    }
    box.append(choices);
    modal(t("Meine Ansicht", "My view"), box);
  }
  const palette = button("", settings, "k-palette");
  palette.append(art("theme"));
  palette.setAttribute("aria-label", t("Meine Ansicht", "My view"));
  const checked = new Set();
  let day;
  const hasToday = config.checklist.length || config.family_note || config.temperature ||
    config.calendar || config.weather || config.forecast;
  const today = button("", showToday, "k-today");
  function weather(code) {
    const conditions = {
      sunny: ["☀️", "Sonnig", "Sunny"], "clear-night": ["🌙", "Klar", "Clear"],
      cloudy: ["☁️", "Bewölkt", "Cloudy"], partlycloudy: ["🌤️", "Wolkig", "Partly cloudy"],
      rainy: ["🌧️", "Regen", "Rain"], pouring: ["🌧️", "Starkregen", "Heavy rain"],
      snowy: ["❄️", "Schnee", "Snow"], "snowy-rainy": ["🌨️", "Schneeregen", "Sleet"],
      windy: ["💨", "Windig", "Windy"], "windy-variant": ["💨", "Windig", "Windy"],
      lightning: ["⛈️", "Gewitter", "Thunder"], "lightning-rainy": ["⛈️", "Gewitter", "Thunderstorm"],
      hail: ["🌨️", "Hagel", "Hail"], fog: ["🌫️", "Nebel", "Fog"], exceptional: ["🌡️", "Wetter", "Weather"],
    };
    const [icon, de, en] = conditions[code] || ["", "", ""];
    return icon + " " + t(de, en);
  }
  function showToday() {
    const box = el("div", "", "k-today-panel");
    const readings = el("div", "");
    box.append(readings);
    function updateReadings() {
      const { temperature, calendar, weather: condition, forecast, family_note: note } = state.kids;
      const lines = [];
      if (temperature) lines.push(t("Im Zimmer", "Room") + " · " + temperature.value.toLocaleString(language) + " " + temperature.unit);
      if (condition) lines.push(t("Draußen", "Outside") + " · " + weather(condition));
      for (const entry of forecast ?? []) {
        const label = new Date(entry.date + "T12:00").toLocaleDateString(language, { weekday: "short", day: "numeric", month: "short" });
        lines.push(label + " · " + weather(entry.condition) + (entry.high == null ? "" : " " + entry.high + " " + entry.unit));
      }
      if (note) lines.push(note);
      if (calendar) {
        const allDay = !calendar.start.includes("T");
        const when = new Date(calendar.start + (allDay ? "T12:00" : ""));
        const fmt = { weekday: "short", day: "numeric", month: "short" };
        if (!allDay) Object.assign(fmt, { hour: "2-digit", minute: "2-digit" });
        lines.push(when.toLocaleString(language, fmt) + " · " + calendar.title);
      }
      readings.replaceChildren(...lines.map(line => el("p", line)));
      if (!lines.length && !config.checklist.length) readings.append(el("p", message("unavailable")));
    }
    updateReadings();
    config.checklist.forEach((text, i) => {
      const task = button(text, () => {
        if (checked.has(i)) checked.delete(i);
        else checked.add(i);
        task.setAttribute("aria-pressed", String(checked.has(i)));
        tick();
      }, "k-task");
      task.setAttribute("aria-pressed", String(checked.has(i)));
      box.append(task);
    });
    modal(t("Heute", "Today"), box);
    updateDialog = updateReadings;
  }
  tools.append(date, today, clock, palette);
  header.append(identity, tools);

  const music = createKidsMusic({ snapshot, name, t, art, modal, close, openSleep: openTimer, toast });
  const panels = el("div", "", "k-panels");
  if (!music.shelf.hidden && config.order[0] === "players") panels.append(music.shelf);
  if (rowTemplate.length) panels.append(room);
  if (!music.shelf.hidden && !panels.contains(music.shelf)) panels.append(music.shelf);
  panels.classList.toggle("k-single", !rowTemplate.length || music.shelf.hidden);
  function tick() {
    const now = new Date();
    const localDay = now.toDateString();
    if (day !== localDay) {
      if (day && dialog.open && content.querySelector(".k-today-panel")) close();
      checked.clear();
      day = localDay;
      date.textContent = now.toLocaleDateString(language, { weekday: "short", month: "short", day: "numeric" });
    }
    const hm = now.toTimeString().slice(0, 5);
    clock.textContent = hm;
    const quiet = config.bedtime && (config.bedtime > "06:00"
      ? hm >= config.bedtime || hm < "06:00" : hm >= config.bedtime && hm < "06:00");
    if (quiet !== bedtimePeriod) dimOverride = undefined;
    bedtimePeriod = quiet;
    root.classList.toggle("k-dim", Boolean(dimOverride ?? quiet));
    today.hidden = !(hasToday || state.kids.weather || state.kids.temperature || state.kids.calendar || state.kids.forecast?.length);
    const symbol = state.kids.weather ? weather(state.kids.weather).split(" ")[0] : "☷";
    today.textContent = symbol + " " + (config.checklist.length
      ? checked.size + "/" + config.checklist.length : t("Heute", "Today"));
    today.setAttribute("aria-label", t("Heute", "Today") + " " + today.textContent);
    if (tidyEnd && now.getTime() >= tidyEnd) {
      tidyEnd = 0;
      toast(t("Aufräumzeit vorbei!", "Tidy time is up!"));
    }
    if (config.tidy_timer) {
      tidy.style.setProperty("--remaining", tidyEnd ? (tidyEnd - now.getTime()) * 100 / tidyLength + "%" : "0%");
      tidyLabel.textContent = t("Aufräumen", "Tidy up") + (tidyEnd ? " " + remaining(tidyEnd) : "");
    }
    music.tick?.(state);
  }

  root.classList.add("kids");
  root.dataset.theme = config.theme;
  document.documentElement.classList.add("kids-page");
  root.append(header, panels, music.dock, dialog, notice);
  mirrorError.observe(actionError, { childList: true });
  const interval = setInterval(() => {
    tick();
    if (content.querySelector(".k-countdown")) updateDialog?.();
  }, 1000);
  return {
    update(next) {
      state = next;
      for (const part of parts) part.update(next);
      music.update(next);
      tick();
      updateDialog?.();
    },
    destroy() {
      alive = false;
      clearInterval(interval);
      clearTimeout(noticeTimeout);
      mirrorError.disconnect();
      close();
      music.destroy();
      root.classList.remove("kids", "k-dim");
      delete root.dataset.theme;
      document.documentElement.classList.remove("kids-page");
    },
  };
}
