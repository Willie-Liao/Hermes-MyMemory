# MyMemory weekly UI

Human review UI for weekly staging. Optional. The provider works without it.

```bash
npm install
npm run dev
```

Or run `/weekly ui` from Hermes chat after MyMemory is enabled. Do not commit `.env` or live staging files.

## Sharing from the Mac mini

`/weekly ui` prefers the existing Cloudflare Quick Tunnel link. If Cloudflare is unavailable, it reads the Mac mini's Tailscale app status and returns its MagicDNS hostname on port 3000 (or its tailnet IPv4 address if MagicDNS is absent). Both the mini and the device opening that fallback link must be connected to the same tailnet. The existing server listens on `0.0.0.0:3000`, so local-interface access is not disabled by this fallback.

Keep Tailscale running on the mini for the fallback. `WEEKLY_UI_TAILSCALE_URL` can override the automatic tailnet endpoint when necessary; `WEEKLY_UI_URL` remains the explicit static share-URL override. The existing Cloudflare link is a bearer link: anyone who obtains it can use the UI. No application sign-in is added.

Stopping or idling out the UI still stops its tracked Cloudflare tunnel. The Tailscale fallback is a direct tailnet connection to the same server and does not create a separate public tunnel.
