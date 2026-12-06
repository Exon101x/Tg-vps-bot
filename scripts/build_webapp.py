"""Build the deployable Mini App for static hosting (Netlify, Cloudflare Pages, Render, Vercel,
GitHub Pages, or your own nginx): rewrites webapp/ into webapp-dist/ with

  * root-relative asset paths (a static host serves from its root, not from /static/),
  * static/config.js carrying window.API_BASE (the bot's public address) - a separate file,
    because the CSP this build ships allows same-origin scripts only and blocks inline ones,
  * a small _headers file (Netlify/Cloudflare) and _redirects for SPA-ish 404s -> /.

The bot serves the same app itself at /app; this build only exists for the split setup:

    python scripts/build_webapp.py https://vps.example.com
    python scripts/build_webapp.py            # API_BASE from BOT_API_URL, else same-origin

Netlify connected to the repo deploys this on every push: the committed netlify.toml runs the
script, so set BOT_API_URL (the bot's public https address) in Site settings -> Environment
variables first. On Netlify a same-origin build is always wrong (the origin there is the static
site, not the bot) and fails the deploy with the fix in the message.

Then point the static host's output directory at webapp-dist/, and on the bot set
ALLOWED_ORIGINS to the host the app is served from (see DEPLOY.md, 'Hosting the Mini App
elsewhere'). The webapp/ sources stay the single source of truth: rerun after editing them.
"""
import json
import os
import shutil
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SRC = os.path.join(ROOT, "webapp")
OUT = os.path.join(ROOT, "webapp-dist")


def host_guard(api_base):
    """Static hosts build this folder on their own machines, where a same-origin build ships an
    app that calls the static site instead of the bot: with no base at all, or a base equal to
    the site's own address, every API request dies on the /index.html fallback. Netlify and
    Render both mark their build environment (NETLIFY=true / RENDER=true), so the deploy fails
    with the fix instead of going live broken. Local builds are untouched."""
    for host, flag, url_var in (("Netlify", "NETLIFY", "DEPLOY_PRIME_URL"),
                                ("Render", "RENDER", "RENDER_EXTERNAL_URL")):
        if os.getenv(flag) != "true":
            continue
        site = (os.getenv("URL") or os.getenv(url_var) or "").rstrip("/")
        if not api_base:
            sys.exit(f"same-origin build on {host}: the app would call the static site, not the bot.\n"
                     "Set BOT_API_URL to the bot's public https address (Netlify: Site settings ->\n"
                     "Environment variables; Render: the static site's Environment), then redeploy.")
        if site and api_base == site:
            sys.exit(f"BOT_API_URL is this {host} site's own address ({site}); it must be the BOT's\n"
                     "public https address - that is where the API the app calls lives.")


def csp_policy(api_base):
    """The policy this build is served with: the bot's own CSP plus the API host, which only a
    split deployment (static host + bot API) has to allow. One string feeds _headers and the
    nginx / Vercel snippets in the README, so no host ends up shipping a different policy."""
    return ("default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; "
            f"connect-src 'self'{f' {api_base}' if api_base else ''}; img-src 'self' data:; "
            "object-src 'none'; base-uri 'self'; "
            "frame-ancestors https://web.telegram.org https://*.telegram.org; form-action 'none'")


def headers_file(api_base):
    """Netlify/Cloudflare _headers: cache policy plus a CSP shaped like the one the bot itself
    sends - the difference being connect-src, which must allow the API host.

    The CSP belongs on /* and not on /: _redirects rewrites every unknown path to the app
    shell, so a rule for "/" alone left deep links (/queue, /admin, any pushState route) with
    no policy at all. Cache-Control stays off /* on purpose - a host that applies both /* and
    /static/* sends the two values joined (no-cache, public, max-age=3600) and caches then
    treat the asset as stale; hosts already revalidate HTML by default."""
    csp = csp_policy(api_base)
    return f"""\
# every path is the app shell (see _redirects): the CSP has to cover all of them, not just /
/*
  Content-Security-Policy: {csp}
# permissive cache for assets only; the shell keeps the host's revalidate, so deploys show at once
/static/*
  Cache-Control: public, max-age=3600
"""


REDIRECTS = """\
# any unknown path is the app shell (the app is one page); keep 200 so relative assets resolve
/*  /index.html  200
"""


def readme(api_base):
    host = "https://your-app.pages.dev"
    csp = csp_policy(api_base)
    return f"""# vpsbot Mini App - static hosting build

This folder is the Mini App ready for any static host. The API it calls
{f"(`{api_base}`)" if api_base else "(same origin)"} is served by the **bot itself**;
rebuild with `python scripts/build_webapp.py <your-bot-https-address>` if that changes.

Deploy this folder, then on the bot set one variable:

    ALLOWED_ORIGINS={host}     # the address the host gave you

(Also fine as a comma list. `WEBAPP_URL` origins are always allowed.)

## Cloudflare Pages (recommended: free, fast, no build)

Dashboard -> Workers & Pages -> Create -> Pages -> Upload assets: drop this folder.
Note the `https://<name>.pages.dev` address it prints.

## Netlify

Two ways:

* **Git-connected (recommended)**: the repo's `netlify.toml` builds this folder on every push.
  In Netlify: Add new site -> Import an existing project -> GitHub -> this repo. Before the
  first deploy, set `BOT_API_URL` to the bot's public https address (Site settings ->
  Environment variables). The build refuses to ship an app that would call the static site
  instead of the bot, with the fix in the message.
* **Drag and drop**: drag this folder onto https://app.netlify.com/drop, or
  `netlify deploy --dir webapp-dist`.

The `_headers` and `_redirects` files are already here and are picked up automatically.

## Vercel

Point a project's output directory at `webapp-dist/`, or `vercel deploy --prebuilt` with it.
Vercel ignores `_headers`/`_redirects`, so drop this `vercel.json` next to the folder's files:
it carries the same policy and the same deep-link fallback the underscore files give the
other hosts.

```json
{{
  "rewrites": [{{ "source": "/(.*)", "destination": "/index.html" }}],
  "headers": [
    {{
      "source": "/(.*)",
      "headers": [{{ "key": "Content-Security-Policy", "value": "{csp}" }}]
    }},
    {{
      "source": "/static/(.*)",
      "headers": [{{ "key": "Cache-Control", "value": "public, max-age=3600" }}]
    }}
  ]
}}
```

## Render (static site)

Render serves static sites from its CDN and ignores `_headers`/`_redirects`, so the policy and
the deep-link fallback come from the service's own settings. New -> Static Site -> this repo,
then:

    Build Command:      sh scripts/build_webapp.sh
    Publish Directory:  webapp-dist
    Environment:        BOT_API_URL = https://<your-bot>.onrender.com

`build_webapp.sh` is POSIX shell and needs nothing installed - no python3, no pip - so it cannot
fail on a build image that lacks an interpreter; it reads `BOT_API_URL` and bakes that address
into the app. On Render's build machines a missing or self-pointing base fails the build rather
than shipping an app that calls the CDN. (`python3 scripts/build_webapp.py` writes the same files
plus this longer README; use it where python3 is present.) A build log that says
`python3: not found` means the image has no interpreter - the shell build above is the fix and
needs nothing else. Add the headers and the rewrite under Settings -> Headers / Redirects &
Rewrites, or keep all of it in a Blueprint service block:

```yaml
services:
  - type: web
    runtime: static
    name: vpsbot-app
    buildCommand: sh scripts/build_webapp.sh   # POSIX shell: no python3 on the build image needed
    staticPublishPath: ./webapp-dist
    envVars:
      - key: BOT_API_URL
        sync: false                     # the bot's public https address, not this site's
    routes:
      - type: rewrite
        source: /*
        destination: /index.html        # every unknown path is the app shell
    headers:
      - path: /*
        name: Content-Security-Policy
        value: "{csp}"
      - path: /static/*
        name: Cache-Control
        value: public, max-age=3600
```

The repo's root `render.yaml` now ships both services (bot + static app), so a fork deploys both at once.
This block is the standalone static service for deploying only the app, or for customising the service:

## Your own nginx (on the same or another VPS)

nginx ignores `_headers` too - paste this into the site's server block. The policy goes at
server level (or into every `location`) because nginx only inherits `add_header` where a block
adds none of its own; that keeps it on deep links such as `/queue`, not only on `/`.

```nginx
server {{
    listen 443 ssl;
    server_name app.example.com;
    root /var/www/vpsbot-webapp;     # this folder
    index index.html;

    # identical to this build's _headers policy
    add_header Content-Security-Policy "{csp}" always;

    location / {{
        try_files $uri /index.html;  # every unknown path is the app shell
    }}
    location /static/ {{
        expires 1h;                  # assets; expires sets Cache-Control without add_header
        try_files $uri =404;
    }}
}}
```

## After deploying

* set `ALLOWED_ORIGINS` on the bot and restart it,
* in BotFather -> /mybots -> Bot Settings -> Menu Button (or the bot's `WEBAPP_URL`),
  point the app at `{host}`.

Sign-in needs no setup: every request carries Telegram's initData signature, which
the bot verifies - from any origin.
"""



def build(api_base):
    api_base = (api_base or "").strip().rstrip("/")
    if api_base and not api_base.startswith("https://"):
        sys.exit(f"API base must be an https address (Telegram only opens https web apps): {api_base!r}")
    host_guard(api_base)
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(os.path.join(OUT, "static"))
    shutil.copy2(os.path.join(SRC, "logo.png"), os.path.join(OUT, "static", "logo.png"))

    js = open(os.path.join(SRC, "app.js"), encoding="utf-8").read()
    css = open(os.path.join(SRC, "app.css"), encoding="utf-8").read()
    html = open(os.path.join(SRC, "index.html"), encoding="utf-8").read()

    with open(os.path.join(OUT, "static", "app.js"), "w", encoding="utf-8") as f:
        f.write(js)
    with open(os.path.join(OUT, "static", "app.css"), "w", encoding="utf-8") as f:
        f.write(css)

    # the API base goes in its own script file, loaded before app.js: the CSP in _headers
    # (script-src 'self') blocks inline <script>, so an inline assignment would never run
    if api_base:
        with open(os.path.join(OUT, "static", "config.js"), "w", encoding="utf-8") as f:
            f.write(f"window.API_BASE={json.dumps(api_base)};\n")
        html = html.replace('<script src="/static/app.js"></script>',
                            '<script src="/static/config.js"></script>\n'
                            '<script src="/static/app.js"></script>')
        if "/static/config.js" not in html:
            sys.exit("index.html changed: the app.js script tag was not found to load API_BASE before")
    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    with open(os.path.join(OUT, "_headers"), "w", encoding="utf-8") as f:
        f.write(headers_file(api_base))
    with open(os.path.join(OUT, "_redirects"), "w", encoding="utf-8") as f:
        f.write(REDIRECTS)
    with open(os.path.join(OUT, "README.md"), "w", encoding="utf-8") as f:
        f.write(readme(api_base))

    print(f"built {os.path.relpath(OUT, ROOT)}/ for static hosting"
          + (f" - API base: {api_base}" if api_base else " - same-origin API (the bot serves it)"))


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else os.getenv("BOT_API_URL", "")
    build(base)
