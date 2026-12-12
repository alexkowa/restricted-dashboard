// Run from the repository root with Playwright CLI. No HA or Sonos connection.
(async (page) => {
  const origin = "https://tablet.test";
  const assets = "/restricted-dashboard/assets/";
  const root = "custom_components/restricted_dashboard/frontend/";
  const issued = [], errors = [];
  const check = (v, msg) => { if (!v) throw Error(msg); };
  const make = (actions, fields) => ({ available: true, actions, configured_actions: actions, ...fields });
  const lamp = (on) => make(["turn_on", "turn_off", "set_brightness"], { on, brightness: on ? 65 : 0 });
  const titles = ["Fuchsbande", "Discozeit", "Walgesang", "Sternenreise"];
  const pins = ["fox", "disco", "whale", "moon"].map((art, i) => ({
    art, player: "room", key: art, source: "favorites", kind: i % 3 === 0 ? "story" : "music",
  }));
  const favorites = Object.fromEntries(pins.map(({key}, i) => [key, { title: titles[i] }]));
  const player = make(["play", "pause", "volume_set", "play_favorite"], {
    provider: "sonos", playback_state: "paused", title: titles[0], volume: .18, max_volume: .35, favorites,
  });
  const kids = {
    theme: "orbit", avatar: "planet", order: ["players", "lights", "covers", "scripts"],
    pins, labels: { room: "Demo", reading: "Leselicht", night: "Nachtlicht", blind: "Rollo", read: "Lesen", bed: "Gute Nacht" },
    sleep_timer: true, tidy_timer: true, bedtime: "", checklist: ["Zähne putzen", "Schultasche"],
    family_note: "<i>Ausflug</i>", calendar: { title: "Klavier", start: "2026-12-14T16:30:00" },
    weather: "partlycloudy", temperature: { value: 21, unit: "°C" },
    forecast: [{date: "2026-12-14", condition: "rainy", high: 12, unit: "°C"}],
    routines: { read: {art: "book", description: "Leselicht auf 80 %"}, bed: {art: "bed", description: "Nachtlicht ein"} },
  };
  const state = {
    title: "Testzimmer", language: "de", access_mode: "paired", csrf_token: "mock-tablet", kids,
    players: { room: player }, lights: { reading: lamp(true), night: lamp(false) },
    covers: { blind: make(["open_cover", "stop_cover", "close_cover"], { position: 72, state: "open" }) },
    scripts: { read: make(["run"]), bed: make(["run"]) },
  };
  page.setDefaultTimeout(4500);
  page.on("pageerror", e => errors.push(e.message));
  page.on("console", msg => { if (msg.type() === "error") errors.push(msg.text()); });
  let paired = true;
  await page.route(origin + "/**", async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    if (path === "/restricted-dashboard/demo") return route.fulfill({
      path: root + "index.html", headers: {
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-src 'self'",
      },
    });
    if (path.startsWith(assets)) return route.fulfill({ path: root + path.slice(assets.length) });
    if (path.endsWith("/state")) return paired ? route.fulfill({json:state})
      : route.fulfill({status:401, json:{error:"pairing_required",csrf_token:"again"}});
    if (req.method() !== "POST") return route.fulfill({status:404});
    const {target,action,value,minutes} = req.postDataJSON();
    check(req.headers()["x-csrf-token"] === "mock-tablet", "missing proof");
    if (path.endsWith("/artwork")) {
      check(target === "room" && req.postDataJSON().artwork === "hash1", "wrong artwork scope");
      return route.fulfill({ json: { image: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=" } });
    }
    issued.push(req.postDataJSON());
    if (path.endsWith("/timer")) {
      if (minutes) state.sleep_timer = {target,ends_at:Date.now()/1000+60*minutes};
      else delete state.sleep_timer;
    } else if (path.endsWith("/logout")) paired = false;
    else if (path.endsWith("/action")) {
      if (action === "play_favorite") {
        player.playback_state = "playing";
        player.title = favorites[value].title;
      }
      if (action === "pause") player.playback_state = "paused";
      if (action === "turn_on") state.lights[target].on = true;
      if (action === "volume_set") player.volume = value;
      if (action === "set_brightness") state.lights[target].brightness = value;
    } else errors.push("Unknown route "+path);
    return route.fulfill({json:{}});
  });
  const sel = s => page.locator(s);
  const tap = s => sel(s).click();
  const byName = name => page.getByRole("button",{name,exact:true});
  async function mutate(locator, action, field = "action", key) {
    const result = page.waitForResponse(r => r.url().endsWith("/state"));
    const request = page.waitForResponse(r => r.url().endsWith("/" + field));
    if (key) await locator.press(key);
    else await locator.click();
    await request;
    await result;
    check(issued.at(-1).action === action, "unexpected operation " + JSON.stringify(issued.at(-1)));
  }
  await page.setViewportSize({width:1194,height:834});
  await page.goto(origin+"/restricted-dashboard/demo");
  await sel(".km-shelf").waitFor();
  check(await sel(".km-shelf button").count() === 4, "four favorites");
  for (const [width,height] of [[1194,834],[834,1194],[768,1024],[1024,768],[960,600]]) {
    await page.setViewportSize({width,height});
    const dims = await page.evaluate(() => [document.documentElement.scrollWidth-innerWidth,document.documentElement.scrollHeight-innerHeight]);
    check(dims.every(n=>n<3), "overflow "+[width,height,...dims]);
    const a=await sel(".km-section").boundingBox(), b=await sel(".k-room").boundingBox();
    check(width>height ? b.x>a.x+a.width-1 : b.y>a.y+a.height-1, "wrong panel order");
  }
  player.sonos_card = true;
  player.artwork = "hash1";
  await page.reload();
  await sel(".km-track canvas").waitFor();
  delete player.artwork;
  await mutate(byName("Sternenreise"),"play_favorite");
  check(issued.at(-1).value==="moon","wrong favorite");
  await sel(".km-track").filter({hasText:"Sternenreise"}).waitFor();
  await mutate(sel(".km-volume input"),"volume_set","action","ArrowLeft");
  check(issued.at(-1).value===.17,"wrong dock volume");
  await tap(".km-sleep"); await mutate(byName("30 min"),undefined,"timer");
  check(issued.at(-1).target==="room" && issued.at(-1).minutes===30,"timer target");
  await tap(".k-tidy");await byName("5 min").click();
  await tap(".k-today");
  check(await sel(".k-today-panel i").count()===0 && (await sel(".k-today-panel").innerText()).includes("Regen"),"unsafe note or no forecast");
  await tap(".k-task:first-of-type");
  await page.setViewportSize({width:768,height:1024});
  check(await sel(".k-task:first-of-type").getAttribute("aria-pressed")==="true","lost checklist");
  await tap(".k-dismiss");
  check(await sel(".km-sleep.km-active").isVisible() && (await sel(".k-tidy").innerText()).includes(":"),"lost timers");
  await mutate(sel(".k-lamp button").nth(1),"turn_on");
  await mutate(sel(".k-lamp input").first(),"set_brightness","action","ArrowRight");
  await mutate(sel(".k-stop"),"stop_cover");
  await mutate(sel(".km-toggle"),"pause");
  await tap(".k-scene:first-child");
  const count=issued.length;
  await byName("Zurück").last().click();
  check(issued.length===count,"unconfirmed routine");
  await tap(".k-scene:first-child");await mutate(byName("Starten"),"run");
  await tap(".km-more");await byName("Hörspiele").click();
  check(await sel(".km-grid button").count()===2,"story filter");
  await byName("Zuletzt gehört").click();
  check(await sel(".km-grid button").count()===1,"recent picks");
  await tap(".k-dismiss");await tap(".km-sleep");await mutate(byName("Timer beenden"),undefined,"timer");
  check(issued.at(-1).minutes===0,"did not cancel");
  check(!await sel(".km-track canvas").count(), "stale artwork after track change");
  player.sonos_card = false;
  await page.reload();
  await tap(".km-track");await sel(".km-detail").waitFor();await tap(".k-dismiss");
  await tap(".k-palette");await byName("Wald").click();
  check(await sel("#devices").getAttribute("data-theme")==="wald","theme");
  state.language="en";
  state.players.extra=make(["play"],{available:false,actions:[],favorites:{},provider:"sonos"});
  state.lights = {main:make(["turn_off"],{on:true})};
  state.covers.blind = make(["open_cover","stop_cover","set_cover_position"],{position:null,state:"opening"});
  state.scripts={};kids.tidy_timer=false;
  await page.reload();await byName("Speaker").click();
  await byName("extra").click();
  check(await sel(".km-toggle").isDisabled(),"unavailable player");
  check(await sel(".k-lamp input").count()===0,"unapproved dimmer");
  check(await sel(".k-window.k-unknown").isVisible(),"unknown position");
  await page.setViewportSize({width:375,height:720});
  check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),"phone overflow");
  state.players={};kids.pins=[];state.covers={};await page.reload();
  await sel(".k-lamp").waitFor();
  check(!await sel(".km-dock").isVisible(),"phantom music player");
  await tap(".k-palette");await byName("Sign out").click();await byName("Sign out").click();
  await sel("#pair-code").waitFor();
  check(await sel(".kids").count()===0,"stale tablet after logout");
  check(!errors.filter(e=>!e.includes("401")).length, JSON.stringify(errors));
  return "Passed tablet rotation, music, light/shade actions, routines, timers, family info, extra speaker, single lamp and logout.";
})
