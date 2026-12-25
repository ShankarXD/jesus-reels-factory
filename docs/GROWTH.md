# Reach

Nobody can guarantee that a Reel goes viral, or that Facebook never lowers a Page's reach. This page covers what improves the odds.

## What the factory already does
- **Fast start:** the first line is said right away and is already says what can be lost.
- **Cover text:** 2-6 words on the cover and in the first two seconds name the story's open question.
- **Quick cuts:** most shots last 2-5 seconds and switch between faces.
- **A turn at the end:** every story ends on something you see, not a sermon.
- **Series:** each part ends on a question that the next part answers.
- **Captions:** large word-by-word text for people who watch without sound.
- **Real comments:** the post ends with one honest question. It never begs for likes, shares or "amen".
- **Variety:** art style, Jesus design, voices, caption style and problem change from story to story.

## What only you can do
1. **Review the first 10 Reels.** Use `set-mode-approval`, watch each one, then `approve` or `reject`. Switch to `set-mode-auto` when you are happy.
2. **Start slowly.** The warm-up in `publishing.warmup` is on by default (2 a day, rising to 6 on day 9), above all if the account was restricted before.
3. **Answer comments early,** in the first hour or two if you can.
4. **Pin the best Reel** to the top of the Page.
5. **Share a Reel** only in groups that allow it.
6. **Never** buy followers or views, or ask for "amen", tags or shares.

## After two weeks: read the numbers
In Supabase > SQL Editor:

```sql
select s.category, s.look->>'style' as art_style, s.kind, count(*) as reels, round(avg(m.plays)) as plays,
       round(avg(m.avg_watch_ms / 1000.0 / v.duration) * 100) as watched_percent, sum(m.shares) as shares, sum(m.comments) as comments
from (select distinct on (episode_id) * from reel_metrics order by episode_id, captured_on desc) m
join episodes e on e.id = m.episode_id join stories s on s.id = e.story_id join generated_videos v on v.episode_id = e.id
group by 1, 2, 3 order by watched_percent desc;
```

Statistics need the `read_insights` permission. Ignore rows with fewer than 5 Reels.

| You see | Try |
|---|---|
| Few plays, but people watch to the end | Different times: `publishing.slots`, `publishing.timezone` |
| People leave early | Shorter Reels: `story.duration: [22, 34]`, `story.max_words: 75` |
| One topic clearly wins | Repeat its name in `rotation.standalone_categories`. Its ideas then run out sooner |
| Series do worse than single stories | More `standalone` entries in `rotation.pattern` |
| One art style does badly | Remove it from `art_styles` in `config/looks.yaml` |

Change one thing at a time and wait a week. The factory also learns by itself: after 5 Reels with enough plays it slightly prefers topics that people finish and share.

## AI content rules
Follow Meta's current rules on labelling AI-made content, and turn the label on where they ask for it. Nothing here hides that AI was used, and it should not be changed to do so. What helps is original stories, real variety and your own review.
