# Native Spawn/Google sign-in — 2026-12-01

The console menu now calls the account what it is: **Spawn account**. Its primary action opens Spawn's own `?auth=sign-in` sheet, the same link used by the native application's header. The desktop application's frontend owns OAuth/PKCE, its desktop handoff secret, account state and authentication. The OS does not collect Google passwords, exchange tokens or copy cookies between profiles.

## Fixed problems

- The old menu opened myaccount.google.com, which manages a Google account and does not sign Spawn in.
- The standalone `/login` page uses the web authentication layout. Opening it directly in the native app bypasses DesktopAppProvider and the native desktop handoff. The menu now opens the in-app auth sheet through `spawn://?auth=sign-in`.
- New releases run `spawn-desktop-bin`; the warm handoff check recognized only the legacy executable. Both known paths are accepted now. Failed warm handoffs produce an error and keep the browser open instead of silently queuing a link that an already-running service would never consume.
- UWSM activation does not reliably preserve per-launch environment markers. `/desktop-connect`, its return routes, authentication routes and the connection-check page always stay in the external browser, even without SPAWN_POINT_FROM_APP. This prevents a browser → app → browser loop and preserves the browser's PKCE state.
- The kiosk browser policy blocked Spawn's actual production auth broker. Only the observed `fbatattkftnlxclfnuew.supabase.co` host is added, not all Supabase domains. Google and Spawn origins remain scoped; arbitrary browsing, downloads and DevTools remain blocked.

## Experience

Settings → Spawn account → Sign in to Spawn opens the native sheet. Choose Google there. A centered browser pane opens over Spawn, with a native branded header and a visible Cancel button. On a controller, a Select tap cancels (it works with the on-screen keyboard up, and the Guide menu also shows "cancel sign-in" while the pane is open); Super+Backspace does the same from a keyboard. Cancelling closes the pane and returns to Spawn. Super+Escape remains the system menu; plain Escape belongs to the app. The existing on-screen keyboard appears for the Google input field and works through the normal Wayland input method.

The account page can resume an open sign-in window, cancel, open the official desktop-link connection check, retry, or deliberately forget browser sign-in. Sign out is confirmed twice, forgets this console's browser sign-in, and delegates Spawn logout to its native page. Clearing the sign-in browser is separate from factory reset and does not erase the native game/profile cache. No OS UI claims that receiving a callback means authentication succeeded; Spawn verifies the handoff and displays the real account.

`spawn-account status` returns flow phase, browser-open and native-process-running booleans only. The private runtime phase file contains no URLs, email addresses, tokens or handoff codes. Browser state stays in its private 0700 profile. Credentials remain with Google/Spawn. One existing Quickshell process supplies the menu and transient header; there is no second shell or embedded Google password form.

## Validation

- Seven pure account tests cover the new executable, auth-sheet entry, browser-only auth routes without environment markers, cancellation, deliberate browser clearing/logout, official help launch, and callback status without a false authenticated claim.
- Browser/link/layout and all existing build validation suites pass; actual Hyprland reload reports no errors and QML loads without type/reference errors.
- In the isolated VM, the menu opens Spawn's in-app auth sheet; Google reaches the real “Sign in — Google Accounts” credential page in the special-workspace pane with the native header and on-screen keyboard. No credentials were entered. Screenshot: `vm-desktop-spawn7/signin-google.png`.
- Super+Backspace was sent to the guest via QMP and closed the pane; status became cancelled and Spawn remained running. The live custom-protocol handler is also exercised with a non-authenticated `spawn://` return. Successful credential/2FA submission and the resulting authenticated session still require the owner; no completed Google login is claimed.

Reference: [Google's native-app OAuth guidance](https://developers.google.com/identity/protocols/oauth2/native-app) requires a real browser flow rather than collecting passwords inside a custom UI. Spawn's public frontend and verified 0.7.122 client supplied the actual routes and handoff behavior.
