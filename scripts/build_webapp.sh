#!/bin/sh
# Build the deployable Mini App with nothing but a POSIX shell: same serving files as
# scripts/build_webapp.py (index.html, static/*, _headers, _redirects), for build images that
# may not ship python3 (some static/CDN builders). The Python build also writes README.md with
# per-host snippets (Render, Netlify, Cloudflare Pages, Vercel, nginx) - the README written here
# points at docs/DEPLOY.md for those instead.
#
#     sh scripts/build_webapp.sh https://vps.example.com
#     BOT_API_URL=https://vps.example.com sh scripts/build_webapp.sh
#
# No argument and no BOT_API_URL builds the same-origin variant (the bot serving the app itself).
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
src="$root/webapp"
out="$root/webapp-dist"

api_base=${1:-${BOT_API_URL:-}}
while [ "${api_base%/}" != "$api_base" ]; do api_base=${api_base%/}; done

case "$api_base" in
    "") ;;
    https://*) ;;
    *)
        printf 'API base must be an https address (Telegram only opens https web apps): %s\n' "$api_base" >&2
        exit 1
        ;;
esac

# The hosts build this folder themselves; with no base, or a base pointing at the site's own
# address, the app would call the static host and every API request would die on /index.html.
if [ "${RENDER:-}" = "true" ] || [ "${NETLIFY:-}" = "true" ]; then
    if [ "${NETLIFY:-}" = "true" ]; then host=Netlify; else host=Render; fi
    site=${URL:-${DEPLOY_PRIME_URL:-${RENDER_EXTERNAL_URL:-}}}
    if [ -z "$api_base" ]; then
        printf 'same-origin build on %s: the app would call the static site, not the bot.\n' "$host" >&2
        printf "Set BOT_API_URL to the bot's public https address (Netlify: Site settings ->\nEnvironment variables; Render: the static site's Environment), then redeploy.\n" >&2
        exit 1
    fi
    if [ -n "$site" ] && [ "${site%/}" = "$api_base" ]; then
        printf "BOT_API_URL is this %s site's own address (%s); it must be the BOT's public https\naddress - that is where the API the app calls lives.\n" "$host" "$site" >&2
        exit 1
    fi
fi

csp="default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; connect-src 'self'"
if [ -n "$api_base" ]; then csp="$csp $api_base"; fi
csp="$csp; img-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors https://web.telegram.org https://*.telegram.org; form-action 'none'"

rm -rf "$out"
mkdir -p "$out/static"
cp "$src/logo.png" "$out/static/logo.png"
cp "$src/app.js" "$out/static/app.js"
cp "$src/app.css" "$out/static/app.css"

# the API base goes in its own script file, loaded before app.js: the CSP in _headers
# (script-src 'self') blocks inline <script>, so an inline assignment would never run
if [ -n "$api_base" ]; then
    printf 'window.API_BASE="%s";\n' "$api_base" > "$out/static/config.js"
    awk '{
        if ($0 == "<script src=\"/static/app.js\"></script>") {
            print "<script src=\"/static/config.js\"></script>"
        }
        print
    }' "$src/index.html" > "$out/index.html"
    if ! grep -q '/static/config.js' "$out/index.html"; then
        printf 'index.html changed: the app.js script tag was not found to load API_BASE before\n' >&2
        exit 1
    fi
else
    cp "$src/index.html" "$out/index.html"
fi

{
    printf '# every path is the app shell (see _redirects): the CSP has to cover all of them, not just /\n'
    printf '/*\n  Content-Security-Policy: %s\n' "$csp"
    printf "# permissive cache for assets only; the shell keeps the host's revalidate, so deploys show at once\n"
    printf '/static/*\n  Cache-Control: public, max-age=3600\n'
} > "$out/_headers"

{
    printf '# any unknown path is the app shell (the app is one page); keep 200 so relative assets resolve\n'
    printf '/*  /index.html  200\n'
} > "$out/_redirects"

{
    printf '# vpsbot Mini App - static hosting build\n\n'
    printf 'This folder is the Mini App ready for any static host. The API it calls\n'
    if [ -n "$api_base" ]; then printf '(`%s`)\n' "$api_base"; else printf '(same origin)\n'; fi
    printf 'is served by the **bot itself**.\n\n'
    printf 'Built by `scripts/build_webapp.sh` (no Python needed). The Python build\n'
    printf '(`scripts/build_webapp.py`) writes the same files plus a longer README with ready-to-paste\n'
    printf 'Render, Netlify, Cloudflare Pages, Vercel and nginx config; docs/DEPLOY.md has them too.\n\n'
    printf '_headers and _redirects are read by Netlify and Cloudflare Pages. Render and Vercel ignore\n'
    printf 'them: copy the Content-Security-Policy value from _headers into the service headers and\n'
    printf 'rewrite /* to /index.html, or deep links like /queue lose both the policy and the shell.\n'
} > "$out/README.md"

printf 'built webapp-dist/ for static hosting (shell build)'
if [ -n "$api_base" ]; then printf ' - API base: %s\n' "$api_base"; else printf ' - same-origin API (the bot serves it)\n'; fi
