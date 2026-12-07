"""Drive every certificate management command against the running stack.

Each command is run as a subprocess through `manage.py lms`, which is what an operator does. The
checks are deliberately about *observed effect*, not exit code alone: a command that prints nothing
and exits 0 has not been proven to do anything.

`delete_cert` / the agent's `delete_certificate` are listed separately as not implemented, because
`NotImplementedError` is the honest description and pretending otherwise would hide it.

Usage: probe_management_commands.py
Exits non-zero if any expectation is unmet.
"""
import json
import os
import subprocess
import sys

COURSE = os.environ.get("PROBE_COURSE", "course-v1:PY313+demo+certcheck")
USERNAME = os.environ.get("PROBE_USER", "edx")
PY = "/edx/app/edxapp/venvs/edxapp/bin/python"
PLATFORM = "/edx/app/edxapp/edx-platform"

PREAMBLE = (
    "import sys; sys.path.insert(0, '/startup'); sys.path.insert(0, '/startup/settings');"
    "import django; django.setup();"
)

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    line = "%-58s %s%s" % (name, "PASS" if ok else "FAIL", ("  " + detail) if detail else "")
    print(line, flush=True)
    with open("/tmp/probe_cmd.log", "a") as fh:
        fh.write(line + "\n")


def django(code):
    out = subprocess.run([PY, "-c", PREAMBLE + code], capture_output=True, text=True, cwd=PLATFORM)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[-1200:])
    return [ln for ln in out.stdout.splitlines() if not ln.startswith(("Warning", " ", "Initializing"))]


def manage(*args):
    env = dict(os.environ)
    # manage.py imports DJANGO_SETTINGS_MODULE by name, so the directory holding it has to be on
    # the path for the subprocess as well, not just for this interpreter.
    env["PYTHONPATH"] = "/startup:/startup/settings:" + env.get("PYTHONPATH", "")
    out = subprocess.run(
        [PY, "manage.py", "lms", *args],
        capture_output=True,
        text=True,
        cwd=PLATFORM,
        timeout=300,
        env=env,
    )
    return out.returncode, out.stdout + out.stderr


def reset(status="unavailable"):
    """Force the learner's row into `status`, creating it if an earlier step deleted it."""
    django(
        "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
        "from django.contrib.auth import get_user_model;"
        "u=get_user_model().objects.get(username=%r);"
        "G.objects.get_or_create(user=u, course_id=%r, defaults={'status':%r,'mode':'honor'});"
        "G.objects.filter(course_id=%r, user__username=%r).update(status=%r, download_url='',"
        " verify_uuid='', error_reason='')" % (USERNAME, COURSE, status, COURSE, USERNAME, status)
    )


def state():
    lines = django(
        "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
        "c=G.objects.filter(course_id=%r, user__username=%r).first();"
        "print(repr((c.status, c.download_url, c.verify_uuid) if c else None))" % (COURSE, USERNAME)
    )
    for line in reversed(lines):
        if line.startswith("("):
            return eval(line)
    return None


def status_of():
    current = state()
    return current[0] if current else None


print("=" * 80)
print("course:", COURSE, "| user:", USERNAME)
print("=" * 80)

# --- 1. ungenerated_certs: --noop should report, not write. --course is required. ---
reset("unavailable")
code, out = manage("ungenerated_certs", "--course", COURSE, "--noop")
check("ungenerated_certs --noop exits 0", code == 0, "exit %s" % code)
check("ungenerated_certs names the learner", USERNAME in out, out.strip().splitlines()[-1][:70] if out.strip() else "")
check("the no-op run left the row untouched", status_of() == "unavailable", str(state())[:60])

# --- 2. ungenerated_certs: real run dispatches ---
code, out = manage("ungenerated_certs", "--course", COURSE)
check("ungenerated_certs exits 0", code == 0, "exit %s" % code)
check("the row moved off unavailable", status_of() != "unavailable", str(state())[:60])

# --- 3. resubmit_error_certificates ---
reset("error")
code, out = manage("resubmit_error_certificates")
check("resubmit_error_certificates exits 0", code == 0, "exit %s" % code)
check("an error row was resubmitted", status_of() != "error", str(state())[:60])

# --- 4. resubmit_stuck_certificates. Default is a dry run, so --no-dry-run is what actually
# dispatches; without it the command only reports and nothing reaches the queue. ---
reset("generating")
ORPHAN = "course-v1:PY313+nosuchcourse+orphan"
BACKDATE = (
    "import datetime; from django.utils import timezone;"
    "G.objects.filter(course_id=%r).update("
    " modified_date=timezone.now()-datetime.timedelta(days=2))"
)
django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;" + BACKDATE % COURSE
)
django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
    "from django.contrib.auth import get_user_model;"
    "u=get_user_model().objects.get(username=%r);"
    "G.objects.get_or_create(user=u, course_id=%r, defaults={'status':'generating','mode':'honor'});"
    % (USERNAME, ORPHAN)
    + BACKDATE % ORPHAN
)
code, out = manage("resubmit_stuck_certificates", "--no-dry-run")
check("resubmit_stuck_certificates --no-dry-run exits 0", code == 0, "exit %s" % code)
check("the stuck real course was resubmitted", "resubmitted 1" in out, [l for l in out.splitlines() if "resubmitted" in l][-1][:80] if "resubmitted" in out else "")
check("the orphan course was skipped", "skipped 1" in out, "")
orphan_status = django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
    "c=G.objects.filter(course_id=%r, user__username=%r).first();"
    "print(c.status if c else 'absent')" % (ORPHAN, USERNAME)
)
check("the orphan stayed at generating", orphan_status and orphan_status[-1] == "generating", str(orphan_status))
django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
    "G.objects.filter(course_id=%r).delete()" % ORPHAN
)

# --- 5. cert_whitelist add / list / del (a soft delete). Flags are -a/-d/-c, not positionals. ---
code, out = manage("cert_whitelist", "-a", USERNAME, "-c", COURSE)
added = django(
    "from lms.djangoapps.certificates.models import CertificateWhitelist as W;"
    "print(W.objects.filter(course_id=%r, user__username=%r, whitelist=True).count())" % (COURSE, USERNAME)
)
check("cert_whitelist -a creates a whitelisted row", added and added[-1] == "1", str(added))
code, out = manage("cert_whitelist", "-c", COURSE)
check("cert_whitelist -c lists the learner", USERNAME in out, "")
code, out = manage("cert_whitelist", "-d", USERNAME, "-c", COURSE)
rows = django(
    "from lms.djangoapps.certificates.models import CertificateWhitelist as W;"
    "qs=W.objects.filter(course_id=%r, user__username=%r);"
    "print(qs.count(), qs.filter(whitelist=True).count())" % (COURSE, USERNAME)
)
check("--del is a soft delete: the row survives, whitelist goes false", rows and rows[-1] == "1 0", str(rows))

# --- 6. create_fake_cert, whose arguments are positional ---
django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
    "G.objects.filter(course_id=%r, user__username=%r).delete()" % (COURSE, USERNAME)
)
code, out = manage("create_fake_cert", USERNAME, COURSE)
fake = django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
    "c=G.objects.filter(course_id=%r, user__username=%r).first();"
    "print(repr((c.status, c.download_url, c.verify_uuid) if c else None))" % (COURSE, USERNAME)
)
check("create_fake_cert exits 0", code == 0, "exit %s" % code)
check("create_fake_cert writes a downloadable row", fake and "downloadable" in fake[-1], str(fake[-1])[:70] if fake else "")
check("create_fake_cert sets the placeholder URL", fake and "example.com" in fake[-1], "")

# --- 7. gen_cert_report. --course is not optional: without it the command raises by design. ---
code, out = manage("gen_cert_report", "-c", COURSE)
check("gen_cert_report -c exits 0", code == 0, "exit %s" % code)
check("gen_cert_report prints a status count", any(w in out.lower() for w in ("downloadable", "generating", "total")), out.strip().splitlines()[-1][:70] if out.strip() else "")

# --- 8. fix_ungraded_certs, the command that used to be broken everywhere ---
code, out = manage("fix_ungraded_certs", "--course", COURSE)
check("fix_ungraded_certs exits 0 (was broken before dbd6f33f4a)", code == 0, "exit %s" % code)
check(
    "fix_ungraded_certs no longer raises CourseKey/AttributeError",
    "AssertionError" not in out and "has no attribute 'id'" not in out,
    "",
)

# --- 9. regenerate_user on a real row. -u and -c are required. ---
django(
    "from lms.djangoapps.certificates.models import GeneratedCertificate as G;"
    "G.objects.filter(course_id=%r, user__username=%r).update(status='downloadable',"
    " download_url='http://stale', verify_uuid='stale')" % (COURSE, USERNAME)
)
code, out = manage("regenerate_user", "-u", USERNAME, "-c", COURSE)
check("regenerate_user exits 0", code == 0, "exit %s" % code)
check("regenerate_user replaces the stale url", "stale" not in str(state()), str(state())[:80] if state() else "")

# --- 10. Deletion is not a command and not implemented: `CertificateQueue.del_cert` raises. ---
del_state = django(
    "from lms.djangoapps.certificates.queue import XQueueCertInterface;"
    "import inspect;"
    "src=inspect.getsource(XQueueCertInterface.del_cert);"
    "print('NotImplementedError' in src)"
)
check("del_cert raises NotImplementedError, as on Python 2.7", del_state and del_state[-1] == "True", str(del_state))

print()
print("=" * 80)
failed = [n for n, ok, _ in results if not ok]
print("passed %d / %d" % (len(results) - len(failed), len(results)))
if failed:
    print("failed:", "; ".join(failed))
print("=" * 80)
sys.exit(1 if failed else 0)
