# Typography — Wallpaper App window

## Pairing

The reference for this pairing is landonorris.com, whose headings use
**Brier Bold** (a sophisticated serif display face with humanist
letterforms and delicate broken crossbars) over **Mona Sans** body
text. Brier is a paid commercial typeface (Type Department, from
£22.50) and the user could not obtain the file, so it is **not** used,
copied, or cloned here. Instead:

- **Display: Zodiak Bold (700)** — hero title, card headings, stat
  numbers. The closest legal free match to Brier's character found on
  Fontshare (evaluated against Boska, Sentient, Gambetta, Erode and
  Melodrama in a rendered specimen): a refined, high-contrast display
  serif with sharp, delicate edges and a contemporary editorial feel,
  where the other candidates were either too Didone-thin (Boska,
  Melodrama) or too sturdy/old-style (Sentient, Gambetta, Erode).
  It lacks Brier's broken-crossbar detail, but keeps the same
  sophisticated serif-over-sans hierarchy.
- **Body: Mona Sans Variable** (weight 200–900, width 75–125%) —
  body text, buttons, inputs, labels, brand wordmark. This is the
  exact body face landonorris.com uses, and it is free (OFL 1.1).
  Buttons and the wordmark use the slightly condensed width
  (`font-stretch: 86–88%`) at heavy weights, mirroring that site.

The contrast is intentional: Zodiak appears only where type is the
visual event (titles, numbers); everything the user reads or clicks
is Mona Sans. Fallback stacks if a font file is missing:
display `Georgia, "Times New Roman", serif`,
body `"Segoe UI", system-ui, sans-serif`.

## Files (bundled locally, offline-safe)

`ui/fonts/` contains only what is used, unmodified:

- `zodiak-700.woff2` (≈22 KB) — official woff2 from Fontshare
  (api.fontshare.com, fetched 19 Dec 2026)
- `mona-sans-variable.woff2` (≈96 KB) — Mona Sans variable font
  (latin, width + weight axes), via Fontsource

Total ≈ 118 KB. Loaded with `@font-face` + `font-display: swap` in
`ui/index.html`; no network is needed to render the window.

## Licence

Zodiak is an Indian Type Foundry font under the ITF Free Font
License (Fontshare): free for personal and commercial use,
self-hosting with `@font-face` and embedding in desktop
applications are permitted; the font files must not be modified,
subset, or redistributed on their own. Licence:
https://www.fontshare.com/licenses/fs-1-1

Mona Sans is GitHub's typeface under the SIL Open Font License 1.1:
free to use, embed, and redistribute with the licence. Source:
https://github.com/github/mona-sans

Brier remains a paid font; if the user later buys/provides Brier
Bold, it can replace Zodiak in the `--font-display` stack.

## Type scale (CSS tokens in ui/index.html)

| Token | Size | Use |
|---|---|---|
| `--fs-display` | `clamp(34px, 4.4vw, 52px)` | Hero title (Zodiak 700) |
| `--fs-h2` | `clamp(18px, 1.9vw, 22px)` | Card headings (Zodiak 700) |
| `--fs-body` | `clamp(13px, 1.25vw, 14.5px)` | Body, buttons, inputs (Mona Sans 500–700, condensed on buttons) |
| `--fs-small` | `12px` | Notes, hints, chips (Mona Sans 500–600) |
| `--fs-label` | `10.5px`, uppercase, `letter-spacing: .18em` | Field labels, eyebrows (Mona Sans 700) |

Stat numbers use Zodiak 700 at 21 px so the display face carries
the data hierarchy too. Line-height is 1.02 for the hero title and
normal (~1.45 in notes) for body text.
