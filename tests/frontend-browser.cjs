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
  const actions = [];

  function check(condition, message) {
    if (!condition) {
      throw new Error(message);
    }
  }

  function equal(actual, expected, message) {
    check(JSON.stringify(actual) === JSON.stringify(expected), message);
  }

  function state() {
    const lightActions = ["turn_on", "turn_off", "set_brightness"];
    const playerActions = ["play", "pause", "stop", "next_track", "previous_track", "volume_set", "play_favorite"];
    return {
      title: "Testzimmer",
      language: "de",
      access_mode: "paired",
      csrf_token: "paired-test-token",
      lights: {
        main: { available: true, on: lightOn, brightness, configured_actions: lightActions, actions: lightActions },
      },
      players: {
        speaker: {
          available: true, playback_state: "playing", title: metadata, artist: "Sample artist",
          volume, max_volume: 0.3, configured_actions: playerActions, actions: playerActions,
          favorites: { station: { title: "Sender" } },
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
  await dimmer.press("Home");
  await page.waitForFunction(() => document.querySelector("#lights-main").getAttribute("aria-valuetext") === "0\u00a0%");

  const loudness = page.getByRole("slider", { name: "Lautstärke" });
  check(await loudness.getAttribute("max") === "30", "The volume slider must use the configured cap.");
  await loudness.press("Home");
  await loudness.press("End");
  await page.getByRole("button", { name: "Sender · speaker" }).click();
  await page.getByRole("button", { name: "Starten · bedtime" }).click();
  await page.waitForTimeout(600);
  equal(actions.filter(({ action }) => action === "volume_set"), [{ target: "speaker", action: "volume_set", value: 0.3 }],
    "Rapid slider input should send one request at the volume cap.");
  check(actions.some(({ action, value }) => action === "set_brightness" && value === 0), "Brightness request should use percent.");
  check(actions.some(({ action, value }) => action === "play_favorite" && value === "station"), "Favorite request should use the alias.");
  check(actions.some(({ action, target, value }) => action === "run" && target === "bedtime" && value === undefined),
    "The routine request should have no caller variables.");

  await page.getByRole("button", { name: "Abmelden" }).click();
  await page.getByRole("heading", { name: "Dieses Gerät verbinden" }).waitFor();
  check(await page.getByText(metadata, { exact: true }).count() === 0, "Signing out must clear private state from the page.");
  return "Passed English pairing, German controls, CSP and Origin, safe title rendering, responsive controls, debouncing, actions and sign-out.";
})
