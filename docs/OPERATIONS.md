# Operations

Everything is under **Actions > Manual control**. `status` lists the last 30 Reels with their IDs.

| Goal | Action |
|---|---|
| Approve everything waiting / one Reel | `approve` without / with an ID |
| Throw a Reel away | `reject` + ID |
| Try a failed Reel again | `retry` (+ ID) |
| Publish a part although the previous one is missing | `allow-order` + ID |
| Drop a whole series | `abandon` + ID of any of its parts |
| See the next 7 days in Page time and Nepal time | `schedule` |
| Settle a Reel Facebook never confirmed | look at the Page, then `mark-live` or `mark-not-live` + ID |
| Continue after a Facebook block | `resume-publishing` |
| Stop everything | `set-mode-queue_only`, or disable the workflows |

## Modes
- `auto`: generate and publish.
- `approval`: generate, then wait for `approve`.
- `queue_only`: generate and keep; nothing is published until you change the mode and approve.

## Exact posting times
Facebook itself publishes each Reel at its slot (`publishing.scheduling: native`). The next Reel is handed over up to 90 minutes before (`lead_minutes`), so a late GitHub run does not matter. If Facebook refuses scheduling, the factory posts directly for a day and then tries again. `reject`, `abandon` and `set-mode-queue_only` first take a planned Reel back from Facebook.

## When something goes wrong
| Message | Meaning |
|---|---|
| "free Cloudflare picture allowance is used up" | Normal on a busy day. Continues after 00:00 UTC. |
| "Page token is invalid or expired" | Repeat step 5 of the setup and replace the secret. |
| "Facebook has temporarily blocked posting" | All publishing pauses for 48 hours. Check the Page's **Page status** before `resume-publishing`. |
| "Facebook never confirmed video ..." | Look at the Page. Use `mark-live` or `mark-not-live` with the ID. It is never re-posted by itself. |
| "Still planned on Facebook for ..." | A cancellation was not confirmed. Delete the planned Reel in Meta Business Suite if it must not appear. |
| "Retry or abandon: ..." | A part failed four times. Its series waits, everything else continues. |

## Changing things
| What | Where |
|---|---|
| Times, daily number, rotation | `config/settings.yaml`: `publishing`, `rotation` |
| Length, words, number of shots | `config/settings.yaml`: `story` |
| Speed of the cuts | `render.transition`: `0.1` is nearly a hard cut, `0.4` a soft fade |
| Art styles, Jesus designs, caption fonts and colors | `config/looks.yaml`: `art_styles`, `jesus`, `captions` |
| Rules for every picture | `config/visual_style.yaml` |
| Story ideas | `config/bank/*.jsonl`, one idea per line, each with a new `id` |
| Voices | `config/settings.yaml`: `voice` |
| Music | put licensed files named `tender*.mp3`, `tense*.mp3`, `sorrowful*.mp3`, `hopeful*.mp3` in `assets/music` |

Changes apply to new stories. A running series keeps its look.

`story.format: narrated` switches to voice-over stories. It also needs longer limits: 95-145 words, `duration: [40, 65]`, `hard_duration: [35, 75]`.

## If lips do not move
Gemini could not find the face, or its free quota was used up. The Reel is still made, with camera movement only. `motion.talking_faces: false` turns face animation off.

## Paid AI acting (hands and body)
Add the secret `FAL_KEY`, then set `motion.mode` and `motion.daily_budget_usd`. The budget is 0 by default, which keeps it off.

| Mode | What it does | Rough cost |
|---|---|---|
| `hybrid` | AI acting in 2 key shots (`hybrid_scenes`) | about $0.50 per Reel, $3 for six |
| `full` | AI acting in every shot | about $2 for a 34-second Reel, $12 for six |

Speaking shots cost $0.0562 per second (Kling avatar, using our own voice track). Each shot is rounded up to a full second, and silent shots use Wan 3.0 at $0.10 per second. When the daily budget is reached, the free animation takes over. Check current prices on fal.ai first.
