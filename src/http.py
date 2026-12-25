"""One HTTP door for every provider: retries, typed errors, secret-free logging."""
import logging
import random
import re
import time

import httpx

from .config import redact
from .errors import AuthError, PermanentError, QuotaError, TransientError

log = logging.getLogger("http")


class Http:
    def __init__(self, sink=None, transport=None, sleep=time.sleep):
        self.client = httpx.Client(timeout=httpx.Timeout(120, connect=20), transport=transport, follow_redirects=True)
        self.sink, self.sleep = sink, sleep      # sink(service, operation, status, ok, ms, cost, units, error)

    def record(self, service, operation, status=None, ok=True, ms=0, cost=0.0, units=0.0, error=None):
        if self.sink:
            try:
                self.sink(service, operation, status, ok, ms, cost, units, redact(error)[:500] if error else None)
            except Exception as e:               # a logging hiccup must never fail a render
                log.warning("api log not written: %s", type(e).__name__)

    def request(self, service, operation, method, url, *, retries=3, cost=0.0, units=0.0, classify=None, **kw):
        """`classify(response)` may raise a typed error for provider-specific failures."""
        for attempt in range(retries + 1):
            t = time.time()
            try:
                r = self.client.request(method, url, **kw)
                err = self._error(service, r, classify)
            except httpx.TransportError as e:
                r, err = None, TransientError(f"{service}: network error {type(e).__name__}")
            ms = int((time.time() - t) * 1000)
            self.record(service, operation, r.status_code if r is not None else None, err is None, ms,
                        cost if err is None else 0, units if err is None else 0, str(err) if err else None)
            if err is None:
                return r
            if not isinstance(err, TransientError) or attempt == retries:
                raise err
            wait = min(60, 2 ** attempt * 3) + random.random()
            log.warning("%s %s failed (%s), retry in %.0fs", service, operation, redact(err)[:160], wait)
            self.sleep(wait)

    @staticmethod
    def _error(service, r, classify):
        if classify:
            try:
                classify(r)
            except Exception as e:
                return e
        if r.is_success:
            return None
        body = redact(r.text[:400])
        msg = f"{service} HTTP {r.status_code}: {body}"
        if r.status_code in (401, 403) or (r.status_code == 400 and re.search(r"API_KEY_INVALID|API key (not valid|expired)", r.text)):
            return AuthError(msg)
        if r.status_code == 429:
            return QuotaError(msg)
        if r.status_code in (408, 409, 425) or r.status_code >= 500:
            return TransientError(msg)
        return PermanentError(msg)
