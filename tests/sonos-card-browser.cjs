// Run with Playwright CLI from the repository root.
(async (page) => {
  const origin = "https://sonos-card.test";
  const assets = "/restricted-dashboard/assets/";
  const frontend = "custom_components/restricted_dashboard/frontend/";
  const framePath = assets + "sonos-frame.html";
  const vendorPath = assets + "vendors/custom-sonos-card-10.12.0.js";
  const frameHeaders = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts",
    "X-Frame-Options": "SAMEORIGIN",
  };
  const pageErrors = [];
  let moduleLoaded = false;
  const guestActions = [];
  let guestPlayback = "playing";
  let guestVolume = 0.18;
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") pageErrors.push(message.text());
  });
  page.on("requestfailed", (request) => pageErrors.push(request.url() + " " + request.failure()?.errorText));
  page.setDefaultTimeout(7500);
  await page.setViewportSize({ width: 360, height: 640 });

  const fixture = `<!doctype html>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Sonos fixture</title>
    <iframe title="Scoped Sonos" sandbox="allow-scripts" src="${framePath}" style="width: 100%;height: 280px;border: 0"></iframe>
    <script>
      const fixtureFrame = document.querySelector("iframe");
      window.messages = [];
      window.update = (state) => {
        fixtureFrame.contentWindow.postMessage({
          type: "rd-sonos-state",
          name: "Gastzimmer",
          language: "de",
          state,
        }, "*");
      };
      window.initialState = {
        provider: "sonos",
        available: true,
        actions: ["play", "pause", "previous_track", "next_track", "volume_set"],
        playback_state: "playing",
        title: "<i>Beispieltitel</i>",
        artist: "Beispielband",
        volume: 0.18,
        max_volume: 0.3,
      };
      window.addEventListener("message", (event) => {
        if (event.source !== fixtureFrame.contentWindow || event.origin !== "null") return;
        window.messages.push(event.data);
        if (event.data?.type === "rd-sonos-ready") window.update(window.initialState);
      });
    </script>`;
  await page.route(origin + "/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/fixture") return route.fulfill({ contentType: "text/html", body: fixture });
    if (path === "/restricted-dashboard/sonos-room") {
      return route.fulfill({ path: frontend + "index.html", headers: {
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self'; frame-ancestors 'none'",
      } });
    }
    if (path === "/api/restricted_dashboard/sonos-room/state") {
      const available = ["play", "pause", "volume_set", "play_favorite"];
      return route.fulfill({json: {
        title: "Test Room", language: "de", access_mode: "local_only", csrf_token: "test-guest-proof",
        players: {
          family_room: {
            available: true, provider: "sonos", sonos_card: true,
            actions: available, configured_actions: available, playback_state: guestPlayback,
            album: "Guest Album", artwork: "cover1", duration: 180, position: 72,
            favorites: { station: { title: "Morning radio" } },
            title: "Guest Track", artist: "Guest Artist", volume: guestVolume, max_volume: 0.3,
          },
        },
      }});
    }
    if (path.endsWith("/artwork")) {
      check(route.request().postDataJSON().target === "family_room", "Wrong artwork alias");
      return route.fulfill({ json: { image: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIW2P4z8DwHwAFAAH/VscvDQAAAABJRU5ErkJggg==" } });
    }
    if (path === "/api/restricted_dashboard/sonos-room/action") {
      const body = route.request().postDataJSON();
      guestActions.push({ proof: route.request().headers()["x-csrf-token"], body });
      if (body.action === "pause") guestPlayback = "paused";
      if (body.action === "volume_set") guestVolume = body.value;
      return route.fulfill({json: {}});
    }
    if (path === framePath) return route.fulfill({ path: frontend + "sonos-frame.html", headers: frameHeaders });
    if (path === vendorPath) {
      moduleLoaded = true;
      return route.fulfill({
        path: frontend + "vendors/custom-sonos-card-10.12.0.js",
        headers: {
          "Access-Control-Allow-Origin": "*",
          "Cross-Origin-Resource-Policy": "cross-origin",
          "Content-Type": "application/javascript",
        },
      });
    }
    if (path === assets + "sonos-frame.js") {
      return route.fulfill({ path: frontend + "sonos-frame.js", contentType: "application/javascript" });
    }
    if (path.startsWith(assets)) return route.fulfill({ path: frontend + path.slice(assets.length) });
    return route.fulfill({ status: 404 });
  });
  const check = (def, message) => { if (!def) throw new Error(message); };
  await page.goto(origin + "/fixture");
  const frame = page.frameLocator("iframe");
  try {
    await frame.getByRole("button", { name: "Pause", exact: true }).waitFor();
  } catch (error) {
    throw Error(error.message + " " + JSON.stringify(await page.evaluate(() => window.messages)) + " " + JSON.stringify(pageErrors) + " module reached: " + moduleLoaded);
  }
  check(moduleLoaded, "Upstream module was not loaded.");
  check(await frame.getByText("<i>Beispieltitel</i>", { exact: false }).count() === 1,
    "The permitted track title is shown as plain text.");
  const ranger = frame.getByRole("slider", { name: "Lautstärke" });
  check(await ranger.getAttribute("max") === "30", "The upstream slider must display the configured volume cap.");
  await frame.getByRole("button", { name: "Pause", exact: true }).click();
  await frame.getByRole("button", { name: "Nächster Titel", exact: true }).click();

  const restrictions = await frame.locator("sonos-card").evaluate(async (card) => {
    const results = [];
    for (const read of [() => window.parent.document, () => window.localStorage]) {
      try {
        read();
        results.push(false);
      } catch {
        results.push(true);
      }
    }
    const aliases = Object.keys(card.hass.states);
    const call = card.hass.callService;
    const entity_id = aliases[0];
    await call("media_player", "join", { entity_id, group_members: ["media_player.other"] });
    await call("media_player", "media_pause", { entity_id: "media_player.other" });
    await call("media_player", "play_media", { entity_id, media_content_id: "opaque-example" });
    await call("media_player", "volume_set", { entity_id, volume_level: 0.95 });
    return { results, aliases, hassKeys: Object.keys(card.hass).sort() };
  });
  check(restrictions.results.every(Boolean), "The iframe must be isolated from the parent and site storage.");
  check(JSON.stringify(restrictions.aliases) === '["media_player.restricted_sonos"]', "Only a synthetic player may be present.");
  check(JSON.stringify(restrictions.hassKeys) === '["callService","entities","states"]', "Unexpected hass access in the frame.");
  await page.waitForFunction(() => window.messages.filter(m => m.type === "rd-sonos-action").length >= 3);
  const actions = await page.evaluate(() => window.messages.filter(m => m.type === "rd-sonos-action"));
  check(JSON.stringify(actions) === JSON.stringify([
    { type: "rd-sonos-action", action: "pause" },
    { type: "rd-sonos-action", action: "next_track" },
    { type: "rd-sonos-action", action: "volume_set", value: 0.3 },
  ]), "Unexpected action was routed outside the frame.");
  await page.evaluate(() => window.update({ ...window.initialState, actions: [], playback_state: "idle", title: null, artist: null }));
  const play = frame.getByRole("button", { name: "Abspielen", exact: true });
  await play.waitFor();
  check(await play.isDisabled(), "Denied playback should be shown as disabled.");
  check(!await ranger.isVisible(), "Denied volume must be hidden.");
  await page.goto(origin + "/restricted-dashboard/sonos-room");
  const guestFrame = page.frameLocator(".sonos-card-frame");
  // The cover arrives separately and changes the upstream transport layout.
  // Wait for that render before interacting with the playback controls.
  await guestFrame.getByText("Guest Album", { exact: false }).waitFor();
  await guestFrame.locator('.artwork[style*="iVBORw0KGgoAAAANSUhEUgAAAAEAAAA"]').waitFor();
  const guestRefresh = page.waitForResponse(response => response.url().endsWith("/state") && guestActions.length > 0);
  await guestFrame.getByRole("button", { name: "Pause", exact: true }).click();
  await guestRefresh;
  await guestFrame.getByRole("button", { name: "Abspielen", exact: true }).waitFor();
  const volumeRequest = page.waitForResponse(response => response.url().endsWith("/action"));
  await guestFrame.getByRole("slider", { name: "Lautstärke" }).press("ArrowRight");
  await volumeRequest;
  check(JSON.stringify(guestActions) === JSON.stringify([
    { proof: "test-guest-proof", body: { target: "family_room", action: "pause" } },
    { proof: "test-guest-proof", body: { target: "family_room", action: "volume_set", value: 0.19 } },
  ]), "The guest shell must forward the active CSRF proof and alias to the authorized route.");
  check(!await page.locator(".sonos-fallback").isVisible(), "The built-in controls should be hidden when the bundled card loads.");
  await guestFrame.locator("sonos-card").evaluate(async card => {
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const root = card.ownerDocument.documentElement;
    if (root.scrollHeight > root.clientHeight + 1 || root.scrollWidth > root.clientWidth + 1) {
      throw Error("Sonos frame overflow " + [root.scrollHeight, root.clientHeight, root.scrollWidth, root.clientWidth]);
    }
  });
  await page.getByText("Musik auswählen", { exact: false }).click();
  const favoriteRequest = page.waitForResponse(response => response.url().endsWith("/action"));
  await page.getByRole("button", { name: "Morning radio · family room" }).click();
  await favoriteRequest;
  check(guestActions.at(-1).body.action === "play_favorite" && guestActions.at(-1).body.value === "station", "Wrong favorite");
  check(!pageErrors.length, "Unexpected errors: " + JSON.stringify(pageErrors));
  return "Passed original Sonos Card rendering, sandbox, capped volume, allowed actions, and guest shell integration.";
})
