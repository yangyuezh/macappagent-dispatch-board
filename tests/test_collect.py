"""Adversarial accounting checks; fixtures live only in a temporary directory."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'collect'
loader = importlib.machinery.SourceFileLoader('collect_native', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
c = importlib.util.module_from_spec(spec)
loader.exec_module(c)


class Accounting(unittest.TestCase):
    def read(self, rows, reader, tail=''):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / 'session.jsonl'
            p.write_text(''.join(json.dumps(r) + '\n' for r in rows) + tail)
            return reader(p)

    def cx(self, snapshots, **meta):
        rows = [dict(type='session_meta', payload=dict(id='s', **meta))]
        for x in snapshots:
            u = dict(input_tokens=x, output_tokens=2, total_tokens=x+2)
            rows.append(dict(type='event_msg', payload=dict(type='token_count',
                info=dict(total_token_usage=u, last_token_usage=u))))
        return rows

    def child(self, requests, baseline=0, extra=(), **meta):
        """A child thread whose counter adds each (input, output) request to a carried baseline."""
        rows = [dict(type='session_meta', payload=dict(id='s', parent_thread_id='p', **meta)), *extra]
        total_in, total_out = baseline, 0
        for i, o in requests:
            total_in, total_out = total_in + i, total_out + o
            rows.append(dict(type='event_msg', payload=dict(type='token_count', info=dict(
                total_token_usage=dict(input_tokens=total_in, output_tokens=total_out,
                                       total_tokens=total_in + total_out),
                last_token_usage=dict(input_tokens=i, output_tokens=o, total_tokens=i + o)))))
        return rows

    def cl(self, mid='m', count=2, **extra):
        return dict(type='assistant', sessionId='s', timestamp='2026-11-01T01:00:00Z',
            message=dict(id=mid, model='m1', stop_reason='end_turn',
                usage=dict(input_tokens=count, cache_read_input_tokens=10,
                           cache_creation_input_tokens=3, output_tokens=5), **extra))

    def test_codex_cumulative_not_summed(self):
        s = self.read(self.cx([10, 10, 20]), c.codex_session)
        self.assertEqual(s['tokens']['total_tokens'], 22)
        self.assertIsNone(s['tokens']['cached_input_tokens'])

    def test_codex_reset_and_inherited_unknown(self):
        for rows in (self.cx([20, 10]), self.child([(20, 2)], baseline=500, forked_from_id='parent')):
            self.assertIsNone(self.read(rows, c.codex_session)['tokens'])

    def test_codex_child_own_counter_counted(self):
        rows = self.child([(100, 5), (50, 3)])
        rows.append(rows[-1])  # the same counter emitted again
        s = self.read(rows, c.codex_session)
        self.assertEqual((s['association'], s['tokens']['total_tokens']), ('已关联', 158))
        self.assertEqual(s['parent_session_id'], 'p')
        self.assertIn('子会话', s['token_basis']['kind'])

    def test_codex_fork_keeps_own_id_and_start(self):
        parent_meta = dict(type='session_meta', payload=dict(id='parent', timestamp='2026-09-01T00:00:00Z'))
        boundary = dict(type='event_msg', payload=dict(type='thread_settings_applied', thread_id='s'))
        s = self.read(self.child([(100, 5)], extra=[parent_meta, boundary], forked_from_id='parent',
                                 subagent_history_start_ordinal=2, timestamp='2026-11-01T00:00:00Z'), c.codex_session)
        self.assertEqual((s['session_id'], s['association'], s['started_at']),
                         ('s', '已关联', '2026-11-01T00:00:00Z'))
        self.assertEqual(s['tokens']['total_tokens'], 105)
        other = dict(type='session_meta', payload=dict(id='other'))
        s = self.read(self.child([(100, 5)], extra=[other], forked_from_id='parent'), c.codex_session)
        self.assertEqual((s['session_id'], s['association']), ('s', '无法关联'))
        self.assertIsNone(s['tokens'])

    def test_codex_child_unverifiable_increments_unknown(self):
        rows = self.child([(100, 5), (50, 3)])
        rows[-1]['payload']['info']['last_token_usage']['input_tokens'] = 49
        self.assertIsNone(self.read(rows, c.codex_session)['tokens'])
        rows = self.child([(100, 5)])
        del rows[-1]['payload']['info']['last_token_usage']
        self.assertIsNone(self.read(rows, c.codex_session)['tokens'])

    def fork_rows(self):
        stamp = '2026-11-01T00:00:00Z'
        return [
            dict(type='session_meta', timestamp=stamp, payload=dict(
                id='s', forked_from_id='p', subagent_history_start_ordinal=5)),
            dict(type='session_meta', timestamp=stamp, payload=dict(id='p')),
            dict(type='turn_context', timestamp=stamp, payload=dict(model='parent-model')),
            dict(type='event_msg', timestamp=stamp, payload=dict(type='task_complete', turn_id='parent-turn')),
            self.child([(500, 20)])[-1],  # copied counter must not contaminate the child
            dict(type='event_msg', timestamp=stamp, payload=dict(type='thread_settings_applied', thread_id='s')),
            dict(type='event_msg', timestamp=stamp, payload=dict(type='task_started', turn_id='child-turn')),
            dict(type='turn_context', timestamp=stamp, payload=dict(model='child-model')),
            self.child([(100, 5)])[-1],
            dict(type='event_msg', timestamp=stamp, payload=dict(type='task_complete', turn_id='child-turn')),
        ]

    def test_codex_fork_filters_copied_models_state_and_counters(self):
        result = self.read(self.fork_rows(), c.codex_session)
        self.assertEqual(result['models'], ['child-model'])
        self.assertEqual(result['tokens']['total_tokens'], 105)
        self.assertEqual(result['usage_records'], 1)
        self.assertEqual(result['sources'][0]['own_history_line'], 6)
        self.assertEqual(result['state_basis']['line'], 10)

    def test_codex_fork_missing_or_invalid_boundary_stays_unknown(self):
        for variant in ('missing', 'wrong_line', 'wrong_thread', 'boolean_ordinal', 'not_started'):
            rows = self.fork_rows()
            if variant == 'missing': del rows[0]['payload']['subagent_history_start_ordinal']
            elif variant == 'wrong_line': rows[0]['payload']['subagent_history_start_ordinal'] = 6
            elif variant == 'wrong_thread': rows[5]['payload']['thread_id'] = 'other'
            elif variant == 'boolean_ordinal': rows[0]['payload']['subagent_history_start_ordinal'] = True
            else: rows = rows[:5]
            with self.subTest(variant=variant):
                result = self.read(rows, c.codex_session)
                self.assertEqual(result['models'], [])
                self.assertEqual(result['state'], '未知')
                self.assertIsNone(result['ended_at'])
                self.assertIsNone(result['tokens'])

    def test_codex_fork_keeps_real_model_switches_and_counter_guard(self):
        rows = self.fork_rows()
        rows += [dict(type='turn_context', payload=dict(model='child-model-2')),
                 self.child([(100, 5), (50, 3)])[-1]]
        result = self.read(rows, c.codex_session)
        self.assertEqual(result['models'], ['child-model', 'child-model-2'])
        self.assertEqual(result['tokens']['total_tokens'], 158)
        rows[-1]['payload']['info']['last_token_usage']['input_tokens'] = 49
        self.assertIsNone(self.read(rows, c.codex_session)['tokens'])

    def test_claude_stream_duplicates_and_cache_total(self):
        s = self.read([self.cl(), self.cl(), self.cl('other')], c.claude_session)
        self.assertEqual(s['usage_records'], 2)
        self.assertEqual(s['tokens']['total_tokens'], 40)

    def test_claude_last_stream_snapshot(self):
        s = self.read([self.cl(count=1), self.cl(count=4)], c.claude_session)
        self.assertEqual(s['tokens']['input_tokens'], 4)

    def test_missing_message_id_or_counter_rollback_unknown(self):
        for rows in ([self.cl(mid=None)], [self.cl(count=4), self.cl(count=1)]):
            self.assertIsNone(self.read(rows, c.claude_session)['tokens'])

    def test_no_usage_is_unknown(self):
        s = self.read([dict(type='user', sessionId='s')], c.claude_session)
        self.assertIsNone(s['tokens'])
        self.assertEqual(s['state'], '未知')

    def test_unassociated_and_partial_record(self):
        s = self.read([self.cl()], c.claude_session, tail='{"type":')
        self.assertIn('部分', s['coverage'])
        rows = [self.cl()]
        rows[0].pop('sessionId')
        s = self.read(rows, c.claude_session)
        self.assertEqual(s['association'], '无法关联')
        self.assertIsNone(s['tokens'])

    def test_new_user_after_completed_turn_is_not_completed(self):
        s = self.read([self.cl(), dict(type='user', sessionId='s',
            timestamp='2026-11-01T02:00:00Z')], c.claude_session)
        self.assertEqual(s['state'], '未知')
        self.assertIsNone(s['ended_at'])

    def test_private_body_not_exported(self):
        row = self.cl(content=[dict(type='text', text='PRIVATE_SENTINEL')])
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(self.read([row], c.claude_session)))

    def test_partial_counters_do_not_count_as_known_total(self):
        row = self.cl()
        del row['message']['usage']['cache_read_input_tokens']
        s = self.read([row], c.claude_session)
        self.assertIsNone(s['tokens']['total_tokens'])
        self.assertEqual(c.usage_summary([s])['known_usage_sessions'], 0)


if __name__ == '__main__':
    unittest.main()
