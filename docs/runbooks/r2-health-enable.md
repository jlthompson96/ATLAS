# Runbook: R2 enable atlas-mcp + atlas-health

Owner ops after the Forward Roadmap code is released. **Full walkthrough:** [forward-ops-guide.md](forward-ops-guide.md) Part C. Never paste API keys into a chat or commit them.

## 1. Provision (overlay off)

```sh
sudo /var/lib/atlas/current/deploy/provisioning/provision-pi.sh
# creates atlas-mcp / atlas-health users, installs units, nftables 3137/3138
```

Ensure `/etc/atlas/weather.json` exists (lat/lon rounded per PLAN). Example shape only:

```json
{"latitude": 40.7, "longitude": -74.0, "timezone": "America/New_York"}
```

## 2. Store credentials (stdin only)

```sh
# Hevy personal API key (plain string)
printf '%s' 'YOUR_KEY' | sudo store-credential.sh atlas-health hevy-api-key

# Withings / Oura OAuth clients (JSON)
printf '%s' '{"client_id":"...","client_secret":"..."}' | sudo store-credential.sh atlas-health withings-oauth-client
printf '%s' '{"client_id":"...","client_secret":"..."}' | sudo store-credential.sh atlas-health oura-oauth-client
```

Register redirect URI `http://127.0.0.1:8766/health/callback` in each vendor console. Then use HUD **Settings → Reconnect Withings / Oura** (PIN + paste) to obtain refresh tokens. Optional seed:

```sh
printf '%s' 'REFRESH_TOKEN' | sudo store-credential.sh atlas-health withings-refresh-token
printf '%s' 'REFRESH_TOKEN' | sudo store-credential.sh atlas-health oura-refresh-token
```

## 3. Enable + ship

`services.conf` already lists `atlas-mcp` / `atlas-health` as `yes`. After provision and a release that includes those units:

```sh
sudo systemctl enable --now atlas-mcp.socket atlas-mcp.service
sudo systemctl enable --now atlas-health.socket atlas-health.service
systemctl is-active atlas-mcp atlas-health
```

## 4. Verify

- Chat: weather, search enqueue, `get_hevy` / `get_withings` / `get_oura`.
- `journalctl -u atlas-health -u atlas-mcp -n 50` — no secrets.
- HUD Settings → Reconnect Withings/Oura for renewals.

## Done when

Both units active; three health tools + weather/search work; no secrets in logs.
