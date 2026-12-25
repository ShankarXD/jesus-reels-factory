"""Optional Telegram alerts. A missing token or a Telegram outage never affects the factory."""
import logging
import time

from ..config import redact
from ..errors import FactoryError

log = logging.getLogger("telegram")
TITLES = {"new_story": "✍️ New story", "rendered": "🎬 Video ready", "published": "✅ Reel published", "publish_failed": "⚠️ Publishing problem",
          "quota": "⏳ Limit reached", "auth": "🔑 Login or permission problem", "target_reached": "🎯 Daily target reached", "blocked": "⛔ Facebook blocked posting",
          "render_failed": "⚠️ A story could not be finished", "needs_decision": "🧭 Needs your decision"}
QUIET_HOURS = {"quota": 6, "auth": 6, "blocked": 12, "needs_decision": 24}     # the publisher runs every few minutes: say it once, not all day


class Notifier:
    def __init__(self, cfg, http, repo=None):
        self.http, self.repo = http, repo
        self.token, self.chat = cfg.env("TELEGRAM_BOT_TOKEN"), cfg.env("TELEGRAM_CHAT_ID")

    def send(self, event: str, text: str = "") -> bool:
        if not (self.token and self.chat):
            return False
        try:
            key = f"notified:{event}"
            if self.repo and event in QUIET_HOURS:
                if time.time() - float(self.repo.get_setting(key, 0) or 0) < QUIET_HOURS[event] * 3600:
                    return False
            body = redact(f"{TITLES.get(event, event)}\n{text}")[:3500]
            self.http.request("telegram", event, "POST", f"https://api.telegram.org/bot{self.token}/sendMessage", retries=1,
                              json={"chat_id": self.chat, "text": body, "disable_web_page_preview": event != "published"})
            if self.repo and event in QUIET_HOURS:
                self.repo.set_setting(key, time.time())
            return True
        except (FactoryError, ValueError) as e:
            log.warning("notification not sent: %s", redact(e)[:160])
        except Exception as e:
            log.warning("notification not sent: %s", type(e).__name__)
        return False
