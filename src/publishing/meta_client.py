"""Official Meta Graph API for Page Reels. The Page token travels only in the Authorization header."""
import re
from pathlib import Path
from urllib.parse import urlparse

from ..errors import AuthError, FactoryError, PermanentError, PublishingBlocked, QuotaError, TransientError


def _classify(r):
    try:
        d = r.json()
    except ValueError:
        return
    e = d.get("error") if isinstance(d, dict) else None
    if not isinstance(e, dict):
        info = d.get("debug_info") if isinstance(d, dict) else None       # rupload.facebook.com's own error shape
        if info and not r.is_success:
            raise (TransientError if info.get("retriable") else PermanentError)(f"Meta upload: {info.get('type')} {info.get('message', '')}"[:300])
        return
    code, text = e.get("code"), f"Meta error {e.get('code')}/{e.get('error_subcode', '-')}: {e.get('message', '')}"[:400]
    if code == 190:
        raise AuthError(f"The Facebook Page token is invalid or expired. Create a new one. ({text})")
    if code == 10 or (isinstance(code, int) and 200 <= code <= 299):
        need = sorted(set(re.findall(r"\b(?:pages_\w+|read_insights|publish_video|business_management)\b", text)))
        raise AuthError(f"The Facebook token lacks permission: {', '.join(need) or 'see message'}. ({text})")
    if code == 368:
        raise PublishingBlocked(f"Facebook has temporarily blocked posting. ({text})")
    if code in (4, 17, 32, 613, 80001):
        raise QuotaError(text)
    if code in (1, 2) or e.get("is_transient"):
        raise TransientError(text)
    raise PermanentError(text)


class MetaClient:
    can_schedule = True

    def __init__(self, http, page_id: str, token: str, version="v26.0"):
        self.http, self.page_id, self._token = http, page_id, token
        self.version, self.base = version, f"https://graph.facebook.com/{version}"
        self._upload_urls: dict[str, str] = {}
        self._refused: dict[str, int] = {}         # metric name -> times Meta rejected it

    def _graph(self, op, method, path, **kw):
        kw.setdefault("retries", 2)
        return self.http.request("meta", op, method, f"{self.base}/{path}", classify=_classify,
                                 headers={"Authorization": f"Bearer {self._token}"}, **kw).json()

    # ---- publishing -----------------------------------------------------
    def start_reel(self) -> str:
        d = self._graph("reel_start", "POST", f"{self.page_id}/video_reels", json={"upload_phase": "start"})
        vid = str(d.get("video_id") or "")
        if not vid:
            raise TransientError("Meta did not return a video id")
        url = d.get("upload_url") or ""
        if urlparse(url).scheme == "https" and urlparse(url).hostname == "rupload.facebook.com":   # never send the token anywhere else
            self._upload_urls[vid] = url
        return vid

    def upload(self, video_id: str, path: Path, offset=0):
        size = Path(path).stat().st_size
        with open(path, "rb") as f:
            f.seek(offset)
            body = f.read()
        url = self._upload_urls.get(video_id) or f"https://rupload.facebook.com/video-upload/{self.version}/{video_id}"
        r = self.http.request("meta", "reel_upload", "POST", url, classify=_classify, retries=0, timeout=600, content=body,
                              headers={"Authorization": f"OAuth {self._token}", "offset": str(offset), "file_size": str(size),
                                       "Content-Type": "application/octet-stream"}).json()
        if not r.get("success"):
            raise TransientError("Meta did not confirm the upload")

    def finish(self, video_id: str, caption: str, when=None):
        """Publishes now, or at `when` (aware datetime). No automatic retry: after a network error the Reel may be live, and only status() can tell."""
        state = {"video_state": "SCHEDULED", "scheduled_publish_time": str(int(when.timestamp()))} if when else {"video_state": "PUBLISHED"}
        d = self._graph("reel_schedule" if when else "reel_finish", "POST", f"{self.page_id}/video_reels", retries=0,
                        data={"upload_phase": "finish", "video_id": video_id, "description": caption, **state})
        if d.get("success") is False:
            raise TransientError("Meta did not confirm publication")

    def status(self, video_id: str) -> dict:
        """{'state': published | scheduled | processing | not_published | error | unknown, 'uploaded': bytes, 'error': str}"""
        s = self._graph("reel_status", "GET", video_id, params={"fields": "status"}).get("status") or {}
        up, pr, pb = (s.get(k) or {} for k in ("uploading_phase", "processing_phase", "publishing_phase"))
        out = {"uploaded": int(up.get("bytes_transfered") or up.get("bytes_transferred") or 0), "error": "", "video_status": s.get("video_status")}
        failed = next((p for p in (up, pr, pb) if p.get("status") == "error"), None)
        if pb.get("status") == "complete" and (pb.get("publish_status") or "published") == "published":
            state = "published"
        elif failed or s.get("video_status") in ("error", "upload_failed", "expired"):
            err = (failed or {}).get("error") or (failed or {}).get("errors") or {}
            err = err[0] if isinstance(err, list) and err else err
            state, out["error"] = "error", str(err.get("message", err) if isinstance(err, dict) else err)[:300] or "Meta could not process the video"
        elif not s:
            state = "unknown"
        elif pb.get("publish_status") == "scheduled":
            state = "scheduled"
        elif pr.get("status") == "complete" and pb.get("status") == "not_started":
            state = "not_published"
        else:
            state = "processing"
        return {**out, "state": state}

    def delete(self, video_id: str):
        """Removes a video. Callers must make sure first that it is not live yet."""
        self._graph("reel_delete", "DELETE", video_id, retries=1)

    def gone(self, video_id: str) -> bool:
        """True only when Meta says that the video does not exist."""
        try:
            self.status(video_id)
        except PermanentError as e:
            return "Meta error 100/" in str(e)
        return False

    def set_thumbnail(self, video_id: str, image: Path) -> bool:
        try:
            with open(image, "rb") as f:
                data = f.read()
            self._graph("thumbnail", "POST", f"{video_id}/thumbnails", retries=1, data={"is_preferred": "true"},
                        files={"source": ("cover.jpg", data, "image/jpeg")})
            return True
        except (FactoryError, OSError):
            return False

    def permalink(self, video_id: str) -> str:
        try:
            u = self._graph("permalink", "GET", video_id, params={"fields": "permalink_url"}, retries=1).get("permalink_url") or ""
        except FactoryError:
            u = ""
        return ("https://www.facebook.com" + u if u.startswith("/") else u) or f"https://www.facebook.com/reel/{video_id}"

    # ---- reading --------------------------------------------------------
    def insights(self, video_id: str, names: list[str]) -> dict:
        """One request per metric: Meta retires metrics often and rejects the whole call for one bad name."""
        out = {}
        for n in names:
            if self._refused.get(n, 0) >= 2:
                continue
            try:
                d = self._graph("insights", "GET", f"{video_id}/video_insights", params={"metric": n}, retries=1)
            except PermanentError:
                self._refused[n] = self._refused.get(n, 0) + 1
                continue
            except TransientError:
                continue
            for row in d.get("data") or []:
                if row.get("values"):
                    out[row.get("name", n)] = row["values"][-1].get("value")
        return out

    def check_token(self) -> dict:
        """Raises AuthError when the token is dead. Expiry and scopes appear only if Meta lets this token inspect itself."""
        me = self._graph("token_check", "GET", self.page_id, params={"fields": "id,name"})
        out = {"valid": True, "page": me.get("name"), "expires_at": None, "data_access_expires_at": None, "scopes": None}
        try:                                      # GET semantics through POST keeps the token out of the URL
            d = self._graph("debug_token", "POST", "debug_token", retries=0, data={"method": "get", "input_token": self._token}).get("data") or {}
            out.update(expires_at=d.get("expires_at"), data_access_expires_at=d.get("data_access_expires_at"), scopes=d.get("scopes"))
        except FactoryError:
            pass
        return out
