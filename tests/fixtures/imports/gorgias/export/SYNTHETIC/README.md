# Synthetic Gorgias export fixtures: NOT real Gorgias exports

These files were written by hand for CeDesk's tests (Gorgias plan G-4/G-9). They follow only
the column lists Gorgias documents (read 15 Dec 2026):

- `view.csv`: the ticket view export
  (https://docs.gorgias.com/en-US/export-tickets-from-gorgias-404844). "Order number" stands
  for one of the "Ticket and customer fields" columns.
- `drilldown.csv`: the analytics drill-down export "with message content"
  (https://docs.gorgias.com/en-US/drill-down-338008).
- `macros.csv`: the macro export (Settings > Productivity > Macros > Export Macros as CSV,
  https://docs.gorgias.com/en-US/import-and-export-macros-207786). The docs list only the
  columns the import reads (`name`, `body_text`, `tags`, `id`); the real export may carry more
  columns (ignored) and its tag separator is not documented. Rows cover: a macro the API mock
  also has (id 7), a multi-line body, the same id twice, a row without an id, a row without
  text, and two macros with identical text.
- `unknown-layout.csv`: an invented file whose columns match no Gorgias export CeDesk knows. It
  exists only to prove that an unknown layout is reported as "not used", never read.

Custom exports from Gorgias Support have their own synthetic files in `../SYNTHETIC-CUSTOM/`.

Not verified against a real export (see the plan's §18): delimiter, quoting, encoding (written
here as UTF-8 with a BOM), date formats and time zone, how tags are joined (", " here), how
the field columns are named, and whether the drill-down has one row per message. Passing tests
on these files is not proof of compatibility with real Gorgias exports. Put anonymised real
samples in `../real/` and add tests against them before relying on file mode.
