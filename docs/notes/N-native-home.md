# Native home screen (dev branch)

The console draws Spawn's games itself, as a TV-style home screen in the Spawn Point shell, instead of showing spawn.co's web page for browsing. Spawn stays the engine: picking a game shows that game's page in Spawn, which runs it. B on the home screen leaves for Spawn's own website, which keeps every feature the home screen doesn't have yet. The home screen is the first thing shown after start; the menu (Guide) and the quick panel have a **home** row.

Branch: `dev` only. Consoles reach it through Settings → Updates → developer → update branch → dev (1.0.14 and later).

## Where the data comes from (mapped 2026-12-04, spawn.co build 92a52034)

Signed-out headless Chromium on www.spawn.co, recording every fetch, plus the site's scripts; then confirmed inside real Spawn 0.7.122 through the bridge.

| What | Request | Notes |
|---|---|---|
| Home shelves | `GET /api/discovery/home/rows?surface=desktop` | `rows[] {key, kind, label, door, cards[] {game, playing, shelf}}`; 6 shelves (staff picks, for you, playing now, top, updated today, new) |
| Top / new | `GET /api/discovery/tab?filter=top\|new&offset=N&surface=desktop` | `view {headerLabel, headerMeta, cards[] {game}, nextOffset}` |
| Players now | `GET /api/games/live?ids=<app ids>` | `counts {app_id: n}`, `peopleNow` |
| Search | `GET /api/search?q=…&surface=desktop`; genres `GET /api/search/rest` | not used yet |
| A game | `game.games {name, adventure_name, description}`, `game.profiles.username`, `game.box_copy {headline, blurb}`, `game.custom_thumbnail_url` (WebP box art), `genre_tags`, `play_count`, `like_count` | page: `/@<username>/<adventure_name>` |
| Recently played | `GET /api/social/me` → `recent[] {appId, name, coverUrl}` | no page address in it; 401 before the profile has a session. Not used yet |
| Library (liked) | server-rendered (`/library` RSC), no JSON API | linked, not drawn |

These are Spawn's own, undocumented endpoints. They can change with any spawn.co deploy, so every failure shows "spawn's games aren't loading" with A to retry and B for the website.

## The bridge: `spawn-pad/data.js`

Loaded by `spawn-pad/main.js` inside Spawn's main process (the same hook as native controller mode). It serves `$XDG_RUNTIME_DIR/spawn-point/spawn-data.sock`, created 0600 under umask, one request per line:
- `get ID PATH` → `ID STATUS JSON`. GET only, PATH under `/api/discovery/`, `/api/search`, `/api/games/live`, `/api/social/me`, `/api/boxes` or `/api/version`, no `..` or `//`, through `session.defaultSession.fetch`. Spawn's cookies are attached inside Spawn and never leave it; the shell sees only the JSON. Anything else answers `ID 0 null`.
- `open ID PATH` → `ID ok|error`. A www.spawn.co page (not `/api/`), moved with the page's own Next.js router (`window.next.router.push`, no reload), else `loadURL`.

Checked against real Spawn 0.7.122 (scratch copy, scratch home, headless): socket 0600; home rows 200 with six shelves; a disallowed path refused; `open /@117/paper-falls` routed in place and the game frame loaded.

## The screen (shell.qml)

- A full-screen layer-shell window on the Top layer (the menu, keyboard and toasts stay above it), keyboard focus while shown.
- Tabs home / top / new; the chosen game's name, maker, genres, players now, headline and blurb; shelves of box art below. The "more" shelf links to Spawn's library, search and maker pages, and to the website itself.
- Controller: the broker treats the home screen like the menu (`isOpen` / `input` over the `console` IPC), so the pad is grabbed while it shows and goes back to Spawn when a game opens. Up from the first shelf reaches the tabs; left/right there switches tab.
- Box art is WebP. The ISO now ships `qt6-imageformats`; a console updated over the air without it shows titles on plain tiles.

## Tests

- `tests/pad_test.py`: data.js under node with a fake Electron: socket mode, allowed and refused paths, traversal, non-JSON, malformed lines, one line per answer, `open` by router and by load, out-of-order answers paired by ID.
- `tests/menu_smoke.py`: the home screen against a fake bridge socket: shelves (unusable cards and empty shelves dropped), moving, opening a game, the menu and quick panel rows, the tabs, the error state, B to leave.

## Next

Search with the on-screen keyboard; recently played (needs a page address per app id); paging top/new past the first page; a library from the server-rendered page or a JSON source if Spawn has one.
