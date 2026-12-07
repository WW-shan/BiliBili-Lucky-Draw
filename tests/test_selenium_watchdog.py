import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WATCHDOG = ROOT / 'scripts' / 'selenium_watchdog.sh'


class SeleniumWatchdogTests(unittest.TestCase):
    def _run_watchdog(self, busy_seconds, probe_timeout=None):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp = Path(temp_dir)
            fakebin = temp / 'bin'
            fakebin.mkdir()
            restart_marker = temp / 'restart-called'

            curl = fakebin / 'curl'
            curl.write_text('''#!/usr/bin/env python3
import os
import sys
import time

args = sys.argv[1:]
timeout = None
write_format = None
url = ''
i = 0
while i < len(args):
    arg = args[i]
    if arg == '--max-time':
        timeout = float(args[i + 1])
        i += 2
        continue
    if arg == '-w':
        write_format = args[i + 1]
        i += 2
        continue
    if arg.startswith('-'):
        i += 1
        continue
    url = arg
    i += 1

if url.endswith('/status'):
    body = '{"value":{"nodes":[{"slots":[{"session":{"sessionId":"test-session","capabilities":{"chrome":{"chromedriverVersion":"test"}}}}]}]}}'
    code = 200
elif '/session/test-session/url' in url:
    delay = float(os.environ.get('FAKE_CURL_DELAY_SECONDS', '5'))
    time.sleep(min(delay, timeout or delay))
    if timeout is not None and delay > timeout:
        body = ''
        code = 0
    else:
        body = '{"value":"https://www.bilibili.com/"}'
        code = 200
else:
    body = ''
    code = 404

if write_format:
    sys.stdout.write(body + '\\n' + str(code))
else:
    sys.stdout.write(body)
''')
            curl.chmod(0o755)

            docker = fakebin / 'docker'
            docker.write_text(
                '#!/bin/sh\n: > "%s"\n' % restart_marker
            )
            docker.chmod(0o755)

            env = dict(os.environ)
            env.update({
                'PATH': str(fakebin) + os.pathsep + env.get('PATH', ''),
                'FAKE_CURL_DELAY_SECONDS': str(busy_seconds),
                'BILI_WATCHDOG_ROOT': str(temp),
                'BILI_WATCHDOG_SELENIUM_URL': 'http://127.0.0.1:5555',
                'BILI_WATCHDOG_LOCK': str(temp / 'watchdog.lock'),
                'BILI_WATCHDOG_LOG': str(temp / 'watchdog.log'),
                'BILI_WATCHDOG_RESTART_STAMP': str(temp / 'restart.stamp'),
            })
            if probe_timeout is not None:
                env['BILI_WATCHDOG_PROBE_TIMEOUT_SECONDS'] = str(probe_timeout)
            result = subprocess.run(
                ['bash', str(WATCHDOG)],
                env=env,
                capture_output=True,
                text=True,
                timeout=65,
            )
            return result, restart_marker.exists()

    def test_busy_session_longer_than_old_probe_window_is_not_restarted(self):
        # The old 15-second probe killed a legitimate 20-second command.
        result, restarted = self._run_watchdog(busy_seconds=20)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(restarted)

    def test_unresponsive_session_restarts_after_full_timeout(self):
        result, restarted = self._run_watchdog(
            busy_seconds=5, probe_timeout=1
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(restarted)


if __name__ == '__main__':
    unittest.main()
