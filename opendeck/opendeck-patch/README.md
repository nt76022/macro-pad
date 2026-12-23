# Patched OpenDeck: right-click → Set colour

Stock OpenDeck 2.14.3 only shows **Edit / Copy / Delete** when you right-click
a key. This patch adds **Set colour** to that menu so each button can be
colour-coded for the Pico RGB Keypad LEDs:

- Preset swatches + a custom colour picker + **Automatic colour**.
- Writes the key's action `background_colour` (all states) through OpenDeck's
  own `set_state` command, so it is saved in the profile just like the
  background picker in the Edit dialog.
- The `com.herdr.pico.sdPlugin` plugin reads that field and drives the LED with
  it. **Automatic colour** resets it to `#000000`, which makes the plugin fall
  back to the rendered image colour / stable per-action colour.

## Installed build

The patched app is installed as a **user Flatpak** with the same app ID
`me.amankhanna.opendeck`. It shadows the system Flathub install, shares the
same config dir (`~/.var/app/me.amankhanna.opendeck`) — profiles, plugins and
settings are unchanged.

To go back to stock OpenDeck:

```bash
flatpak uninstall --user me.amankhanna.opendeck
```

## Files

- `opendeck-ui.patch` — `Key.svelte` context-menu colour picker + English
  strings (`translations/en.json`).
- `build.rs.patch` — skips the Deno-built starterpack plugin during
  `cargo build`; the existing prebuilt starterpack from the stock Flatpak is
  installed instead.
- `local.yaml` — flatpak-builder manifest (GNOME 50 SDK, Rust extension,
  vendored crates, no network during cargo).
- `opendeck.desktop` — desktop entry used by the manifest.

## Rebuild

Requires `org.flatpak.Builder`, `org.gnome.Sdk//50`,
`org.freedesktop.Sdk.Extension.rust-stable//25.08`, `npm`, and the Flathub
`shared-modules` submodule. The build source is assembled from upstream
OpenDeck v2.14.3 (commit `285ff45`) with `opendeck-ui.patch` and
`build.rs.patch` applied, frontend built with `npm install && npm run build`,
and `cargo vendor` for offline crates. See the local build tree at
`~/.cache/opendeck-build/` (kept for reference).
