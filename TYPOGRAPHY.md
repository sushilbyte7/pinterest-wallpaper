# Typography — Wallpaper App window

## Pairing

The reference for this pairing is **synchronized.studio** (asked for
20 Dec 2026). Its live CSS uses obfuscated family names
(`Font-A/B/C/E`); the font files' own name tables identify them as:

- **RL Unno** (Regular Lines, Jozef Ondrik & Matej Vojtuš) — big
  headlines. A condensed, high-contrast display face with elegant
  organic details. **Paid commercial font** (trial file on the site).
- **Founders Grotesk Regular + Light** (Klim Type Foundry, Kris
  Sowersby) — body text and headings. **Paid** (Klim licences start
  around US$60 per style, one-off).
- **Domaine Display Condensed** (Klim) — accent display. **Paid**
  (test font file on the site; Klim test fonts are internal-use
  only).

None of those files are used, copied, or cloned here. Instead, the
closest legal free matches, chosen from a rendered specimen against
the originals:

- **Display: Boska Bold (700)** — hero title, card headings, stat
  numbers. Fontshare's condensed high-contrast display serif; in the
  specimen it sat closest to RL Unno's tall, sharp, editorial
  character (Melodrama was wider and softer). It lacks RL Unno's
  organic ink-trap details, but keeps the same hierarchy.
- **Body: Switzer Variable** (weight 100–900) — body text, buttons,
  inputs, labels, brand wordmark. A clean grotesque in the same
  early-20th-century spirit as Founders Grotesk, slightly wider in
  proportion.

The contrast is intentional: Boska appears only where type is the
visual event (titles, numbers); everything the user reads or clicks
is Switzer. Fallback stacks if a font file is missing:
display `Georgia, "Times New Roman", serif`,
body `"Segoe UI", system-ui, sans-serif`.

(Previous pairing, 19 Dec 2026: Zodiak Bold + Mona Sans, matched to
landonorris.com's paid Brier Bold. Replaced at the user's request for
the synchronized.studio look. If he later buys/provides licensed
RL Unno / Founders Grotesk files, they can drop into the
`--font-display` / `--font-body` stacks in `ui/index.html`.)

## Files (bundled locally, offline-safe)

`ui/fonts/` contains only what is used, unmodified:

- `boska-700.woff2` (≈30 KB) — official woff2 from Fontshare
  (api.fontshare.com, fetched 20 Dec 2026)
- `switzer-variable.woff2` (≈43 KB) — Switzer variable font
  (weight axis), official woff2 from Fontshare (fetched 20 Dec 2026)

Total ≈ 73 KB. Loaded with `@font-face` + `font-display: swap` in
`ui/index.html`; no network is needed to render the window.

## Licence

Boska and Switzer are Indian Type Foundry fonts under the ITF Free
Font License (Fontshare): free for personal and commercial use,
self-hosting with `@font-face` and embedding in desktop
applications are permitted; the font files must not be modified,
subset, or redistributed on their own. Licence:
https://www.fontshare.com/licenses/fs-1-1

RL Unno, Founders Grotesk and Domaine Display remain paid fonts.

## Type scale (CSS tokens in ui/index.html)

| Token | Size | Use |
|---|---|---|
| `--fs-display` | `clamp(34px, 4.4vw, 52px)` | Hero title (Boska 700) |
| `--fs-h2` | `clamp(18px, 1.9vw, 22px)` | Card headings (Boska 700) |
| `--fs-body` | `clamp(13px, 1.25vw, 14.5px)` | Body, buttons, inputs (Switzer 500–700) |
| `--fs-small` | `12px` | Notes, hints, chips (Switzer 500–600) |
| `--fs-label` | `10.5px`, uppercase, `letter-spacing: .18em` | Field labels, eyebrows (Switzer 700) |

Stat numbers use Boska 700 at 21 px so the display face carries
the data hierarchy too. Line-height is 1.02 for the hero title and
normal (~1.45 in notes) for body text.
