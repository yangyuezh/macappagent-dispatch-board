"""Quota protocol regression with local fake clients only; no account or model calls."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

script = Path(__file__).resolve().parents[1] / 'collect'
loader = importlib.machinery.SourceFileLoader('quota_collect', str(script))
spec = importlib.util.spec_from_loader(loader.name, loader)
c = importlib.util.module_from_spec(spec)
loader.exec_module(c)


class Quota(unittest.TestCase):
    def run_client(self, result=None, behavior='normal'):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            log = root / 'requests.jsonl'
            pidfile = root / 'pid'
            client = root / 'native-client'
            client.write_text('#!' + sys.executable + '\n' + f'''
import json,os,sys,time
from pathlib import Path
Path({str(pidfile)!r}).write_text(str(os.getpid()))
behavior={behavior!r}
result=json.loads({json.dumps(result)!r})
if behavior == 'stall': time.sleep(30)
for line in sys.stdin:
 request=json.loads(line)
 with open({str(log)!r},'a') as log: log.write(json.dumps(request)+'\\n')
 if request['method']=='initialize':
  if behavior=='error':
   print(json.dumps({{'id':request['id'],'error':{{'code':-1,'message':'PRIVATE_SENTINEL'}}}}),flush=True)
  else: print(json.dumps({{'id':request['id'],'result':{{}}}}),flush=True)
 elif request['method']=='account/rateLimits/read':
  print('[]',flush=True)
  print(json.dumps({{'id':request['id'],'result':result}}),flush=True)
''')
            client.chmod(0o700)
            value = c.codex_quota(str(client), timeout_seconds=3)
            requests = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            pid = int(pidfile.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
            self.assertNotIn('PRIVATE_SENTINEL', json.dumps(value))
            self.assertTrue(all(r['method'] in ('initialize', 'initialized', 'account/rateLimits/read') for r in requests))
            return value

    def test_official_windows_and_zero_remaining(self):
        value = self.run_client({'rateLimitsByLimitId': {'codex': {
            'primary': {'usedPercent': 100, 'windowDurationMins': 300, 'resetsAt': 1793548757},
            'secondary': {'usedPercent': 44, 'windowDurationMins': 10080}}},
            'accountId': 'PRIVATE_SENTINEL'})
        self.assertEqual(value['status'], '已读取')
        self.assertEqual([w['remaining_percent'] for w in value['windows']], [0, 56])

    def test_legacy_response(self):
        value = self.run_client({'rateLimits': {'primary': {'usedPercent': 20}}})
        self.assertEqual(value['windows'][0]['remaining_percent'], 80)

    def test_missing_windows_are_unknown(self):
        self.assertEqual(self.run_client({})['status'], '未知')

    def test_invalid_percent_never_becomes_zero_usage(self):
        for bad in (None, True, -1, 101, '20'):
            value = self.run_client({'rateLimits': {'primary': {'usedPercent': bad}}})
            self.assertIsNone(value['windows'][0]['remaining_percent'])
            self.assertEqual(value['status'], '未知')

    def test_error_and_unexpected_response(self):
        self.assertEqual(self.run_client({}, 'error')['status'], '未知')
        self.assertEqual(self.run_client([])['status'], '未知')

    def test_timeout_cleans_native_process(self):
        self.assertEqual(self.run_client({}, 'stall')['status'], '未知')


if __name__ == '__main__':
    unittest.main()
