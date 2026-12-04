<p align="center">
  <img src="docs/assets/banner.png" alt="Spawn Point" width="640">
</p>

<p align="center"><b>Turn a PC into a <a href="https://www.spawn.co/">Spawn</a> console.</b></p>

Spawn Point installs onto a computer, signs in by itself and opens Spawn full screen. You can play, browse and change settings with just a game controller. It updates itself over the internet.

> Spawn Point is a community console build powered by [Omarchy](https://omarchy.org/). It is not an official Spawn product.

## What you need

- A PC you can dedicate to it. **Installing erases its drive.**
- A USB stick of 8 GB or more. It gets erased too.
- A game controller. USB or Bluetooth Xbox-style controllers work best.
- Ethernet or Wi-Fi.

## 1. Make the USB stick

1. Download **`spawn-point.iso`** from the [latest release](https://github.com/HowieDuhzit/spawn-point/releases/latest).
2. Open [balenaEtcher](https://etcher.balena.io/) (Windows, macOS or Linux), choose the ISO, choose your USB stick, then click **Flash**.

## 2. Install

1. Plug the USB stick and the controller into the PC, then turn it on. Open the boot menu (usually **F12**, **F11**, **F8** or **Esc** as it starts) and pick the USB stick.
   - If it won't boot from USB, turn off **Secure Boot** in the PC's firmware settings.
2. Press **A** (or Enter) to start, then pick your **language**.
3. On Wi-Fi, choose your network and enter its password with the on-screen letters. On Ethernet this step is skipped.
4. Check the drive it names and confirm **Yes, install**.

It takes a few minutes. When it says **Reboot Now**, press **A** and remove the USB stick. The PC starts straight into Spawn, and every boot after that does the same.

## 3. Use it

| To… | Press |
|---|---|
| Open the console menu | **Guide** (Xbox) button, or hold **Select** and press **Start**. While a game has the controller, **hold** Guide. |
| Move, choose, go back in menus | **D-pad** or **left stick**, **A**, **B** |
| Use Spawn: point and click | **Left stick** moves the pointer, **A** clicks, **X** right-clicks, **right stick** scrolls |
| Type | **Y** opens the on-screen keyboard |
| Switch the controller between pointer, native and game controls | Click **both sticks** (L3 + R3), or "controller" in the menu |
| Cancel a Google sign-in | **Select** |
| Quick settings (volume, Wi-Fi, battery, updates) | **Hold Guide**. While a game has the controller, just **tap** Guide. |

The menu also has **Settings** for Wi-Fi, Bluetooth, audio, the controller, the display, sleep, your Spawn account, updates, and resetting the console.

### Native controls

Click both sticks once from the pointer to get **native controls**: you move around Spawn like a console menu.

| To… | Press |
|---|---|
| Move between games, buttons and links | **D-pad** or **left stick** |
| Open it, press it | **A** |
| Close a window, or go back | **B** |
| Search | **Y** |
| A screen up or down | **LB** / **RB** |
| Scroll | **Right stick**, or **RT** / **LT** |

Each kind of controller adds its own:

- **Xbox:** Elite paddles go back, search and page.
- **PlayStation (DualShock 4, DualSense):** ✕ presses, ○ goes back, △ searches. Swipe the **touchpad** to move, scroll with two fingers, click it to press. **Hold L2 and tilt** the controller to point at something. The light bar shows the mode: blue pointer, purple native, green game.
- **Switch (Pro Controller, Joy-Con):** Nintendo's way round, **A** presses and **B** goes back, X searches. **Hold ZL and tilt** to point. A single Joy-Con works too: SR presses, SL goes back.
- **Steam Controller and Steam Deck:** the left pad moves, the right pad scrolls like a trackball (flick it), the grips go back, search and page, **hold LT and tilt** to point, and quick access opens quick settings.

In a game, the game has the controller, and **Select** opens Spawn's own menu (home, people, settings). The console menu is still on **Guide**. Click both sticks again for plain game controls, and once more for the pointer.

Switch 2 controllers and the 2026 Steam Controller need a newer Linux kernel than the console has today. Until a system update brings one, the 2026 Steam Controller only works as its own built-in mouse and keyboard, and Switch 2 controllers may not work at all.

### Talk to Spawn

Turn on **Settings → Audio → voice prompts**, then say **"Hey Savi"** and describe what you want. Prefer a different wake word? Change **wake word** just below it: "hey savi", "hey spawn", "okay spawn", "hey computer" or "hey buddy". Spawn Point holds Spawn's talk button while you speak and lets go when you stop. Listening for "Hey Savi" happens entirely on the console and nothing is recorded or sent until you say it; after that, Spawn hears you exactly as if you had held its talk button. The microphone is only used for this while the setting is on. It needs a microphone (a USB mic, a headset, or one paired over Bluetooth).

### Spoken notices and menus

Under **Settings → Audio → speech**, turn on **spoken notices** to hear notices out loud (updates ready, a controller's battery running low, voice prompt problems), and **read menus aloud** to hear each menu item and its setting as you move. **Speaking voice** picks a male or female voice. The speech is made on the console by [tiny-voca](https://github.com/n4ze3m/tiny-voca); nothing is sent anywhere. While voice prompts are holding Spawn's talk button, the console stays quiet so Spawn only hears you.

## Updates

Spawn Point checks for updates every few hours: Spawn itself, Spawn Point and the system. When some are ready, a notice appears and the menu shows **install updates**. They also install by themselves on Sunday mornings. If the console fails to start after an update, it rolls itself back.

Settings → Updates has three switches under **automatic updates**:
- **auto download** (on): the background check downloads what it finds. Off, it only looks, and **install updates** downloads first.
- **auto install** (on): the Sunday-morning run installs. Off, updates install only from the menu.
- **auto restart** (off): on, the console restarts by itself after an install that needs it (system packages or Spawn Point). It doesn't restart after a failed install. A Spawn-only update never needs one.

Under **developer**, **update branch** switches Spawn Point between **main** (releases) and **dev** (test builds from the `dev` branch, which can break things). Switching checks the chosen branch straight away; **install updates** then moves the console to it, including back to an older main release.

## Troubleshooting

- **No picture or no Spawn window after install:** check the PC has a supported GPU (recent Intel, AMD or NVIDIA).
- **Controller does nothing:** plug it in with a USB cable, or pair it under Settings → Bluetooth.
- **Start over:** Settings → System → reset console returns it to how it was right after install.

## For developers

Building the ISO, the security model, internals and tests are in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md). Publishing updates is covered in [docs/notes/L-ota-updates.md](docs/notes/L-ota-updates.md).

<p align="center">
  <img src="docs/assets/logo.png" alt="Spawn Point logo" width="120">
</p>
