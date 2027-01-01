# Security

- Never commit `.env`, `data/`, tokens, API keys, `mapping.json`, or generated `.strm` files.
  They are covered by `.gitignore`; double-check `git status` before pushing.
- The play token embedded in `.strm` files grants playback. Treat a shared
  `JavStrm` folder like a shared password.
- Management endpoints (`/sync`, `/chain`, `/notify-download`, `/upload115`,
  `/cleanup-local`) accept private IPs only. Do not expose them through a
  public reverse proxy.
- 115 refresh tokens rotate on refresh. Keep a single owner refreshing a
  given authorization, and sync the newest copy before use elsewhere.
- Report issues via GitHub issues without including tokens, keys, or direct links.
