"use strict";

// Keep the selection, player and recent picks local to this paired dashboard.
function createKidsMusic(ctx) {
  const { t, name, art, modal, close, openSleep } = ctx;
  let state = ctx.snapshot;
  const shelf = textElement("section", "", "k-section km-section");
  const dock = textElement("footer", "", "k-card km-dock");
  const aliases = Object.keys(state.players);
  if (!aliases.length) {
    shelf.hidden = dock.hidden = true;
    return { shelf, dock, update() {}, destroy() {} };
  }

  const images = ["fox", "disco", "whale", "moon", "mountains", "space"];
  const choices = [];
  for (const player of aliases) {
    for (const [source, action] of [["favorites", "play_favorite"], ["spotify_presets", "play_spotify"]]) {
      for (const [key, { title }] of Object.entries(state.players[player][source] ?? {})) {
        choices.push({ player, source, key, title, action, kind: "music", art: images[choices.length % images.length] });
      }
    }
  }
  const pinned = [];
  for (const pin of state.kids.pins ?? []) {
    const item = choices.find(c => c.player === pin.player && c.source === pin.source && c.key === pin.key);
    if (!item || pinned.includes(item)) continue;
    item.art = pin.art;
    item.kind = pin.kind;
    pinned.push(item);
  }

  let selected = aliases.find(alias => state.players[alias].playback_state === "playing")
    ?? pinned[0]?.player ?? choices[0]?.player ?? state.music_library?.player ?? aliases[0];
  let recent = [];
  let pending = false;
  let destroyed = false;
  let refreshDialog;
  let detail;
  let level;
  const tiles = [];
  const multiple = aliases.length > 1;

  function button(label, className, handler) {
    const element = textElement("button", label, className);
    element.type = "button";
    element.addEventListener("click", handler);
    return element;
  }

  function allowed(alias, action) {
    const device = state.players[alias];
    return !destroyed && !pending && !signingOut && device?.available && device.actions.includes(action);
  }

  async function perform(alias, action, item) {
    if (!allowed(alias, action)) return;
    pending = true;
    update(state);
    try {
      const success = await sendAction(alias, action, action === "volume_set" ? 0 : item?.key);
      if (destroyed || !success || !item) return;
      recent = [item, ...recent.filter(previous => previous !== item)].slice(0, 12);
      selectPlayer(alias);
    } finally {
      pending = false;
      if (!destroyed) update(state);
    }
  }

  function pick(item) {
    if (!allowed(item.player, item.action)) return;
    close();
    void perform(item.player, item.action, item);
  }

  function tile(item, list) {
    const el = button("", "k-card km-tile", () => pick(item));
    const label = textElement("span", "", "km-label");
    const text = textElement("span", item.title);
    if (multiple) text.append(textElement("small", name(item.player)));
    label.append(text, art("play"));
    el.append(art(item.art, "km-image"), label);
    el.title = multiple ? item.title + " · " + name(item.player) : item.title;
    list.push({ el, item });
    return el;
  }

  function updateTiles(list) {
    for (const { el, item } of list) {
      el.disabled = !allowed(item.player, item.action);
    }
  }

  function clearDialog() {
    refreshDialog = undefined;
    detail?.destroy?.();
    detail = undefined;
  }

  function showLibrary() {
    const body = textElement("div", "", "km-browser");
    const filters = textElement("div", "", "km-filters");
    const results = textElement("div", "", "km-grid");
    const empty = textElement("p", t("Hier erscheinen deine zuletzt gewählten Favoriten.", "Your recent picks will appear here."));
    body.append(filters, results, empty);
    const list = [];
    const categories = [[t("Alle", "All"), choices]];
    const stories = choices.filter(item => item.kind === "story");
    if (stories.length) categories.push([t("Hörspiele", "Stories"), stories]);
    if (stories.length && stories.length < choices.length) {
      categories.push([message("players"), choices.filter(item => item.kind !== "story")]);
    }
    categories.push([t("Zuletzt gehört", "Recent"), recent]);
    // A surprise should never start audio on a different speaker.
    const eligible = item => item.player === selected && allowed(item.player, item.action);
    const surprise = button(t("Überraschung", "Surprise me") + (multiple ? " · " + name(selected) : ""), "", () => {
      const playable = choices.filter(eligible);
      if (playable.length) pick(playable[Math.floor(Math.random() * playable.length)]);
    });
    function filter(items, active) {
      for (const control of filters.querySelectorAll("[aria-pressed]")) {
        control.setAttribute("aria-pressed", control === active);
      }
      list.length = 0;
      results.replaceChildren(...items.map(item => tile(item, list)));
      empty.hidden = items.length > 0;
      updateTiles(list);
    }
    if (choices.length) {
      for (const [label, items] of categories) {
        const control = button(label, "", () => filter(items, control));
        control.setAttribute("aria-pressed", "false");
        filters.append(control);
      }
      filters.append(surprise);
      filter(choices, filters.firstElementChild);
    } else {
      empty.hidden = true;
    }
    let browser;
    const library = state.music_library;
    if (library) {
      const label = message("musicLibrary") + (multiple ? " · " + name(library.player) : "");
      const browse = () => {
        selectPlayer(library.player);
        browser = musicBrowser(state.music_library);
        body.replaceChildren(browser.element);
        browser.update(state.music_library);
      };
      if (choices.length) filters.append(button(label, "", browse));
      else browse();
    }
    modal(t("Meine Sammlung", "My collection"), body, clearDialog);
    refreshDialog = () => {
      updateTiles(list);
      surprise.disabled = !choices.some(eligible);
      browser?.update(state.music_library);
    };
    refreshDialog();
  }

  function showPlayer() {
    const alias = selected;
    const device = state.players[alias];
    // The tablet shelf already contains the curated choices. Use the same
    // restricted Sonos frame, fallback controls and authorization as classic.
    level?.cancel();
    const control = card("players", alias, { ...device, favorites: {}, spotify_presets: {} });
    control.element.classList.add("km-detail");
    control.element.querySelector(".sonos-picker")?.remove();
    control.element.querySelector(".device-name h3").textContent = name(alias);
    modal(name(alias), control.element, clearDialog);
    detail = control;
    refreshDialog = () => control.update(state.players[alias]);
    refreshDialog();
  }

  function choosePlayer() {
    const options = textElement("div", "", "km-filters");
    for (const alias of aliases) {
      const choice = button(name(alias), "", () => { close(); selectPlayer(alias); });
      choice.setAttribute("aria-pressed", selected === alias);
      options.append(choice);
    }
    modal(t("Lautsprecher", "Speaker"), options);
  }

  const header = textElement("div", "", "k-heading");
  const title = textElement("h2", t("Meine Musik", "My music"));
  const grid = textElement("div", "", "km-shelf");
  const more = button(t("Alle ansehen", "See all"), "km-more", showLibrary);
  header.append(title);
  if (multiple) header.append(button(t("Lautsprecher", "Speaker"), "km-more", choosePlayer));
  if (choices.length || state.music_library) header.append(more);
  shelf.append(header, grid);
  const visible = (pinned.length ? pinned : choices).slice(0, 4);
  for (const item of visible) grid.append(tile(item, tiles));
  if (!visible.length) {
    const open = state.music_library ? showLibrary : showPlayer;
    const label = state.music_library ? message("musicLibrary") : t("Zum Player", "Open player");
    const shortcut = button("", "k-card km-tile", open);
    shortcut.append(art("disco", "km-image"), textElement("span", label, "km-label"));
    grid.append(shortcut);
  }

  const track = button("", "km-track", showPlayer);
  const caption = textElement("span", "");
  const status = textElement("small", "");
  const trackTitle = textElement("b", "");
  caption.append(status, trackTitle);
  const toggle = button("", "km-toggle", () => {
    void perform(selected, transport());
  });
  const volume = textElement("div", "", "km-volume");
  const sleep = button("", "km-sleep", () => openSleep(selected));
  const timer = textElement("span", "");
  sleep.append(art("moon"), timer);
  dock.append(track, toggle, volume, sleep);

  function selectPlayer(alias) {
    selected = alias;
    const device = state.players[alias];
    level?.cancel();
    level = undefined;
    volume.replaceChildren();
    if ((device.configured_actions ?? device.actions).includes("volume_set")) {
      if (device.max_volume > 0) {
        level = slider("players", alias, name(alias), device, "-dock");
        volume.append(art("volume", "ico"), level.element);
      } else {
        volume.append(button(message("mute"), "", () => perform(selected, "volume_set")));
      }
    }
    update(state);
  }

  function transport() {
    const device = state.players[selected];
    if (device.playback_state === "playing") {
      return device.actions.includes("pause") || !device.actions.includes("stop") ? "pause" : "stop";
    }
    return "play";
  }

  function tick(snapshot) {
    const current = snapshot.sleep_timer;
    const seconds = current && Math.max(0, Math.ceil(current.ends_at - Date.now() / 1000));
    const label = t("Schlaftimer", "Sleep timer");
    timer.textContent = current ? Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0") : label;
    sleep.classList.toggle("km-active", !!current);
    sleep.setAttribute("aria-label", label + " · " + name(current?.target ?? selected)
      + (current ? " · " + timer.textContent : ""));
  }

  // Decode only the image returned by the scoped artwork endpoint. No HA
  // image URLs, external hosts, tokens or broader page image policy are needed.
  let pictureKey;
  async function cover(alias, key) {
    try {
      const { image } = await request("artwork", {
        body: { target: alias, artwork: key }, token: session.csrf_token,
      });
      if (!image || destroyed || selected !== alias || pictureKey !== key) return;
      const match = /^data:(image\/(?:jpeg|png|webp));base64,([A-Za-z0-9+/]+=*)$/.exec(image);
      if (!match) return;
      const bytes = Uint8Array.from(atob(match[2]), char => char.charCodeAt(0));
      const bitmap = await createImageBitmap(new Blob([bytes], { type: match[1] }));
      try {
        if (destroyed || selected !== alias || pictureKey !== key) return;
        const canvas = textElement("canvas", "", "km-image");
        canvas.width = canvas.height = 160;
        canvas.setAttribute("aria-hidden", "true");
        const side = Math.min(bitmap.width, bitmap.height);
        canvas.getContext("2d").drawImage(bitmap, (bitmap.width - side) / 2,
          (bitmap.height - side) / 2, side, side, 0, 0, 160, 160);
        track.replaceChildren(canvas, caption);
      } finally {
        bitmap.close();
      }
    } catch {
      // The pinned illustration remains visible when an image is unavailable.
    }
  }

  function update(snapshot) {
    state = snapshot;
    const device = state.players[selected];
    const action = transport();
    const available = device.available && device.playback_state;
    const info = available ? message("player_" + device.playback_state) : message("unavailable");
    track.disabled = pending || signingOut;
    for (const control of header.querySelectorAll("button")) control.disabled = pending || signingOut;
    status.textContent = multiple ? name(selected) + " · " + info : info;
    trackTitle.textContent = device.title || name(selected);
    const match = available && choices.find(item => item.player === selected &&
      (item.title === device.title || item.title === device.album));
    const image = match?.art ?? "disco";
    const key = available && device.sonos_card ? device.artwork : undefined;
    if (track.dataset.player !== selected || pictureKey !== key ||
        (!key && track.dataset.art !== image)) {
      track.dataset.player = selected;
      pictureKey = key;
      track.dataset.art = image;
      track.replaceChildren(art(image, "km-image"), caption);
      if (key) void cover(selected, key);
    }
    toggle.hidden = !(device.configured_actions ?? device.actions).includes(action);
    toggle.disabled = !allowed(selected, action);
    const resume = action === "play" && device.playback_state === "paused";
    toggle.setAttribute("aria-label", resume ? t("Weiterhören", "Resume") : message(action));
    if (toggle.dataset.action !== action) {
      toggle.dataset.action = action;
      if (action === "stop") toggle.textContent = "■";
      else toggle.replaceChildren(art(action));
    }
    volume.hidden = !volume.childElementCount;
    if (level) level.update(device);
    else if (!volume.hidden) volume.firstElementChild.disabled = !allowed(selected, "volume_set");
    sleep.hidden = !snapshot.kids.sleep_timer ||
      (!snapshot.sleep_timer && !(device.configured_actions ?? device.actions).includes("pause"));
    sleep.disabled = signingOut || (!snapshot.sleep_timer && !allowed(selected, "pause"));
    tick(snapshot);
    updateTiles(tiles);
    refreshDialog?.();
  }

  selectPlayer(selected);
  return {
    shelf, dock, update, tick,
    destroy() {
      destroyed = true;
      level?.cancel();
      clearDialog();
    },
  };
}
