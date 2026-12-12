"use strict";

const slug = location.pathname.slice(location.pathname.lastIndexOf("/") + 1);
const apiBase = "/api/restricted_dashboard/" + encodeURIComponent(slug) + "/";
const assets = "/restricted-dashboard/assets/";
const pollInterval = 4000;
const locales = new Map();
const cards = [];
const byId = (id) => document.getElementById(id);
const groups = ["lights", "covers", "players", "scripts"];
const sliderTypes = {
  lights: { field: "brightness", action: "set_brightness" },
  covers: { field: "position", action: "set_cover_position" },
  players: { field: "volume", action: "volume_set" },
};
const coverActionIcons = new Map([
  ["open_cover", "↑"],
  ["stop_cover", "■"],
  ["close_cover", "↓"],
]);
const mediaChoices = [
  { field: "favorites", action: "play_favorite", label: "favorites" },
  { field: "spotify_presets", action: "play_spotify", label: "spotify" },
];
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
    for (const control of cards) control.destroy?.();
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
    music_unavailable: "musicUnavailable",
    music_item_expired: "musicItemExpired",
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
    return generation === sessionGeneration;
  } catch (error) {
    if (generation === sessionGeneration) {
      setNotice(actionError, requestMessage(error));
    }
    return false;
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

function slider(group, alias, name, config, idSuffix = "") {
  const { field, action } = sliderTypes[group];
  const id = group + "-" + alias + idSuffix;
  const label = message(field);
  const isVolume = group === "players";
  const maximum = isVolume ? Math.round(config.max_volume * 100) : 100;
  const wrapper = textElement("div", "");
  const heading = textElement("div", "", "slider-header");
  const caption = textElement("label", label);
  caption.htmlFor = id;
  const display = textElement("span", "", "slider-value");
  display.setAttribute("aria-hidden", "true");
  heading.append(caption, display);
  const input = document.createElement("input");
  input.id = id;
  input.setAttribute("aria-label", label + " · " + name);
  input.type = "range";
  input.min = "0";
  input.max = String(maximum);
  input.step = "1";
  wrapper.append(heading, input);
  if (isVolume) {
    const cap = textElement("p", message("volumeLimit").replace("{value}", percent(maximum)), "slider-limit");
    cap.id = "limit-" + id;
    input.setAttribute("aria-describedby", cap.id);
    wrapper.append(cap);
  } else if (group === "covers") {
    const ends = textElement("div", "", "slider-endpoints");
    ends.append(textElement("span", message("cover_closed")), textElement("span", message("cover_open")));
    ends.id = "ends-" + id;
    input.setAttribute("aria-describedby", ends.id);
    wrapper.append(ends);
  }

  let remoteValue;
  let timer;
  let draft;
  let sending = false;
  let queued = false;

  function showValue(value) {
    display.textContent = Number.isFinite(value) ? percent(value) : message("valueUnknown");
    input.setAttribute("aria-valuetext", display.textContent);
    input.style.setProperty("--fill", (100 * input.valueAsNumber / maximum) + "%");
  }

  function useRemoteValue() {
    input.value = String(Number.isFinite(remoteValue) ? Math.min(maximum, remoteValue) : 0);
    showValue(remoteValue);
  }

  async function submit() {
    if (input.disabled || !input.isConnected || draft === undefined) {
      return;
    }
    if (sending) {
      queued = true;
      return;
    }
    queued = false;
    sending = true;
    const value = isVolume ? Math.min(config.max_volume, draft / 100) : draft;
    draft = undefined;
    try {
      await sendAction(alias, action, value);
    } finally {
      sending = false;
      if (draft === undefined) {
        useRemoteValue();
      } else if (queued) {
        void submit();
      }
    }
  }

  function cancel() {
    clearTimeout(timer);
    timer = undefined;
    draft = undefined;
    queued = false;
    useRemoteValue();
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = undefined;
      void submit();
    }, 250);
  }

  input.addEventListener("input", () => {
    queued = false;
    draft = Math.min(maximum, input.valueAsNumber);
    showValue(draft);
    clearTimeout(timer);
    timer = undefined;
    if (group !== "covers") {
      schedule();
    }
  });
  if (group === "covers") {
    // Send a shade position only after the user commits the slider movement.
    input.addEventListener("change", schedule);
    input.addEventListener("pointercancel", cancel);
  }
  return {
    element: wrapper,
    cancel,
    update(device) {
      const value = device[field];
      remoteValue = isVolume && value != null ? value * 100 : value;
      input.disabled = !device.available || !device.actions.includes(action) || signingOut;
      if (input.disabled) {
        cancel();
      } else if (draft === undefined && !sending) {
        useRemoteValue();
      }
    },
  };
}

function percent(value) {
  return new Intl.NumberFormat(language, { style: "percent", maximumFractionDigits: 2 }).format(value / 100);
}

function musicBrowser(config) {
  const element = textElement("section", "", "music-browser");
  const heading = textElement("h4", message("musicLibrary"));
  heading.id = "music-library-heading";
  heading.tabIndex = -1;
  element.setAttribute("aria-labelledby", heading.id);

  const search = textElement("button", message("musicSearch"));
  search.type = "button";
  search.setAttribute("aria-controls", "music-search-form");
  const favorites = textElement("button", message(config.spotify ? "spotifyFavorites" : "musicFavorites"));
  favorites.type = "button";
  favorites.setAttribute("aria-controls", "music-favorites-form");
  const queue = textElement("button", message("musicQueue"));
  queue.type = "button";
  queue.setAttribute("aria-controls", "music-queue-tools");
  const modes = textElement("div", "", "music-modes");
  modes.append(search, favorites);

  const searchForm = textElement("form", "", "music-form");
  searchForm.id = "music-search-form";
  const label = textElement("label", message("musicQuery"));
  label.htmlFor = "music-query";
  const query = document.createElement("input");
  query.id = label.htmlFor;
  query.type = "search";
  query.minLength = 2;
  query.maxLength = 80;
  query.required = true;
  query.autocomplete = "off";
  query.enterKeyHint = "search";
  const submit = textElement("button", message("musicSearch"), "primary");
  submit.type = "submit";
  searchForm.append(label, query, submit);

  const filters = textElement("form", "", "music-form");
  filters.id = "music-favorites-form";
  const typeLabel = textElement("label", message("musicMediaType"));
  typeLabel.htmlFor = "music-favorites-kind";
  const type = document.createElement("select");
  type.id = typeLabel.htmlFor;
  const kinds = ["track", "album", "playlist"];
  for (const kind of kinds) {
    type.add(new Option(message("music_" + kind + "s"), kind));
  }
  const reload = textElement("button", message("musicReload"));
  reload.type = "submit";
  filters.append(typeLabel, type, reload);

  const queueTools = textElement("div", "", "music-queue-tools");
  queueTools.id = "music-queue-tools";
  const refreshQueue = textElement("button", message("musicReload"), "secondary");
  refreshQueue.type = "button";
  queueTools.append(refreshQueue);

  const unavailable = textElement("p", message("musicUnavailable"), "muted");
  const status = textElement("p", "", "music-feedback");
  status.setAttribute("role", "status");
  const results = textElement("ul", "", "music-results");
  results.setAttribute("aria-label", message("musicResults"));
  results.setAttribute("role", "list");
  results.hidden = true;
  const more = textElement("button", message("musicMore"), "secondary music-more");
  more.type = "button";
  more.hidden = true;
  element.append(heading, modes, searchForm, filters, queueTools, unavailable, status, results, more);

  let mode = "search";
  let requestVersion = 0;
  let previousProof;
  let available = false;
  let playbackSupported = config.playback_supported !== false;
  let submitting = false;
  let pending;
  let selected;
  let nextOffset;
  const shown = new Set();

  function setStatus(key, title) {
    status.textContent = key ? message(key).replace("{title}", () => title) : "";
  }

  function updateControls() {
    search.setAttribute("aria-pressed", String(mode === "search"));
    favorites.setAttribute("aria-pressed", String(mode === "favorites"));
    queue.setAttribute("aria-pressed", String(mode === "queue"));
    searchForm.hidden = mode !== "search";
    filters.hidden = mode !== "favorites";
    queueTools.hidden = mode !== "queue";
    unavailable.hidden = available;
    results.setAttribute("aria-label", message(mode === "queue" ? "musicQueue" : "musicResults"));
    more.hidden = !available || mode === "search" || nextOffset === undefined;
    more.disabled = !available || submitting || pending !== undefined;
    for (const control of [search, favorites, queue, query, submit, type, reload, refreshQueue]) {
      control.disabled = !available || submitting;
    }
    for (const actions of results.querySelectorAll(".music-result-actions")) {
      actions.hidden = !playbackSupported;
    }
    for (const button of results.querySelectorAll("button")) {
      button.disabled = !playbackSupported || !available || submitting || pending !== undefined;
    }
  }

  function clearResults() {
    requestVersion += 1;
    pending = undefined;
    selected = undefined;
    nextOffset = undefined;
    shown.clear();
    submitting = false;
    results.replaceChildren();
    results.hidden = true;
    setStatus();
  }

  function drawItems(items) {
    const rows = [];
    for (const item of items) {
      if (typeof item?.id !== "string" || shown.has(item.id)
          || typeof item.title !== "string" || !kinds.includes(item.type)) {
        continue;
      }
      shown.add(item.id);
      const row = textElement("li", "", "music-result");
      const details = textElement("div", "", "music-result-details");
      const kind = message("music_" + item.type);
      details.append(
        textElement("p", item.title, "track-title"),
        textElement("p", item.artist ? kind + " · " + item.artist : kind, "track-artist"),
      );
      row.append(details);
      if (mode === "queue") {
        row.classList.add("music-queue-item");
        if (item.current === true) {
          row.classList.add("music-queue-current");
          row.setAttribute("aria-current", "true");
          details.prepend(textElement("p", message("musicCurrent"), "music-current"));
        }
      } else if (playbackSupported) {
        const actions = textElement("div", "", "music-result-actions");
        const play = textElement("button", message("play"), "music-result-play");
        play.type = "button";
        play.setAttribute("aria-label", message("playPreset").replace("{title}", () => item.title));
        play.addEventListener("click", () => void submitItem("play", item));
        const add = textElement("button", "+", "music-result-add");
        add.type = "button";
        add.title = message("musicAdd");
        add.setAttribute("aria-label", message("musicAddItem").replace("{title}", () => item.title));
        add.addEventListener("click", () => void submitItem("enqueue", item));
        actions.append(play, add);
        row.append(actions);
      }
      rows.push(row);
    }
    results.append(...rows);
    results.hidden = shown.size === 0;
    if (shown.size) {
      setStatus();
    } else if (nextOffset !== undefined) {
      setStatus("musicEmptyPage");
    } else {
      setStatus(mode === "queue" ? "musicEmptyQueue" : "musicEmpty");
    }
    updateControls();
  }

  function canUseLibrary() {
    return available && !!session && !signingOut && element.isConnected;
  }

  function isCurrent(generation, version) {
    return canUseLibrary() && generation === sessionGeneration && version === requestVersion;
  }

  async function loadItems(body, append = false) {
    if (!canUseLibrary() || submitting || (body.operation === "queue" && !queue.isConnected)) {
      return;
    }
    const key = JSON.stringify(body);
    if (pending === key) {
      return;
    }
    if (!append) {
      clearResults();
    }
    selected = body;
    pending = key;
    const generation = sessionGeneration;
    const version = ++requestVersion;
    setStatus("musicLoading");
    updateControls();
    try {
      const response = await request("music", { body, token: session.csrf_token });
      if (isCurrent(generation, version)) {
        const offset = response.next_offset;
        const paged = body.operation === "favorites" || body.operation === "queue";
        nextOffset = paged && Number.isSafeInteger(offset) && offset > (body.offset ?? 0)
          ? offset : undefined;
        drawItems(Array.isArray(response.items) ? response.items : []);
      }
    } catch (error) {
      if (isCurrent(generation, version)) {
        status.textContent = requestMessage(error);
        if (error.status === 401) {
          void refresh();
        }
      }
    } finally {
      if (isCurrent(generation, version)) {
        pending = undefined;
        updateControls();
      }
    }
  }

  async function submitItem(operation, item) {
    if (!playbackSupported || !canUseLibrary() || submitting || pending !== undefined) {
      return;
    }
    const generation = sessionGeneration;
    const version = requestVersion;
    submitting = true;
    updateControls();
    const enqueue = operation === "enqueue";
    setStatus(enqueue ? "musicAdding" : "musicStarting", item.title);
    try {
      await request("music", {
        body: { operation, item: item.id },
        token: session.csrf_token,
      });
      if (isCurrent(generation, version)) {
        setStatus(enqueue ? "musicAdded" : "musicStarted", item.title);
      }
    } catch (error) {
      if (isCurrent(generation, version)) {
        status.textContent = requestMessage(error);
      }
    } finally {
      if (isCurrent(generation, version)) {
        submitting = false;
        updateControls();
        await refresh();
      }
    }
  }

  function showFavorites() {
    void loadItems({ operation: "favorites", media_type: type.value });
  }

  function switchMode(next) {
    if (submitting) {
      return;
    }
    if (mode !== next) {
      mode = next;
      clearResults();
      updateControls();
    }
    if (mode === "search") {
      query.focus();
    } else if (selected === undefined) {
      if (mode === "favorites") {
        showFavorites();
      } else {
        void loadItems({ operation: "queue" });
      }
    }
  }

  search.addEventListener("click", () => switchMode("search"));
  favorites.addEventListener("click", () => switchMode("favorites"));
  queue.addEventListener("click", () => switchMode("queue"));
  refreshQueue.addEventListener("click", () => void loadItems({ operation: "queue" }));
  searchForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = query.value.trim();
    if (text.length < query.minLength) {
      setStatus("musicShortQuery");
    } else {
      void loadItems({ operation: "search", query: text });
    }
  });
  filters.addEventListener("submit", (event) => {
    event.preventDefault();
    showFavorites();
  });
  type.addEventListener("change", showFavorites);
  more.addEventListener("click", () => {
    if (selected && pending === undefined && nextOffset !== undefined) {
      void loadItems({ ...selected, offset: nextOffset }, true);
    }
  });

  return {
    element,
    update(next) {
      const nextPlaybackSupported = next?.playback_supported !== false;
      const playbackRestored = !playbackSupported && nextPlaybackSupported;
      playbackSupported = nextPlaybackSupported;
      const queueSupported = next?.queue_supported !== false;
      const lostQueue = !queueSupported && mode === "queue";
      if (queueSupported && queue.parentNode !== modes) {
        modes.append(queue);
      } else if (!queueSupported) {
        queue.remove();
      }
      if (lostQueue) {
        mode = "search";
      }
      const nextAvailable = next?.available === true && !signingOut;
      if (lostQueue || previousProof !== session?.csrf_token || (available && !nextAvailable)) {
        clearResults();
      }
      available = nextAvailable;
      previousProof = session?.csrf_token;
      if (playbackRestored && mode !== "queue" && selected !== undefined) {
        // Refresh from the first page with playback tickets and discard older requests.
        const { offset, ...selection } = selected;
        clearResults();
        void loadItems(selection);
      }
      updateControls();
    },
  };
}

function sonosCard(alias, name, fallback) {
  const frame = document.createElement("iframe");
  frame.className = "sonos-card-frame";
  frame.title = "Sonos Card · " + name;
  frame.src = assets + "sonos-frame.html";
  frame.setAttribute("sandbox", "allow-scripts");
  frame.height = "350";
  frame.hidden = true;

  const transport = ["play", "pause", "stop", "previous_track", "next_track", "volume_set"];
  let device;
  let ready = false;
  let previousState;
  let artwork;
  let image;
  let imageRequest = 0;

  async function loadArtwork(key) {
    const id = ++imageRequest;
    artwork = key;
    image = undefined;
    if (!key) return;
    try {
      const result = await request("artwork", {
        body: { target: alias, artwork: key }, token: session.csrf_token,
      });
      if (id !== imageRequest || !frame.isConnected) return;
      image = result.image;
      sendState();
    } catch {
      if (id === imageRequest) artwork = undefined;
    }
  }

  let sending = false;

  function sendState() {
    if (!device || !frame.contentWindow || !ready) return;
    const state = {
      provider: "sonos",
      available: device.available,
      actions: device.actions.filter(action => transport.includes(action)),
      playback_state: device.playback_state,
      title: device.title,
      artist: device.artist,
      album: device.album,
      duration: device.duration,
      position: device.position,
      updated: device.updated,
      image,
      volume: device.volume,
      max_volume: device.max_volume,
    };
    const next = JSON.stringify({ ...state, image: image ? artwork : null });
    if (previousState === next) return;
    previousState = next;
    frame.contentWindow.postMessage({ type: "rd-sonos-state", name, language, state }, "*");
  }

  window.addEventListener("message", receive);
  function receive(event) {
    // The sandbox uses an opaque origin. Match the exact child window and
    // validate requests against the current guest snapshot and server policy.
    if (!frame.isConnected || event.source !== frame.contentWindow || event.origin !== "null") return;
    const message = event.data;
    if (!message || typeof message !== "object") return;
    if (message.type === "rd-sonos-ready") {
      ready = true;
      frame.hidden = false;
      fallback.hidden = true;
      previousState = undefined;
      sendState();
    } else if (message.type === "rd-sonos-failed") {
      ready = false;
      frame.hidden = true;
      fallback.hidden = false;
    } else if (message.type === "rd-sonos-action") {
      if (!ready || !session || signingOut || sending || !device?.available ||
          !transport.includes(message.action) || !device.actions.includes(message.action)) return;
      if (message.action === "volume_set") {
        if (!Number.isFinite(message.value) || message.value < 0 || message.value > device.max_volume) return;
      } else if (message.value !== undefined) {
        return;
      }
      sending = true;
      void sendAction(alias, message.action, message.value).finally(() => { sending = false; });
    }
    if (ready && ["rd-sonos-ready", "rd-sonos-size"].includes(message.type) && Number.isFinite(message.height)) {
      frame.height = String(Math.max(100, Math.min(800, Math.ceil(message.height))));
    }
  }

  return {
    frame,
    update(next) {
      device = next;
      const key = device.available ? device.artwork : undefined;
      if (key !== artwork) void loadArtwork(key);
      sendState();
    },
    destroy() {
      window.removeEventListener("message", receive);
    },
  };
}

function card(group, alias, config, libraryConfig, hasLibrary) {
  const name = alias.replace(/[_-]+/g, " ");
  const element = textElement("article", "", "card");
  const header = textElement("header", "", "card-header");
  const status = textElement("span", "", "device-status");
  const heading = textElement("div", "", "device-name");
  heading.append(textElement("h3", name));
  if (group === "players" && config.provider) {
    const provider = config.provider === "music_assistant" ? "Music Assistant" : "Sonos";
    heading.append(textElement("p", provider, "provider"));
  }
  header.append(heading, status);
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
  const sliderAction = sliderTypes[group]?.action;
  const muteOnly = group === "players" && config.max_volume === 0;
  const level = actions.includes(sliderAction) && !muteOnly ? slider(group, alias, name, config) : undefined;
  for (const action of actions) {
    if (mediaChoices.some((choice) => choice.action === action) || (level && action === sliderAction)) {
      continue;
    }
    const mute = action === "volume_set" && muteOnly;
    const button = actionButton(message(mute ? "mute" : action), name, () => {
      if (group === "covers" || group === "lights") {
        // A pending slider request must not restart a stopped shade or switch a light back on.
        level?.cancel();
      }
      return sendAction(alias, action, mute ? 0 : undefined);
    });
    const icon = group === "covers" && coverActionIcons.get(action);
    if (icon) {
      const symbol = textElement("span", icon);
      symbol.setAttribute("aria-hidden", "true");
      button.element.prepend(symbol, "\u00a0");
    }
    buttons.set(action, button);
    controls.append(button.element);
  }
  if (buttons.size) {
    element.append(controls);
  }

  if (level) {
    element.append(level.element);
  }

  let enhanced = undefined;
  if (group === "players" && config.provider === "sonos" && config.sonos_card === true) {
    const fallback = textElement("div", "", "sonos-fallback");
    for (const part of [track, controls, level?.element]) {
      if (part?.parentNode === element) fallback.append(part);
    }
    element.classList.add("sonos-player-card");
    enhanced = sonosCard(alias, name, fallback);
    element.append(enhanced.frame, fallback);

    // The upstream transport uses one button for Pause or Stop, and a
    // slider cannot represent the dashboard's intentional mute-only limit.
    const extra = textElement("div", "", "controls");
    if (buttons.has("stop") && buttons.has("pause")) extra.append(buttons.get("stop").element);
    if (muteOnly && buttons.has("volume_set")) extra.append(buttons.get("volume_set").element);
    if (extra.childElementCount) element.append(extra);
    if (!controls.childElementCount) controls.remove();
  }

  const choiceButtons = [];
  let picker;
  if (enhanced) {
    picker = document.createElement("details");
    picker.className = "sonos-picker";
    picker.append(textElement("summary", "♫  " + message("chooseMusic")));
    if (hasLibrary) {
      const shortcut = textElement("button", message("musicLibrary"));
      shortcut.type = "button";
      shortcut.addEventListener("click", () => {
        const heading = document.getElementById("music-library-heading");
        heading?.focus({ preventScroll: true });
        heading?.scrollIntoView({ block: "start" });
      });
      picker.append(shortcut);
    } else if (!Object.keys(config.favorites ?? {}).length) {
      picker.append(textElement("p", message("noSonosFavorites")));
    }
    element.append(picker);
  }
  for (const { field, action, label } of mediaChoices) {
    const choices = Object.entries(config[field] ?? {});
    if (!choices.length) {
      continue;
    }
    const section = textElement("section", "", "media-choices");
    const selection = textElement("div", "", "controls");
    section.append(textElement("h4", message(label)), selection);
    for (const [key, choice] of choices) {
      const caption = action === "play_spotify"
        ? message("playPreset").replace("{title}", () => choice.title)
        : choice.title;
      const button = actionButton(caption, name, () => sendAction(alias, action, key));
      choiceButtons.push({ action, button });
      selection.append(button.element);
    }
    (picker ?? element).append(section);
  }

  const library = libraryConfig ? musicBrowser(libraryConfig) : undefined;
  if (library) {
    element.classList.add("library-player");
    element.append(library.element);
  }

  return {
    element,
    group,
    alias,
    destroy: enhanced?.destroy,
    update(device, libraryState) {
      library?.update(libraryState);
      enhanced?.update(device);
      let state = device.available ? "available" : "unavailable";
      if (device.available && group === "lights") {
        state = device.on ? "lightOn" : "lightOff";
      }
      if (device.available && group === "covers") {
        const shade = "cover_" + device.state;
        if (device.state === "open" && device.position > 0 && device.position < 100) {
          state = "cover_partial";
        } else if (Object.hasOwn(locales.get(language), shade)) {
          state = shade;
        }
      }
      if (device.available && group === "players") {
        const playback = "player_" + device.playback_state;
        state = Object.hasOwn(locales.get(language), playback) ? playback : state;
      }
      status.textContent = message(state);
      status.classList.toggle("active", ["lightOn", "player_playing", "cover_opening", "cover_closing"].includes(state));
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
      level?.update(device);
      for (const { action, button } of choiceButtons) {
        button.update(device.available && device.actions.includes(action));
      }
    },
  };
}

function render(snapshot) {
  const library = snapshot.music_library;
  // Only configuration changes rebuild the tablet. Live readings must not
  // interrupt a gesture, close a dialog or discard the child's checklist.
  const kids = snapshot.kids && { ...snapshot.kids };
  if (kids) {
    for (const key of ["weather", "temperature", "forecast", "activity", "calendar"]) delete kids[key];
  }
  const nextLayout = JSON.stringify([
    kids, snapshot.title, snapshot.access_mode,
    language, library?.player, library?.spotify,
    groups.map((group) => Object.entries(snapshot[group] ?? {}).map(
      ([alias, device]) => [
        alias, device.configured_actions ?? device.actions, device.provider, device.max_volume,
        device.favorites, device.spotify_presets, device.sonos_card,
      ],
    )),
  ]);
  if (layout !== nextLayout) {
    layout = nextLayout;
    const content = document.createDocumentFragment();
    for (const control of cards) control.destroy?.();
    cards.length = 0;
    if (kids) {
      screenElements.ready.replaceChildren();
      cards.push(createKidsDashboard(snapshot, screenElements.ready));
    } else {
      renderStandard(snapshot, library, content);
    }
  }
  for (const control of cards) {
    if (kids) control.update(snapshot);
    else control.update(snapshot[control.group][control.alias], library);
  }
}

function renderStandard(snapshot, library, content) {
  for (const group of groups) {
    const entries = Object.entries(snapshot[group] ?? {});
    if (!entries.length) {
      continue;
    }
    const section = textElement("section", "", "device-section");
    const grid = textElement("div", "", "device-grid");
    section.append(textElement("h2", message(group)), grid);
    for (const [alias, config] of entries) {
      const control = card(group, alias, config, group === "players" && library?.player === alias ? library : undefined, Boolean(library));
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
