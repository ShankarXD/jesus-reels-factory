"""Plans series, writes episodes, has them reviewed, and repairs them until they pass."""
import hashlib
import json
import logging

from ..errors import ContentRejected
from ..quality import story_validator
from . import continuity_engine, hook_generator
from .schemas import EpisodeScript, Review, SeriesPlan

log = logging.getLogger("story")

NARRATED = """You write short animated films about Jesus for a worldwide Facebook audience. Each film is 40-65 seconds, told by a narrator with a few lines of real dialogue.

How these films hold attention:
- Open inside the action, at a moment that already hurts or puzzles. The first line makes a viewer ask one specific question.
- Raise the stakes again within ten seconds, then every scene changes something: a choice, a loss, a discovery.
- Use short spoken sentences that a twelve-year-old follows the first time. Concrete objects and actions, not abstract feelings.
- The turn near the end is surprising but fair: earlier details made it possible.
- Leave a silence after the line that matters most.

Jesus:
- Warm, calm, attentive. He notices the person others ignore. He speaks briefly, often with a question, and helps without spectacle.
- He never endorses cruelty, politics, a church brand, money requests or prosperity promises, and never promises that good people get rich or healed.

Truthfulness:
- Fictional stories are fiction. Never say or imply that they happened, never write "the Bible says", never cite a verse in them.
- In a biblical retelling, keep to the events of the passage given. Paraphrase in fresh words instead of quoting a modern translation.
- Never portray any people, religion or ethnicity as villains. Pharisees, Samaritans, Romans and merchants are individuals.

Every scene is drawn by an image generator that remembers nothing, so each visual must be complete by itself. Refer to people by their key. Describe one frozen moment with visible emotion and depth. No written text in any image.
Write original stories. Never retell an existing viral script, film or book."""

DIALOGUE = """You write animated short films, 45-50 seconds long, that people cannot scroll away from. Today's world. One person is in the worst minutes of their life, and Jesus is right there beside them, doing something ordinary. Nobody finds that strange. Only people talking and what we see; a narrator may speak the hook when you are asked for one, and never again.

THE STORY ARC. Every film follows these five beats in this order, and each scene names its beat:
1. hook (0-2 s, scene 1): a surprising event, an emotional statement or an unanswered question, in one breath. A stranger with no context instantly understands WHO this is, WHAT is happening and WHAT can be lost. "The man on that table killed my son." No riddles, no "you will understand later".
2. conflict (3-10 s): who this person is, what they are up against, and why we should care: the thing they love that is at risk. The clock is named ("He has nine minutes"). Jesus says the uncomfortable truth aloud.
3. build (10-30 s): real back-and-forth dialogue, faces reacting, a new camera angle every few seconds, tension that only rises. The person is tempted to do the wrong thing and says why, and we half agree. They attack Jesus' answer. He does not back down and does not preach. One silent beat before it breaks open.
4. payoff (30-45 s): an unexpected act of kindness, a lesson lived out, or a revelation. A new fact or an act flips what we believed since the first line. It must be fair: re-watching, the clues are there. We SEE it happen; nobody explains it.
5. ending (45-50 s): ONE powerful last sentence, at most 12 words, that makes people want to send this to somebody they love. It is said by a person in the story, about this story, in plain words. Then one silent picture. Stop there: no moral, no slogan, no request to share.
Every single line must do one of these: raise the danger, reveal something, or turn the relationship. Delete every line that only describes a feeling. Something new must happen every 5 seconds.

HOW PEOPLE TALK: short, raw, interrupted, specific. "Don't you dare tell me to forgive him." Real words under pressure, everyday English a twelve-year-old and a non-native speaker follow on first hearing. No poetry, no therapy-speak, no greeting-card lines ("you are never alone"), no jokes that release the tension too early.

JESUS: calm when everyone else is not. Few words, never a sermon. He says what nobody dares to say, or asks the one question that stops them ("You'd know."). He takes the person's side without lying to them. He never scolds, never uses magic, never promises riches, a cure or an easy ending, names no church and no politics.

TRUTH AND CARE: these are invented stories; never claim they happened, never write "the Bible says", never cite a verse. In a parable film Jesus tells the passage today to one person who urgently needs it, in fresh plain words, while we see it happen; add no new events to the passage. Deaths stay off screen. No suicide, self-harm, sexual content, gore or child abuse. No nation, religion or group is ever the villain.

PICTURES: every scene is ONE shot of 2-5 seconds with ONE speaker. Open wide with the danger visible in the picture, then cut fast between medium and close shots of whoever speaks. In a conversation, go back to the same framing instead of drawing a new one: set same_picture_as to the number of the earlier scene with the same person, same place and same expression. Each new visual is drawn by a generator that remembers nothing, so it must be complete by itself. Refer to people by their key. No written text in any image. In medium and close shots the speaker's face is large, front or three-quarter view, lips gently closed, eyes and mouth clearly visible. Strong emotion in the face, dramatic light.
Write original stories. Never retell an existing viral video, film or book."""


class StoryEngine:
    def __init__(self, llm, cfg):
        self.llm, self.cfg = llm, cfg
        self.dialogue = cfg["story.format"] == "dialogue"
        self.system = DIALOGUE if self.dialogue else NARRATED

    # ---- planning -------------------------------------------------------
    def plan_series(self, idea: dict, parts: int, recent: list[str], notes="") -> dict:
        p = self.llm.structured(SeriesPlan, self.system, f"""Plan an original series of exactly {parts} parts, each a {self.cfg['story.duration'][0]}-{self.cfg['story.duration'][1]} second film.
Protagonist: {idea['protagonist']}. Main setting: {idea['setting']}. Theme: {idea['theme']}. The conflict: {idea['shape']}. Opening line idea: {idea.get('hook', '')} Clock: {idea.get('clock', '')}. Escalation: {idea.get('escalation', '')} Final reveal: {idea['twist']}.
How Jesus is there: {idea.get('jesus_as', 'sitting quietly beside them')}. Tone: {idea.get('tone', 'tender')}. Suggested cliffhangers: {json.dumps(idea.get('cliffhangers', []), ensure_ascii=False)}.
{"One present-day person returns in every part; add 1-3 others who appear when needed. At most 3 people speak in any part." if self.dialogue else "Give 2-4 characters besides Jesus."} Give 2-4 locations and one outline per part. Jesus must matter to the plot in every part, not just appear.
Each part except the last ends on a real unanswered question that the next part answers. The last part resolves everything.
Avoid being similar to these recent stories: {json.dumps(recent[:40], ensure_ascii=False)}{notes}""").model_dump()
        if len(p["parts"]) != parts:
            raise ContentRejected(f"series plan has {len(p['parts'])} parts, expected {parts}")
        if any(c["key"] in ("jesus", "narrator") for c in p["characters"]):
            p["characters"] = [c for c in p["characters"] if c["key"] not in ("jesus", "narrator")]
        return p

    # ---- writing --------------------------------------------------------
    def _rules(self):
        c = self.cfg
        lo, hi = c["story.scenes"]
        size = f"Return {lo}-{hi} scenes and {c['story.min_words']}-{c['story.max_words']} spoken words in total across all lines. "
        if self.dialogue:
            return size + (f"One speaker per scene, 1-2 short lines, never more than {story_validator.MAX_SCENE_WORDS} words in a scene. "
                           "The first line of scene 1 is hooks[0], never said by Jesus. Scene 1 and the last scene are wide shots; use at least 3 close shots. "
                           f"Use 1-{c['story.max_silent_scenes']} silent shots (lines empty, silence_after 1.2-3.0). Jesus speaks less than half of the words. "
                           f"At most {c['story.max_pictures']} different pictures: every other scene repeats one through same_picture_as (0 = new picture). "
                           "Beats: scene 1 is hook; 2-4 scenes of conflict; 4-6 of build with at least two people speaking and changing shot sizes; 2-4 of payoff, starting a little after the middle; "
                           "then ending, which holds the last spoken sentence and the silent picture after it. "
                           "Set key_scene true for the opening and for the line that turns the story.")
        return size + ("The first line of scene 1 is the narrator's hook (hooks[0]). Keep any single line under 22 words. "
                       "At most 3 people in a scene. Vary the camera and framing: mix wide, medium and close shots.")

    def _told(self, idea) -> bool:
        """Some hooks are told by a narrator, the others are said by the person, so openings do not all sound alike."""
        return int(hashlib.sha256(str(idea.get("id") or idea.get("hook") or idea).encode()).hexdigest(), 16) % 100 < self.cfg["story.narrated_hooks"] * 100

    def write(self, *, kind: str, idea: dict, bible: dict | None = None, characters: list[dict] = (), number=1, total=1,
              recent: list[str] = (), recent_hooks: list[str] = (), recent_captions: list[str] = (), notes="") -> dict:
        scripture = idea.get("scripture_ref")
        if kind == "series":
            final = number == total
            brief = continuity_engine.brief(bible, characters, number)
            task = (f"{brief}\n\nWrite PART {number} of {total}. Follow its outline. Continue directly from the previous part and do not retell it, "
                    "but open so that a first-time viewer still understands within five seconds. Introduce at least one new development. "
                    + ("This is the FINAL part: answer every open question and end with a satisfying, quiet resolution."
                       if final else "End on the outlined cliffhanger, at its most tense second. Do not resolve it."
                       + (" The last spoken line is the cliffhanger." if self.dialogue else "")))
        elif scripture and self.dialogue:
            task = (f"Jesus tells {idea['title']} ({scripture}) today, to one present-day listener in one real place, because it is exactly what they need. "
                    f"Listener: {idea.get('protagonist') or 'choose one'}. Seen through: {idea.get('angle', 'the listener')}. "
                    "Start with the listener's raw line. Then we see the parable or event itself while Jesus tells it off screen (he is the speaker but not in 'characters'). "
                    "Come back to the listener at the end for one small visible change. Stay faithful to the passage: no new events. If the passage is an event from "
                    "Jesus' own life, he simply remembers it. The word limit is tight, so tell only its heart.")
        elif scripture:
            task = (f"Retell {idea['title']} ({scripture}) as a complete film. Stay faithful to the passage: add only small human detail, no new events. "
                    "If Jesus tells the parable, show him teaching it at the start or the end. "
                    f"Tell it through the eyes of {idea.get('angle', 'the person who is helped')}.")
        elif self.dialogue:
            task = (f"Write a complete original standalone story set today. Person: {idea['protagonist']}. Place: {idea['setting']}. "
                    f"Situation: {idea.get('problem', 'choose one concrete problem with a life-changing risk')}. Hook idea: {idea.get('hook', 'write one')} Clock: {idea.get('clock', 'invent one')}. Escalation: {idea.get('escalation', '')} How Jesus is there: {idea.get('jesus_as', 'sitting quietly beside them')}. Tone: {idea.get('tone', 'tender')}. "
                    f"Theme, never named aloud: {idea['theme']}. Turn: {idea['twist']}. Use this material fully; sharpen it, never soften it. "
                    "It must be understood at once and must not depend on any other episode.")
        else:
            task = (f"Write a complete original standalone {idea['category']} story. Protagonist: {idea['protagonist']}. Setting: {idea['setting']}. "
                    f"Theme: {idea['theme']}. Turn: {idea['twist']}. Seen through: {idea.get('angle', 'the protagonist')}. It needs a relatable human problem, an interesting development, Jesus helping, teaching "
                    "or guiding someone, a meaningful conclusion and a memorable lesson. It must not depend on any other episode.")
        base = (f"{task}\n\n{self._rules()}\nRecent stories to stay away from: {json.dumps(list(recent)[:40], ensure_ascii=False)}\n"
                f"Recent opening lines not to imitate: {json.dumps(list(recent_hooks)[:15], ensure_ascii=False)}{notes}")
        if self.dialogue and kind != "series" and not scripture and self._told(idea):
            base += ("\nTHE HOOK OF THIS FILM is spoken by the narrator (speaker 'narrator', all three hooks): two short sentences about the person, the second one opens a question. "
                     "Like: \"Everyone in the village hated this man. But Jesus did something nobody expected.\" Use your own words and this story's facts. "
                     "Scene 1 shows the person at that moment. From scene 2 on the narrator is silent.")
        known = {c["key"] for c in characters}
        feedback, draft = "", None
        for attempt in range(self.cfg["story.max_revisions"] + 1):
            draft = self.llm.structured(EpisodeScript, self.system, base + feedback).model_dump()
            hook = hook_generator.best(draft["hooks"], recent_hooks, self.cfg["story.format"])
            problems = [] if hook else ["All three hooks are generic, vague or already used. Write three concrete first lines that are already inside the painful moment."]
            if hook and draft["scenes"] and draft["scenes"][0]["lines"]:
                first = draft["scenes"][0]["lines"][0]
                first.update(text=hook, speaker=first["speaker"] if self.dialogue else "narrator")
            draft["hook"] = hook or ""
            if kind == "series":               # known people keep their stored look; only truly new ones are added
                draft["new_characters"] = [c for c in draft["new_characters"] if c["key"] not in known]
            story_validator.repair(draft, self.cfg)
            problems += story_validator.check(draft, self.cfg, known_characters=known, locations=set((bible or {}).get("locations", {})),
                                              scripture_ref=scripture, recent_captions=recent_captions)
            if not problems:
                problems = self._review(draft, kind, bible, characters, number, scripture)
            if not problems:
                return draft
            log.info("draft %d needs work: %s", attempt + 1, "; ".join(problems)[:400])
            feedback = ("\n\nYOUR PREVIOUS DRAFT:\n" + json.dumps(draft, ensure_ascii=False) +
                        "\n\nFix every one of these problems and return the full corrected script:\n- " + "\n- ".join(problems))
        raise ContentRejected("script did not pass review: " + "; ".join(problems)[:600])

    def _review(self, draft, kind, bible, characters, number, scripture) -> list[str]:
        ctx = continuity_engine.brief(bible, characters, number) if kind == "series" else (f"Biblical retelling of {scripture}" if scripture else "Fictional standalone story")
        ctx += "\nFORMAT: present-day dialogue (a narrator may speak only the first line). Five beats: hook that stops a thumb in two seconds; conflict that makes us care about this person by second 10; build with dialogue, reactions and rising tension; payoff with an unexpected act of kindness, lesson or revelation that flips the first line; one powerful last sentence people want to send to a friend. Score below 7 if any beat is weak. Jesus says little and never preaches." if self.dialogue else ""
        r = self.llm.structured(Review, "You are a ruthless short-form script editor for a Christian animation studio. You read the script as a bored stranger with a thumb on the screen. Score low if the stakes are unclear in the first line, if any line could be cut, if the middle sags, if the twist is weak, guessable or missing, or if it is merely nice. Also protect continuity and respectful, honest treatment of Jesus and scripture. 8 means you would send it to a friend.",
                                f"CONTEXT:\n{ctx}\n\nSCRIPT:\n{json.dumps(draft, ensure_ascii=False)}", role="reviewer")
        low = min(r.story_score, r.continuity_score, r.faith_score, r.dialogue_score, r.clarity_score, r.twist_score)
        if low >= self.cfg["story.min_review_score"]:
            draft["viral_score"] = round((4 * r.story_score + 2 * r.clarity_score + 3 * r.twist_score + r.dialogue_score), 1)   # 0-100, decides which Reel goes out first
            return []
        return r.issues or [f"Overall quality is too low (story {r.story_score}, continuity {r.continuity_score}, faith {r.faith_score}, dialogue {r.dialogue_score}, clarity {r.clarity_score}, twist {r.twist_score})."]
