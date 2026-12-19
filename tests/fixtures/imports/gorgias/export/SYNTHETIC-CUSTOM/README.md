# Synthetic Gorgias Support custom-export fixtures: NOT a real Gorgias export

Gorgias Support makes custom exports on request. Gorgias lists the data such an export may
hold (tickets with message ids and bodies, ticket fields, Help Center articles with SEO data,
agents with email/role/bio/id, customers with notes, integrations, tags, macros) but publishes
**no file layout**: file names, column names, separators, date formats, how messages say who
wrote them and whether they were public, and how attachments are laid out are all
vendor-dependent. These files were written by hand for CeDesk's tests (Gorgias plan §24) from
that list of data only. Every column name here is one CeDesk accepts
(`src/cedesk/helpdesk/service/imports/gorgias_custom.py`, `ROLES`); a real export may name
them differently, and then only names are added there.

The ids match the API importer's mock (`../../*.json`: ticket 100, messages 1 and 3, customer 1,
macro 7), so the tests can import the same Gorgias records through the API, the standard
exports and this one.

- `tickets.csv`: three tickets (100 also in the API mock and the standard view export; 500 and
  501 only here).
- `messages.csv`: per-message rows. Ticket 500 holds every case: a customer message, agent
  replies, an internal note, a message with no time, one listed out of time order, one with no
  visibility (quarantined), one with no author (quarantined), the same message id twice, an
  attachment that is in the ZIP (`files/500/photo.png`, named only by its file name), one that
  is only a link (never fetched) and one that is neither. Ticket 501 has no message ids
  (stable `gx:` ids are made).
- `customers.csv`, `agents.csv`, `macros.csv`, `articles.csv`, `fields.csv`,
  `integrations.csv`, `tags.csv`: one file per kind of data.
- `files/`: attachment files, as a ZIP would carry them [NEEDS_REAL_GORGIAS_EXPORT_SAMPLE: the
  real layout].

Passing tests on these files is not proof of compatibility with a real Gorgias Support export.
Put an anonymised real export in `../real/` and add tests against it before relying on it.
