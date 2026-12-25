# Jesus Reels Factory

Writes, paints, voices, edits, checks and publishes 5-7 original animated Reels a day to one Facebook Page. It runs on GitHub Actions with your computer off.

Each Reel is 45-50 seconds, set in today's world, and follows one arc: hook (0-2 s), conflict (3-10 s), build (10-30 s), payoff (30-45 s), one last sentence worth sharing (45-50 s). Scripts that miss a beat are sent back to the writer. A narrator may tell the hook; after that only the people in the story talk.

**Setup:** [docs/SETUP.md](docs/SETUP.md) | **Daily use and problems:** [docs/OPERATIONS.md](docs/OPERATIONS.md) | **Reach:** [docs/GROWTH.md](docs/GROWTH.md) | **Design:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## What it uses

| Job | Default (free) | Optional (paid) |
|---|---|---|
| Stories, dialogue, review | Gemini free tier, four models tried in turn | Claude: `llm.provider: claude` |
| Pictures | FLUX.2 klein on Cloudflare Workers AI, 10,000 free neurons a day | fal.ai: `images.provider: fal` |
| Talking faces | Gemini finds each mouth and eye, then code animates lips, blinking and head movement | AI acting with hands and body (Kling avatar on fal.ai): `motion.mode: hybrid` or `full` plus a `daily_budget_usd` |
| Camera | 3D movement from Depth Anything V2, with light and particles | |
| Voices | Gemini acted voices. If their free quota is used up, the whole Reel uses Kokoro, which runs on the GitHub machine | ElevenLabs: `voice.provider: elevenlabs` |
| Music and sound effects | Generated in code, or your own files in `assets/music` and `assets/sfx` | |
| Database and video storage | Supabase free plan | |
| Timer and computer | GitHub Actions, free for public repositories | |

**Limit of the free mode:** mouths, eyes and heads move, but characters do not walk or gesture with their hands. That needs the paid option.

## Why Reels do not repeat

- **Idea bank:** 1,400 listed ideas in `config/bank`: 990 single stories, 110 Gospel passages and 300 series. The database refuses to use one twice.
- **How long it lasts at 6 a day:** single stories and passages about 365 days, series about 423 days. After that, new combinations are mixed from `config/story_matrix.yaml`, checked against earlier stories. To stay with listed ideas, add lines to the bank.
- **Changing looks:** 10 art styles, 8 Jesus designs and 5 caption styles rotate from story to story. A series keeps one look in all its parts. Voices change too.

## Try it without any key

```bash
pip install -r requirements-render.txt cairocffi      # FFmpeg must be installed
python scripts/demo.py                                # writes out/demo.mp4
```
The demo's characters are painted by code. Real Reels use the picture generator and look different.

## Tests

```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://postgres:test@localhost:5432/postgres pytest
```
They cover a simulated two-week unattended run, a simulated year of ideas, series order, crash recovery and double-post protection on a real PostgreSQL. External services are simulated, so run **Manual control > doctor** once your keys are in place.
