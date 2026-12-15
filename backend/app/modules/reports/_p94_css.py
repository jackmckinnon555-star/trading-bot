"""P.94 — the print-first report stylesheet.

The old sheet was a screen UI in a file: iOS-blue rules, 10px radii,
card shadows. These reports are read on screen AND printed to PDF, and
the printed copy is the one that gets filed, so the sheet is now
ink-on-paper first:

  * a serif display face for headings and a mono tabular face for every
    number, so columns align and a figure never reflows;
  * hairline rules instead of rounded cards — a card border costs ink and
    says nothing;
  * real ``@media print`` control: page-break rules so a section never
    splits across a page mid-table, and charts that keep their ink on
    white;
  * the dark-mode block is kept for on-screen reading, but the light
    (paper) rendering is the canonical one.

Self-containment is unchanged and non-negotiable: system font stacks
only, no ``@import``, no ``url()``, no external anything.
"""
from __future__ import annotations

CSS = """
:root { color-scheme: light dark; }
* { box-sizing: border-box; }
body { font: 15px/1.6 Georgia, "Iowan Old Style", "Times New Roman", serif;
       margin: 0; background: #f4f2ec; color: #1b1a17; }
.wrap { max-width: 940px; margin: 0 auto; padding: 36px 28px 72px;
        background: #fffdf8; border-left: 1px solid #e0dbcf;
        border-right: 1px solid #e0dbcf; }

header { border-bottom: 3px double #1b1a17; padding-bottom: 14px;
         margin-bottom: 22px; }
h1 { font-size: 27px; margin: 0 0 4px; letter-spacing: -0.01em; font-weight: 700; }
.sub { color: #6a6459; font-size: 13px; font-family: ui-monospace, "Consolas", monospace;
       letter-spacing: .04em; }

/* Numbers are the product: one tabular mono face everywhere. */
.kpi .val, table td, table th, .mono, .chart text {
  font-family: ui-monospace, "IBM Plex Mono", "Consolas", "Menlo", monospace;
  font-variant-numeric: tabular-nums;
}

.kpis { display: flex; flex-wrap: wrap; gap: 0; margin: 18px 0 24px;
        border-top: 1px solid #d8d2c4; border-bottom: 1px solid #d8d2c4; }
.kpi { padding: 10px 20px 10px 0; min-width: 132px; flex: 0 0 auto;
       border-right: 1px solid #e6e1d5; margin: 8px 20px 8px 0; }
.kpi:last-child { border-right: none; }
.kpi .label { font-size: 10px; letter-spacing: .12em; text-transform: uppercase;
              color: #857e70; font-family: ui-monospace, "Consolas", monospace; }
.kpi .val { font-size: 21px; font-weight: 700; margin-top: 3px; letter-spacing: -0.01em; }
.pos { color: #0a6e3d; } .neg { color: #a3242a; }

table { width: 100%; border-collapse: collapse; margin: 12px 0 20px;
        font-size: 12.5px; }
th, td { padding: 6px 10px; text-align: right;
         border-bottom: 1px solid #ece7db; }
th:first-child, td:first-child { text-align: left; font-family: Georgia, serif; }
thead th { border-bottom: 1.5px solid #1b1a17; font-size: 10px;
           letter-spacing: .1em; text-transform: uppercase; color: #6a6459;
           font-weight: 600; }
tbody tr:last-child td { border-bottom: 1px solid #d8d2c4; }

.narrative { border-left: 3px solid #1b1a17; padding: 4px 0 4px 18px;
             margin: 20px 0 24px; }
.narrative p { margin: 0 0 11px; } .narrative p:last-child { margin-bottom: 0; }
.muted { color: #857e70; }

h2.sect { font-size: 13px; margin: 30px 0 2px; letter-spacing: .1em;
          text-transform: uppercase; font-family: ui-monospace, "Consolas", monospace;
          color: #1b1a17; border-bottom: 1px solid #d8d2c4; padding-bottom: 4px; }

.chart { margin: 10px 0 18px; }
.chart svg { display: block; }

.tradecard { border-top: 1px solid #ece7db; padding: 10px 0; margin: 0; }
.tradecard .tc-head { font-weight: 700; }
.tradecard .tc-body { margin-top: 4px; font-size: 13px; color: #55503f; }

.note { font-size: 12px; color: #6a6459; font-style: italic; margin: 6px 0 14px; }
.badge { font-family: ui-monospace, "Consolas", monospace; font-size: 10px;
         letter-spacing: .08em; text-transform: uppercase; padding: 1px 6px;
         border: 1px solid #b9b1a0; border-radius: 2px; color: #55503f; }
.badge.warn { border-color: #a3242a; color: #a3242a; }

footer { margin-top: 40px; padding-top: 14px; border-top: 1px solid #d8d2c4;
         font-size: 11.5px; color: #857e70; }

/* ── printed copy ─────────────────────────────────────────────────── */
@media print {
  body { background: #fff; color: #000; font-size: 10.5pt; }
  .wrap { max-width: none; padding: 0; border: none; background: #fff; }
  h2.sect { page-break-after: avoid; break-after: avoid; }
  table, .chart, .tradecard, .narrative { page-break-inside: avoid;
                                          break-inside: avoid; }
  thead { display: table-header-group; }
  tfoot { display: table-footer-group; }
  .kpis { border-color: #000; }
  footer { page-break-before: avoid; }
  a { text-decoration: none; color: inherit; }
}

/* ── on-screen dark reading ───────────────────────────────────────── */
@media (prefers-color-scheme: dark) {
  body { background: #0e0f12; color: #e8eaed; }
  .wrap { background: #131519; border-color: #2a2e35; }
  header { border-bottom-color: #e8eaed; }
  .kpis { border-color: #2a2e35; }
  .kpi { border-right-color: #23262d; }
  thead th { border-bottom-color: #e8eaed; color: #9aa3ad; }
  th, td { border-color: #23262d; }
  tbody tr:last-child td { border-bottom-color: #2a2e35; }
  h2.sect { color: #e8eaed; border-bottom-color: #2a2e35; }
  .narrative { border-left-color: #e8eaed; }
  .tradecard { border-top-color: #23262d; }
  .sub, .muted, .note, footer, .kpi .label { color: #9aa3ad; }
  .pos { color: #2ecc71; } .neg { color: #ff6b6b; }
  .badge { border-color: #3a3f4a; color: #9aa3ad; }
  .badge.warn { border-color: #ff6b6b; color: #ff6b6b; }
}
"""
