"""Run edx-video-pipeline §7.3 contract scripts against this run's VEDA sidecar.

Host: val_contract.py (LMS only accepts localhost Host).
Containers: encode_matrix, val_from_veda, s3_contract (ingest paused), queue_routing.
"""
import argparse
import subprocess
import sys
from core import fail, load_config
from veda import paths as veda_paths


def run(cmd, *, input_bytes=None, check=True):
    result = subprocess.run(cmd, input=input_bytes, capture_output=True, text=False if input_bytes else True)
    if check and result.returncode:
        stderr = (result.stderr or b'').decode(errors='replace') if input_bytes else (result.stderr or '')
        stdout = (result.stdout or b'').decode(errors='replace') if input_bytes else (result.stdout or '')
        fail('command failed (%s): %s\n%s' % (result.returncode, ' '.join(cmd), stderr or stdout))
    return result


def docker_exec_stdin(container, script_path):
    with open(script_path, 'rb') as script:
        return run(['docker', 'exec', '-i', container, 'python', '-'], input_bytes=script.read(), check=False)


def emit_subprocess_output(result):
    stdout = result.stdout.decode(errors='replace') if isinstance(result.stdout, bytes) else (result.stdout or '')
    stderr = result.stderr.decode(errors='replace') if isinstance(result.stderr, bytes) else (result.stderr or '')
    if stdout:
        sys.stdout.write(stdout)
    if stderr:
        sys.stderr.write(stderr)


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--skip-s3', action='store_true', help='skip s3_contract (leaves ingest running)')
    parser.add_argument('--skip-queue', action='store_true', help='skip queue_routing.py')
    args = parser.parse_args()
    config = load_config(args.config)
    places = veda_paths(config)
    web = places['containers']['web']
    ingest = places['containers']['ingest']
    contract_dir = places['compose_dir'] / 'contract'
    lms = 'http://localhost:%d' % config['lms_port']
    mgmt_port = places['web_port'] + 3

    print('=== encode_matrix_contract ===')
    result = docker_exec_stdin(web, contract_dir / 'encode_matrix_contract.py')
    emit_subprocess_output(result)
    if result.returncode:
        fail('encode_matrix_contract failed')

    print('=== val_contract (host) ===')
    run([sys.executable, '-B', str(contract_dir / 'val_contract.py'), lms])

    print('=== val_from_veda (container) ===')
    result = docker_exec_stdin(web, contract_dir / 'val_from_veda.py')
    emit_subprocess_output(result)
    if result.returncode:
        fail('val_from_veda failed')

    if not args.skip_s3:
        print('=== s3_contract (ingest paused) ===')
        run(['docker', 'stop', ingest])
        try:
            result = docker_exec_stdin(web, contract_dir / 's3_contract.py')
            emit_subprocess_output(result)
            if result.returncode:
                fail('s3_contract failed')
        finally:
            run(['docker', 'start', ingest])

    if not args.skip_queue:
        print('=== queue_routing (host) ===')
        script = (contract_dir / 'queue_routing.py').read_text()
        script = script.replace('veda-py313-veda-web-1', web)
        script = script.replace('veda-py313-veda-encode-1', places['containers']['encode'])
        script = script.replace('veda-py313-veda-deliver-1', places['containers']['deliver'])
        script = script.replace('http://localhost:15672', 'http://localhost:%d' % mgmt_port)
        result = subprocess.run([sys.executable, '-B', '-'], input=script, capture_output=True, text=True)
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        if result.returncode:
            fail('queue_routing failed')

    print('PASS contract_veda', config['run_id'])


if __name__ == '__main__':
    main()