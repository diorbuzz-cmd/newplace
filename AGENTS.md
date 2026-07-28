# Public contributor and agent rules

This public repository contains the portable, preview-only version of the Naver Place News workspace.

## Safety boundaries

- Do not commit `.env`, tokens, cookies, passwords, browser profiles, raw `.har` captures, local SQLite databases, screenshots, or files under `var/`.
- Do not add code that logs in to Naver, replays private endpoints, publishes externally, or stores credentials without a separate reviewed policy and explicit operator approval.
- Default behavior must remain local-loopback and preview-only. Treat `VERIFIED` in local dry-run flows as local artifact verification, not proof of a real Naver publication.
- If a local operator creates `var/registered-public-place-api-template.json`, keep it local and ignored unless it has been independently reviewed for public release.

## Development workflow

- Inspect existing code and tests before editing.
- Add or update tests for behavior changes.
- Run `PYTHONPATH=src python -m unittest discover -s tests -v` and `PYTHONPATH=src python -m compileall -q src tests` before claiming completion.
- Keep generated runtime outputs out of Git.
