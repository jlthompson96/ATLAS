# Changing an API key or other credential on the Pi

Use this when a key changes: you regenerated it at the vendor, it leaked, a vendor app was recreated, or a value was stored wrong. For a stolen card, start with [theft.md](theft.md); it tells you what to revoke first and then sends you back here.

Never paste a key into a Claude session, a chat, a commit or a file in this repository. Type it only on the Pi, at the prompts below.

## How credentials work here (read once)

- Each service has its own encrypted credentials in `/var/lib/atlas/credentials/<service>/<name>.cred` (root, mode 600). The names are fixed by `contracts/services.md` §4 and by the service's unit (`LoadCredentialEncrypted=` lines).
- `systemd` decrypts them **when the service starts**. A new `.cred` file does nothing until you restart that service.
- `store-credential.sh` writes one credential. It **refuses to overwrite** an existing file and **refuses an empty secret**. To change a value you delete the old file on purpose, then store the new one.
- `provision-pi.sh` enables a service only when every credential it loads exists. If you delete a credential and don't store it again, the service fails at its next start.
- None of this needs the root overlay off. Credentials live on the data partition (`/var/lib/atlas`), which stays writable with the overlay on.

## Before you start

On the Pi, in your own SSH session or the `clude` tmux session (`tmux attach -t clude`; never `tmux new -s clude`, which says "duplicate session"):

```sh
sudo -v
S=~/atlas-deploy/provisioning/store-credential.sh
C=/var/lib/atlas/credentials
```

`~/atlas-deploy` is the copy of this repository's `deploy/` folder on the Pi. If it's missing, copy it from the Mac first (no secrets in it): `COPYFILE_DISABLE=1 scp -rq deploy atlas-pi:atlas-deploy`.

## The general recipe

Every rotation is these four steps. The sections below fill in the service, the name and the format.

```sh
# 1. Remove the old value (does nothing if there isn't one)
sudo rm -f $C/<service>/<name>.cred

# 2. Store the new one. With nothing piped in, it prompts and hides what you type:
sudo $S <service> <name>

# 3. Restart the service so it reads it
sudo systemctl restart <service>

# 4. Check it came up and logged no errors (logs never contain secrets)
systemctl is-active <service>
sudo journalctl -u <service> --since -5min --no-pager | tail -20
```

If you get step 2 wrong (empty, typo, wrong field), repeat steps 1–3. Nothing reads the bad value until the restart.

## Plain keys (one string)

Press Enter after pasting at the hidden prompt.

| Key | Service | Name | Where to get a new one |
|---|---|---|---|
| Hevy API key | `atlas-health` | `hevy-api-key` | Hevy's API settings (needs Hevy Pro). Regenerating it makes the old one stop working. |
| Twelve Data key | `atlas-market` | `twelvedata-api-key` | Twelve Data dashboard → API keys → regenerate. |
| Discord reader bot token | `atlas-discord` | `discord-reader-bot-token` | Discord Developer Portal → the reader application → Bot → Reset Token. |
| Discord poster bot token | `atlas-executor` | `discord-poster-bot-token` | Same, for the poster application. |
| LM Studio API token | `atlas-core` | `lmstudio-api-token` | LM Studio on the desktop → server settings → create a token, then delete the old one there ([core-link.md](core-link.md)). |

Example, Hevy:

```sh
sudo rm -f $C/atlas-health/hevy-api-key.cred
sudo $S atlas-health hevy-api-key          # paste the key at "secret for atlas-health/hevy-api-key:"
sudo systemctl restart atlas-health
```

Restarting `atlas-core` (for the LM Studio token) drops any conversation in progress and the six-turn chat window; memory on the Pi is kept.

## OAuth clients (JSON: `client_id` + `client_secret`)

These are one line of JSON: `{"client_id":"…","client_secret":"…"}`, both non-empty strings, no other keys needed. A malformed value isn't always reported: `atlas-health` then quietly treats the vendor as not set up. So let the shell build the JSON instead of typing quotes:

```sh
read -rsp 'client_id: ' ID; echo
read -rsp 'client_secret: ' SEC; echo
printf '{"client_id":"%s","client_secret":"%s"}' "$ID" "$SEC" | sudo $S <service> <name>
unset ID SEC
```

| Client | Service | Name | Where |
|---|---|---|---|
| Withings | `atlas-health` | `withings-oauth-client` | Withings developer dashboard → your app |
| Oura | `atlas-health` | `oura-oauth-client` | Oura developer portal → your app |
| Google (read) | `atlas-google` | `google-oauth-client` | Google Cloud console → APIs & Services → Credentials → the ATLAS OAuth client |
| Google (send) | `atlas-executor` | `google-oauth-client` | The same Google client: store it for **both** services |

Example, Withings:

```sh
sudo rm -f $C/atlas-health/withings-oauth-client.cred
read -rsp 'Withings client_id: ' ID; echo
read -rsp 'Withings client_secret: ' SEC; echo
printf '{"client_id":"%s","client_secret":"%s"}' "$ID" "$SEC" | sudo $S atlas-health withings-oauth-client
unset ID SEC
sudo systemctl restart atlas-health
```

**Only the secret changed** (same `client_id`): the stored refresh tokens normally keep working. Restart and check the log.

**A new app** (new `client_id`), or the vendor revoked access: the old refresh tokens belong to the old app and stop working. After storing the client and restarting, connect again from the HUD (next section).

### The callback address (redirect URI)

After you approve on the vendor's consent page, the browser goes to the app's callback address with a one-time `code` in it. You copy that address into the HUD. The page itself doesn't have to load.

Use one `https://` address on a host you control for **both** Withings and Oura: your own domain or your own GitHub Pages site, for example `https://<you>.github.io/atlas-callback`. Register it in both apps and store it as `redirect_uri` in both client JSONs. ATLAS tells the two apart by `state`, so they can share it.

- Withings refuses `localhost` and IP addresses as callbacks, so ATLAS's built-in default `http://127.0.0.1:8766/health/callback` always fails there with `redirect_uri_mismatch`.
- The page can be a 404. It must keep `?code=…&state=…` in the address bar: no redirect that drops the query. Withings may refuse to save a host that doesn't answer.
- Don't use someone else's host: the one-time code is sent to it.

Store each client with the address (run once with `V=withings`, once with `V=oura`):

```sh
V=withings   # then again with V=oura
sudo rm -f $C/atlas-health/$V-oauth-client.cred
read -rsp "$V client_id: " ID; echo
read -rsp "$V client_secret: " SEC; echo
read -rp "$V callback URL (exactly as registered): " CB
printf '{"client_id":"%s","client_secret":"%s","redirect_uri":"%s"}' "$ID" "$SEC" "$CB" | sudo $S atlas-health $V-oauth-client
unset ID SEC CB
sudo systemctl restart atlas-health
```

The address must match what the vendor's dashboard shows character for character (scheme, host, path, trailing slash). If it isn't an absolute `http(s)` URL, atlas-health logs `<vendor>-oauth-client: redirect_uri ignored` and falls back to the `127.0.0.1` default. A client JSON with no `redirect_uri` also uses that default.

## Refresh tokens: use Reconnect in the HUD, not the shell

Withings, Oura and Google read access get their refresh tokens from a consent page, not from a key you copy. To renew one, use the HUD on a paired remote device:

- **Withings / Oura:** Settings → **Reconnect Withings…** / **Reconnect Oura…**. Open the consent page from the dialog, approve, copy the address the browser lands on (the callback above, ending in `?code=…&state=…`; it may not load, which is expected), paste it into the dialog, enter your PIN, Finish.
- **Google (read):** the HUD's **Reconnect** for Google works the same way ([google-dev.md](google-dev.md)).

A HUD reconnect writes the new token into the service's own state directory (`/var/lib/atlas/health/withings-refresh-token.txt`, `…/oura-refresh-token.txt`, `/var/lib/atlas/google/google-read-grant.json`). The service uses that copy in preference to the `.cred` seed, so you don't need to touch `withings-refresh-token`, `oura-refresh-token` or `google-read-refresh-token` again.

Those three `.cred` files still have to **exist**, or the unit won't start. If you ever delete one, store a placeholder:

```sh
printf '%s' pending-hud-reauth | sudo $S atlas-health withings-refresh-token
```

**Google send** (`google-send-refresh-token`, `atlas-executor`) has no HUD reconnect. It isn't stored on the Pi yet (forward-ops guide step D2). [phase6-dev.md](phase6-dev.md) covers getting a `gmail.send` grant on the Mac. Once it lives on the Pi, a new grant goes in with the general recipe, followed by a restart of `atlas-executor`.

## Check a credential without showing it

This decrypts a credential and prints only its length, or for JSON only whether the two fields are present. Run it as root on the Pi; it never prints the value.

```sh
n=hevy-api-key; s=atlas-health     # change both
sudo systemd-creds decrypt --name="$n" $C/$s/$n.cred - | wc -c
```

For an OAuth client:

```sh
n=withings-oauth-client; s=atlas-health
sudo systemd-creds decrypt --name="$n" $C/$s/$n.cred - | python3 -I -c '
import json, sys
d = json.load(sys.stdin)
print("client_id:", len(d.get("client_id") or ""), "chars;", "client_secret:", len(d.get("client_secret") or ""), "chars")'
```

A length of `0` means the value went in empty: repeat the recipe. `sudo ls -l` doesn't tell you this; an encrypted empty secret is still a few hundred bytes.

## Keys ATLAS makes itself

These aren't from a vendor. Each has its own script and its own consequences, so don't use the general recipe for them:

| What | How | Runbook |
|---|---|---|
| Approval PIN (`stepup-pin-hash`) | `gen-ui-pin.sh --change` at the Pi's own screen, or the no-screen recipe | [ui-on-pi.md](ui-on-pi.md#changing-the-pin-without-a-screen) |
| TLS certificate (`tls-key`) | `gen-ui-keys.sh --renew-tls`; every device trusts the new CA once | [ui-on-pi.md](ui-on-pi.md) |
| Device-token key | Delete it, rerun `gen-ui-keys.sh --renew-tls`; every device pairs again | [ui-on-pi.md](ui-on-pi.md) |
| Approval-signing key | Delete it, rerun `gen-core-keys.sh` | [ui-on-pi.md](ui-on-pi.md) |
| Audit keys | `gen-audit-keys.sh`; affects verification of existing segments | [provisioning.md](provisioning.md), [audit.md](audit.md) |
| Backup repository password | `gen-backup-key.sh`; keep the paper copy in step | [backup.md](backup.md) |

## After any change

- `systemctl --failed` is empty and the service is `active`.
- The HUD shows the integration working (panel updates, or a reply that uses it).
- The journal for that service shows no new errors. A key never appears in it; if one ever does, rotate it again and report it as a bug.
- If you typed a key on a command line by mistake (not at a prompt), it is in `~/.bash_history`. Remove that line (`history -d <n>`, then `history -w`) and rotate the key, since it was written to the card.
