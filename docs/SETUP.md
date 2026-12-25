# Setup (about 30 minutes, once)

Never paste a key into a chat, an issue or a file in this repository. Keys go only into **GitHub > your repository > Settings > Secrets and variables > Actions > New repository secret**.

**Fastest way on a Mac:** after step 1, run `python3 scripts/connect.py OWNER/REPO`. It opens each page, takes every key from the clipboard, tests it and stores it on GitHub without showing it. The steps below are the same thing by hand.

## 1. Repository
Create a **public** repository (public ones get free Actions minutes) and upload these files. Keys stay hidden in a public repository, but code, run logs and story titles can be read by anyone.

## 2. Supabase (database and storage)
1. Create a free project at supabase.com and save the database password.
2. Press **Connect**, choose **Transaction pooler** and copy the address (port 6543). Put your password in it. Secret: `DATABASE_URL`. The direct address does not work from GitHub.
3. **Settings > API**: copy the project URL to `SUPABASE_URL` and the secret (service role) key to `SUPABASE_SERVICE_ROLE_KEY`.

## 3. Gemini (stories, voices, finding faces)
Create a key at aistudio.google.com/apikey. Secret: `GEMINI_API_KEY`.

**Create it in a new Google project.** The free quota belongs to the project, so sharing Two Coffees' project would make both pages run short. Google may use free-tier content to improve its products.

## 4. Cloudflare (pictures)
1. In the Cloudflare dashboard open **Workers AI > Use REST API**.
2. Copy the account ID to `CLOUDFLARE_ACCOUNT_ID` and create the offered Workers AI token as `CLOUDFLARE_API_TOKEN`.

## 5. Facebook Page
1. In your Meta app, open **Graph API Explorer** and select the app.
2. Generate a token with `pages_show_list`, `pages_read_engagement`, `pages_manage_posts` and, for statistics, `read_insights`. Tick only the Page this factory posts to, plus any Pages the same app already serves.
3. Extend the token in the Access Token Debugger, then use it to get the **Page** token (`me/accounts`).
4. Secrets: `META_PAGE_ID`, `META_PAGE_ACCESS_TOKEN`.

You must have permission to create content on the Page. Meta allows 30 API Reels per Page in 24 hours; the factory stops at 25.

## 6. Telegram alerts (optional)
Create a bot with @BotFather, send it one message, and store `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

## 7. Start
In **Actions > Manual control > Run workflow**:
1. `bootstrap` creates the tables and storage, then checks every key. Every line should say OK.
2. `set-mode-approval`, then `generate` with count 1. Watch the result in Supabase **Storage > media > episodes**. Check the lips, the voices and the story.
3. Happy with it? `approve`, then `publish`.
4. `set-mode-auto` lets it run by itself.

**Warm-up:** a new Page starts with 2 Reels a day and reaches 6 on day 9 (`publishing.warmup` in `config/settings.yaml`). Set it to `[]` for full speed at once; that is riskier for an account Facebook has restricted before.

## 8. Exact timing (optional)
GitHub's timer can start late or skip runs. Missed slots are caught up later the same day. For better timing let Supabase press the button: see `scripts/reliable_clock.sql`.

## 9. The built-in clock
`clock.yml` wakes the publisher every 20 minutes. Create its waiting room once: `gh api -X PUT repos/OWNER/REPO/environments/clock -F wait_timer=20`, then start it: `gh workflow run clock.yml`.
