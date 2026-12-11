// Run with Playwright CLI from the repository root in an isolated browser session.
(async (page) => {
  const origin = "https://dashboard.test";
  const frontend = "custom_components/restricted_dashboard/frontend/";
  const staticHeaders = {
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'",
  };
  const metadata = "<em>Sample track</em>";
  const premutationHeaders = { "Content-Type": "application/json" };
  let paired = false;
  let volume = 0.2;
  let brightness = 85;
  let lightOn = false;
  let position = 45;
  let coverState = "open";
  let musicSolo = true;
  const actions = [];

  function check(condition, message) {
    if (!condition) {
      throw new Error(message);
    }
  }

  function equal(actual, expected, message) {
    check(JSON.stringify(actual) === JSON.stringify(expected), message);
  }

  function waitForAction(target, action) {
    return page.waitForResponse((response) => {
      if (!response.url().endsWith("/action")) {
        return false;
      }
      const body = response.request().postDataJSON();
      return body.target === target && body.action === action;
    });
  }

  function state() {
    const lightActions = ["turn_on", "turn_off", "set_brightness"];
    const coverActions = ["open_cover", "stop_cover", "close_cover", "set_cover_position"];
    const playerActions = ["play", "pause", "stop", "next_track", "previous_track", "volume_set", "play_favorite"];
    const musicActions = ["play", "pause", "volume_set", "play_favorite", "play_spotify"];
    return {
      title: "Testzimmer",
      language: "de",
      access_mode: "paired",
      csrf_token: "paired-test-token",
      lights: {
        main: { available: true, on: lightOn, brightness, configured_actions: lightActions, actions: lightActions },
      },
      covers: {
        south: { available: true, state: coverState, position, configured_actions: coverActions, actions: coverActions },
        west: { available: false, state: null, position: null, configured_actions: coverActions, actions: [] },
      },
      players: {
        speaker: {
          available: true, provider: "sonos", playback_state: "playing", title: metadata, artist: "Sample artist",
          volume, max_volume: 0.3, configured_actions: playerActions, actions: playerActions,
          favorites: { station: { title: "Sender" } },
        },
        desk: {
          available: musicSolo, provider: "music_assistant", playback_state: musicSolo ? "idle" : null,
          title: null, artist: null, volume: 0.1, max_volume: 0.25, configured_actions: musicActions,
          actions: musicSolo ? musicActions : [], favorites: { radio: { title: "Zimmermusik" } },
          spotify_presets: { morning: { title: "<b>Frühstück</b>" } },
        },
      },
      scripts: {
        bedtime: { available: true, configured_actions: ["run"], actions: ["run"] },
      },
    };
  }

  await page.route(origin + "/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/restricted-dashboard/test") {
      return route.fulfill({ path: frontend + "index.html", headers: staticHeaders });
    }
    if (path.startsWith("/restricted-dashboard/assets/")) {
      const file = path.slice("/restricted-dashboard/assets/".length);
      return route.fulfill({ path: frontend + file, headers: staticHeaders });
    }
    function json(status, data, headers = premutationHeaders) {
      return route.fulfill({ status, headers, body: JSON.stringify(data) });
    }
    const headers = await request.allHeaders();
    const hasSession = paired && headers.cookie?.includes("restricted_dashboard_test=paired");
    if (path.endsWith("/state")) {
      return hasSession ? json(200, state()) : json(401, {
        error: "pairing_required", csrf_token: "pre-pair-test-token",
      });
    }
    if (headers.origin !== origin || headers["content-type"] !== "application/json") {
      return json(403, { error: "blocked_request" });
    }
    const token = headers["x-csrf-token"];
    const body = request.postDataJSON();
    if (path.endsWith("/pair") && token === "pre-pair-test-token") {
      if (body.code !== "test-pairing-code" || Object.keys(body).length !== 1) {
        return json(401, { error: "invalid_code" });
      }
      paired = true;
      return json(200, {}, {
        ...premutationHeaders,
        "Set-Cookie": "restricted_dashboard_test=paired; Secure; HttpOnly; SameSite=Strict; Path=/api/",
      });
    }
    if (!hasSession || token !== "paired-test-token") {
      return json(403, { error: "blocked_request" });
    }
    if (path.endsWith("/logout")) {
      paired = false;
      return Object.keys(body).length === 0 ? json(200, {}) : json(400, { error: "invalid_json" });
    }
    actions.push(body);
    if (body.action === "volume_set") {
      volume = body.value;
    } else if (body.action === "set_brightness") {
      brightness = body.value;
    } else if (body.action === "turn_on") {
      lightOn = true;
    } else if (body.action === "set_cover_position") {
      position = body.value;
      coverState = position === 0 ? "closed" : "open";
    } else if (body.action === "close_cover") {
      coverState = "closing";
    } else if (body.action === "stop_cover") {
      coverState = "open";
    }
    return json(200, {});
  });

  await page.setViewportSize({ width: 360, height: 780 });
  await page.addInitScript(() => Object.defineProperty(navigator, "language", { value: "en-US" }));
  await page.goto(origin + "/restricted-dashboard/test");
  await page.getByRole("heading", { name: "Connect this device" }).waitFor();
  check(await page.locator("html").getAttribute("lang") === "en", "The pairing screen should use the browser language.");
  check(await page.getByRole("heading", { name: "Testzimmer" }).count() === 0, "Pairing must not show the dashboard title.");

  const code = page.getByLabel("Pairing code");
  const connect = page.getByRole("button", { name: "Connect", exact: true });
  await code.fill("incorrect");
  await connect.click();
  await page.getByText("The pairing code is invalid or has expired.", { exact: true }).waitFor();
  await code.fill("test-pairing-code");
  await connect.click();
  await page.getByRole("heading", { name: "Testzimmer" }).waitFor();
  check(await page.locator("html").getAttribute("lang") === "de", "The paired dashboard should use its configured language.");

  await page.getByText(metadata, { exact: true }).waitFor();
  check(await page.locator(".track-title em").count() === 0, "Track titles must be rendered as text.");
  check(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    "The dashboard must fit a 360 pixel viewport.");
  check(await page.evaluate(() => localStorage.length === 0 && sessionStorage.length === 0),
    "The application should leave browser storage empty.");

  await page.getByRole("button", { name: "Einschalten · main" }).click();
  await page.getByRole("button", { name: "Einschalten · main", pressed: true }).waitFor();
  const dimmer = page.getByRole("slider", { name: "Helligkeit" });
  check(await dimmer.inputValue() === "85", "The brightness should match the filtered state.");
  const brightnessSent = waitForAction("main", "set_brightness");
  await dimmer.press("Home");
  await page.waitForFunction(() => document.querySelector("#lights-main").getAttribute("aria-valuetext") === "0\u00a0%");

  await page.getByRole("heading", { name: "Sonnenschutz" }).waitFor();
  await page.getByText("Teilweise geöffnet", { exact: true }).waitFor();
  const shade = page.getByRole("slider", { name: "Öffnungsgrad · south" });
  check(await shade.inputValue() === "45", "The shade should display its opening percentage.");
  check(await page.getByRole("button", { name: "Öffnen · west" }).isDisabled(), "An offline shade must block opening.");
  check(await page.getByRole("slider", { name: "Öffnungsgrad · west" }).isDisabled(), "An offline shade must block positioning.");
  const positionSent = waitForAction("south", "set_cover_position");
  await shade.press("Home");
  await shade.press("End");
  await positionSent;
  await page.getByRole("button", { name: "Schließen · south" }).click();
  await page.getByText("Schließt", { exact: true }).waitFor();

  // Dispatch a slider edit and Stop in a single turn so wall-clock scheduling cannot affect this race.
  const stopSent = waitForAction("south", "stop_cover");
  await shade.evaluate((input) => {
    input.value = "20";
    input.dispatchEvent(new Event("input"));
    input.dispatchEvent(new Event("change"));
    input.closest("article").querySelector('[aria-label="Stopp · south"]').click();
  });
  await stopSent;

  const loudness = page.getByRole("slider", { name: "Lautstärke · speaker" });
  check(await loudness.getAttribute("max") === "30", "The volume slider must use the configured cap.");
  const volumeSent = waitForAction("speaker", "volume_set");
  await loudness.press("Home");
  await loudness.press("End");
  await Promise.all([brightnessSent, volumeSent]);
  await page.getByRole("button", { name: "Sender · speaker" }).click();
  await page.getByRole("heading", { name: "Spotify" }).waitFor();
  const preset = page.getByRole("button", { name: "<b>Frühstück</b> abspielen · desk" });
  check(await preset.locator("b").count() === 0, "Spotify preset names must be plain text.");
  const presetSent = waitForAction("desk", "play_spotify");
  await preset.click();
  await presetSent;
  await page.getByText("Music Assistant", { exact: true }).waitFor();
  const musicVolume = page.getByRole("slider", { name: "Lautstärke · desk" });
  check(await musicVolume.getAttribute("max") === "25", "Each provider must use its own volume cap.");
  const musicSent = waitForAction("desk", "play_favorite");
  await page.getByRole("button", { name: "Zimmermusik · desk" }).click();
  await musicSent;
  const routineSent = waitForAction("bedtime", "run");
  await page.getByRole("button", { name: "Starten · bedtime" }).click();
  await routineSent;
  equal(actions.filter(({ action }) => action === "set_cover_position"),
    [{ target: "south", action: "set_cover_position", value: 100 }],
    "Position changes must be debounced, integer percentages. Stop should cancel any pending position.");
  equal(actions.filter(({ action }) => action === "play_spotify"),
    [{ target: "desk", action: "play_spotify", value: "morning" }],
    "Spotify requests must use only the preset and output aliases.");
  equal(actions.filter(({ target, action }) => target === "desk" && action === "play_favorite"),
    [{ target: "desk", action: "play_favorite", value: "radio" }],
    "Music Assistant requests must use only the approved aliases.");
  equal(actions.filter(({ action }) => action === "volume_set"), [{ target: "speaker", action: "volume_set", value: 0.3 }],
    "Rapid slider input should send one request at the volume cap.");
  check(actions.some(({ action, value }) => action === "set_brightness" && value === 0), "Brightness request should use percent.");
  check(actions.some(({ action, value }) => action === "play_favorite" && value === "station"), "Favorite request should use the alias.");
  check(actions.some(({ action, target, value }) => action === "run" && target === "bedtime" && value === undefined),
    "The routine request should have no caller variables.");

  musicSolo = false;
  await page.reload();
  await musicVolume.waitFor();
  check(await musicVolume.isDisabled(), "The client must respect disabled Music Assistant volume.");
  check(await preset.isDisabled(), "Spotify playback must follow the player availability.");
  check(await page.getByRole("button", { name: "Zimmermusik · desk" }).isDisabled(),
    "The client must respect disabled Music Assistant playback.");
  await page.getByRole("button", { name: "Abmelden" }).click();
  await page.getByRole("heading", { name: "Dieses Gerät verbinden" }).waitFor();
  check(await page.getByText(metadata, { exact: true }).count() === 0, "Signing out must clear private state from the page.");
  return "Passed pairing, localization, CSP and Origin, safe rendering, mobile controls, shades, media, scripts and sign-out.";
})
