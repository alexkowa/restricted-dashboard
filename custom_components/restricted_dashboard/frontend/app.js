"use strict";

const slug = location.pathname.slice(location.pathname.lastIndexOf("/") + 1);
const apiBase = "/api/restricted_dashboard/" + encodeURIComponent(slug) + "/";
const assets = "/restricted-dashboard/assets/";
const pollInterval = 4000;
const locales = new Map();
const cards = [];
const byId = (id) => document.getElementById(id);
const groups = ["lights", "players", "scripts"];
const screenElements = {
  loading: byId("loading"),
  pairing: byId("pairing"),
  ready: byId("devices"),
  error: byId("connection-error"),
};
const pageTitle = byId("page-title");
const logoutButton = byId("logout");
const pairForm = byId("pair-form");
const pairInput = byId("pair-code");
const pairButton = pairForm.querySelector("button");
const pairError = byId("pair-error");
const actionError = byId("action-error");
const retryButton = byId("retry");

let language = document.documentElement.lang;
let screen = "loading";
let session;
let prePairToken;
let sessionGeneration = 0;
let signingOut = false;
let layout;
let pollTimer;
let refreshTask;
let refreshQueued = false;

function message(key) {
  return locales.get(language)?.[key] ?? locales.get("en")?.[key] ?? key;
}

function textElement(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) {
    element.className = className;
  }
  return element;
}

function selectLanguage(next) {
  if (!locales.has(next)) {
    return;
  }
  language = next;
  document.documentElement.lang = language;
  for (const element of document.querySelectorAll("[data-i18n]")) {
    element.textContent = message(element.dataset.i18n);
  }
}

function setNotice(element, value) {
  element.textContent = value ?? "";
  element.hidden = !value;
}

function show(next) {
  const previous = screen;
  screen = next;
  for (const [name, element] of Object.entries(screenElements)) {
    element.hidden = name !== next;
  }
  logoutButton.hidden = next !== "ready" || session.access_mode !== "paired";
  logoutButton.disabled = signingOut;
  pageTitle.textContent = next === "ready" ? session.title : message("pageTitle");
  document.title = pageTitle.textContent;
  if (next !== "ready") {
    screenElements.ready.replaceChildren();
    cards.length = 0;
    layout = undefined;
    setNotice(actionError);
  }
  if (next !== "pairing") {
    pairInput.value = "";
    setNotice(pairError);
  }
  if (next !== previous && previous !== "loading") {
    const heading = {
      pairing: byId("pairing-title"),
      ready: pageTitle,
      error: byId("connection-title"),
    }[next];
    heading?.focus();
  }
}

class RequestError extends Error {
  constructor(status, data) {
    super("Dashboard request failed");
    this.status = status;
    this.data = data;
  }
}

async function fetchJSON(url, options, timeout) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    const data = await response.json().catch(() => null);
    if (!response.ok || data === null) {
      throw new RequestError(response.status, data);
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

async function request(route, { body, token } = {}) {
  const options = {
    cache: "no-store",
    credentials: "same-origin",
    mode: "same-origin",
    redirect: "error",
    referrerPolicy: "origin",
    headers: { Accept: "application/json" },
  };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.headers["X-CSRF-Token"] = token;
    options.body = JSON.stringify(body);
  }
  return fetchJSON(apiBase + route, options, 15000);
}

function requestMessage(error) {
  const codeKey = {
    https_required: "httpsRequired",
    session_limit: "sessionLimit",
    player_grouped: "groupedPlayer",
    action_unsupported: "unsupportedAction",
  }[error.data?.error];
  const statusKey = {
    400: "invalidRequest",
    401: "sessionExpired",
    403: "accessDenied",
    404: "notFound",
    429: "tooManyRequests",
    503: "unavailableRequest",
  }[error.status];
  return message(codeKey ?? statusKey ?? "connectionFailure");
}

async function readState(generation) {
  try {
    const snapshot = await request("state");
    if (generation !== sessionGeneration) {
      return;
    }
    session = snapshot;
    prePairToken = undefined;
    selectLanguage(snapshot.language);
    show("ready");
    render(snapshot);
  } catch (error) {
    if (generation !== sessionGeneration) {
      return;
    }
    session = undefined;
    if (error.status === 401 && error.data?.error === "pairing_required") {
      prePairToken = error.data.csrf_token;
      show("pairing");
      return;
    }
    prePairToken = undefined;
    byId("connection-message").textContent = requestMessage(error);
    show("error");
  }
}

function refresh() {
  clearTimeout(pollTimer);
  if (refreshTask) {
    refreshQueued = true;
    return refreshTask;
  }
  refreshTask = (async () => {
    try {
      do {
        refreshQueued = false;
        await readState(sessionGeneration);
      } while (refreshQueued);
    } finally {
      refreshTask = undefined;
      if (screen === "ready" && !document.hidden) {
        pollTimer = setTimeout(refresh, pollInterval);
      }
    }
  })();
  return refreshTask;
}

async function sendAction(target, action, value) {
  if (!session || signingOut) {
    return;
  }
  const generation = sessionGeneration;
  const body = value === undefined ? { target, action } : { target, action, value };
  setNotice(actionError);
  try {
    await request("action", { body, token: session.csrf_token });
  } catch (error) {
    if (generation === sessionGeneration) {
      setNotice(actionError, requestMessage(error));
    }
  } finally {
    if (generation === sessionGeneration) {
      await refresh();
    }
  }
}

function actionButton(label, name, onClick) {
  const button = textElement("button", label);
  button.type = "button";
  button.setAttribute("aria-label", label + " · " + name);
  let allowed = false;
  let sending = false;
  const update = () => { button.disabled = !allowed || sending || signingOut; };
  button.addEventListener("click", async () => {
    sending = true;
    update();
    try {
      await onClick();
    } finally {
      sending = false;
      update();
    }
  });
  return {
    element: button,
    update(enabled) {
      allowed = enabled;
      update();
    },
  };
}

function slider(label, id, maximum, change, limit) {
  const wrapper = textElement("div", "");
  const heading = textElement("div", "", "slider-header");
  const caption = textElement("label", label);
  caption.htmlFor = id;
  const display = textElement("span", "", "slider-value");
  display.setAttribute("aria-hidden", "true");
  heading.append(caption, display);
  const input = document.createElement("input");
  input.id = id;
  input.type = "range";
  input.min = "0";
  input.max = String(maximum);
  input.step = limit ? "0.1" : "1";
  wrapper.append(heading, input);
  if (limit) {
    const cap = textElement("p", message("volumeLimit").replace("{value}", percent(maximum)), "slider-limit");
    cap.id = id + "-limit";
    input.setAttribute("aria-describedby", cap.id);
    wrapper.append(cap);
  }

  let remoteValue;
  let timer;
  let draft;
  let sending = false;

  function showValue(value) {
    display.textContent = Number.isFinite(value) ? percent(value) : message("valueUnknown");
    input.setAttribute("aria-valuetext", display.textContent);
  }

  function useRemoteValue() {
    input.value = String(Number.isFinite(remoteValue) ? Math.min(maximum, remoteValue) : 0);
    showValue(remoteValue);
  }

  async function submit() {
    if (sending || input.disabled || !input.isConnected || draft === undefined) {
      return;
    }
    sending = true;
    const value = draft;
    draft = undefined;
    try {
      await change(value);
    } finally {
      sending = false;
      if (draft === undefined) {
        useRemoteValue();
      } else if (timer === undefined) {
        void submit();
      }
    }
  }

  input.addEventListener("input", () => {
    draft = Math.min(maximum, input.valueAsNumber);
    showValue(draft);
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = undefined;
      void submit();
    }, 250);
  });
  return {
    element: wrapper,
    update(value, enabled) {
      remoteValue = value;
      input.disabled = !enabled || signingOut;
      if (input.disabled) {
        clearTimeout(timer);
        timer = undefined;
        draft = undefined;
      }
      if (draft === undefined && !sending) {
        useRemoteValue();
      }
    },
  };
}

function percent(value) {
  return new Intl.NumberFormat(language, { style: "percent", maximumFractionDigits: 2 }).format(value / 100);
}

function card(group, alias, config) {
  const name = alias.replace(/[_-]+/g, " ");
  const element = textElement("article", "", "card");
  const header = textElement("header", "", "card-header");
  const status = textElement("span", "", "device-status");
  header.append(textElement("h3", name), status);
  element.append(header);

  const track = textElement("div", "");
  const title = textElement("p", "", "track-title");
  const artist = textElement("p", "", "track-artist");
  if (group === "players") {
    track.append(title, artist);
    element.append(track);
  }

  const controls = textElement("div", "", "controls");
  const buttons = new Map();
  const actions = config.configured_actions ?? config.actions;
  for (const action of actions) {
    if (["set_brightness", "volume_set", "play_favorite"].includes(action)) {
      continue;
    }
    const button = actionButton(message(action), name, () => sendAction(alias, action));
    buttons.set(action, button);
    controls.append(button.element);
  }
  if (buttons.size) {
    element.append(controls);
  }

  const hasBrightness = actions.includes("set_brightness");
  const hasVolume = actions.includes("volume_set");
  const maximumVolume = config.max_volume * 100;
  const dimmer = hasBrightness
    ? slider(message("brightness"), group + "-" + alias, 100, (value) => sendAction(alias, "set_brightness", value))
    : undefined;
  const volume = hasVolume
    ? slider(message("volume"), group + "-" + alias, maximumVolume,
      (value) => sendAction(alias, "volume_set", Math.min(config.max_volume, value / 100)), true)
    : undefined;
  if (dimmer || volume) {
    element.append((dimmer ?? volume).element);
  }

  const favorites = [];
  const favoriteControls = textElement("div", "", "controls");
  for (const [key, favorite] of Object.entries(config.favorites ?? {})) {
    const button = actionButton(favorite.title, name, () => sendAction(alias, "play_favorite", key));
    favorites.push(button);
    favoriteControls.append(button.element);
  }
  if (favorites.length) {
    const section = textElement("section", "", "favorites");
    section.append(textElement("h4", message("favorites")), favoriteControls);
    element.append(section);
  }

  return {
    element,
    group,
    alias,
    update(device) {
      let state = device.available ? "available" : "unavailable";
      if (device.available && group === "lights") {
        state = device.on ? "lightOn" : "lightOff";
      }
      if (device.available && group === "players") {
        const playback = "player_" + device.playback_state;
        state = Object.hasOwn(locales.get(language), playback) ? playback : state;
      }
      status.textContent = message(state);
      status.classList.toggle("active", state === "lightOn" || state === "player_playing");
      if (group === "players") {
        title.textContent = device.title ?? "";
        artist.textContent = device.artist ?? "";
        track.hidden = !device.available || !(device.title || device.artist);
      }
      for (const [action, button] of buttons) {
        button.update(device.available && device.actions.includes(action));
        if (group === "lights" && ["turn_on", "turn_off"].includes(action)) {
          button.element.setAttribute("aria-pressed", String(device.available && (action === "turn_on") === device.on));
        }
      }
      dimmer?.update(device.brightness, device.available && device.actions.includes("set_brightness"));
      volume?.update(device.volume == null ? null : device.volume * 100,
        device.available && device.actions.includes("volume_set"));
      for (const favorite of favorites) {
        favorite.update(device.available && device.actions.includes("play_favorite"));
      }
    },
  };
}

function render(snapshot) {
  const nextLayout = JSON.stringify([language, groups.map((group) => Object.entries(snapshot[group]).map(
    ([alias, device]) => [alias, device.configured_actions ?? device.actions, device.max_volume, device.favorites],
  ))]);
  if (layout !== nextLayout) {
    layout = nextLayout;
    const content = document.createDocumentFragment();
    cards.length = 0;
    for (const group of groups) {
      const entries = Object.entries(snapshot[group]);
      if (!entries.length) {
        continue;
      }
      const section = textElement("section", "", "device-section");
      const grid = textElement("div", "", "device-grid");
      section.append(textElement("h2", message(group)), grid);
      for (const [alias, config] of entries) {
        const control = card(group, alias, config);
        cards.push(control);
        grid.append(control.element);
      }
      content.append(section);
    }
    if (!cards.length) {
      content.append(textElement("p", message("empty"), "muted"));
    }
    screenElements.ready.replaceChildren(content);
  }
  for (const control of cards) {
    control.update(snapshot[control.group][control.alias]);
  }
}

pairForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const code = pairInput.value.trim();
  if (!prePairToken || pairButton.disabled || !code) {
    return;
  }
  pairInput.value = "";
  pairButton.disabled = true;
  setNotice(pairError);
  sessionGeneration += 1;
  try {
    await request("pair", { body: { code }, token: prePairToken });
    await refresh();
  } catch (error) {
    setNotice(pairError, [400, 401].includes(error.status) ? message("invalidCode") : requestMessage(error));
    if (error.status === 403) {
      await refresh();
    }
  } finally {
    pairButton.disabled = false;
  }
});

logoutButton.addEventListener("click", async () => {
  if (!session || signingOut) {
    return;
  }
  signingOut = true;
  logoutButton.disabled = true;
  render(session);
  clearTimeout(pollTimer);
  sessionGeneration += 1;
  try {
    await request("logout", { body: {}, token: session.csrf_token });
  } catch (error) {
    setNotice(actionError, requestMessage(error));
  } finally {
    signingOut = false;
    await refresh();
  }
});

retryButton.addEventListener("click", async () => {
  retryButton.disabled = true;
  try {
    if (!locales.size) {
      await initialize();
    } else {
      await refresh();
    }
  } finally {
    retryButton.disabled = false;
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearTimeout(pollTimer);
  } else if (screen === "ready" && !signingOut) {
    void refresh();
  }
});

async function initialize() {
  await Promise.allSettled(["en", "de"].map(async (locale) => {
    locales.set(locale, await fetchJSON(assets + "locales/" + locale + ".json", {}, 5000));
  }));
  if (!locales.size) {
    byId("connection-message").textContent = "Could not load the dashboard. Das Dashboard konnte nicht geladen werden.";
    screenElements.loading.hidden = true;
    screenElements.error.hidden = false;
    return;
  }
  selectLanguage(navigator.language.toLowerCase().split("-")[0]);
  if (!locales.has(language)) {
    selectLanguage(locales.keys().next().value);
  }
  await refresh();
}

void initialize();
