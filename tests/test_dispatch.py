"""Dispatch checks with fake native CLIs; no real task is sent."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True

SCRIPT = Path(__file__).resolve().parents[1] / 'dispatch'
loader = importlib.machinery.SourceFileLoader('dispatch_native', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
d = importlib.util.module_from_spec(spec)
loader.exec_module(d)


def fake(lines):
    """A command that prints the given stdout lines, standing in for a native CLI."""
    return [sys.executable, '-c', f'print({json.dumps(chr(10).join(lines))})']


class Dispatch(unittest.TestCase):
    def test_persistence_and_owned_flags_blocked(self):
        for app, extras in [('codex', ['--ephemeral']), ('codex', ['resume', '--last']),
                            ('codex', ['-mother']), ('codex', ['-C/tmp']),
                            ('codex', ['--sandbox=danger-full-access']),
                            ('claude-code', ['--session-id=x']), ('claude-code', ['--no-session-persistence']),
                            ('claude-code', ['--fallback-model', 'opus']),
                            ('claude-code', ['--background']), ('claude-code', ['-rOLD']),
                            ('claude-code', ['--permission-mode', 'bypassPermissions'])]:
            with self.subTest(app=app, extras=extras), self.assertRaises(ValueError):
                d.validate_extra(app, extras)
        self.assertEqual(d.validate_extra('codex', ['--sandbox=read-only', '--skip-git-repo-check']),
                         ['--sandbox', 'read-only', '--skip-git-repo-check'])
        self.assertEqual(d.validate_extra('claude-code', ['--permission-mode', 'plan']),
                         ['--permission-mode', 'plan'])

    def test_commands_keep_human_choice(self):
        cx = d.codex_command('codex', 'm1', Path('/w'), ['--sandbox', 'read-only'], 'task')
        self.assertEqual(cx[:6], ['codex', 'exec', '--json', '-m', 'm1', '-C'])
        self.assertEqual(cx[-1], 'task')
        self.assertEqual(cx[-2], '--')
        cl = d.claude_command('claude', 'haiku', 'sid', [], 'task')
        self.assertIn('--session-id', cl)
        self.assertEqual(cl[cl.index('--model') + 1], 'haiku')
        self.assertEqual(d.claude_command('claude', 'haiku', 'sid', [], '--help')[-2:], ['--', '--help'])

    def test_codex_events(self):
        report = {}
        d.run_codex(fake([json.dumps(dict(type='thread.started', thread_id='t1')), 'noise',
                          json.dumps(dict(type='item.completed', item=dict(type='agent_message', text='OK'))),
                          json.dumps(dict(type='turn.completed', usage={}))]), '.', report)
        self.assertEqual((report['session_id'], report['final_message'], report['native_status'], report['exit_code']),
                         ('t1', 'OK', 'turn.completed', 0))

    def test_codex_failure_reported(self):
        report = {}
        d.run_codex(fake([json.dumps(dict(type='turn.failed', error=dict(message='quota')))]), '.', report)
        self.assertEqual(report['native_error'], 'quota')

    def test_claude_error_and_id(self):
        report = dict(requested_session_id='sid', session_id=None)
        d.run_claude(fake([json.dumps(dict(type='result', subtype='success', is_error=True, result='Not logged in',
                                           session_id='sid'))]), '.', report)
        self.assertEqual(report['native_error'], 'Not logged in')
        self.assertIsNone(report.get('final_message'))
        report = dict(requested_session_id='sid', session_id=None)
        d.run_claude(fake([json.dumps(dict(type='result', subtype='success', is_error=False, result='OK', session_id='other'))]),
                     '.', report)
        self.assertEqual((report['final_message'], report['session_id']), ('OK', 'other'))
        self.assertIn('native_note', report)

    def test_missing_native_confirmation_is_failure(self):
        for run in (d.run_codex, d.run_claude):
            for output in ('usage, not a result', '[]', '{}'):
                report = dict(requested_session_id='requested', session_id=None)
                run(fake([output]), '.', report)
                self.assertEqual(report['exit_code'], 0)
                self.assertTrue(report.get('native_error'))
                self.assertIsNone(report['session_id'])

    def test_empty_native_error_still_fails(self):
        report = dict(requested_session_id='sid', session_id=None)
        d.run_claude(fake([json.dumps(dict(type='result', subtype='success', is_error=True,
                                           result='', session_id='sid'))]), '.', report)
        self.assertTrue(report['native_error'])
        report = {}
        d.run_codex(fake([json.dumps(dict(type='turn.failed', error={}))]), '.', report)
        self.assertTrue(report['native_error'])

    def test_main_invalid_output_and_requested_id(self):
        with tempfile.TemporaryDirectory() as td:
            for name in ('claude', 'codex'):
                executable = Path(td) / name
                executable.write_text('#!' + sys.executable + '\nprint("usage")\n')
                executable.chmod(0o755)
            env = dict(os.environ, PATH=td + os.pathsep + os.environ['PATH'])
            for app in ('codex', 'claude-code'):
                done = subprocess.run([sys.executable, str(SCRIPT), app, '-m', 'fake', 'task'],
                                      env=env, capture_output=True, text=True, timeout=5)
                self.assertEqual(done.returncode, 1)
                report = json.loads(done.stdout)
                self.assertIsNone(report['session_id'])
                self.assertEqual(report['association'], '无法关联')
                if app == 'claude-code':
                    self.assertTrue(report['requested_session_id'])

    def test_interruption_stops_native_process(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pidfile, marker = root / 'pid', root / 'continued'
            executable = root / 'codex'
            executable.write_text('#!' + sys.executable + '\nimport pathlib,os,time\n'
                f'pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid()))\n'
                'time.sleep(1)\n' + f'pathlib.Path({str(marker)!r}).write_text("continued")\n')
            executable.chmod(0o755)
            env = dict(os.environ, PATH=td + os.pathsep + os.environ['PATH'])
            process = subprocess.Popen([sys.executable, str(SCRIPT), 'codex', '-m', 'fake', 'task'],
                                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 4
                while not pidfile.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(pidfile.exists())
                process.send_signal(signal.SIGINT)
                stdout, _ = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 1)
                self.assertEqual(json.loads(stdout)['native_error'], '已手动中断')
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(pidfile.read_text()), 0)
                self.assertFalse(marker.exists())
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()

    def check_orphaned_group(self, stop_signal, ignore_term=False):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ready, group = root / 'ready', root / 'group'
            child = ('import pathlib,os,signal,time\n'
                     + ('signal.signal(signal.SIGTERM, signal.SIG_IGN)\n' if ignore_term else '')
                     + f'pathlib.Path({str(ready)!r}).write_text(str(os.getpid()))\n'
                     + 'time.sleep(20)\n')
            executable = root / 'codex'
            executable.write_text('#!' + sys.executable + '\nimport subprocess,sys,pathlib,os\n'
                + f'pathlib.Path({str(group)!r}).write_text(str(os.getpid()))\n'
                + f'subprocess.Popen([sys.executable, "-c", {child!r}])\n')
            executable.chmod(0o755)
            env = dict(os.environ, PATH=td + os.pathsep + os.environ['PATH'])
            process = subprocess.Popen([sys.executable, str(SCRIPT), 'codex', '-m', 'fake', 'task'],
                                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic() + 4
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(ready.exists())
                # The leader has exited; only its descendant keeps stdout open.
                time.sleep(.1)
                process.send_signal(stop_signal)
                stdout, _ = process.communicate(timeout=7)
                self.assertEqual(process.returncode, 1)
                self.assertIn('中断', json.loads(stdout)['native_error'])
                pid = int(ready.read_text())
                deadline = time.monotonic() + 2
                while True:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    if time.monotonic() >= deadline:
                        self.fail('native descendant survived interruption')
                    time.sleep(.02)
            finally:
                if group.exists():
                    try:
                        os.killpg(int(group.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if process.poll() is None:
                    process.kill()
                    process.communicate()

    def test_sigint_cleans_descendant_after_leader_exit(self):
        self.check_orphaned_group(signal.SIGINT)

    def test_sigterm_escalates_when_descendant_ignores_term(self):
        self.check_orphaned_group(signal.SIGTERM, ignore_term=True)

    def test_normal_completion_preserves_detached_output_work(self):
        with tempfile.TemporaryDirectory() as td:
            marker = Path(td) / 'delivered'
            child = f'import time,pathlib; time.sleep(.2); pathlib.Path({str(marker)!r}).write_text("done")'
            script = ('import subprocess,sys,json\n'
                      + f'subprocess.Popen([sys.executable,"-c",{child!r}],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
                      + 'print(json.dumps({"type":"thread.started","thread_id":"normal"}))\n'
                      + 'print(json.dumps({"type":"turn.completed"}))\n')
            report = {}
            d.run_codex([sys.executable, '-c', script], '.', report)
            deadline = time.monotonic() + 3
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(marker.exists())
            self.assertEqual(report['exit_code'], 0)


if __name__ == '__main__':
    unittest.main()
