# IBM Plex Mono

Drop the following two files here for production builds:

- `IBMPlexMono-Regular.woff2`
- `IBMPlexMono-Bold.woff2`

Source: https://github.com/IBM/plex (OFL 1.1).

The CSS in `src/theme/tokens.css` references these files via `@font-face`
with `font-display: swap`, so missing files do not break the layout — they
just fall back to `ui-monospace`. Step 42 of the implementation plan
formalizes the switch to IBM Plex Mono once the woff2 files are committed.

To extract just these two weights from the IBM Plex repo (saves ~80% size):

```bash
# Requires fonttools (pip install fonttools brotli)
pyftsubset IBMPlexMono-Regular.ttf \
  --flavor=woff2 \
  --output-file=IBMPlexMono-Regular.woff2 \
  --unicodes="U+0020-007E,U+00A0-00FF,U+2010-2027,U+2030-205E,U+2070-209F,U+2122,U+2190-21FF,U+2200-22FF,U+2300-23FF,U+25A0-25FF,U+2700-27BF"
```

Bundle target: each woff2 ≤ 45 KB, total fonts ≤ 90 KB.
