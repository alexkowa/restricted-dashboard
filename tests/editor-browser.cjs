// Exercise the real panel module with a simulated HA frontend and no device calls.
(async (page) => {
  const origin = "https://editor.test";
  const assets = "/restricted-dashboard/assets/";
  const data = {
    revision: "start", dashboards: {},
    choices: {
      lights: [{id:"light.reading", name:"<b>Desk</b>"}, {id:"light.bedside", name:"Bedside"}],
      covers: [{id:"cover.east", name:"East"}], sonos: [{id:"media_player.sonos", name:"Kitchen"}],
      music_assistant: [{id:"media_player.room", name:"Guest room"}],
      scripts: [{id:"script.bedtime", name:"Bedtime"}],
      temperature: [{id:"sensor.room", name:"Room"}], weather: [{id:"weather.home", name:"Home"}],
      calendar: [{id:"calendar.family", name:"Family"}],
    },
  };
  const errors = [];
  const writes = [];
  page.on("pageerror", err => errors.push(err.message));
  function check(condition, message) { if (!condition) throw Error(message); }
  await page.route(origin + "/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.startsWith(assets)) return route.fulfill({ path: "custom_components/restricted_dashboard/frontend/" + path.slice(assets.length) });
    if (path === "/restricted-dashboard-admin") {
      return route.fulfill({ contentType:"text/html", body:`<!doctype html>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>body{margin:0;height:100dvh}</style>
        <restricted-dashboard-editor></restricted-dashboard-editor>
        <script type="module">
          import "/restricted-dashboard/assets/editor.js";
          window.confirm = () => true;
          window.hass = { language: location.hash === "#de" ? "de" : "en",
            fetchWithAuth(path, options) {
              const headers = new Headers(options.headers);
              headers.set("Authorization", "Bearer simulated-frontend");
              return fetch(path, {...options, headers});
            }};
          document.querySelector("restricted-dashboard-editor").hass = window.hass;
        </script>` });
    }
    const headers = request.headers();
    check(headers.authorization === "Bearer simulated-frontend", "Expected authenticated admin request");
    if (request.method() === "POST") {
      check(headers.origin === origin && headers["content-type"] === "application/json", "Invalid request headers");
      const body = request.postDataJSON();
      if (path.endsWith("/admin/pair")) return route.fulfill({json:{code:"ABCD12345678",expires_in:300}});
      if (path.endsWith("/admin/revoke")) return route.fulfill({json:{}});
      if (body.operation === "music_accounts") {
        check(body.entity_id === "media_player.room", "Wrong library account lookup scope");
        return route.fulfill({json:{accounts: body.spotify ? {child:"Room Spotify"} : {child:"Local music"}}});
      }
      if (body.operation === "accounts") {
        check(body.entity_id === "media_player.room", "Wrong account lookup scope");
        return route.fulfill({json:{accounts: {child:"Room Spotify", guest:"Guest Spotify"}}});
      }
      check(body.revision === data.revision, "Missing current revision");
      writes.push(body);
      if (body.operation === "delete") delete data.dashboards[body.dashboard_id];
      else data.dashboards[body.dashboard_id] = body.dashboard;
      data.revision = "rev" + writes.length;
    }
    check(path === "/api/restricted_dashboard/admin/config", "Unexpected admin endpoint");
    return route.fulfill({json:data});
  });
  const button = name => page.getByRole("button", {name, exact:true});
  page.setDefaultTimeout(4000);
  const field = name => page.getByLabel(name, {exact:true});
  const dropdown = name => page.getByRole("combobox", {name, exact:true});
  await page.setViewportSize({width:1150,height:910});
  await page.goto(origin + "/restricted-dashboard-admin");
  await button("New dashboard").click();
  await field("Dashboard title").fill("Guest Room");
  await page.evaluate(() => { document.querySelector("restricted-dashboard-editor").hass = {...window.hass}; });
  check(await field("URL slug").inputValue() === "guest_room", "HA refresh lost draft");
  await dropdown("Guest language").selectOption("de");
  await button("Add light").click();
  await dropdown("Light").selectOption("light.reading");
  await field("Brightness").check();
  await button("Add light").click();
  await dropdown("Light").nth(1).selectOption("light.bedside");
  await button("+ Sonos").click();
  await dropdown("Sonos").selectOption("media_player.sonos");
  await field("Show Sonos Card").check();
  await field("Volume").check();
  await field("Maximum volume (%)").fill("27");
  await button("+ Music Assistant").click();
  await dropdown("Music Assistant").selectOption("media_player.room");
  await button("Add favorite").nth(1).click();
  await field("Button title").fill("Library");
  await field("Library ID").fill("123");
  await field("Use this player for the default Spotify account").check();
  await dropdown("Default Spotify account").selectOption("child");
  await button("Add Spotify preset").click();
  await field("Button title").nth(1).fill("Morning");
  await field("Spotify URI or link").fill("spotify:playlist:0000000000000000000000");
  await field("Enable music search and favorites").check();
  await dropdown("Music source").selectOption("spotify");
  await dropdown("Account for search and favorites").selectOption("child");
  await button("Add shade").click();
  await dropdown("Overkiz").selectOption("cover.east");
  await field("Position").check();
  await button("Add script").click();
  await dropdown("Script").selectOption("script.bedtime");
  await button("Save dashboard").click();
  await button("Pair device").waitFor();
  const saved = writes[0].dashboard;
  check(!("kids" in saved), "Standard layout unexpectedly changed");
  check(saved.players.sonos.sonos_card === true, "Sonos Card opt-in was not saved");
  check(saved.players.sonos.max_volume === 0.27 && saved.players.room.provider === "music_assistant", "Incorrect player setup");
  check(saved.players.room.favorites.library.media_content_id === "123" && saved.players.room.actions.includes("play_favorite"), "Favorite not authorized");
  check(saved.spotify.username === "child" && saved.spotify.player === "room" && saved.spotify.presets.morning && saved.players.room.actions.includes("play_spotify"), "Incorrect Spotify mapping");
  check(saved.music_library.player === "room" && saved.music_library.username === "child" && saved.music_library.spotify === true, "Music library scope missing");
  check(saved.covers.east.actions.includes("set_cover_position") && saved.scripts.bedtime === "script.bedtime", "Missing shade or script");
  check(Object.keys(saved.lights).length === 2 && !saved.lights.bedside.actions.includes("set_brightness"), "Light permissions mixed");
  await button("Pair device").click();
  await page.getByText("ABCD12345678").waitFor();
  await button("Revoke access").click();
  await page.getByText("Access revoked.").waitFor();
  check(!await page.getByText("ABCD12345678").count(), "Old code remained visible");
  await page.setViewportSize({width:375,height:812});
  await button("Edit").click();
  check(await field("Show Sonos Card").isChecked(), "Sonos Card opt-in failed to reload");
  check(await dropdown("Default Spotify account").inputValue() === "child", "Default account failed to reload");
  check(await page.locator("main b").count() === 0, "Injected entity label HTML");
  check(await page.locator("main").evaluate(node => node.scrollWidth <= node.clientWidth), "Horizontal scrolling on mobile");
  check(await dropdown("Music source").inputValue() === "spotify", "Music search mode failed to reload");
  check(await dropdown("Account for search and favorites").inputValue() === "child", "Music library account failed to reload");
  await field("Dashboard title").fill("Quiet room");
  await field("Kids · Tablet").check();
  await dropdown("Theme").selectOption("wald");
  await dropdown("Avatar").selectOption("fox");
  await field("Bedtime dimming").fill("20:00");
  await field("Sleep timer for players with Pause").check();
  await field("Tidy-up timer").check();
  await field("Family note").fill("<b>Don't forget your books!</b>");
  await page.locator("textarea").fill("Read\nSleep");
  await dropdown("Weather").selectOption("weather.home");
  await dropdown("Family calendar").selectOption("calendar.family");
  await dropdown("Room temperature").selectOption("sensor.room");
  await field("Short name on tablet").first().fill("My light");
  await dropdown("Routine icon").selectOption("bed");
  await field("What will happen?").fill("Dim the lights");
  await field("Pin to tablet").first().check();
  await field("Pin to tablet").nth(1).check();
  await dropdown("Cover").first().selectOption("whale");
  await dropdown("Category").first().selectOption("story");
  await dropdown("Shelf position").nth(1).selectOption({label:"1"});
  await field("Show music before room controls").uncheck();
  await button("↑ Shades").click();
  await dropdown("Orientation").selectOption("tall");
  check((await page.locator(".kids-preview").textContent()).includes("My light"), "Live preview missing label");
  check(await page.locator(".kids-preview b").count() === 0, "Injected note HTML");
  check(await page.locator("main").evaluate(node => node.scrollWidth <= node.clientWidth), "Tablet options overflow on phone");
  check(writes.length === 1, "Preview caused a write");
  await button("Save dashboard").click();
  await button("Edit").waitFor();
  check(writes[1].operation === "update" && writes[1].dashboard.spotify.username === "child", "Existing settings lost");
  const kids = writes[1].dashboard.kids;
  check(kids.pins[0].source === "spotify_presets" && kids.pins[1].key === "library" && kids.pins[1].kind === "story", "Pinned titles or order lost");
  check(kids.order[0] === "covers" && kids.order.at(-1) === "players" && kids.routines.bedtime.art === "bed" && kids.labels.reading === "My light", "Layout options lost");
  check(kids.bedtime === "20:00" && kids.tidy_timer && kids.sleep_timer && kids.checklist[1] === "Sleep", "Timers or checklist lost");
  await button("Edit").click();
  check(await dropdown("Avatar").inputValue() === "fox" && await dropdown("Theme").inputValue() === "wald", "Tablet settings failed to reload");
  check(await dropdown("Cover").first().inputValue() === "whale", "Cover missing after reload");
  await button("Delete").click();
  await page.getByText("Dashboard deleted.").waitFor();
  await page.goto(origin + "/restricted-dashboard-admin#de");
  await page.reload();
  await button("Neues Dashboard").click();
  await field("Dashboard-Titel").fill("Zimmer");
  await button("Dashboard speichern").click();
  await page.getByText("Mindestens ein Bedienelement hinzufügen.").waitFor();
  check(writes.length === 3 && errors.length === 0, "Invalid requests or script errors " + errors);
  return "Passed admin create, edit, delete, pairing, revocation, MA account discovery, music search configuration, presets, two lights, shade, script, tablet options, shelf reordering, read-only preview, German and mobile.";
})
