# Restricted Dashboard for Home Assistant

Give a child or guest a room dashboard for selected lights, Sonos players, and scripts. The dashboard opens in a regular browser without a Home Assistant account. It runs inside Home Assistant Core with English and German controls, and it serves its assets locally.

Restricted Dashboard targets Home Assistant Core **2026.12.1**, including Home Assistant OS and Green. Verification used that Core release, simulated devices, and a headless browser. [Core 2026.12.1](https://github.com/home-assistant/core/releases/tag/2026.12.1)

## Install

### HACS custom repository

1. In Home Assistant, open **HACS → ⋮ → Custom repositories**.
2. Paste `https://github.com/alexkowa/restricted-dashboard`, choose **Integration**, and select **Add**.
3. Open **Restricted Dashboard** in HACS and select **Download**.
4. Add the configuration below and restart Home Assistant. [HACS custom repositories](https://hacs.xyz/docs/faq/custom_repositories/)

### Manual installation

Copy the entire `custom_components/restricted_dashboard` directory to `/config/custom_components/restricted_dashboard` on Home Assistant OS. The destination must contain `manifest.json` and the `frontend/` directory. Add the configuration below and restart Home Assistant. [Accessing the Home Assistant configuration directory](https://www.home-assistant.io/docs/configuration/#to-find-the-configuration-directory)

## Configure

Add one `restricted_dashboard` block to `configuration.yaml`. Replace each example subnet, hostname, and entity ID. `allowed_networks` contains the source CIDRs of the actual dashboard clients. `allowed_origins` contains exact browser origins, with scheme and a non-default port if used. Leave off the trailing slash. Check entity IDs under **Settings → Tools → States**. [Home Assistant tools](https://www.home-assistant.io/docs/tools/dev-tools/)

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

After edits, use **Settings → Tools → YAML → Check configuration**, then do a full Home Assistant restart. Check **Settings → System → Logs** for a setup error. Invalid configuration disables the integration. A full restart applies changes to target permissions, allowed networks, origins, and access modes. [Validating and applying Home Assistant YAML](https://www.home-assistant.io/docs/configuration/#validating-the-configuration)

## Pair and revoke access

For `paired` dashboards, an administrator generates a one-time code from a terminal on an allowed network. Sign in to Home Assistant as an administrator and create an access token under **User profile → Security → Long-lived access tokens**. Use the token only in the administrator's terminal, and delete it from the profile when administration is done. [Home Assistant access tokens](https://www.home-assistant.io/docs/authentication/)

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
- Playback and favorites require Core and the device to confirm that the Sonos speaker is standalone. The dashboard hides the current title and artist when Core cannot confirm standalone playback. A group can still change between the check and device execution, and bonded stereo or home theater hardware can act as one logical speaker. Keep exposed speakers out of shared groups. [Core Sonos media player](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/sonos/media_player.py)
- Volume changes target the individual logical Sonos speaker. `max_volume` caps dashboard volume requests. Use the native Sonos volume limit to apply a device-wide cap. Other Sonos controllers and scripts can change the volume independently of this dashboard. [Sonos volume limit](https://support.sonos.com/en-us/article/setting-a-volume-limit-on-sonos-products)
- The dashboard polls only its approved controls and playback fields. A displayed Sonos track title and artist can reveal what is playing in a room.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Page missing after install | Confirm the component and frontend files are present, review the setup log, and restart Home Assistant fully. |
| Access denied | Check the device's actual IPv4 or IPv6 source CIDR and the exact scheme, hostname, and port it opened. Check your proxy, VPN, and remote-access route. |
| Pairing fails | Use a direct connection to the configured HTTPS origin and a fresh code. Check the URL spelling, since a mistyped dashboard ID can also show the pairing screen. After several attempts, wait for the rate limit to clear. |
| Sonos controls are disabled | Check that the alias points to an entity from the Sonos integration, the speaker is available and standalone, and the entity advertises the required features. |
| Light brightness is missing | Check that `set_brightness` is configured and the light reports a brightness-capable color mode. |

## Uninstall

1. Remove the `restricted_dashboard` block from `configuration.yaml` and restart Home Assistant to close the dashboard routes.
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

The browser smoke test uses Playwright CLI and simulated dashboard responses. Run these commands from the repository root.

```sh
playwright-cli -s=restricted-dashboard-test open about:blank --browser=chrome
playwright-cli -s=restricted-dashboard-test run-code --filename tests/frontend-browser.cjs
playwright-cli -s=restricted-dashboard-test close
```

GitHub Actions runs Ruff, pytest, hassfest, and HACS validation. [HACS validation](https://hacs.xyz/docs/publish/action/) · [Home Assistant hassfest](https://contributors.home-assistant.io/blog/2020/04/16/hassfest/)

The [MIT license](LICENSE) covers Restricted Dashboard and its tests and documentation.
