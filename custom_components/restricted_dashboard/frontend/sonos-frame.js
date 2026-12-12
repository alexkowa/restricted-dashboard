/* The upstream module runs here with an opaque origin and a simulated hass object. */
(() => {
  "use strict";

  if (window.parent === window) return;

  const parentOrigin = new URL(window.location.href).origin;
  const entity = "media_player.restricted_sonos";
  const actionsByService = new Map([
    ["media_play", "play"],
    ["media_pause", "pause"],
    ["media_stop", "stop"],
    ["media_previous_track", "previous_track"],
    ["media_next_track", "next_track"],
    ["volume_set", "volume_set"],
  ]);
  const labels = {
    en: { volume: "Volume", previous: "Previous track", next: "Next track", play: "Play", pause: "Pause", stop: "Stop" },
    de: { volume: "Lautstärke", previous: "Vorheriger Titel", next: "Nächster Titel", play: "Abspielen", pause: "Pause", stop: "Stopp" },
  };

  let current;
  let card;
  let lastConfig;
  let updateId = 0;

  const send = (type, fields = {}) => window.parent.postMessage({ type, ...fields }, parentOrigin);
  const local = (key) => labels[current?.language ?? "en"][key];
  const volumeCap = () => Math.round((current?.maxVolume ?? 0) * 100);
  const numberInRange = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1;
  const shortText = (value, limit) => typeof value === "string" ? value.slice(0, limit) : "";

  class SvgIcon extends HTMLElement {
    set path(value) {
      if (typeof value !== "string") {
        this.replaceChildren();
        return;
      }
      const ns = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(ns, "svg");
      const path = document.createElementNS(ns, "path");
      svg.setAttribute("viewBox", "0 0 24 24");
      svg.setAttribute("fill", "currentColor");
      svg.setAttribute("aria-hidden", "true");
      svg.setAttribute("width", "100%");
      svg.setAttribute("height", "100%");
      path.setAttribute("d", value);
      svg.append(path);
      this.replaceChildren(svg);
    }
  }

  class ControlSlider extends HTMLElement {
    constructor() {
      super();
      this.slider = document.createElement("input");
      this.slider.type = "range";
      this.slider.min = "0";
      this.slider.step = "1";
      this.slider.addEventListener("input", () => { this.dragging = true; });
      this.slider.addEventListener("change", () => {
        this.dragging = false;
        this.dispatchEvent(new CustomEvent("value-changed", { bubbles: true }));
      });
    }

    connectedCallback() {
      this.slider.setAttribute("aria-label", local("volume"));
      this.append(this.slider);
    }

    set value(value) {
      const cap = volumeCap();
      this.slider.max = String(cap);
      this.slider.setAttribute("aria-label", local("volume"));
      if (!this.dragging) this.slider.value = String(Math.min(cap, Number(value) || 0));
    }

    get value() {
      return this.slider.value;
    }

    set disabled(value) {
      this.slider.disabled = Boolean(value) || volumeCap() === 0;
    }
  }

  function projection(message) {
    const { state, name, language } = message;
    if (!state || typeof state !== "object" || state.provider !== "sonos") return null;
    const available = state.available === true;
    return {
      available,
      actions: new Set(available && Array.isArray(state.actions) ? state.actions : []),
      language: language === "de" ? "de" : "en",
      name: shortText(name, 100),
      title: available ? shortText(state.title, 240) : "",
      album: available ? shortText(state.album, 240) : "",
      image: available && typeof state.image === "string" && /^data:image\/(jpeg|png|webp);base64,[A-Za-z0-9+/]+=*$/.test(state.image) ? state.image : undefined,
      duration: available ? state.duration : undefined,
      position: state.position,
      updated: state.updated,
      artist: available ? shortText(state.artist, 240) : "",
      playback: available && ["playing", "paused", "idle"].includes(state.playback_state) ? state.playback_state : "idle",
      volume: available && numberInRange(state.volume) ? state.volume : 0,
      maxVolume: available && numberInRange(state.max_volume) ? state.max_volume : 0,
    };
  }

  function callService(domain, service, fields) {
    if (domain !== "media_player" || !fields || fields.entity_id !== entity) return Promise.resolve();
    const action = actionsByService.get(service);
    if (!action || !current?.actions.has(action)) return Promise.resolve();
    if (action === "volume_set") {
      if (Object.keys(fields).length === 2 && numberInRange(fields.volume_level)) {
        const value = Math.min(fields.volume_level, current.maxVolume);
        send("rd-sonos-action", { action, value });
      }
    } else if (Object.keys(fields).length === 1) {
      send("rd-sonos-action", { action });
    }
    return Promise.resolve();
  }

  function setCardConfig(player) {
    const canVolume = player.actions.has("volume_set") && player.maxVolume > 0;
    const stopInsteadOfPause = !player.actions.has("pause") && player.actions.has("stop");
    const key = [Boolean(player.image), player.language, canVolume, stopInsteadOfPause, player.actions.has("previous_track"), player.actions.has("next_track")].join("|");
    if (key === lastConfig) return;
    lastConfig = key;
    card.setConfig({
      type: "custom:sonos-card",
      entities: [entity],
      entityId: entity,
      doNotRememberSelectedPlayer: true,
      sections: ["player"],
      heightPercentage: (canVolume ? 48 : 36) + (player.image ? 35 : 0),
      minWidth: 0,
      changeVolumeOnSlide: false,
      player: {
        hideArtwork: !player.image,
        hideControlPowerButton: true,
        hideControlFavoriteButton: true,
        hideControlShuffleButton: true,
        hideControlRepeatButton: true,
        hideControlPrevTrackButton: !player.actions.has("previous_track"),
        hideControlNextTrackButton: !player.actions.has("next_track"),
        hideVolumeMuteButton: true,
        hideVolume: !canVolume,
        showBrowseMediaButton: false,
        labelWhenNoMediaIsSelected: player.language === "de" ? "Keine Wiedergabe" : "No media selected",
        stopInsteadOfPause,
      },
    });
  }

  async function updateControls(id, player) {
    await card.updateComplete;
    const section = card.shadowRoot?.querySelector("sonos-player");
    await section?.updateComplete;
    const controls = section?.shadowRoot?.querySelector("sonos-player-controls");
    await controls?.updateComplete;
    if (id !== updateId || !controls) return;
    const button = controls.shadowRoot?.querySelector("sonos-icon-button.big-icon");
    if (!button) return;
    let action = "play";
    if (player.playback === "playing") action = player.actions.has("pause") ? "pause" : "stop";
    button.disabled = !player.actions.has(action);
    button.title = local(action);

    // The pinned card renders unlabeled arrow buttons before and after the
    // main playback control. Keep the visible arrows keyboard accessible.
    const transport = [...controls.shadowRoot.querySelectorAll(".icons:first-child > sonos-icon-button:not([hidden])")];
    const center = transport.indexOf(button);
    if (center !== -1) {
      const previous = transport[center - 1];
      const next = transport[center + 1];
      if (previous) previous.title = local("previous");
      if (next) next.title = local("next");
    }
  }

  function show(message) {
    current = projection(message);
    if (!current) return;

    const player = current;
    const first = !card;
    if (first) card = document.createElement("sonos-card");
    setCardConfig(player);
    card.hass = {
      entities: { [entity]: { platform: "sonos" } },
      states: {
        [entity]: {
          entity_id: entity,
          state: player.available ? player.playback : "unavailable",
          attributes: {
            friendly_name: player.name,
            group_members: [entity],
            supported_features: 0,
            media_title: player.title,
            media_artist: player.artist,
            media_album_name: player.album,
            entity_picture: player.image,
            media_duration: player.duration,
            media_position: player.position,
            media_position_updated_at: player.updated || new Date().toISOString(),
            volume_level: player.volume,
          },
        },
      },
      callService,
    };
    document.documentElement.lang = player.language;
    if (first) {
      document.body.append(card);
      let reportedHeight;
      new ResizeObserver(() => {
        const height = Math.ceil(card.getBoundingClientRect().height);
        if (height > 0 && height !== reportedHeight) {
          reportedHeight = height;
          send("rd-sonos-size", { height });
        }
      }).observe(card);
    }
    void updateControls(++updateId, player).catch(() => send("rd-sonos-failed"));
  }

  async function start() {
    try {
      window.customCards = [];
      customElements.define("ha-svg-icon", SvgIcon);
      customElements.define("ha-control-slider", ControlSlider);
      await import(new URL("./vendors/custom-sonos-card-10.12.0.js", window.location.href).href);
      if (!customElements.get("sonos-card")) throw Error("Sonos Card unavailable");
      window.addEventListener("message", (event) => {
        if (event.source === window.parent && event.origin === parentOrigin && event.data?.type === "rd-sonos-state") {
          try {
            show(event.data);
          } catch {
            send("rd-sonos-failed");
          }
        }
      });
      send("rd-sonos-ready");
    } catch {
      send("rd-sonos-failed");
    }
  }

  void start();
})();
