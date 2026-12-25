-- OPTIONAL. GitHub's own timer can start late or skip runs. This lets Supabase (free) press the button instead.
-- 1. Create a fine-grained GitHub token for this one repository with the single permission "Actions: Read and write".
-- 2. In Supabase > SQL Editor run, with your token:  select vault.create_secret('YOUR_TOKEN', 'github_actions');
-- 3. Replace OWNER/REPO below and run this file. Extra wake-ups are harmless: slots and locks prevent double posts.
create extension if not exists pg_cron;
create extension if not exists pg_net;
create or replace function public.wake(workflow text) returns bigint language sql security definer set search_path = '' as $$
  select net.http_post(
    url := 'https://api.github.com/repos/OWNER/REPO/actions/workflows/' || workflow || '/dispatches',
    headers := jsonb_build_object('Authorization', 'Bearer ' || (select decrypted_secret from vault.decrypted_secrets where name = 'github_actions'),
                                  'Accept', 'application/vnd.github+json', 'User-Agent', 'reels-clock', 'Content-Type', 'application/json'),
    body := '{"ref":"main"}'::jsonb)
$$;
revoke all on function public.wake(text) from public, anon, authenticated;
select cron.schedule('reels-publish',  '*/20 * * * *',   $$select public.wake('publish.yml')$$);
select cron.schedule('reels-generate', '30 */4 * * *',   $$select public.wake('generate.yml')$$);
