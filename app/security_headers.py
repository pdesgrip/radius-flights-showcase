"""Browser security headers on every response.

The frontend is same-origin (index.html + app.js + styles.css served by this
app), so the API needs no CORS at all — the old wildcard was a leftover from
a separate dev server. Instead of allowing every origin, tell browsers what
the page is permitted to do:

* **Content-Security-Policy** — the page's own script, styles and fetches
  only, plus Google Fonts until F (self-hosted fonts) lands. ``style-src``
  carries ``'unsafe-inline'`` on purpose: the score bars set their width via
  an inline ``style=""`` attribute inside the results template (and the
  destination picker dims the IATA code the same way). Dropping it means
  refactoring those to CSS classes or CSSOM writes first — a Phase 3 nicety,
  not a gate. Scripts stay strict: no inline script anywhere.
* **X-Content-Type-Options / X-Frame-Options / Referrer-Policy** — the
  usual trio: no MIME sniffing, no framing, origin-only referrers off-site
  (the "book" links).
* **Strict-Transport-Security** — a year of https-only for the host. Sent
  always: browsers ignore it over plain http, so LAN/phone testing over
  http is unaffected.

Added OUTERMOST (after the beta gate) so even the gate's 401 carries them.
"""

from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Strict-Transport-Security": "max-age=31536000",
}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response
