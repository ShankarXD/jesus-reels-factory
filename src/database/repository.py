"""All SQL for stories, episodes, continuity and rendering. Publishing SQL lives in publishing_repo.py."""
import uuid
from datetime import UTC, datetime, timedelta

from .models import Db, Jsonb
from .publishing_repo import PublishingRepo


class Repo(PublishingRepo, Db):
    # ---- settings and locks ----------------------------------------------
    def get_setting(self, key, default=None):
        r = self.one("select value from settings where key=%s", key)
        return r["value"] if r else default

    def set_setting(self, key, value):
        self.q("insert into settings(key,value) values (%s,%s) on conflict (key) do update set value=excluded.value, updated_at=now()", key, Jsonb(value))

    def acquire(self, name: str, minutes: int) -> str | None:
        """A lease that survives crashes: it simply expires. Returns a token, or None if someone else holds it."""
        me, until = uuid.uuid4().hex, (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()
        r = self.one("""insert into settings(key,value) values (%s,%s)
                        on conflict (key) do update set value=excluded.value, updated_at=now()
                        where (settings.value->>'until')::timestamptz < now() returning key""",
                     f"lock:{name}", Jsonb({"owner": me, "until": until}))
        return me if r else None

    def release_lock(self, name: str, token: str):
        self.q("delete from settings where key=%s and value->>'owner'=%s", f"lock:{name}", token)

    def log_api(self, service, operation, status, ok, ms, cost, units, error):
        self.q("insert into api_logs(service,operation,status,ok,duration_ms,cost_usd,units,error) values (%s,%s,%s,%s,%s,%s,%s,%s)",
               service, operation[:120], status, ok, ms, cost, units, error)

    def used_today(self, service: str) -> dict:
        """Provider quotas reset at 00:00 UTC."""
        return self.one("""select coalesce(sum(units),0)::float units, coalesce(sum(cost_usd),0)::float cost from api_logs
                           where service=%s and ok and created_at >= date_trunc('day', now() at time zone 'utc') at time zone 'utc'""", service)

    # ---- what was made before --------------------------------------------
    def used_seeds(self) -> set[str]:
        return {r["seed_id"] for r in self.q("select seed_id from stories where seed_id is not null")}

    def recent_stories(self, limit=250) -> list[dict]:
        return self.q("select title,look,jsonb_build_object('tone',plan->'tone') plan,premise,theme,setting,protagonist,twist,category,scripture_ref,kind from stories order by created_at desc limit %s", limit)

    def recent_texts(self, column: str, limit=100) -> list[str]:
        assert column in ("caption", "hook", "summary")
        return [r["v"] for r in self.q(f"select {column} v from episodes where {column} <> '' order by created_at desc limit %s", limit)]

    def slot_position(self) -> int:
        return self.one("select count(*) n from episodes")["n"]

    def standalone_count(self) -> int:
        return self.one("select count(*) n from stories where kind='standalone'")["n"]

    def active_series(self, tz: str) -> list[dict]:
        return self.q("""select s.id, s.title, s.planned_parts, s.created_at, coalesce(l.number,0) last_number, l.status last_status,
                 (select count(*) from episodes e where e.story_id=s.id and (e.created_at at time zone %s)::date=(now() at time zone %s)::date) parts_today
               from stories s left join lateral (select number,status from episodes e where e.story_id=s.id order by number desc limit 1) l on true
               where s.kind='series' and s.status='active' and coalesce(l.number,0) < s.planned_parts order by s.created_at""", tz, tz)

    def backlog(self) -> int:
        """Reels that can still go out. Parts stuck behind a failed or rejected part do not count, or they would stop generation forever."""
        return self.one("""select count(*) n from content_queue q join episodes e on e.id=q.episode_id join stories s on s.id=e.story_id
                 where q.status in ('ready','awaiting_approval','held','publishing') and s.status<>'abandoned' and not exists
                   (select 1 from episodes p join content_queue pq on pq.episode_id=p.id
                     where p.story_id=e.story_id and p.number<e.number and pq.status in ('failed','rejected') and not exists
                       (select 1 from episodes m left join content_queue mq on mq.episode_id=m.id where m.story_id=e.story_id
                         and m.number>p.number and m.number<=e.number and (m.order_override or mq.status='published')))""")["n"]

    def needs_decision(self) -> list[dict]:
        """Work that will not move again until a person decides."""
        return self.q("""select e.id, s.title series, e.number from episodes e join stories s on s.id=e.story_id left join content_queue q on q.episode_id=e.id
                 where s.status='active' and (e.status='failed' or q.status='failed' or (q.status='rejected' and exists
                   (select 1 from episodes n join content_queue nq on nq.episode_id=n.id where n.story_id=e.story_id and n.number=e.number+1
                     and not n.order_override and nq.status in ('ready','awaiting_approval','held')))) order by e.created_at limit 20""")

    # ---- stories -----------------------------------------------------------
    def add_story(self, kind, idea: dict, title, premise, parts=1, plan=None) -> str:
        return self.one("""insert into stories(kind,category,title,premise,theme,setting,protagonist,twist,scripture_ref,planned_parts,plan,seed_id,look)
                           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""", kind, idea["category"], title, premise, idea["theme"], idea.get("setting", ""),
                        idea.get("protagonist", ""), idea.get("twist", ""), idea.get("scripture_ref"), parts, Jsonb(plan or {}), idea.get("seed_id"), Jsonb(idea.get("look") or {}))["id"]

    def add_series(self, idea, plan, bible) -> str:
        sid = self.add_story("series", idea, plan["title"], plan["premise"], len(plan["parts"]), plan)
        self.q("insert into story_bible(story_id,bible) values (%s,%s)", sid, Jsonb(bible))
        for c in plan["characters"]:
            self.add_character(sid, c)
        return sid

    def story(self, sid) -> dict:
        return self.one("select * from stories where id=%s", sid)

    def bible(self, sid) -> dict:
        r = self.one("select bible from story_bible where story_id=%s", sid)
        return r["bible"] if r else {}

    def abandon(self, sid):
        self.q("update stories set status='abandoned', completed_at=now() where id=%s", sid)
        self.q("""update content_queue set status='rejected', updated_at=now() where status in ('ready','awaiting_approval','held','failed')
                  and episode_id in (select id from episodes where story_id=%s)""", sid)

    # ---- characters ----------------------------------------------------------
    def add_character(self, story_id, c: dict):
        """`do nothing` on purpose: a stored character can never be redrawn by a later script."""
        self.q("""insert into characters(story_id,key,name,role,visual_dna,personality,relationships,voice) values (%s,%s,%s,%s,%s,%s,%s,%s)
                  on conflict (story_id,key) do nothing""", story_id, c["key"], c["name"], c.get("role", ""), c["visual_dna"],
               c.get("personality", ""), c.get("relationships", ""), c["voice"])

    def characters(self, story_id) -> list[dict]:
        return self.q("select * from characters where story_id=%s order by created_at, key", story_id)

    def set_reference(self, char_id, path):
        self.q("update characters set reference_path=%s where id=%s", path, char_id)

    # ---- episodes --------------------------------------------------------------
    def add_episode(self, story_id, number, is_final) -> str:
        r = self.one("""insert into episodes(story_id,number,is_final) values (%s,%s,%s)
                        on conflict (story_id,number) do update set updated_at=now() returning id""", story_id, number, is_final)
        return r["id"]

    def save_script(self, episode_id, script: dict, caption: str, bible: dict | None):
        with self.connect() as c:                 # script and bible change together or not at all
            row = c.execute("""update episodes set script=%s,title=%s,summary=%s,lesson=%s,caption=%s,hashtags=%s,hook=%s,cover_text=%s,status='scripted',
                               last_error=null,next_attempt_at=null,updated_at=now() where id=%s returning story_id""",
                            (Jsonb(script), script["title"], script["summary"], script["lesson"], caption, script["hashtags"], script["hook"], script["cover_text"], episode_id)).fetchone()
            if bible is not None:
                c.execute("update story_bible set bible=%s, version=version+1, updated_at=now() where story_id=%s", (Jsonb(bible), row["story_id"]))

    def episode(self, eid) -> dict:
        return self.one("""select e.*, s.kind, s.title series_title, s.planned_parts, s.scripture_ref, s.category, s.theme, s.plan, s.look
                           from episodes e join stories s on s.id=e.story_id where e.id=%s""", eid)

    def resumable(self) -> dict | None:
        """Unfinished work always comes before new work."""
        return self.one("""select e.id, e.status, e.number, e.story_id from episodes e join stories s on s.id=e.story_id
                           where e.status in ('planned','scripted') and s.status='active' and coalesce(e.next_attempt_at,now())<=now()
                           order by e.created_at limit 1""")

    def episode_failed(self, eid, error: str, *, max_retries=4, count=True, wait_minutes=30) -> str:
        r = self.one("""update episodes set retry_count=retry_count+%s, last_error=%s, updated_at=now(),
                          next_attempt_at=now()+make_interval(mins => (%s*power(2, case when %s then retry_count else 0 end))::int),
                          status=case when retry_count+%s >= %s then 'failed' else status end where id=%s returning status""",
                     int(count), error[:800], wait_minutes, count, int(count), max_retries, eid)
        return r["status"]

    def reset_failed(self, eid=None) -> int:
        """Manual retry. Goes back to the furthest stage that is still valid."""
        return len(self.q("""update episodes set status=case when script is null then 'planned' else 'scripted' end, retry_count=0, next_attempt_at=null
                             where status='failed' and (%s::uuid is null or id=%s) returning id""", eid, eid))

    def requeue_failed(self, eid=None) -> int:
        """Lets a Reel whose publishing gave up try again. Unknown outcomes (needs_review) stay untouched."""
        return len(self.q("""update content_queue q set status='ready', retry_count=0, next_attempt_at=null, updated_at=now()
                             where status='failed' and (%s::uuid is null or episode_id=%s) and not exists
                               (select 1 from publishing_history h where h.episode_id=q.episode_id and h.state in ('published','needs_review')) returning id""", eid, eid))

    # ---- rendering ----------------------------------------------------------------
    def scenes(self, eid) -> dict[int, dict]:
        return {r["idx"]: r for r in self.q("select * from generated_scenes where episode_id=%s", eid)}

    def save_scene(self, eid, idx, **f):
        cols = list(f)
        self.q(f"""insert into generated_scenes(episode_id,idx,{','.join(cols)}) values (%s,%s,{','.join(['%s'] * len(cols))})
                   on conflict (episode_id,idx) do update set {','.join(f'{c}=excluded.{c}' for c in cols)}, updated_at=now()""", eid, idx, *f.values())

    def save_video(self, eid, *, path, thumb, sha, qc, size, queue_status):
        """The finished video and its queue entry appear in one transaction."""
        with self.connect() as c:
            c.execute("""insert into generated_videos(episode_id,storage_path,thumb_path,sha256,duration,width,height,bytes,qc) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                         on conflict (episode_id) do update set storage_path=excluded.storage_path, thumb_path=excluded.thumb_path, sha256=excluded.sha256,
                           duration=excluded.duration, bytes=excluded.bytes, qc=excluded.qc, purged_at=null""",
                      (eid, path, thumb, sha, qc["duration"], qc["width"], qc["height"], size, Jsonb(qc)))
            c.execute("update episodes set status='rendered', last_error=null, next_attempt_at=null, updated_at=now() where id=%s", (eid,))
            c.execute("insert into content_queue(episode_id,status) values (%s,%s) on conflict (episode_id) do nothing", (eid, queue_status))

    # ---- administrator ----------------------------------------------------------------
    def approve(self, eid=None) -> int:
        return len(self.q("""update content_queue set status='ready', approved_at=now(), updated_at=now()
                             where (status in ('awaiting_approval','held') or (status='ready' and approved_at is null)) and (%s::uuid is null or episode_id=%s) returning id""", eid, eid))

    def reject(self, eid):
        self.q("update content_queue set status='rejected', updated_at=now() where episode_id=%s and status<>'published'", eid)

    def allow_out_of_order(self, eid):
        self.q("update episodes set order_override=true where id=%s", eid)

    def overview(self) -> list[dict]:
        return self.q("""select e.id, s.kind, s.title series, e.number, s.planned_parts total, e.title, e.status made, coalesce(q.status,'-') queue, e.retry_count,
                           left(coalesce(e.last_error,q.last_error,''),90) error
                         from episodes e join stories s on s.id=e.story_id left join content_queue q on q.episode_id=e.id
                         order by e.created_at desc limit 30""")

    def prune(self):
        self.q("delete from api_logs where created_at < now()-interval '60 days'")
