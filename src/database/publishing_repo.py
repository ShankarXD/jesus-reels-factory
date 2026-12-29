"""Publishing half of the repository. Every rule against double posting is enforced in SQL, not only in Python."""
from datetime import datetime, timedelta

from .models import Jsonb

LOCK = 73020115     # any constant: serialises "is a slot due?" + "claim the item" across concurrent runs

# The best one waiting goes first: the reviewer's viral score, a little extra for a next part viewers wait for and for waiting days.
# Part N is eligible only when part N-1 is live on Facebook, unless the administrator approved a gap.
ELIGIBLE = """
  from content_queue q
  join episodes e on e.id = q.episode_id
  join stories s on s.id = e.story_id
  join generated_videos v on v.episode_id = e.id
 where q.status = any(%(statuses)s)
   and (q.next_attempt_at is null or q.next_attempt_at <= %(now)s or %(episode)s::uuid is not null)
   and (%(episode)s::uuid is null or e.id = %(episode)s::uuid)
   and (not %(approval)s or q.approved_at is not null)
   and v.purged_at is null and s.status <> 'abandoned'
   and not exists (select 1 from publishing_history h where h.episode_id = e.id and h.state <> 'failed')
   and (e.number = 1 or e.order_override or exists (
        select 1 from episodes p join publishing_history h on h.episode_id = p.id and h.state = 'published'
         where p.story_id = e.story_id and p.number = e.number - 1))
 order by coalesce((e.script->>'viral_score')::numeric, 70) + case when e.number > 1 then 6 else 0 end
        + least(10, 2 * extract(epoch from (now() - q.created_at)) / 86400) desc, q.id limit 1"""

DETAIL = """select e.id as episode_id, e.number, e.is_final, e.title, e.caption, s.id as story_id, s.title as story_title, s.kind,
                   v.storage_path, v.thumb_path, v.sha256, v.duration, q.id as queue_id, q.retry_count
              from episodes e join stories s on s.id = e.story_id join generated_videos v on v.episode_id = e.id
              join content_queue q on q.episode_id = e.id where e.id = %s"""


class PublishingRepo:
    # ---- choosing -------------------------------------------------------
    @staticmethod
    def _params(now, episode_id, approval, allow_held):
        return {"now": now, "episode": str(episode_id) if episode_id else None, "approval": approval,
                "statuses": ["ready", "held"] if allow_held else ["ready"]}

    def peek_publishable(self, now: datetime, episode_id=None, approval=False, allow_held=False) -> dict | None:
        with self.connect() as c:
            r = c.execute("select e.id " + ELIGIBLE, self._params(now, episode_id, approval, allow_held)).fetchone()
            return c.execute(DETAIL, (r["id"],)).fetchone() if r else None

    def next_publishable(self, now: datetime, page_id: str, decide=None, episode_id=None, approval=False, allow_held=False, ahead_after: datetime | None = None):
        """Atomically: check the schedule, claim one item, open its publication record. Returns (item | None, reason).
        decide may return a third value: the exact time the Reel is planned for. ahead_after: refuse while another Reel is planned later than this."""
        with self.connect() as c:
            c.execute("select pg_advisory_xact_lock(%s)", (LOCK,))
            when = None
            if ahead_after:
                r = c.execute("select max(scheduled_for) t from publishing_history where page_id=%s and state in ('started','uploaded','finishing','scheduled') and scheduled_for > %s",
                              (page_id, ahead_after)).fetchone()
                if r["t"]:
                    return None, f"the next Reel is already planned for {r['t']:%Y-%m-%d %H:%M} UTC"
            if decide:
                ok, why, *plan = decide(*self._times(c, page_id, now))
                if not ok:
                    return None, why
                when = plan[0] if plan else None
            row = c.execute("select q.id, e.id as eid " + ELIGIBLE.replace("limit 1", "limit 1 for update of q skip locked"),
                            self._params(now, episode_id, approval, allow_held)).fetchone()
            if not row:
                return None, "nothing is ready to publish in the correct order"
            c.execute("update content_queue set status='publishing', updated_at=%s where id=%s", (now, row["id"]))
            item = c.execute(DETAIL, (row["eid"],)).fetchone()
            pub = c.execute("insert into publishing_history (episode_id, page_id, caption, started_at, updated_at, scheduled_for) values (%s,%s,%s,%s,%s,%s) returning id",
                            (row["eid"], page_id, item["caption"], now, now, when)).fetchone()
            return {**item, "publication_id": pub["id"], "scheduled_for": when}, "claimed"

    @staticmethod
    def _times(c, page_id, now):
        """In-flight and scheduled publications count as published at their planned time, so an unknown outcome can never cause an extra post."""
        rows = c.execute("""select coalesce(published_at, scheduled_for, started_at) as t from publishing_history
                             where page_id=%s and state <> 'failed' and coalesce(published_at, scheduled_for, started_at) > %s order by 1""",
                         (page_id, now - timedelta(days=2))).fetchall()
        first = c.execute("select min(published_at) as t from publishing_history where page_id=%s and state='published'", (page_id,)).fetchone()
        return [r["t"] for r in rows], first["t"]

    def publication_times(self, page_id, now):
        with self.connect() as c:
            return self._times(c, page_id, now)

    def schedule_slots(self) -> list:
        return [r["slot"] for r in self.q("select slot from publishing_schedule where enabled order by slot")]

    # ---- recording ------------------------------------------------------
    def in_flight(self, page_id) -> list[dict]:
        return self.q("""select h.id as publication_id, h.episode_id, h.fb_video_id, h.state, h.caption, h.started_at, h.updated_at, h.scheduled_for, s.id as story_id,
                                e.number, e.title, s.title as story_title, s.kind, q.retry_count, v.thumb_path
                           from publishing_history h join episodes e on e.id=h.episode_id join stories s on s.id=e.story_id
                           join content_queue q on q.episode_id=e.id left join generated_videos v on v.episode_id=e.id
                          where h.page_id=%s and h.state in ('started','uploaded','finishing','scheduled') order by h.id""", page_id)

    def planned(self, page_id, episode_id=None, story_id=None) -> list[dict]:
        """Reels that Facebook holds, or may hold, for a later time."""
        return [i for i in self.in_flight(page_id) if i["scheduled_for"] and i["state"] in ("finishing", "scheduled")
                and (not episode_id or str(i["episode_id"]) == str(episode_id)) and (not story_id or str(i["story_id"]) == str(story_id))]

    def calendar(self, page_id, since: datetime) -> list[dict]:
        return self.q("""select coalesce(h.published_at, h.scheduled_for, h.started_at) t, h.state, s.title as story_title, s.kind, e.number
                           from publishing_history h join episodes e on e.id=h.episode_id join stories s on s.id=e.story_id
                          where h.page_id=%s and h.state<>'failed' and coalesce(h.published_at, h.scheduled_for, h.started_at) >= %s order by 1""", page_id, since)

    def publication_state(self, pub_id, state: str, now: datetime, video_id=None, error=None):
        self.q("""update publishing_history set state=%s, fb_video_id=coalesce(%s, fb_video_id), error=%s, updated_at=%s where id=%s""",
               state, video_id, error, now, pub_id)

    def mark_published(self, pub_id, now: datetime, permalink=None):
        with self.connect() as c:
            ep = c.execute("""update publishing_history set state='published', published_at=%s, updated_at=%s, permalink=%s, error=null
                               where id=%s returning episode_id""", (now, now, permalink, pub_id)).fetchone()["episode_id"]
            c.execute("update content_queue set status='published', last_error=null, next_attempt_at=null, updated_at=%s where episode_id=%s", (now, ep))
            c.execute("""update stories s set status='completed', completed_at=%s from episodes e
                          where e.id=%s and s.id=e.story_id and s.status='active' and (e.is_final or s.kind='standalone')""", (now, ep))

    def release(self, pub_id, episode_id, now: datetime, error: str, *, retry_at: datetime | None, count=True, video_state="failed"):
        """Close a publication that is certain not to be live. retry_at=None means give up."""
        with self.connect() as c:
            c.execute("update publishing_history set state=%s, error=%s, updated_at=%s where id=%s", (video_state, error, now, pub_id))
            c.execute("""update content_queue set status=case when status='rejected' then status else %s end, retry_count=retry_count+%s, next_attempt_at=%s, last_error=%s, updated_at=%s
                          where episode_id=%s""", ("ready" if retry_at else "failed", int(count), retry_at, error, now, episode_id))

    def resolve_review(self, episode_id, published: bool, now: datetime):
        """Administrator looked at the Page and says whether the uncertain Reel is live."""
        r = self.one("select id from publishing_history where episode_id=%s and state='needs_review'", episode_id)
        if not r:
            return False
        if published:
            self.mark_published(r["id"], now)
        else:
            self.release(r["id"], episode_id, now, "administrator confirmed it was not published", retry_at=now, count=False)
        return True

    # ---- housekeeping and analytics --------------------------------------
    def purgeable_media(self, before: datetime) -> list[dict]:
        return self.q("""select v.episode_id, v.storage_path, v.thumb_path,
                                (select array_remove(array_agg(g.image_path) || array_agg(g.clip_path), null) from generated_scenes g where g.episode_id=v.episode_id) as scenes
                           from generated_videos v join content_queue q on q.episode_id=v.episode_id
                           join episodes e on e.id=v.episode_id join stories s on s.id=e.story_id
                           left join publishing_history h on h.episode_id=v.episode_id and h.state='published'
                          where v.purged_at is null and ((q.status='published' and h.published_at < %s) or (q.status='rejected' and q.updated_at < %s)
                             or (s.status='abandoned' and s.completed_at < %s and q.status not in ('publishing','published')))""", before, before, before)

    def mark_purged(self, episode_id, now):
        self.q("update generated_videos set purged_at=%s where episode_id=%s", now, episode_id)

    def leftover_media(self, before: datetime) -> tuple[list[dict], list[dict]]:
        """Portraits of finished or dropped stories, and pictures of dropped episodes that never became a video."""
        return (self.q("""select c.id, c.reference_path path from characters c join stories s on s.id=c.story_id
                           where c.reference_path is not null and s.status<>'active' and s.completed_at < %s""", before),
                self.q("""select g.id, g.image_path path from generated_scenes g join episodes e on e.id=g.episode_id join stories s on s.id=e.story_id
                           where g.image_path is not null and s.status='abandoned' and s.completed_at < %s
                             and not exists (select 1 from generated_videos v where v.episode_id=e.id)""", before))

    def forget_media(self, characters: list, scenes: list):
        self.q("update characters set reference_path=null where id=any(%s)", characters)
        self.q("update generated_scenes set image_path=null where id=any(%s)", scenes)

    def published_since(self, since: datetime, day=None) -> list[dict]:
        """day: leave out Reels that already have their numbers for that day."""
        return self.q("""select episode_id, fb_video_id from publishing_history h where state='published' and fb_video_id is not null and published_at > %s
                           and not exists (select 1 from reel_metrics m where m.episode_id=h.episode_id and m.captured_on=%s) order by published_at desc""", since, day)

    def save_metrics(self, episode_id, day, m: dict, plays, avg_ms, shares, comments, reactions):
        self.q("""insert into reel_metrics (episode_id, captured_on, metrics, plays, avg_watch_ms, shares, comments, reactions) values (%s,%s,%s,%s,%s,%s,%s,%s)
                  on conflict (episode_id, captured_on) do update set metrics=excluded.metrics, plays=excluded.plays, avg_watch_ms=excluded.avg_watch_ms,
                  shares=excluded.shares, comments=excluded.comments, reactions=excluded.reactions""", episode_id, day, Jsonb(m), plays, avg_ms, shares, comments, reactions)

    def performance_rows(self) -> list[dict]:
        return self.q("""select distinct on (m.episode_id) s.theme, s.category, s.kind, m.plays, m.avg_watch_ms, m.shares, v.duration::float as duration
                           from reel_metrics m join episodes e on e.id=m.episode_id join stories s on s.id=e.story_id
                           join generated_videos v on v.episode_id=e.id order by m.episode_id, m.captured_on desc""")
