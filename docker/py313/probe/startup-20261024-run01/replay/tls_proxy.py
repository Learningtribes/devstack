"""Minimal TLS terminator in front of the run's LMS, for the certificate callback.

The platform builds the XQueue callback URL from `settings.SITE_NAME`, and the scheme comes from
`settings.DEBUG`: with `DEBUG` off it is always `https`. That is correct in production, where nginx
terminates TLS in front of gunicorn, and wrong here, where the LMS runserver speaks plain HTTP and
the callback therefore fails to connect at all — the certificate then stays in `generating`.

Two ways out, and this is the narrower one. Flipping `DEBUG` on for the local run would change error
pages, static handling and caching across everything else the run verifies; a terminator changes
nothing about the application and reproduces what production actually does. XQueue posts with
`verify=False`, so the self-signed certificate is accepted.

Runs inside the runtime container, next to the LMS it fronts. Not an evidence-capturing step: it has
no output of its own, and the proof it works is the callback landing in the platform's database.
"""
import argparse
import os
import socket
import socketserver
import ssl
import subprocess
import threading


def ensure_certificate(certificate_dir):
    """Generate a throwaway self-signed certificate once per run."""
    certificate = os.path.join(certificate_dir, 'lms-tls.pem')
    key = os.path.join(certificate_dir, 'lms-tls.key')
    if os.path.exists(certificate) and os.path.exists(key):
        return certificate, key
    os.makedirs(certificate_dir, mode=0o700, exist_ok=True)
    subprocess.run(
        ['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
         '-keyout', key, '-out', certificate, '-days', '30',
         '-subj', '/CN=localhost',
         '-addext', 'subjectAltName=DNS:localhost,DNS:*,IP:127.0.0.1'],
        check=True, capture_output=True)
    os.chmod(key, 0o600)
    return certificate, key


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            tls = self.server.context.wrap_socket(self.request, server_side=True)
        except (ssl.SSLError, OSError):
            # A plain-HTTP probe (a health check, or a browser typing http://) lands here.
            return
        try:
            upstream = socket.create_connection(('127.0.0.1', self.server.target_port), timeout=10)
        except OSError:
            tls.close()
            return
        backwards = threading.Thread(target=self._pump, args=(upstream, tls), daemon=True)
        backwards.start()
        self._pump(tls, upstream)
        backwards.join(timeout=5)
        for stream in (tls, upstream):
            try:
                stream.close()
            except OSError:
                pass

    @staticmethod
    def _pump(source, destination):
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    break
                destination.sendall(data)
        except OSError:
            pass
        finally:
            try:
                destination.shutdown(socket.SHUT_WR)
            except OSError:
                pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--listen-port', type=int, required=True)
    parser.add_argument('--target-port', type=int, default=18000)
    parser.add_argument('--certificate-dir', required=True)
    parser.add_argument('--pid-file')
    args = parser.parse_args()

    certificate, key = ensure_certificate(args.certificate_dir)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)

    server = Server(('0.0.0.0', args.listen_port), Handler)
    server.context = context
    server.target_port = args.target_port
    if args.pid_file:
        with open(args.pid_file, 'w') as stream:
            stream.write(str(os.getpid()) + '\n')
    print('TLS terminator on %d -> 127.0.0.1:%d' % (args.listen_port, args.target_port), flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
