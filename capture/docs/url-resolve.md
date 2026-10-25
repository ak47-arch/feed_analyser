# URL-resolve sidecar

The URL-resolve sidecar is a **derived** layer. It resolves captured links
through HTTP redirects and records the final URL and its kind. It never
changes `artefacts.jsonl` or its `links` (programme P5 / G2 L4).

## Store

Default path: `capture/server/data/derived/url-resolve.jsonl`.

The path follows the configured artefact store. When `CAPTURE_DATA` names an
artefact file, the sidecar is `<parent of that file>/derived/url-resolve.jsonl`.
The default path above is the result when `CAPTURE_DATA` is not set.

The store is JSONL, one row per line, schema version 1:

```json
{
  "schema_version": 1,
  "url_as_captured": "https://t.co/abc",
  "resolved_url": "https://github.com/owner/repo",
  "kind": "github_repo",
  "owner": "owner",
  "name": "repo",
  "first_resolved_at": "2026-10-19T12:00:00+00:00",
  "last_resolved_at": "2026-10-19T12:00:00+00:00",
  "error": null
}
```

- `kind` is `github_repo`, `github_non_repo`, `other`, or `failed`.
- `owner` and `name` are set only for `github_repo`.
- `error` carries failure text for `failed` rows and is `null` otherwise.
- All fields are always present.

### Upsert key

Rows upsert by the normalized `url_as_captured` value:

1. trim surrounding whitespace;
2. lowercase the scheme and host;
3. remove the default port for the scheme;
4. remove the fragment.

Path case, a path trailing slash, the query string, and percent-encoding are
preserved. Only `http` and `https` URLs are accepted.

Writes replace the store atomically (temporary file plus `os.replace`). A
missing file reads as empty and a corrupt line is ignored; the next write
rebuilds a clean store. A read I/O error propagates, so no write can replace
the existing rows from a false empty state.

## Resolve rules

- Follow at most 10 HTTP redirects with a timeout of at most 10 seconds per
  attempt.
- `github.com/{owner}/{repo}` is `github_repo`; a trailing `.git` is removed
  for identity and query/fragment are ignored. Fewer than two path segments
  is `github_non_repo`. Every other final host is `other`.
- A network or HTTP failure is a `failed` row with error text. It is never a
  silent skip.
- No Twitter/X API and no GraphQL call exists on this path.

## Read API

```
GET /api/url-resolve?url=<url>
    -> {"record": <row>}          stored row
    -> {"record": null}           no row

GET /api/url-resolve?url=<a>&url=<b>
    -> {"records": [{"url": <requested>, "record": <row-or-null>}, ...]}
```

Batch records keep request order. A default read is sidecar-only and does not
resolve. Add `refresh=1` to resolve the requested URL(s) again, fresh or not,
then return the stored row shape.

## Batch CLI

```bash
cd capture/server
.venv/bin/python bin/resolve-urls.py                 # missing URLs only
.venv/bin/python bin/resolve-urls.py --refresh       # re-resolve all
.venv/bin/python bin/resolve-urls.py --list <id>     # one people list
```

The CLI reads the canonical artefacts (including curated child links) and
writes only the sidecar. Without `--refresh`, fresh successful rows are
skipped; stale and failed rows are retried only with `--refresh`. A row is
stale when `last_resolved_at` is more than 30 days before the request.
