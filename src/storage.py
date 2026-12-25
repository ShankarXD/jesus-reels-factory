"""Private media storage. Supabase in production, a folder for tests and the offline demo."""
import shutil
from pathlib import Path

from .errors import PermanentError

TYPES = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".png": "image/png", ".wav": "audio/wav"}


class SupabaseStorage:
    def __init__(self, http, url: str, key: str, bucket="media"):
        self.http, self.base, self.bucket = http, url.rstrip("/") + "/storage/v1", bucket
        self.h = {"apikey": key, "Authorization": f"Bearer {key}"}

    def ensure(self):
        try:
            self.http.request("supabase", "create bucket", "POST", f"{self.base}/bucket", headers=self.h,
                              json={"id": self.bucket, "name": self.bucket, "public": False})
        except PermanentError as e:
            if "exist" not in str(e).lower() and "duplicate" not in str(e).lower():
                raise
        except Exception as e:
            if "HTTP 409" not in str(e):
                raise

    def upload(self, src: Path, path: str) -> str:
        self.http.request("supabase", "upload", "POST", f"{self.base}/object/{self.bucket}/{path}", content=src.read_bytes(),
                          headers={**self.h, "content-type": TYPES.get(src.suffix, "application/octet-stream"), "x-upsert": "true"})
        return path

    def download(self, path: str, dest: Path) -> Path:
        r = self.http.request("supabase", "download", "GET", f"{self.base}/object/authenticated/{self.bucket}/{path}", headers=self.h)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.content)
        return dest

    def delete(self, paths: list[str]):
        if paths:
            self.http.request("supabase", "delete", "DELETE", f"{self.base}/object/{self.bucket}", headers=self.h, json={"prefixes": paths})


class LocalStorage:
    def __init__(self, root: Path):
        self.root = Path(root)

    def ensure(self):
        self.root.mkdir(parents=True, exist_ok=True)

    def upload(self, src, path):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, self.root / path)
        return path

    def download(self, path, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.root / path, dest)
        return dest

    def delete(self, paths):
        for p in paths:
            (self.root / p).unlink(missing_ok=True)
