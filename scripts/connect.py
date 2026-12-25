"""One-time connection on your Mac: python3 scripts/connect.py OWNER/REPO
You copy each key, it goes straight into GitHub's secret store. Nothing is shown, logged or saved on this computer."""
import getpass
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

REPO = sys.argv[1] if len(sys.argv) > 1 else "ShankarXD/jesus-reels-factory"
GRAPH = "https://graph.facebook.com/v26.0"
APP = "1220517447599314"            # the Meta app that already serves the other Pages
NEEDED = {"pages_show_list", "pages_read_engagement", "pages_manage_posts"}


def run(*a, **k):
    return subprocess.run(a, capture_output=True, text=True, **k)


def call(url, headers=(), method="GET", form=None):
    """curl with everything secret on standard input, so no key appears in the process list."""
    q = lambda s: str(s).replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
    cfg = [f'url = "{q(url)}"', f"request = {method}", *(f'header = "{q(h)}"' for h in headers)]
    if form:
        cfg += (["get"] if method == "GET" else []) + [f'data = "{k}={urllib.parse.quote(str(v), safe="")}"' for k, v in form.items()]
    try:
        return json.loads(run("curl", "-sS", "-m", "60", "-K", "-", input="\n".join(cfg)).stdout)
    except ValueError:
        return {}


def ask_copy(text, ok, hint="That did not look right.", find=None):
    """`find` picks the needed part out of a longer copied text."""
    print(text)
    while True:
        if input("When it is copied, press Enter here (no need to paste), or type stop: ").strip().lower() == "stop":
            sys.exit("Stopped. Finished steps are saved. Run this again any time.")
        v = run("pbpaste").stdout.strip()
        if find and (m := re.search(find, v)):
            v = m[0]
        if ok(v):
            break
        print("  " + hint + " Copy it again.")
    run("pbcopy", input="")
    return v


def save(name, value):
    if run("gh", "secret", "set", name, "-R", REPO, input=value).returncode:
        sys.exit(f"GitHub did not accept {name}. Is this computer signed in? Try: gh auth status")
    print(f"  saved {name}")


def step(title, names):
    """True if this step has to be done now."""
    print(f"\n--- {title} ---")
    if set(names) <= HAVE:
        return input("Already connected. Press Enter to keep it, or type n to replace it: ").strip().lower() == "n"
    return True


def main():
    global HAVE
    HAVE = {x["name"] for x in json.loads(run("gh", "secret", "list", "-R", REPO, "--json", "name").stdout or "[]")}
    print(f"=== Connecting {REPO} ===")
    if step("1 of 4: Gemini, the story writer and the voices (free)", ["GEMINI_API_KEY"]):
        run("open", "https://aistudio.google.com/apikey")
        save("GEMINI_API_KEY", ask_copy('Press "Create API key" and choose "Create API key in new project", so it does not share the free limit of your other pages. Copy the key.',
                                        lambda v: len(v) >= 30 and " " not in v and not v.startswith("EAA")
                                        and "models" in call("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", [f"x-goog-api-key: {v}"]), "Google did not accept that key."))
    if step("2 of 4: Cloudflare, the pictures (free)", ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"]):
        run("open", "https://dash.cloudflare.com/?to=/:account/ai/workers-ai")
        account = ask_copy('Choose "Use REST API". Copy the ACCOUNT ID (32 letters and numbers).', lambda v: re.fullmatch(r"[0-9a-f]{32}", v))
        token = ask_copy('On the same page press "Create a Workers AI API Token", create it, and copy the TOKEN.', lambda v: len(v) >= 30 and " " not in v and v != account
                         and call(f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/models/search?per_page=1", [f"Authorization: Bearer {v}"]).get("success"),
                         "Cloudflare did not accept that token.")
        save("CLOUDFLARE_ACCOUNT_ID", account)
        save("CLOUDFLARE_API_TOKEN", token)
    if step("3 of 4: Supabase, the memory and video storage (free)", ["DATABASE_URL", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"]):
        dsn = os.environ.get("SUPABASE_ADDRESS", "")
        if dsn:
            print("Your project's address is already known.")
        else:
            run("open", "https://supabase.com/dashboard/new/_")
            input("Create a project (any name). Let it generate a database password and keep that password. When the project is ready, press Enter. ")
            address = r"postgres(ql)?://postgres\.[a-z0-9]+:\S*@[a-z0-9.-]+:6543/postgres"
            dsn = ask_copy('At the top press "Connect", then "Direct", choose "Transaction pooler" and copy the address that starts with postgresql://',
                           lambda v: re.fullmatch(address, v), "It must be the Transaction pooler address (port 6543).", address)
        ref = re.match(r"postgres(?:ql)?://postgres\.([a-z0-9]+):", dsn)[1]
        if "[YOUR-PASSWORD]" in dsn:
            run("open", f"https://supabase.com/dashboard/project/{ref}/database/settings")
            pw = ask_copy('Copy the DATABASE PASSWORD. If you did not keep it, press "Reset database password" in the page that opened, generate a new one, copy it, and confirm.',
                          lambda v: 8 <= len(v) <= 100 and not re.search(r"\s|://|^sb_|^eyJ", v), "That does not look like a password.")
            dsn = dsn.replace("[YOUR-PASSWORD]", urllib.parse.quote(pw, safe=""))
        run("open", f"https://supabase.com/dashboard/project/{ref}/settings/api-keys")
        url = f"https://{ref}.supabase.co"
        key = ask_copy("In the page that opened copy the SECRET key (sb_secret_...) or, under Legacy keys, the service_role key.",
                       lambda v: (v.startswith("sb_secret_") or v.startswith("eyJ")) and isinstance(call(f"{url}/storage/v1/bucket", [f"apikey: {v}", f"Authorization: Bearer {v}"]), list),
                       "Supabase did not accept that key. It must be the secret key, not the publishable one.",
                       r"sb_secret_[A-Za-z0-9_-]+|eyJ[\w-]+\.[\w-]+\.[\w-]+")
        for n, v in (("DATABASE_URL", dsn), ("SUPABASE_URL", url), ("SUPABASE_SERVICE_ROLE_KEY", key)):
            save(n, v)
    if step("4 of 4: the Facebook Page", ["META_PAGE_ID", "META_PAGE_ACCESS_TOKEN"]) and input(
            "Is your own Facebook account already a manager of the Page? Press Enter for yes, or type s to do this step later: ").strip().lower() != "s":
        run("open", f"https://developers.facebook.com/tools/explorer/{APP}/")
        tok = lambda v: v.startswith("EAA") and " " not in v and len(v) >= 60  # noqa: E731
        t = ask_copy('Press "Generate Access Token", choose "Edit settings", tick the new Page and LEAVE your other Pages ticked. Also add the permission read_insights if you want statistics. '
                     "Copy the token.", tok)
        got = {x["permission"] for x in call(f"{GRAPH}/me/permissions", form={"access_token": t}).get("data", []) if x["status"] == "granted"}
        if NEEDED - got:
            sys.exit("Missing permissions: " + ", ".join(sorted(NEEDED - got)) + ". Tick them in Explorer, generate again and re-run this.")
        ends = call(f"{GRAPH}/debug_token", form={"input_token": t, "access_token": t}).get("data", {}).get("expires_at", 1)
        if ends and ends - time.time() < 5 * 86400:
            run("pbcopy", input=t)
            run("open", "https://developers.facebook.com/tools/debug/accesstoken/")
            t = ask_copy('Make it last: paste (Cmd+V), press Debug, scroll down, press "Extend Access Token" and copy the NEW token.', lambda v, old=t: tok(v) and v != old)
        pages = call(f"{GRAPH}/me/accounts", form={"limit": 100, "fields": "id,name,access_token", "access_token": t}).get("data", [])
        if not pages:
            sys.exit("No Page was ticked. Generate the token again with the Page ticked, then re-run this.")
        for i, p in enumerate(pages, 1):
            print(f"  {i}. {p['name']}")
        n = input("Type the number of the Page for the Jesus Reels: ").strip()
        while not (n.isdigit() and 1 <= int(n) <= len(pages)):
            n = input("Please type one of the numbers above: ").strip()
        page = pages[int(n) - 1]
        save("META_PAGE_ID", page["id"])
        save("META_PAGE_ACCESS_TOKEN", page["access_token"])
        print(f"  Page: {page['name']}")
    print("\nChecking every connection on GitHub...")
    ok = run("gh", "workflow", "run", "manual.yml", "-R", REPO, "-f", "action=bootstrap").returncode == 0
    print("Started. You can close this window." if ok else "All keys are saved, but the check did not start. Open Actions > Manual control > bootstrap.")


if __name__ == "__main__":
    main()
