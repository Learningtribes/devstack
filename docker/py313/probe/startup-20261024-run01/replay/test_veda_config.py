"""VEDA sidecar generated config lives under the run private dir, not veda_repo."""
import shutil
import tempfile
import unittest
from pathlib import Path

from veda import LMS_COMPOSE_INSTANCE_BIND, LMS_URL_PLACEHOLDER, compose_argv, paths, write_instance_config, write_lms_compose

PIPELINE_LMS_COMPOSE = Path(__file__).resolve().parents[6] / 'edx-video-pipeline' / 'docker' / 'py313' / 'docker-compose.lms.yml'


def minimal_pipeline_tree(root: Path) -> Path:
    veda_repo = root / 'edx-video-pipeline'
    compose_dir = veda_repo / 'docker' / 'py313'
    compose_dir.mkdir(parents=True)
    (veda_repo.parent / 'edx-video-worker').mkdir()
    (compose_dir / 'instance_config.yaml').write_text(
        '\n'.join([
            'val_client_id: test-client',
            'val_secret_key: secret',
            'val_username: veda',
            'val_password: pass',
            'val_url: %s' % LMS_URL_PLACEHOLDER,
            'HOST: mysql',
            'rabbitmq_broker: "rabbitmq"',
            'api_backend: http://veda-web:8000',
        ]) + '\n',
    )
    if PIPELINE_LMS_COMPOSE.is_file():
        shutil.copy(PIPELINE_LMS_COMPOSE, compose_dir / 'docker-compose.lms.yml')
    else:
        (compose_dir / 'docker-compose.lms.yml').write_text(
            'services:\n'
            '  veda-web: &lms_client\n'
            '    networks: [default, lms]\n'
            '    volumes:\n'
            '      - %s\n' % LMS_COMPOSE_INSTANCE_BIND +
            '  veda-encode: *lms_client\n'
            'networks:\n'
            '  lms:\n'
            '    external: true\n'
            '    name: ${VEDA_LMS_NETWORK:?set VEDA_LMS_NETWORK}\n',
        )
    return veda_repo


def minimal_config(root: Path, veda_repo: Path, run_id: str = 'vedacfg') -> dict:
    private = root / 'private'
    private.mkdir(parents=True, exist_ok=True)
    prefix = 'py313-replay-' + run_id
    return {
        'run_id': run_id,
        'veda_repo': str(veda_repo),
        'runtime_container': prefix + '-runtime',
        'network': prefix + '-network',
        'secret_env': str(private / 'services.env'),
        'veda_port': 18400,
    }


class VedaRunScopedConfigTests(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.veda_repo = minimal_pipeline_tree(root)
        self.config = minimal_config(root, self.veda_repo)

    def test_instance_and_lms_compose_paths_stay_outside_veda_repo(self):
        places = paths(self.config)
        veda_root = self.veda_repo.resolve()
        self.assertFalse(places['instance_file'].resolve().is_relative_to(veda_root))
        self.assertFalse(places['lms_compose_file'].resolve().is_relative_to(veda_root))
        self.assertEqual(places['instance_file'].parent, places['lms_compose_file'].parent)

    def test_generated_lms_compose_mounts_run_instance_file(self):
        instance_path = write_instance_config(self.config)
        lms_path = write_lms_compose(self.config)
        text = lms_path.read_text()
        self.assertIn('%s:/edx/etc/veda/instance_config.yaml:ro' % instance_path.resolve(), text)
        self.assertNotIn(LMS_COMPOSE_INSTANCE_BIND, text)
        argv = compose_argv(self.config, 'ps')
        self.assertIn(str(lms_path), argv)
        self.assertNotIn(str(self.veda_repo / 'docker' / 'py313' / 'docker-compose.lms.yml'), argv)

    def test_instance_config_targets_this_run(self):
        body = write_instance_config(self.config).read_text()
        self.assertIn('http://%s:18000' % self.config['runtime_container'], body)
        self.assertIn('vedacfg-veda-mysql', body)


if __name__ == '__main__':
    unittest.main()