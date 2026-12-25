"""Static guard rejecting bare `student` imports and removed `OAuth2Authentication*` names in py313 scripts."""
import ast
from pathlib import Path
import re
import unittest

PROBE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PROBE_ROOT.parents[3]
K8S_SCRIPTS_ROOT = REPO_ROOT / 'k8s/py313/scripts'
BARE_STUDENT_LINE = re.compile(r'^\s*(?:from\s+student\b|import\s+student\b)')
LEGACY_OAUTH2_AUTH = re.compile(r'\bOAuth2Authentication(?:AllowInactiveUser)?\b')


class Py313NamespaceAndAuthGuardTests(unittest.TestCase):
    def test_no_bare_student_imports_in_probe_python_files(self):
        offenders = []
        for path in sorted(PROBE_ROOT.rglob('*.py')):
            if path.resolve() == Path(__file__).resolve():
                continue
            text = path.read_text(encoding='utf-8')
            if 'student' not in text:
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(text, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module and (
                        node.module == 'student' or node.module.startswith('student.')
                    ):
                        offenders.append(f'{rel}:{node.lineno}: from {node.module} import ...')
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == 'student' or alias.name.startswith('student.'):
                            offenders.append(f'{rel}:{node.lineno}: import {alias.name}')
        self.assertEqual(offenders, [], 'Bare student imports are forbidden:\n' + '\n'.join(offenders))

    def test_no_bare_student_imports_in_k8s_py313_scripts(self):
        offenders = []
        for path in sorted(K8S_SCRIPTS_ROOT.rglob('*')):
            if not path.is_file():
                continue
            text = path.read_text(encoding='utf-8', errors='replace')
            if 'student' not in text:
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            for lineno, line in enumerate(text.splitlines(), start=1):
                if BARE_STUDENT_LINE.match(line):
                    offenders.append(f'{rel}:{lineno}: {line.strip()}')
        self.assertEqual(offenders, [], 'Bare student imports in k8s scripts are forbidden:\n' + '\n'.join(offenders))

    def test_no_legacy_oauth2_authentication_class_names(self):
        offenders = []
        targets = [p for p in sorted(PROBE_ROOT.rglob('*.py')) if p.resolve() != Path(__file__).resolve()]
        targets += [p for p in sorted(K8S_SCRIPTS_ROOT.rglob('*')) if p.is_file()]
        for path in targets:
            text = path.read_text(encoding='utf-8', errors='replace')
            if 'OAuth2Authentication' not in text:
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            for lineno, line in enumerate(text.splitlines(), start=1):
                if LEGACY_OAUTH2_AUTH.search(line):
                    offenders.append(f'{rel}:{lineno}: {line.strip()}')
        self.assertEqual(
            offenders,
            [],
            'Use BearerAuthentication* instead of removed OAuth2Authentication*:\n' + '\n'.join(offenders),
        )
