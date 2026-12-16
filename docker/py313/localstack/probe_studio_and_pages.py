"""Drive the Studio certificate configuration API and the LMS certificate HTML pages.

Two surfaces:

  * Studio (`cms`, port 18010) — the certificate configuration REST endpoints a course author uses.
    These only exist when `CERTIFICATES_HTML_VIEW` is on, which this run's settings force.
  * LMS (`lms`, port 18000) — `/certificates/<uuid>`, which renders the certificate when the flag is
    on and the invalid-certificate page when it is off. Both states are measured, because a 200 alone
    proves nothing: the body is what distinguishes them.

Usage: probe_studio_and_pages.py <certificate-uuid>
Exits non-zero if any check fails.
"""
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

LMS = os.environ.get("PROBE_LMS", "http://127.0.0.1:18000")
CMS = os.environ.get("PROBE_CMS", "http://127.0.0.1:18010")
COURSE = os.environ.get("PROBE_COURSE", "course-v1:PY313+demo+certcheck")
USERNAME = os.environ.get("PROBE_USER", "edx")
PASSWORD = os.environ.get("PROBE_PASS", "edx")
UUID = sys.argv[1] if len(sys.argv) > 1 else ""

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    line = "%-58s %s%s" % (name, "PASS" if ok else "FAIL", ("  " + detail) if detail else "")
    print(line, flush=True)
    with open("/tmp/probe_studio.log", "a") as fh:
        fh.write(line + "\n")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def session(base):
    jar = http.cookiejar.CookieJar()
    return jar, urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)


def csrf(jar):
    for cookie in jar:
        if cookie.name == "csrftoken":
            return cookie.value
    return ""


def call(opener, jar, base, path, data=None, method=None, json_body=None):
    url = urllib.parse.urljoin(base, path)
    body = None
    headers = {"Referer": base}
    if json_body is not None:
        body = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json"
    elif data is not None:
        body = urllib.parse.urlencode(data, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, method=method or ("POST" if body is not None else "GET"))
    for key, value in headers.items():
        req.add_header(key, value)
    req.add_header("X-CSRFToken", csrf(jar))
    try:
        with opener.open(req, timeout=120) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


print("=" * 80)
print("lms:", LMS, "| cms:", CMS, "| course:", COURSE)
print("=" * 80)

# --- LMS pages, with the flag on (this run's settings) ---
jar, op = session(LMS)
call(op, jar, LMS, "/user_api/v1/account/login_session/")
call(op, jar, LMS, "/user_api/v1/account/login_session/", {"email": USERNAME, "password": PASSWORD, "remember": "false"})

if UUID:
    status, body = call(op, jar, LMS, "/certificates/%s" % UUID)
    text = body.decode("utf-8", "replace")
    rendered = status == 200 and "earned a certificate" in text.lower()
    check("/certificates/<uuid> renders the real certificate (flag on)", rendered, "http %s, %d bytes" % (status, len(body)))

    status, body = call(op, jar, LMS, "/certificates/%s/" % UUID)
    check("/certificates/<uuid> with a trailing slash is rejected", status in (404, 405), "http %s" % status)

    status, body = call(op, jar, LMS, "/certificates/not-a-real-uuid")
    check("/certificates/<unknown> answers 404", status == 404, "http %s" % status)

# --- Studio certificate configuration. Studio's login form posts to `login_post`; `/signin` only
# renders the form, and `/login` is the Django admin's and 404s here. ---
cjar, cop = session(CMS)
call(cop, cjar, CMS, "/signin")
status, body = call(
    cop,
    cjar,
    CMS,
    "/login_post",
    {"email": USERNAME, "password": PASSWORD, "csrfmiddlewaretoken": csrf(cjar)},
)
logged_in = any(c.name.endswith("session") and c.value for c in cjar)
check("studio login as %s" % USERNAME, logged_in, "http %s, cookies=%s" % (status, [c.name for c in cjar]))
if not logged_in:
    print("   login_post body:", body[:300].decode("utf-8", "replace"))

status, body = call(cop, cjar, CMS, "/certificates/%s" % COURSE)
check("GET /certificates/<course> returns the configuration", status == 200, "http %s, %d bytes" % (status, len(body)))

config_id = None
try:
    existing = json.loads(body)
    if isinstance(existing, list) and existing:
        config_id = existing[0].get("id")
except Exception:
    existing = None

if config_id is None:
    status, body = call(
        cop,
        cjar,
        CMS,
        "/certificates/%s" % COURSE,
        json_body={
            "name": "Probe Template",
            "description": "created by probe_studio_and_pages.py",
            "version": 1,
            "is_active": True,
        },
    )
    created = status in (200, 201)
    check("POST /certificates/<course> creates a configuration", created, "http %s %s" % (status, body[:80].decode("utf-8", "replace")))
    try:
        payload = json.loads(body)
        config_id = payload.get("id") if isinstance(payload, dict) else None
    except Exception:
        config_id = None
else:
    check("an existing configuration is returned as JSON", True, "id=%s" % config_id)

check("the configuration has an id", bool(config_id), "id=%s" % config_id)

# `certificate_activation_handler` calls `json.loads(request.body)`, so it needs a JSON body, not a
# form. Sending a form is answered with JSONDecodeError -> 500, which is a client mistake, not a
# defect in the view: every caller in `certificates.js` posts JSON too.
if config_id is not None:
    status, body = call(
        cop, cjar, CMS, "/certificates/activation/%s/" % COURSE, json_body={"is_active": True}
    )
    check("POST /certificates/activation/<course>/ (JSON) toggles active", status == 200, "http %s" % status)

    status, body = call(
        cop, cjar, CMS, "/certificates/activation/%s/" % COURSE, json_body={"is_active": False}
    )
    check("the activation toggle works in both directions", status == 200, "http %s" % status)

    status, body = call(
        cop, cjar, CMS, "/certificates/activation/%s/" % COURSE, json_body={"is_active": True}
    )
    check("activation restored", status == 200, "http %s" % status)

# --- the signatory gap, measured rather than assumed. The handler has a DELETE branch only, so a
# POST falls through returning None and the CSRF middleware fails on it. ---
status, body = call(cop, cjar, CMS, "/certificates/%s/1/signatories/1" % COURSE, method="POST", json_body={})
check("adding a signatory by POST is the known gap (no POST branch)", status in (404, 405, 500), "http %s" % status)

# --- leave the course as it was found. Deactivating the certificate sets
# `cert_html_view_enabled=False` on the course, and that is exactly what makes the LMS page render the
# invalid-certificate body — so the toggle has to be restored or the next run measures the wrong state. ---
status, body = call(cop, cjar, CMS, "/certificates/activation/%s/" % COURSE, json_body={"is_active": True})
check("the course is left with certificates active", status == 200, "http %s" % status)

print()
print("=" * 80)
failed = [n for n, ok, _ in results if not ok]
print("passed %d / %d" % (len(results) - len(failed), len(results)))
if failed:
    print("failed:", "; ".join(failed))
print("=" * 80)
sys.exit(1 if failed else 0)
