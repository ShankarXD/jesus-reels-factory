# Architecture

```
generate.yml  6x a day   idea > write > review > voices > pictures > find faces > animate > edit > quality check > Supabase queue
publish.yml   every 15m  settle earlier posts > next slot within 90 min? > next part in order > upload > hand to Facebook for the exact time > confirm
recovery.yml  4x a day   key check, statistics, storage clean-up, keeps schedules switched on
manual.yml    on demand  status, approve, retry, generate, publish ...
```

GitHub machines are thrown away after each run, so all state is in PostgreSQL and all media in private Supabase Storage.

## Rules and where they are enforced
| Rule | Where |
|---|---|
| Part N only after part N-1 is live (or approved by you) | SQL in `database/publishing_repo.py` |
| One publication per episode and Page | unique index `one_live_publication` |
| Same video file never twice | unique `sha256` in `generated_videos` |
| No second upload while the first outcome is unknown | `finishing` is saved before Meta is asked to publish; `Publisher.reconcile` |
| At most one Reel is planned ahead on Facebook | `ahead_after` in `next_publishable`; the next one is claimed after the planned one is live |
| A planned Reel is freed only when Facebook confirms the cancellation | `Publisher.cancel` |
| An idea is used once, ever | unique `seed_id` in `stories`; ideas come from `config/bank` |
| Neighbouring stories never share an art style or Jesus design | `choose_look` in `scheduler/rotation_engine.py`, stored in `stories.look` |
| At most 2 active series, unfinished ones first | `scheduler/rotation_engine.py` |
| Characters never change looks inside a story | first stored `visual_dna` wins; code, not the AI, inserts it into every prompt, with a stored portrait as reference |
| Bible references cannot be invented | retellings use only the 110 listed passages in `config/bank/passages.jsonl` |
| Fiction is labelled as fiction | `ai/caption_generator.py`, `quality/story_validator.py` |
| Real dialogue: no narrator, one speaker per shot, Jesus under 45% of the words | `quality/story_validator.py` |
| Statistics guide, never dominate | weights limited to 0.7-1.4 in `analytics/performance_analyzer.py` |

## Failure types
`QuotaError` waits and uses no attempt. `TransientError` retries with growing pauses. `AuthError` stops and alerts. `PublishingBlocked` pauses all posting. Unfinished episodes resume before new ones start, and pictures already drawn are reused.

## How a painted face talks
1. `video/face_rig.py` sends all pictures of a Reel to Gemini in one request and gets the position of mouths, eyes, chins and heads. Every point is checked, and the lip line is refined on the picture itself.
2. `video/puppet.py` turns the words and the sound level into mouth shapes for each frame, opens the jaw, blinks and sways the head.
3. `video/depth_motion.py` moves the 3D camera over the result.

If a face is not found, only the camera moves. A Reel never fails because of this step.

## Voices
Gemini performs the conversation in one request for every two speakers, and `split_takes` cuts the recording into lines. If that fails, the whole Reel is voiced by Kokoro, so voices are never mixed. Characters draw from a pool of voices, so different men or women do not all sound the same.

## Adding a provider
Pictures and AI video: one class in `video/video_provider.py`. Voices: one class with `speak` in `video/voice_generator.py`, added to `PROVIDERS`. Language models: one class in `ai/llm.py`; with a `vision` method it can also find faces.
