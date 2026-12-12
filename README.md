# Restricted Dashboard for Home Assistant

Give a child or guest a room dashboard for selected lights, Sonos and Music Assistant players, music search, Spotify favorites and presets, Overkiz sun shades and scripts. The dashboard opens in a regular browser without a Home Assistant account. It runs inside Home Assistant Core with English and German controls, and it serves its assets locally.

Restricted Dashboard targets Home Assistant Core **2026.12.2**, including Home Assistant OS and Green. Verification used that Core release, simulated devices, and a headless browser. [Core 2026.12.2](https://github.com/home-assistant/core/releases/tag/2026.12.2)

## Install

### HACS custom repository

1. In Home Assistant, open **HACS → ⋮ → Custom repositories**.
2. Paste `https://github.com/alexkowa/restricted-dashboard`, choose **Integration**, and select **Add**.
3. Open **Restricted Dashboard** in HACS and select **Download**.
4. Restart Home Assistant and follow [Set up the graphical editor](#set-up-the-graphical-editor). [HACS custom repositories](https://hacs.xyz/docs/faq/custom_repositories/)

### Manual installation

Copy the entire `custom_components/restricted_dashboard` directory to `/config/custom_components/restricted_dashboard` on Home Assistant OS. The destination must contain `manifest.json` and the `frontend/` directory. Restart Home Assistant and follow [Set up the graphical editor](#set-up-the-graphical-editor). [Accessing the Home Assistant configuration directory](https://www.home-assistant.io/docs/configuration/#to-find-the-configuration-directory)

## Configure

### Set up the graphical editor

1. In Home Assistant, open **Settings → Devices & services → Add integration** and search for **Restricted Dashboard**.
2. Enter the allowed client networks in CIDR notation and the exact allowed browser origins, with one value per line. Include the administrator's network and the guest devices' networks. Include at least one direct HTTPS origin, such as `https://homeassistant.example.internal:8123`. Use the actual scheme, hostname and port, with no path or trailing slash. See [Network and HTTPS](#network-and-https).
3. Sign in as an administrator at the allowed HTTPS address and open **Restricted Dashboard** in the sidebar. Select **New dashboard**. Set a title, URL slug, guest language and access mode. The editor uses your Home Assistant language, with English and German translations.
4. Add each light, speaker, shade or script the room needs. Pick the entity from the list and choose the allowed actions. Set a separate maximum volume for each speaker with volume controls. The display alias becomes the guest label, with spaces replacing hyphens and underscores.
5. Save, then select **Pair device**. On the guest device, open the room link shown in the editor and enter the code. Each new paired browser needs its own code. **Revoke access** signs out all paired browsers for that room.

Repeat for other rooms. To update the allowlists for a setup created through the GUI, open **Settings → Devices & services → Restricted Dashboard** and choose **Reconfigure** from the integration entry menu. Reconfiguring reloads the integration and requires paired devices to pair again.

If you already have a `restricted_dashboard` block in YAML, keep it and open the sidebar panel directly. Existing YAML instances keep their network and origin settings in YAML. The panel can edit their dashboard components.

Saves apply immediately. Changing or deleting a dashboard invalidates its outstanding pairing code and sessions. The editor stores dashboard settings in Home Assistant's private `.storage/restricted_dashboard.dashboards` file. No Spotify passwords, Home Assistant tokens or guest codes are saved there. If Core reports corrupted storage, restore this file from backup before restarting. Include Home Assistant storage when backing up the configuration.

A dashboard defined in YAML can be edited or deleted from the panel. Its saved changes apply while the corresponding YAML definition stays the same. Editing or removing that definition in YAML and restarting discards that dashboard's saved override. A dashboard created entirely in the editor stays in storage until you delete it or define the same ID in YAML.

### Kids · Tablet

Choose **Kids · Tablet** (**Kinder · Tablet**) in a dashboard’s editor. Existing dashboards keep their standard layout until enabled. The tablet puts music beside room controls in landscape and above or below them in portrait. The dock stays accessible while scrolling. Turning the tablet preserves the player, open dialog and timers.

1. Add the room’s lights, shade, player and any reviewed Home Assistant scripts using the normal permissions. Give devices short names for the tablet. For a native Sonos speaker, enable **Show Sonos Card** to see current artwork when the speaker is standalone and offers a supported image.
2. Add Sonos or Music Assistant favorites or Spotify presets. Select **Pin to tablet** on each preferred item, choose a local illustration, set **Music** or **Story**, and order the pins. The first four pins appear on the shelf. With no pins the first four configured choices appear. **See all** includes the other approved choices, so remove items that must not be accessible. Pinning does not change permissions. Broader Music Assistant browsing is optional and uses the separately configured profile.
3. Pick a theme, avatar and section order. For each script choose a picture and explain what will happen. The child confirms before running the script. For example, an existing reading script might set the reading lamp to 80%. Review the script itself and its effects before sharing it. A label does not create an automation.
4. Optionally add a checklist, family note, weather entity, room temperature sensor or calendar. **Today** shows just these selected items. All guests can see the calendar’s current or next event title and start, so use a calendar suitable for everyone in the room. Daily forecasts depend on provider support and can appear after the first refresh.
5. Check the schematic layout preview in both orientations. Save, then pair the tablet again. Tap the palette in the header to change appearance or sign out.

**Playback and time**

- The bottom bar controls the selected speaker within its allowed actions. Tap the cover for the full player. **Resume** uses the existing paused queue. It cannot restore a position after another controller replaces the queue. **Recent** lists up to 12 successful favorite or preset choices from this open dashboard. **Surprise me** chooses among playable favorites and presets on the selected speaker. These choices do not filter the contents of playlists or the existing queue.
- Enable the **Sleep timer** for a player with pause permission. Pick 15, 30, 45 or 60 minutes. One timer runs per dashboard on its chosen speaker, including when the tablet sleeps. It targets the speaker even if the song changes. Tap the countdown to cancel or replace it. The timer checks access and output permissions again before pausing. Restarting Home Assistant, reloading the integration or losing the initiating grant cancels the pending action.
- The **Tidy-up timer** counts down 5, 10 or 15 minutes on the tablet and never changes playback. Recent selections, theme overrides, checklist progress and this countdown stay in the open page and reset on reload. Checklist progress also resets at local midnight. Bedtime dimming uses the tablet’s clock until 06:00. It changes the display only and a child may switch it off.
- The shade illustration is passive. Only the configured buttons and optional positioning slider send requests. The window shows the reported position when available. Choose **Stop** to interrupt motion on supported shades.

**YAML example**

Add the following optional block inside a dashboard. The example assumes an existing player alias `speaker` with an approved favorite `story`, an existing light `reading` and an existing script `bed`. Replace or remove those references as needed.

```yaml
kids:
  theme: orbit
  avatar: planet
  sleep_timer: true
  tidy_timer: true
  bedtime: "19:30"
  checklist: ["Pack schoolbag", "Brush teeth"]
  family_note: "Swimming tomorrow"
  order: [players, lights, covers, scripts]
  labels: {reading: "Reading lamp", bed: "Good night"}
  pins:
    - {player: speaker, source: favorites, key: story, art: fox, kind: story}
  routines:
    bed: {art: bed, description: "Turn off the reading lamp and switch on the nightlight."}
```

Theme choices are `orbit`, `wald` and `beere`. Avatars are `planet`, `fox`, `whale` and `moon`. Use `favorites` or `spotify_presets` for the pin source, `story` or `music` for its kind and `fox`, `whale`, `moon`, `mountains`, `space` or `disco` for its illustration. Routine illustrations are `book`, `box` and `bed`. Up to 24 choices can have pins. Choose up to eight checklist entries. Optional `weather`, `temperature` and `calendar` settings take a weather entity, temperature sensor and calendar entity respectively.

### Music Assistant player

The guest dashboard has a compact Music Assistant player with search, favorites, and the room speaker's queue. Enable it independently for each room.

1. Add a standalone **Music Assistant** player to the dashboard. For a Sonos speaker, select its Music Assistant entity.
2. In Music Assistant, give a user profile explicit access to just that player and the intended music sources. For **Spotify only** mode, restrict that profile to a single Spotify source and turn on Spotify library sync for the items you want to show. Use a profile whose music library you want guests to see. [Music Assistant user management](https://www.music-assistant.io/settings/user-management/) · [Spotify library sync](https://www.music-assistant.io/music-providers/spotify/#other)
3. In the editor, turn on **Enable music search and favorites**, choose **Music Assistant profile** or **Spotify only**, and select the account. If the dashboard also has fixed Spotify preset buttons, select the same profile and player for both. Save the dashboard and pair guest browsers again.
4. In the guest music view, submit a song, album, artist or playlist name under **Search**. Open **Favorites** to see favorite tracks, albums or playlists for the selected profile. In Spotify mode the playlists tab includes synced Spotify playlists such as **Liked Songs** when available. On servers with playback support, choose **Play** to start a result or **Add to queue** to save it for later. Open **Queue** to see the current track and upcoming items from the profile's allowed sources. Use **Load more** when available.

Search and favorites support Music Assistant server 2.10.16 or API schema 101 and newer. Playing search results, adding them to the queue and viewing the queue require schema 101 or newer for profile-scoped streaming and queue access. These features use the Music Assistant connection in Core 2026.12.2. The connection must be able to list user profiles. The browser receives result titles and, on supported servers, temporary play buttons while Music Assistant handles account access and playback. Grouped players and profiles with unrestricted player or source access are excluded from this feature.

### Music Assistant and the default Spotify account

The official Spotify API does not directly support Sonos playback. Use the speaker's **Music Assistant** entity for Spotify in this integration. Native Sonos controls and Sonos favorites remain available separately. [Home Assistant Spotify device support](https://www.home-assistant.io/integrations/spotify/#unsupported-devices)

1. Set up [Music Assistant in Home Assistant](https://www.home-assistant.io/integrations/music_assistant/). Add the speaker and the Spotify accounts you want to use as music sources in Music Assistant.
2. In [Music Assistant user management](https://www.music-assistant.io/settings/user-management/), create or select one user per desired Spotify account. Give that user access to the intended player. Set an explicit music source filter that includes exactly one available Spotify source. Known non-Spotify sources, such as a local library, can also be included. Unrestricted users and users with several Spotify sources are excluded.
3. In the dashboard editor, choose **+ Music Assistant**, select the room's standalone player and enable **Use this player for the default Spotify account**. Pick the user and Spotify source shown together in **Default Spotify account**. The account list requires a connected player and permission for Home Assistant's Music Assistant connection to list users.
4. Use **Add Spotify preset** for an approved Spotify playlist, album or track. Paste a Spotify URI or a standard `https://open.spotify.com/` share link. Alternatively, use **Add favorite** for a Music Assistant library item. Choose its type and enter its numeric library ID. Include at least one favorite or preset with the default account.
5. Save the dashboard. Each guest sees buttons for the approved items. The guest browser never receives the account name, source ID, media URI or provider credentials.

The selected Music Assistant username applies to Spotify presets and library favorites on one designated output per dashboard. Music Assistant resolves the Spotify source assigned to that user, so changing the user's source assignment also changes the dashboard's account. The integration checks the account and player before dispatching [`music_assistant.play_media`](https://www.home-assistant.io/actions/music_assistant.play_media/). If the account cannot be verified, playback requests using that account fail. Transport controls operate on the existing queue. They do not switch accounts. Only allow play, resume or skip if guests may control that queue.

### Optional Sonos Card

Add a native **Sonos** player in the dashboard editor, choose its allowed actions and enable **Show Sonos Card**. Save the dashboard and pair guest browsers again. The original open-source Sonos Card v10.12.0 runs locally in its own browser frame. [Sonos Card source and release](https://github.com/punxaphil/custom-sonos-card/releases/tag/v10.12.0)

The card offers the approved playback and volume controls for the selected speaker. For a standalone speaker, the card shows the current cover, album and playback progress when available. Open **Choose music** below the player for shared Sonos favorites. In the editor, use **Add favorite** with a Sonos favorite ID on that speaker. When you enable Music Assistant search and favorites, the picker also links to the dashboard’s **Music library**. Library playback uses its configured Music Assistant output. Grouping, device discovery and broader Home Assistant controls stay in the administrator interface. The standard Sonos controls appear if the card fails to load.

### Optional Overkiz sun shades

Set up the [Overkiz integration](https://www.home-assistant.io/integrations/overkiz/) and select **Add shade** for each permitted cover. The editor lists Overkiz awnings, blinds, curtains, shades and shutters by their original device class. Select open, stop, close and optionally position. Position uses whole percentages from 0 (closed) to 100 (open). The guest page enables only actions that the entity supports. Other cover types, including garage doors and gates, are excluded.

### Configure dashboards in YAML

For a YAML-based installation, add one `restricted_dashboard` block to `configuration.yaml`. Replace each example subnet, hostname, and entity ID. `allowed_networks` contains the source CIDRs of the actual dashboard clients. `allowed_origins` contains exact browser origins, with scheme and a non-default port if used. Leave off the trailing slash. Check entity IDs under **Settings → Tools → States**. [Home Assistant tools](https://www.home-assistant.io/docs/tools/dev-tools/)

```yaml
restricted_dashboard:
  allowed_networks:
    - 192.168.50.0/24
    # - "2001:db8:50::/64"  # Add your actual IPv6 CIDR if needed.
  allowed_origins:
    - https://homeassistant.example.internal
  dashboards:
    zimmer1:
      title: Mein Kinderzimmer
      language: de
      access_mode: paired
      lights:
        main:
          entity_id: light.kinderzimmer_1
          actions: [turn_on, turn_off, set_brightness]
      players:
        sonos:
          entity_id: media_player.kinderzimmer_1
          actions: [play, pause, stop, next_track, previous_track, volume_set]
          max_volume: 0.30
          sonos_card: true
      scripts:
        bedtime: script.kinderzimmer_1_gute_nacht
    guest:
      title: Guest room
      language: en
      lights:
        reading:
          entity_id: light.guest_reading
          actions: [turn_on, turn_off]
```

`access_mode` defaults to `paired` and `language` defaults to `en`. Each dashboard needs at least one target. Use distinct aliases within a dashboard. Dashboard IDs and aliases can have up to 64 lowercase letters, digits, underscores, and hyphens, and must start with a letter or digit. The browser sends the configured alias as the target and receives a limited state snapshot for that dashboard.

| Target | Available actions | Configuration |
| --- | --- | --- |
| Light | `turn_on`, `turn_off`, `set_brightness` | Brightness runs from 0 to 100 percent on compatible lights. Moving the slider can switch a light on or off. |
| Sonos | `play`, `pause`, `stop`, `next_track`, `previous_track`, `volume_set`, `play_favorite` | `volume_set` requires `max_volume` from `0` to `1`, with at most two decimal places. |
| Music Assistant | Sonos actions plus `play_spotify` | Select `provider: music_assistant`. Library favorites require a quoted numeric ID and type `track`, `album`, `artist`, `playlist` or `radio`. |
| Overkiz shade | `open_cover`, `stop_cover`, `close_cover`, `set_cover_position` | Choose one or more actions the shade supports. |
| Script | `run` | Map an alias to one `script.*` entity. Review the script and everything it calls before exposing it. |

To expose a favorite, explicitly add the `play_favorite` action and list its alias and Sonos favorite ID on that player. Enable the Sonos Favorites sensor in Home Assistant if needed and check its `items` attribute for the ID. Test the chosen favorite on the intended speaker through Home Assistant first. The dashboard exposes only the configured aliases and labels. [Sonos Favorites in Home Assistant](https://www.home-assistant.io/integrations/sonos/#sonos-favorites-support-notes)

```yaml
sonos:
  entity_id: media_player.kinderzimmer_1
  actions: [play, pause, volume_set, play_favorite]
  max_volume: 0.30
  favorites:
    morning:
      title: Morning radio
      media_content_id: 'FV:2/31'  # Replace with the ID from your Sonos Favorites sensor.
      media_content_type: favorite_item_id
```

The following example is a single dashboard under `dashboards`. Replace the user, entities, library ID and illustrative Spotify ID before use. For Music Assistant library playback without a Spotify account, set `music_library.spotify: false`, omit the top-level `spotify` settings and remove the `play_spotify` action. For an account with library favorites alone, omit `presets` and `play_spotify`.

```yaml
guest_room:
  title: Guest room
  players:
    speaker:
      provider: music_assistant
      entity_id: media_player.guest_room_ma
      actions: [play, pause, volume_set, play_favorite, play_spotify]
      max_volume: 0.25
      favorites:
        library:
          title: Library playlist
          media_content_type: playlist
          media_content_id: "123"
  music_library:
    player: speaker
    username: guest_music
    spotify: true
  spotify:
    player: speaker
    username: guest_music
    presets:
      morning:
        title: Morning playlist
        uri: "spotify:playlist:0000000000000000000000"
  covers:
    east:
      entity_id: cover.guest_room_east
      actions: [open_cover, stop_cover, close_cover, set_cover_position]
```

After YAML edits, use **Settings → Tools → YAML → Check configuration**, then do a full Home Assistant restart. Check **Settings → System → Logs** for a setup error. Invalid configuration disables the integration. A full restart applies changes to target permissions, allowed networks, origins, and access modes. [Validating and applying Home Assistant YAML](https://www.home-assistant.io/docs/configuration/#validating-the-configuration)

## Pair and revoke access

For a `paired` dashboard use **Restricted Dashboard → Pair device**. The editor uses your existing administrator session. Only enter the one-time pairing code on the guest device. Use **Revoke access** on the room to invalidate its sessions and any unused code.

### Optional terminal method

Administrators can also generate a code from a terminal on an allowed network. Sign in to Home Assistant as an administrator and create an access token under **User profile → Security → Long-lived access tokens**. Use the token only in the administrator's terminal, and delete it from the profile when administration is done. [Home Assistant access tokens](https://www.home-assistant.io/docs/authentication/)

In Bash or zsh, set `ha_origin` to your configured HTTPS origin. Define the function below, run `dashboard_admin pair zimmer1` with your dashboard ID, and paste the administrator token at the prompt.

```sh
ha_origin='https://homeassistant.example.internal'

dashboard_admin() {
  local dashboard_admin_token
  printf 'Home Assistant administrator token: '
  IFS= read -r -s dashboard_admin_token || return
  printf '\n'
  printf 'Authorization: Bearer %s\n' "$dashboard_admin_token" |
    curl --disable --fail-with-body --silent --show-error --noproxy '*' \
      --header @- --header "Origin: $ha_origin" \
      --header 'Content-Type: application/json' --data '{}' \
      "$ha_origin/api/restricted_dashboard/$2/admin/$1"
}

dashboard_admin pair zimmer1
```

Give the returned `code` to the guest. They open `/restricted-dashboard/zimmer1` on the same origin and enter the code there. Each code works once, expires after five minutes, and replaces any previous unused code for the dashboard. Generate a separate code for each browser you pair.

The paired session expires seven days after issuance. Each dashboard supports up to 32 active sessions. **Sign out** ends the current browser session. From the administrator's terminal, run `dashboard_admin revoke zimmer1` to invalidate all sessions and the unused code for that dashboard. Other dashboards keep their sessions. Revocation takes effect for subsequent requests. An action already dispatched to Home Assistant can still finish. The integration keeps only credential digests in memory, so a Home Assistant restart requires pairing again.

## Use on a phone or tablet

Open your configured HTTPS origin followed by `/restricted-dashboard/zimmer1`. In Safari on an iPad or iPhone, open **Share** and select **Add to Home Screen**. You may need to select **View More** first. In Chrome on Android, open **⋮ → Install and create shortcut → Create shortcut**. The shortcut requires a connection to Home Assistant. Pair from the browser or shortcut you intend to use. [Safari shortcuts on iPad](https://support.apple.com/guide/ipad/bookmark-a-website-ipadc602b75b/ipados) · [Chrome shortcuts on Android](https://support.google.com/chrome/answer/15085120?co=GENIE.Platform%3DAndroid)

For `local_only`, explicitly add `access_mode: local_only` to the individual dashboard. Every client in the allowed CIDRs can use that dashboard without pairing. Choose a constrained client network, especially for shared Wi-Fi. Use HTTPS where possible. If you choose HTTP, add the exact `http://` origin that clients use. HTTP allows clients on the path to observe or modify traffic.

## Network and HTTPS

Configure a LAN hostname that resolves to Home Assistant on the intended client networks. Provision a TLS certificate that covers that hostname and whose issuer the clients trust. A local CA works if you install its root on the intended clients. In **Settings → System → Network → HTTP server**, configure the certificate and key paths, for example `/ssl/fullchain.pem` and `/ssl/privkey.pem`. Use the server port shown in Home Assistant, or the actual HTTPS port if different, and match the resulting origin in `allowed_origins`. Confirm the dashboard opens without a certificate warning. [Home Assistant HTTP server and TLS settings](https://www.home-assistant.io/integrations/http/#http-server-settings)

Use a direct connection to Core for dashboard traffic. The integration checks the address of the connection to Core and rejects requests carrying forwarding headers or marked as remote cloud traffic. It also excludes Home Assistant's configured trusted proxy peers. Keep relay and source-NAT addresses out of the allowed CIDRs, since a relay can hide the browser's real address. Paired mode requires TLS at Core itself.

Keep the dashboard endpoints off public ingress. At each public reverse proxy, deny the exact base paths and both prefixes before any general rule that forwards traffic to Home Assistant. For Nginx, add these locations inside the public `server` block.

```nginx
location = /restricted-dashboard { return 404; }
location ^~ /restricted-dashboard/ { return 404; }
location = /api/restricted_dashboard { return 404; }
location ^~ /api/restricted_dashboard/ { return 404; }
```

For direct port forwarding, remove the public forwarding rule or put a path-filtering proxy in front. Keep VPN client subnets outside `allowed_networks` unless those clients should have access. Cloud remote access (Home Assistant Link, formerly Home Assistant Cloud), proxies, and VPNs can change how the connection reaches Core. If an external ingress cannot filter these routes or you cannot verify isolation from outside the LAN, disable that ingress before enabling the dashboards. Verify all external entry points deny both route prefixes. Use firewall rules or a dedicated VLAN to narrow which devices can reach the LAN listener. [Home Assistant HTTP and reverse proxies](https://www.home-assistant.io/integrations/http/#reverse-proxies)

## Security boundaries

- The integration runs with Home Assistant Core privileges. Configure only intended entities. A script may operate any device its actions target, including indirectly through other scripts or automations.
- Requests for private data and actions must meet the configured source network and origin requirements. Browser mutations require a same-origin request and a CSRF token. Administrator requests instead authenticate with an explicit Home Assistant administrator bearer token. A paired browser stores its dashboard session in a `Secure`, `HttpOnly`, `SameSite=Strict` cookie. Anyone using that profile can use the dashboard until expiry or revocation.
- Use client devices and browser profiles without a signed-in Home Assistant administrator session. The standalone dashboard shares the Home Assistant web server, and a client can navigate to other Home Assistant paths. Scripts and service workers served by that same origin share its browser trust.
- Native Sonos playback and favorites require Core and the device to confirm that the speaker is standalone. The dashboard hides the current title and artist when Core cannot confirm standalone playback. A group can still change between the check and device execution, and bonded stereo or home theater hardware can act as one logical speaker. Keep exposed speakers out of shared groups. [Core Sonos media player](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/sonos/media_player.py)
- Volume changes target the individual logical Sonos speaker. `max_volume` caps dashboard volume requests. Use the native Sonos volume limit to apply a device-wide cap. Other Sonos controllers and scripts can change the volume independently of this dashboard. [Sonos volume limit](https://support.sonos.com/en-us/article/setting-a-volume-limit-on-sonos-products)
- Music Assistant requires a connected standalone player. A grouped speaker, external active queue, missing routing information or a redirected volume control can disable controls. Volume limits cap the requested logical volume. Other apps can change the device volume, queue or group while a request is in progress.
- The dashboard polls only its approved controls and playback fields. A displayed Sonos track title and artist can reveal what is playing in a room.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Page missing after install | Confirm the component and frontend files are present, review the setup log, and restart Home Assistant fully. |
| Access denied | Check the device's actual IPv4 or IPv6 source CIDR and the exact scheme, hostname, and port it opened. Check your proxy, VPN, and remote-access route. |
| Pairing fails | Use a direct connection to the configured HTTPS origin and a fresh code. Check the URL spelling, since a mistyped dashboard ID can also show the pairing screen. After several attempts, wait for the rate limit to clear. |
| Sonos controls are disabled | Check that the alias points to an entity from the Sonos integration, the speaker is available and standalone, and the entity advertises the required features. |
| Standard Sonos controls appear | Enable **Show Sonos Card** for the native Sonos player in the editor. If the card cannot load, the dashboard uses the standard controls. |
| Sidebar panel unavailable | Check that the component is loaded, sign in as an administrator on an allowed network using direct HTTPS and refresh the Home Assistant frontend. |
| Music search accounts are missing | Check the Music Assistant server version, Home Assistant connection, profile's single-player restriction and source permissions, then use **Refresh library accounts**. |
| No Spotify accounts appear | Check the Music Assistant source filter, user and player permissions, connection and user-list access. Ungroup the player and use **Refresh accounts**. |
| Shade missing or disabled | Confirm it is an Overkiz entity with an eligible original device class. Check the device's availability and supported actions. |
| Light brightness is missing | Check that `set_brightness` is configured and the light reports a brightness-capable color mode. |

## Uninstall

1. Delete any editor-created dashboards you no longer want to retain. Remove the Restricted Dashboard entry from **Settings → Devices & services**. For a YAML installation, remove the `restricted_dashboard` block from `configuration.yaml` and restart Home Assistant.
2. Remove **Restricted Dashboard** from HACS, or delete the manually installed `/config/custom_components/restricted_dashboard` directory. Restart Home Assistant after removing the files.
3. Remove any tablet shortcuts and dedicated network rules you created for the integration.

## Development

Run the integration tests in a separate Python 3.14 environment from the repository root.

```sh
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-test.txt
ruff check custom_components/restricted_dashboard tests
python -m pytest
```

The browser checks use Playwright CLI and simulated dashboard and admin responses. Run these commands from the repository root.

```sh
playwright-cli -s=restricted-dashboard-test open about:blank --browser=chrome
playwright-cli -s=restricted-dashboard-test run-code --filename tests/frontend-browser.cjs
playwright-cli -s=restricted-dashboard-test run-code --filename tests/editor-browser.cjs
playwright-cli -s=restricted-dashboard-test run-code --filename tests/sonos-card-browser.cjs
playwright-cli -s=restricted-dashboard-test run-code --filename tests/kids-browser.cjs
playwright-cli -s=restricted-dashboard-test close
```

GitHub Actions runs Ruff, pytest, hassfest, and HACS validation. [HACS validation](https://hacs.xyz/docs/publish/action/) · [Home Assistant hassfest](https://contributors.home-assistant.io/blog/2020/04/16/hassfest/)

The [MIT license](LICENSE) covers Restricted Dashboard's code, tests and documentation. The bundled [Sonos Card](https://github.com/punxaphil/custom-sonos-card/tree/v10.12.0) is distributed under Apache-2.0.
