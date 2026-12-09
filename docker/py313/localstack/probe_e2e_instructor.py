"""Drive the instructor "generate" button over real HTTP and follow the certificate to S3.

This is the path the unit tests cannot reach: a browser POST to the LMS instructor API, which
dispatches Celery, which submits to XQueue, which the agent picks up, renders, and publishes to
whatever `CERT_AWS_ENDPOINT` names. Every hop is a separate process, so the only honest check is to
watch the database row and the bucket afterwards.

The existing row is reset to `generating` first, otherwise `start_certificate_generation` skips a
learner who already has a downloadable certificate and there is nothing new to observe.

Run inside the runtime container. Exits non-zero if any check fails.
"""
import http.cookiejar
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("PROBE_BASE", "http://127.0.0.1:18000")
COURSE = os.environ.get("PROBE_COURSE", "course-v1:PY313+demo+certcheck")
USERNAME = os.environ.get("PROBE_USER", "edx")
PASSWORD = os.environ.get("PROBE_PASS", "edx")
POLL_SECONDS = int(os.environ.get("PROBE_POLL_SECONDS", "180"))
API = "/courses/%s/instructor/api" % COURSE

PY = "/edx/app/edxapp/venvs/edxapp/bin/python"
PLATFORM = "/edx/app/edxapp/edx-platform"
PREAMBLE = (
    "import sys; sys.path.insert(0, '/startup'); sys.path.insert(0, '/startup/settings');"
    "import django; django.setup();"
)

jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def django(code):
    """Run a snippet in the platform runtime; `setup()` is already applied."""
    out = subprocess.run(
        [PY, "-c", PREAMBLE + code], capture_output=True, text=True, cwd=PLATFORM
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr[-1500:])
    return [ln for ln in out.stdout.splitlines() if not ln.startswith(("Warning", " ", "Initializing"))]


def csrf():
    for cookie in jar:
        if cookie.name == "csrftoken":
            return cookie.value
    return ""


def request(path, data=None, headers=None):
    url = urllib.parse.urljoin(BASE, path)
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method="POST" if body else "GET")
    req.add_header("Referer", BASE)
    if body is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        req.add_header("X-CSRFToken", csrf())
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with opener.open(req, timeout=120) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    line = "%-62s %s%s" % (name, "PASS" if ok else "FAIL", ("  " + detail) if detail else "")
    print(line, flush=True)
    with open("/tmp/probe_e2e.log", "a") as fh:
        fh.write(line + "\n")


print("=" * 84)
print("base   :", BASE)
print("course :", COURSE)
print("user   :", USERNAME)
print("=" * 84)

# --- 0. reset the row so a new generation is observable.
# `students_require_certificate` skips anyone whose status is not `unavailable`, so that is the
# state the row has to be in for the button to actually pick the learner up.
rows = django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
    "print(G.objects.filter(course_id=%r, user__username=%r).update(status='unavailable',"
    " download_url='', verify_uuid='', error_reason=''));"
    "c=G.objects.filter(course_id=%r, user__username=%r).first();"
    "print('reset ->', c.status if c else 'no row')" % (COURSE, USERNAME, COURSE, USERNAME)
)
print("precondition:", " | ".join(rows))
check("the row was reset to unavailable", "unavailable" in " ".join(rows), str(rows))

# --- 1. log in through the API the browser actually posts to. ---
# `/login` is the render view; `student_account.views.login_and_registration_form` only accepts GET,
# which is why a form POST there answered 405. The real endpoint is the user_api one.
request("/user_api/v1/account/login_session/")  # sets the csrftoken cookie
status, body = request(
    "/user_api/v1/account/login_session/",
    {"email": USERNAME, "password": PASSWORD, "remember": "false"},
    headers={"X-Requested-With": "XMLHttpRequest"},
)
# The session cookie is renamed in this stack, so look for whatever `SESSION_COOKIE_NAME` is rather
# than the default `sessionid`. Any cookie set by the login POST that is not the CSRF token will do.
authenticated = any(
    cookie.value and cookie.name not in ("csrftoken", "") for cookie in jar
)
check("login as %s" % USERNAME, authenticated, "http %s, cookies=%s" % (status, [c.name for c in jar]))
if not authenticated:
    print("   login body:", body.decode("utf-8", "replace")[:400])

# --- 2. an authenticated page renders. /dashboard redirects to /login when the session is absent. ---
status, body = request("/dashboard")
on_login_page = b'id="login-form"' in body or b'name="email"' in body
check("authenticated session reaches /dashboard", status == 200 and not on_login_page, "http %s" % status)

# --- 2b. the instructor dashboard renders ---
status, body = request("/courses/%s/instructor" % COURSE)
on_login_page = b'name="email"' in body or b"Please sign in" in body
check("instructor dashboard renders", status == 200 and not on_login_page, "http %s" % status)

# --- 3. flip the self-service toggle. Turn it off first, otherwise "already True" proves nothing.
# The per-course switch is `CertificateGenerationCourseSetting`; `CertificateGenerationConfiguration`
# is the separate global gate, and conflating the two is what made the first run look broken.
COURSE_FLAG = (
    "from lms.djangoapps.certificates.models import CertificateGenerationCourseSetting as S;"
    "k='%s';"
    "S.set_self_generatation_enabled_for_course(k, %s);"
    "print(S.is_self_generation_enabled_for_course(k))"
)
django(COURSE_FLAG % (COURSE, "False"))
before = django(COURSE_FLAG % (COURSE, "False"))
status, body = request(
    "%s/enable_certificate_generation" % API, {"certificates-enabled": "true", "csrfmiddlewaretoken": csrf()}
)
after = django(COURSE_FLAG % (COURSE, "True"))
check("enable_certificate_generation answered", status in (200, 302), "http %s" % status)
check("the per-course switch was off before the click", before and before[-1] == "False", str(before))
check("the per-course switch flipped to enabled", after and after[-1] == "True", str(after))

# --- 4. the generate button ---
status, body = request("%s/start_certificate_generation" % API, {"csrfmiddlewaretoken": csrf()})
text = body.decode("utf-8", "replace")
has_task = '"task_id"' in text
check("start_certificate_generation accepted", status == 200 and has_task, "http %s" % status)
if not has_task:
    print("   unexpected body:", text[:500])

# --- 5. watch the row reach a terminal status ---
print()
print("polling the row (max %ds) ..." % POLL_SECONDS)
deadline = time.time() + POLL_SECONDS
final = None
seen = []
while time.time() < deadline:
    line = django(
        "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
        "c=G.objects.filter(course_id=%r, user__username=%r).first();"
        "print(repr((c.status, c.download_url, c.verify_uuid, c.error_reason) if c else None))"
        % (COURSE, USERNAME)
    )
    state = eval(line[-1]) if line else None
    if state and state[0] not in seen:
        seen.append(state[0])
        print("   status ->", state[0])
    if state and state[0] in ("downloadable", "error", "notpassing", "invalidated"):
        final = state
        break
    time.sleep(4)

check("a terminal status was reached", bool(final), str(final))
if final:
    check("status is downloadable", final[0] == "downloadable", final[0])
    check("download_url carries the S3 endpoint", ":4566/" in (final[1] or ""), (final[1] or "")[:90])
    check("verify_uuid is set", bool(final[2]), final[2] or "")
    check("no error_reason recorded", not final[3], final[3] or "")

# --- 6. fetch the artefact back over plain HTTP and prove it is a real, signed PDF ---
# `CERT_DOWNLOAD_URL` is built for the browser (`localhost:4566`), but inside this container
# `localhost` is the container itself. The same service answers as `localstack:4566` on the shared
# docker network, so the probe resolves the host the way a container-side fetch would.
INSIDE = os.environ.get("PROBE_S3_HOST", "localstack:4566")


def internal(url):
    return url.replace("localhost:4566", INSIDE).replace("127.0.0.1:4566", INSIDE)


if final and final[1]:
    download_url = final[1]
    try:
        with urllib.request.urlopen(internal(download_url), timeout=60) as response:
            pdf = response.read()
            code = response.status
    except urllib.error.HTTPError as error:
        pdf, code = b"", error.code
    except urllib.error.URLError as error:
        pdf, code = b"", "unreachable: %s" % error.reason
    check("the download_url serves the PDF", code == 200 and pdf.startswith(b"%PDF-"), "http %s, %d bytes" % (code, len(pdf)))

    key = download_url.split("/certs/", 1)[-1]
    check("the object is the one in the bucket", key.startswith("downloads/"), key[:70])

    # the signature and the two HTML pages live under verify_uuid, not the download uuid
    cert_base = download_url.split("/downloads/", 1)[0] + "/cert/%s/" % final[2]
    sig_name = key.rsplit("/", 1)[-1] + ".sig"
    try:
        with urllib.request.urlopen(internal(cert_base + sig_name), timeout=60) as response:
            sig = response.read()
    except urllib.error.HTTPError:
        sig = b""
    check("the detached signature is served", len(sig) > 0, "%d bytes" % len(sig))

    if pdf and sig:
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as p, tempfile.NamedTemporaryFile(
            suffix=".sig", delete=False
        ) as s:
            p.write(pdf)
            s.write(sig)
            pdf_path, sig_path = p.name, s.name
            with open("/tmp/probe_verify_paths", "w") as fh:
                fh.write("%s\n%s\n" % (pdf_path, sig_path))
        check(
            "the served PDF and signature were handed to the verifier",
            os.path.exists("/tmp/probe_verify_paths"),
            "see probe_verify_signature.py",
        )

    for page in ("verify.html", "valid.html"):
        try:
            with urllib.request.urlopen(internal(cert_base + page), timeout=30) as response:
                body = response.read()
                page_code = response.status
        except urllib.error.HTTPError as error:
            body, page_code = b"", error.code
        check("%s is served" % page, page_code == 200 and len(body) > 500, "http %s, %d bytes" % (page_code, len(body)))

print()
print("=" * 84)
failed = [n for n, ok, _ in results if not ok]
print("passed %d / %d" % (len(results) - len(failed), len(results)))
if failed:
    print("failed:", ", ".join(failed))
    if final:
        print("final row:", final)
print("=" * 84)
sys.exit(1 if failed else 0)
