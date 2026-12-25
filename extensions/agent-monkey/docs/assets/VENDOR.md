# Vendored Monkey Kit Documentation Assets

These static stylesheet and webfont files are vendored from the `altium-monkey`
Monkey Kit documentation theme so Agent Monkey remains fully self-contained when
copied out and built standalone.

## Included assets

- `altium-monkey-theme.css` — Amber phosphor dark and Light engineering paper
  color tokens (`--mk-*`).
- `altium-monkey-docs.css` — Monkey Kit layout, typography, syntax, card, and
  responsive documentation styles (trimmed to `.woff2` `@font-face` entries).
- `fonts/altium-monkey-stroke-fonts.css` and `fonts/*.woff2` — Altium Stroke
  Default, Sans, and Serif web fonts in Light (300), Regular (400), and Bold
  (700) weights.

## Refreshing

When the Monkey Kit theme updates, copy the CSS and `.woff2` files into this
directory, keep `@font-face` rules pointing to `.woff2` only, and run
`node docs/scripts/build-docs.mjs --check`.
