# Caution

- This project is unofficial and not affiliated with the upstream site.
- The site serves adult material. Use the API only where that is lawful for
  you. Never use it for private or non-consensual content.
- Respect the upstream site's rules and local law. The API only links to media
  the site publishes; it gives no right to copy, share or redistribute that
  content.
- Keep API keys private. Prefer `X-API-Key` over query-string keys, because
  URLs can land in logs and browser history. Use HTTPS when the service is
  reachable beyond localhost.
- Keep `.env` and the SQLite file private; the database holds managed key
  digests, favorites and playlists.
- Signed stream links expire quickly and may be tied to the server's IP. Do
  not store or share them.
- An outbound proxy must be permitted by your provider and by the upstream
  site's rules.
- The software comes with no warranty.
