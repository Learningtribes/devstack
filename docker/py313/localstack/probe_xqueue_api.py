"""Drive the XQueue API and the LMS callback endpoints the certificate pipeline uses.

Two surfaces, both required for a certificate to exist:

  * XQueue's own API — the agent authenticates, pulls a submission, posts a result.
  * The LMS callbacks — XQueue posts back into the platform, which flips the row.

XQueue authenticates with a session cookie, so every call has to share one cookie jar; calling
`get_queuelen` on a fresh connection returns `{"return_code": 1, "content": "login_required"}`, which
is a *correct* answer to an unauthenticated request and would pass a status-code-only assertion.
Every check here therefore looks at `return_code`, not the HTTP status.

Usage: probe_xqueue_api.py
Exits non-zero if any check fails.
"""
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

XQUEUE = os.environ.get("PROBE_XQUEUE", "http://xqueue:8000")
LMS = os.environ.get("PROBE_LMS", "http://127.0.0.1:18000")
QUEUE_USER = os.environ.get("PROBE_QUEUE_USER", "lms")
QUEUE_PASS = os.environ.get("PROBE_QUEUE_PASS", "")
QUEUE_NAME = os.environ.get("PROBE_QUEUE_NAME", "certificates")

jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    line = "%-58s %s%s" % (name, "PASS" if ok else "FAIL", ("  " + detail) if detail else "")
    print(line, flush=True)
    with open("/tmp/probe_xqueue.log", "a") as fh:
        fh.write(line + "\n")


def csrf():
    for cookie in jar:
        if cookie.name == "csrftoken":
            return cookie.value
    return ""


def call(path, data=None, base=XQUEUE):
    body = urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None
    req = urllib.request.Request(base + path, data=body, method="POST" if body else "GET")
    if body is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        req.add_header("X-CSRFToken", csrf())
        req.add_header("Referer", base)
    try:
        with opener.open(req, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def as_json(body):
    try:
        return json.loads(body)
    except Exception:
        return {}


print("=" * 80)
print("xqueue:", XQUEUE, "| lms:", LMS, "| queue:", QUEUE_NAME)
print("=" * 80)

# --- health, unauthenticated ---
status, body = call("/xqueue/status/")
payload = as_json(body)
check("GET /xqueue/status/ reports healthy", status == 200 and payload.get("return_code") == 0, str(payload.get("content"))[:40])

# --- an unauthenticated queue-length query must be refused, not served ---
status, body = call("/xqueue/get_queuelen/?queue_name=%s" % QUEUE_NAME)
payload = as_json(body)
check("an unauthenticated get_queuelen is refused", payload.get("return_code") == 1, str(payload.get("content"))[:40])

# --- login, and hold the session for the rest ---
call("/xqueue/login/")  # a GET first, so the csrftoken cookie exists
status, body = call("/xqueue/login/", {"username": QUEUE_USER, "password": QUEUE_PASS})
payload = as_json(body)
check("POST /xqueue/login/ authenticates", payload.get("return_code") == 0, str(payload.get("content"))[:40])

status, body = call("/xqueue/get_queuelen/?queue_name=%s" % QUEUE_NAME)
payload = as_json(body)
check("an authenticated get_queuelen answers", payload.get("return_code") == 0, "content=%s" % payload.get("content"))

# --- submit, then pull it back the way the agent does.
# `_is_valid_request` requires `lms_callback_url`, `lms_key` **and** `queue_name` in the header, and
# the header is what names the queue — not a separate form field. Omitting queue_name is answered
# with "Queue request has invalid format", which is the queue doing its job. ---
marker = "probe-%d" % os.getpid()
submission = {"action": "create", "username": "probe", "course_id": "course-v1:PY313+probe+xq", "probe": marker}
status, body = call(
    "/xqueue/submit/",
    {
        "xqueue_header": json.dumps(
            {
                "lms_callback_url": LMS + "/update_certificate",
                "lms_key": marker,
                "queue_name": QUEUE_NAME,
            }
        ),
        "xqueue_body": json.dumps({"xqueue_header": json.dumps({"submission_id": 1, "submission_key": marker}),
                                   "xqueue_body": json.dumps(submission)}),
    },
)
payload = as_json(body)
check("POST /xqueue/submit/ accepts the job", payload.get("return_code") == 0, str(payload.get("content"))[:40])

# `get_submission` reads `request.GET['queue_name']` only — a POST body is ignored, which is why a
# form-encoded queue_name is answered with "must provide parameter 'queue_name'".
status, body = call("/xqueue/get_submission/?queue_name=%s" % QUEUE_NAME)
payload = as_json(body)
content = payload.get("content") or ""
check("GET /xqueue/get_submission/ hands the job back", payload.get("return_code") == 0 and marker in content, str(content)[:80])

inner = as_json(content) if content else {}
inner_header = as_json(inner.get("xqueue_header", "{}"))

status, body = call(
    "/xqueue/put_result/",
    {
        "xqueue_header": json.dumps(inner_header),
        "xqueue_body": json.dumps({"action": "create", "url": LMS + "/probe.pdf", "verify_uuid": "probe"}),
    },
)
payload = as_json(body)
check("POST /xqueue/put_result/ stores the result", payload.get("return_code") == 0, str(payload.get("content"))[:40])

status, body = call("/xqueue/logout/", {"username": QUEUE_USER, "password": QUEUE_PASS})
payload = as_json(body)
check("POST /xqueue/logout/ ends the session", payload.get("return_code") == 0, str(payload.get("content"))[:40])

# --- the LMS callbacks the queue posts into ---
status, body = call("/update_certificate", base=LMS)
# Known pre-existing defect, identical on origin/master: the body is wrapped in
# `if request.method == "POST"` with no else, so a GET falls off the end and Django raises
# "didn't return an HttpResponse object" -> 500. Recorded, not fixed here.
check(
    "/update_certificate GET is a client error, not a 500",
    status in (400, 405),
    "http %s (500 = known defect, also on origin/master)" % status,
)
if status == 500:
    results[-1] = (results[-1][0], False, results[-1][2])

status, body = call("/request_certificate", base=LMS)
check("/request_certificate rejects GET with 405 (fixed in 98241c439e)", status == 405, "http %s" % status)

status, body = call("/update_example_certificate", base=LMS)
check("/update_example_certificate rejects a bare GET", status in (400, 405), "http %s" % status)

print()
print("=" * 80)
failed = [n for n, ok, _ in results if not ok]
print("passed %d / %d" % (len(results) - len(failed), len(results)))
if failed:
    print("failed:", "; ".join(failed))
print("=" * 80)
sys.exit(1 if failed else 0)
