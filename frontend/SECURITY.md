# Security Policy

## Reporting a vulnerability

Please don't open a public issue. Use GitHub's private vulnerability reporting instead: Security > Report a vulnerability on this repository. Include the affected area, steps to reproduce and the impact you saw.

We aim to acknowledge reports within 3 business days and give a remediation plan within 10 business days. Please give us time to fix the issue before disclosing it publicly.

## Supported versions

Only the latest release on `main` gets security fixes.

## How the app is protected

- The browser never talks to the backend directly. Calls go through the server-side proxy at `/api/*`, and the backend address is not sent to clients.
- The session token is kept in an `httpOnly`, `SameSite=Lax` cookie (`Secure` in production), so page JavaScript can't read it.
- Mutating proxy calls must be same-origin.
- The proxy only reaches an allow-listed set of backend areas and rejects path traversal.
- Credential endpoints are rate limited per client IP. Set `TRUSTED_PROXY_HOPS` to match your deployment so the IP can't be forged.
- Every response carries a per-request nonce CSP (no `unsafe-eval`, no inline scripts), HSTS, COOP/CORP, `frame-ancestors 'none'` and a restrictive Permissions-Policy.
- The container runs as a non-root user from a minimal standalone build.
- Uploads are capped at 25 MB by bytes read, not by the `Content-Length` header. Links from API data only render for `http(s)` URLs.
- A machine-readable contact is published at `/.well-known/security.txt`.

## Automated checks

CI runs CodeQL, gitleaks, dependency review, Trivy (container) and `npm audit`. Actions are pinned to commit SHAs.

`scripts/check-integrity.mjs` runs before any project code: first in every CI job, in the `Integrity` workflow on every push to every branch, and in the pre-commit hook. It reads files without running them and fails on the signs of a tampered checkout: a root `init` file, `package.json` scripts that run a file with `node` or use install hooks, very long or whitespace-padded lines and escape-sequence obfuscation in code and config, `createRequire`/`eval` in config files, `.vscode/tasks.json` that runs on folder open, and a `.gitignore` without `.env*` or `.vscode/*`.

## If the integrity check fails

Do not run `npm` scripts, lint, tests or the dev server in that checkout: the build tooling executes config files, so running them runs the payload. Instead:

1. Tell the repository owner and stop pushing from that machine.
2. Check who pushed the change in the repository's activity log (Insights > Activity, filter by force pushes).
3. Treat the machine and account that pushed it as compromised: scan the machine, then rotate GitHub tokens and SSH keys, npm tokens and any secrets from `.env` files.
4. Remove the change from history and delete old clones; re-clone from GitHub afterwards.

In December 2026 a loader of this kind was pushed to the private repository where the web app is developed, through a compromised developer account. It was removed there on 22 December 2026. We searched this public repository on 28 December 2026: every branch, every pull request and every push GitHub has logged since the repository was created on 23 November 2026. We found no trace of the loader.

## For deployers

- Terminate TLS in front of the app and set `TRUSTED_PROXY_HOPS` correctly.
- Keep the backend's own rate limiting in place. The proxy limiter is per instance.
- Never prefix secrets with `NEXT_PUBLIC_`; those values end up in the browser bundle.
- Turn on branch protection for `main`: required reviews, required status checks, signed commits.
