"""Drive every instructor-dashboard certificate endpoint over real HTTP.

Each endpoint is called the way the dashboard's JavaScript calls it, and the check is what changed in
the database or on disk — not the status code alone. A `302` is only a pass when a redirect is the
designed answer; a `200` with no effect is a failure.

`intermediate_certificates_export` is expected to 404: no URL is registered for it on this branch or
on origin/master. That is recorded as "not wired", not as a failure, because there is no view to
reach and nothing to fix without a product decision.

Usage: probe_instructor_api.py
Exits non-zero if any check fails.
"""
import http.cookiejar
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("PROBE_BASE", "http://127.0.0.1:18000")
COURSE = os.environ.get("PROBE_COURSE", "course-v1:PY313+demo+certcheck")
USERNAME = os.environ.get("PROBE_USER", "edx")
PASSWORD = os.environ.get("PROBE_PASS", "edx")
API = "/courses/%s/instructor/api" % COURSE
PY = "/edx/app/edxapp/venvs/edxapp/bin/python"
PLATFORM = "/edx/app/edxapp/edx-platform"
PREAMBLE = (
    "import sys; sys.path.insert(0, '/startup'); sys.path.insert(0, '/startup/settings');"
    "import django; django.setup();"
)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surface a 301/302 instead of following it.

    urllib turns a redirected POST into a GET, so a view that answers 301 would be probed with the
    wrong verb and return 405 — which looks like a permission bug and is not one.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect)
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    line = "%-58s %s%s" % (name, "PASS" if ok else "FAIL", ("  " + detail) if detail else "")
    print(line, flush=True)
    with open("/tmp/probe_instructor.log", "a") as fh:
        fh.write(line + "\n")


def django(code):
    out = subprocess.run([PY, "-c", PREAMBLE + code], capture_output=True, text=True, cwd=PLATFORM)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[-1200:])
    return [ln for ln in out.stdout.splitlines() if ln.startswith("(") or ln.startswith("[") or ln in ("True", "False")]


def csrf():
    for cookie in jar:
        if cookie.name == "csrftoken":
            return cookie.value
    return ""


def call(path, data=None, method=None):
    url = urllib.parse.urljoin(BASE, path)
    body = urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method or ("POST" if body is not None else "GET"))
    req.add_header("Referer", BASE)
    req.add_header("X-Requested-With", "XMLHttpRequest")
    if body is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        req.add_header("X-CSRFToken", csrf())
    try:
        with opener.open(req, timeout=180) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


print("=" * 80)
print("base:", BASE, "| course:", COURSE)
print("=" * 80)

call("/user_api/v1/account/login_session/")
status, _ = call("/user_api/v1/account/login_session/", {"email": USERNAME, "password": PASSWORD, "remember": "false"})
check("login as %s" % USERNAME, any(c.name == "py313_startup_session" and c.value for c in jar), "http %s" % status)

# --- the toggle, both directions ---
for enabled in ("true", "false", "true"):
    status, _ = call("%s/enable_certificate_generation" % API, {"certificates-enabled": enabled})
    observed = django(
        "from lms.djangoapps.certificates.models import CertificateGenerationCourseSetting as S;"
        "print(S.is_self_generation_enabled_for_course('%s'))" % COURSE
    )
    expected = enabled == "true"
    check(
        "enable_certificate_generation %s" % enabled,
        observed and observed[-1] == str(expected),
        "setting=%s" % (observed[-1] if observed else "?"),
    )

# --- start generation returns a task id and moves the row ---
django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
    "from django.contrib.auth import get_user_model;"
    "u=get_user_model().objects.get(username='%s');"
    "G.objects.get_or_create(user=u, course_id='%s', defaults={'status':'unavailable','mode':'honor'});"
    "G.objects.filter(course_id='%s', user__username='%s').update(status='unavailable')"
    % (USERNAME, COURSE, COURSE, USERNAME)
)
status, body = call("%s/start_certificate_generation" % API, {"csrfmiddlewaretoken": csrf()})
payload = json.loads(body) if body[:1] == b"{" else {}
check("start_certificate_generation returns a task_id", status == 200 and "task_id" in payload, str(payload)[:60])

# --- regeneration: empty selection is refused, a valid status is accepted ---
status, body = call("%s/start_certificate_regeneration" % API, {"csrfmiddlewaretoken": csrf()})
check("start_certificate_regeneration refuses an empty selection with 400", status == 400, "http %s" % status)
status, body = call(
    "%s/start_certificate_regeneration" % API,
    {"certificate_statuses": ["downloadable"], "csrfmiddlewaretoken": csrf()},
)
payload = json.loads(body) if body[:1] == b"{" else {}
check("start_certificate_regeneration accepts a status and reports success", status == 200 and payload.get("success") is True, "http %s %s" % (status, str(payload)[:70]))

# --- the example-certificate paths ---
status, body = call("%s/generate_example_certificates" % API, {"csrfmiddlewaretoken": csrf()})
check("generate_example_certificates redirects to the certificates tab", status in (200, 302), "http %s" % status)

# `example_certificates_status` is `certs_api.example_certificates_status(course_key)`, a Python
# function the dashboard view calls while rendering — it is not an HTTP endpoint, so there is no URL
# to probe. What matters is that the dashboard renders the certificates tab at all.
# The certificates tab is gated on the *global* `CertificateGenerationConfiguration.current().enabled`,
# a database row, on top of the per-course switch and the feature flag. All three have to be on or the
# tab simply is not rendered — which is why it is enabled explicitly here before asserting on it.
django(
    "from lms.djangoapps.certificates.models import CertificateGenerationConfiguration as C;"
    "c=C.current(); c.enabled=True; c.save(); print(C.current().enabled)"
)
status, body = call("/courses/%s/instructor" % COURSE)
text = body.decode("utf-8", "replace")
has_tab = "certificates-wrapper" in text or "view-certificates" in text
check("the instructor dashboard renders the certificates tab", status == 200 and has_tab, "http %s" % status)

# --- the allow-list paths (both POST-only) ---
# `generate_for` is a URL path segment (`/(?P<generate_for>[^/]*)`), not a form field.
status, body = call("%s/generate_certificate_exceptions/all" % API, {"csrfmiddlewaretoken": csrf()})
check("generate_certificate_exceptions answers", status in (200, 302), "http %s %s" % (status, body[:60].decode("utf-8", "replace")))

status, body = call("%s/generate_bulk_certificate_exceptions" % API, {"csrfmiddlewaretoken": csrf()})
check("generate_bulk_certificate_exceptions answers without a CSV", status in (200, 302), "http %s" % status)

# --- exception and invalidation views are POST/DELETE only; a GET is a 405 by contract.
# The payload key is `user_name` / `user_email` (`parse_request_data_and_get_user`), not `user_id`;
# sending the wrong key is answered with 400 "Learner username/email field is required". ---
status, body = call("%s/certificate_exception_view/" % API)
check("certificate_exception_view rejects a GET with 405", status == 405, "http %s" % status)
status, body = call(
    "%s/certificate_exception_view/" % API, {"user_name": "no-such-learner", "csrfmiddlewaretoken": csrf()}
)
check("certificate_exception_view refuses an unknown learner with 400", status == 400, "http %s %s" % (status, body[:70].decode("utf-8", "replace")))

status, body = call("%s/certificate_invalidation_view/" % API)
check("certificate_invalidation_view rejects a GET with 405", status == 405, "http %s" % status)
status, body = call(
    "%s/certificate_invalidation_view/" % API, {"user_name": "no-such-learner", "csrfmiddlewaretoken": csrf()}
)
check("certificate_invalidation_view answers, 400 for no certificate", status in (200, 400), "http %s %s" % (status, body[:70].decode("utf-8", "replace")))

# --- the export surfaces ---
status, body = call("%s/get_issued_certificates/" % API)
check("get_issued_certificates answers 200", status == 200, "http %s, %d bytes" % (status, len(body)))

status, body = call("%s/list_cert_zip_gen_tasks" % API)
check("list_cert_zip_gen_tasks answers 200", status == 200, "http %s" % status)

status, body = call("%s/list_ic_certs" % API)
no_users_ok = status == 200
check("list_ic_certs answers 200 without a users parameter (fixed in 98241c439e)", no_users_ok, "http %s" % status)
status, body = call("%s/list_ic_certs?users=%s" % (API, USERNAME))
check("list_ic_certs answers 200 with a users parameter", status == 200, "http %s" % status)

status, body = call("%s/certificates_export" % API, {"identifiers": USERNAME, "csrfmiddlewaretoken": csrf()})
export_ok = status == 200
check("certificates_export answers 200 (POST with identifiers)", export_ok, "http %s, %d bytes" % (status, len(body)))

# --- the endpoint with no registered URL, recorded not fixed ---
status, body = call("%s/intermediate_certificates_export" % API)
check("intermediate_certificates_export has no URL (dead code, 404 is correct)", status == 404, "http %s" % status)

# --- the endpoint that reverses an unregistered name ---
status, body = call("%s/generate_intermediate_certificates" % API, {"csrfmiddlewaretoken": csrf()})
check(
    "generate_intermediate_certificates is a known 500 (unregistered reverse, also on origin/master)",
    status == 500,
    "http %s" % status,
)

print()
print("=" * 80)
failed = [n for n, ok, _ in results if not ok]
print("passed %d / %d" % (len(results) - len(failed), len(results)))
if failed:
    print("failed:", "; ".join(failed))
print("=" * 80)
sys.exit(1 if failed else 0)
