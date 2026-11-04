"""Readonly native SQLite adapters: use temporary databases, never real tasks."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parents[1] / 'collect'
loader = importlib.machinery.SourceFileLoader('collect_other_apps', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
c = importlib.util.module_from_spec(spec)
loader.exec_module(c)


class OtherApps(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'native.db'
        self.db = sqlite3.connect(self.path)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def science(self, rows):
        self.db.execute('CREATE TABLE frames(id TEXT, parent_frame_id TEXT, root_frame_id TEXT, '
            'input_tokens INTEGER, output_tokens INTEGER, aux_input_tokens INTEGER, aux_output_tokens INTEGER, '
            'cache_read_tokens INTEGER, cache_write_tokens INTEGER)')
        self.db.executemany('INSERT INTO frames VALUES(?,?,?,?,?,?,?,?,?)', rows)
        self.db.commit()

    def test_science_cache_is_subset_and_aux_is_included(self):
        self.science([('s', None, 's', 100, 20, 30, 5, 60, 35)])
        s = c.science_sessions(self.path)[0]
        self.assertEqual(s['tokens']['total_tokens'], 155)
        self.assertEqual(s['tokens']['cache_read_tokens'], 60)
        self.assertEqual(s['association'], '已关联')

    def test_wal_commit_is_visible_without_checkpoint(self):
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA wal_autocheckpoint=0')
        self.science([('s', None, 's', 100, 20, 30, 5, 60, 35)])
        self.assertTrue(Path(str(self.path) + '-wal').exists())
        self.assertEqual(c.science_sessions(self.path)[0]['tokens']['total_tokens'], 155)

    def test_missing_aux_is_not_zero(self):
        self.science([('s', None, 's', 100, 20, None, None, 60, 35)])
        self.assertIsNone(c.science_sessions(self.path)[0]['tokens']['total_tokens'])

    def test_parent_child_attribution_is_unknown(self):
        self.science([('p', None, 'p', 100, 20, 0, 0, 60, 35),
                      ('c', 'p', 'p', 50, 10, 0, 0, 30, 15)])
        self.assertTrue(all(s['tokens'] is None for s in c.science_sessions(self.path)))

    def test_cursor_zero_placeholders_and_drafts(self):
        self.db.execute('CREATE TABLE cursorDiskKV(key TEXT PRIMARY KEY,value TEXT)')
        for sid in ('s', 'empty-state-draft'):
            self.db.execute('INSERT INTO cursorDiskKV VALUES(?,?)',
                ('composerData:' + sid, json.dumps(dict(composerId=sid, status='completed'))))
        self.db.execute('INSERT INTO cursorDiskKV VALUES(?,?)', ('bubbleId:s:m',
            json.dumps(dict(tokenCount=dict(inputTokens=0, outputTokens=0), text='PRIVATE'))))
        self.db.commit()
        result = c.cursor_sessions(self.path)
        self.assertEqual(len(result), 1)
        self.assertIsNone(result[0]['tokens'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_antigravity_keeps_native_state_without_inferred_completion(self):
        self.db.execute('CREATE TABLE conversation_summaries(conversation_id TEXT,status TEXT,last_modified_time TEXT)')
        self.db.execute('INSERT INTO conversation_summaries VALUES(?,?,?)',
                        ('s', 'CASCADE_RUN_STATUS_IDLE', '2026-11-01 01:00:00+00:00'))
        self.db.commit()
        s = c.antigravity_sessions(self.path)[0]
        self.assertEqual(s['state'], '原生状态：CASCADE_RUN_STATUS_IDLE')
        self.assertIsNone(s['ended_at'])
        self.assertIsNone(s['started_at'])
        self.assertIsNone(s['tokens'])

    @staticmethod
    def varint(value):
        result = bytearray()
        while value >= 128:
            result.append((value & 127) | 128)
            value >>= 7
        result.append(value)
        return bytes(result)

    @classmethod
    def proto(cls, number, value):
        if isinstance(value, str):
            value = value.encode()
        if isinstance(value, bytes):
            return cls.varint(number * 8 + 2) + cls.varint(len(value)) + value
        return cls.varint(number * 8) + cls.varint(value)

    def ag_usage(self, input_tokens=100, output_tokens=30, reasoning=10, text=20,
                 cache_write=None, cache_read=None, response='response-1', bot='bot-1'):
        fields = [(1, 1318), (2, input_tokens), (3, output_tokens), (9, reasoning), (10, text),
                  (4, cache_write), (5, cache_read), (7, bot), (11, response)]
        return b''.join(self.proto(number, value) for number, value in fields if value is not None)

    def ag_generation(self, usage, retry=None, model='test-model'):
        chat = self.proto(4, usage)
        if model:
            chat += self.proto(19, model)
        if retry is not None:
            chat += self.proto(17, self.proto(2, retry))
        return self.proto(1, chat)

    def ag_database(self, generations, cascade='s'):
        self.db.execute('CREATE TABLE conversation_summaries(conversation_id TEXT,status TEXT)')
        self.db.execute('INSERT INTO conversation_summaries VALUES(?,?)', ('s', 'IDLE'))
        self.db.commit()
        folder = self.path.parent / 'conversations'
        folder.mkdir()
        db = sqlite3.connect(folder / 's.db')
        try:
            db.execute('CREATE TABLE trajectory_meta(cascade_id TEXT)')
            db.execute('INSERT INTO trajectory_meta VALUES(?)', (cascade,))
            db.execute('CREATE TABLE gen_metadata(idx INTEGER PRIMARY KEY,data BLOB)')
            db.executemany('INSERT INTO gen_metadata VALUES(?,?)', enumerate(generations))
            # This mirror must not be summed a second time.
            db.execute('CREATE TABLE steps(idx INTEGER PRIMARY KEY,metadata BLOB)')
            db.executemany('INSERT INTO steps VALUES(?,?)', enumerate(generations))
            db.commit()
        finally:
            db.close()

    def test_antigravity_counters_cache_and_reasoning_are_not_double_counted(self):
        usage = self.ag_usage(cache_write=7, cache_read=50)
        self.ag_database([self.ag_generation(usage, retry=usage)])
        session = c.antigravity_sessions(self.path)[0]
        self.assertEqual(session['tokens']['total_tokens'], 187)
        self.assertEqual(session['tokens']['output_tokens'], 30)
        self.assertEqual(session['tokens']['reasoning_output_tokens'], 10)
        self.assertEqual(session['tokens']['cache_creation_input_tokens'], 7)
        self.assertEqual(session['tokens']['cache_read_input_tokens'], 50)
        self.assertEqual(session['usage_records'], 1)
        self.assertEqual(session['models'], ['test-model'])
        self.assertIsNone(session['started_at'])
        self.assertIsNone(session['ended_at'])

    def test_antigravity_recognized_cache_omission_is_protocol_zero(self):
        self.ag_database([self.ag_generation(self.ag_usage())])
        tokens = c.antigravity_sessions(self.path)[0]['tokens']
        self.assertEqual(tokens['cache_read_input_tokens'], 0)
        self.assertEqual(tokens['cache_creation_input_tokens'], 0)
        self.assertEqual(tokens['total_tokens'], 130)

    def test_antigravity_missing_required_counter_is_unknown(self):
        for required in ('input_tokens', 'output_tokens'):
            with self.subTest(required=required):
                with self.assertRaises(ValueError):
                    c.antigravity_generation(self.ag_generation(self.ag_usage(**{required: None})))

    def test_antigravity_inconsistent_output_is_unknown(self):
        self.ag_database([self.ag_generation(self.ag_usage(output_tokens=99))])
        self.assertIsNone(c.antigravity_sessions(self.path)[0]['tokens'])

    def test_antigravity_duplicate_responses_count_once(self):
        generation = self.ag_generation(self.ag_usage())
        self.ag_database([generation, generation])
        session = c.antigravity_sessions(self.path)[0]
        self.assertEqual(session['tokens']['total_tokens'], 130)
        self.assertEqual(session['usage_records'], 1)

    def test_antigravity_distinct_retry_is_counted(self):
        first = self.ag_usage()
        retry = self.ag_usage(input_tokens=50, response='response-2', bot='bot-2')
        self.ag_database([self.ag_generation(first, retry=retry)])
        session = c.antigravity_sessions(self.path)[0]
        self.assertEqual(session['tokens']['total_tokens'], 210)
        self.assertEqual(session['usage_records'], 2)

    def test_antigravity_retry_different_model_is_not_misattributed(self):
        retry = self.ag_usage(response='response-2', bot='bot-2') + self.proto(1, 1319)
        self.ag_database([self.ag_generation(self.ag_usage(), retry=retry)])
        session = c.antigravity_sessions(self.path)[0]
        self.assertEqual(session['tokens']['total_tokens'], 260)
        self.assertFalse(session['model_usage_attributable'])

    def test_antigravity_overflow_or_wrong_wire_never_becomes_zero(self):
        for extra in (self.proto(5, 2**64 - 1), self.proto(5, 'wrong-wire')):
            with self.subTest(extra=extra):
                with self.assertRaises(ValueError):
                    c.antigravity_generation(self.ag_generation(self.ag_usage() + extra))

    def test_antigravity_conflicting_duplicate_is_unknown(self):
        self.ag_database([self.ag_generation(self.ag_usage()),
                          self.ag_generation(self.ag_usage(input_tokens=101))])
        self.assertIsNone(c.antigravity_sessions(self.path)[0]['tokens'])

    def test_antigravity_internal_conversation_id_must_match(self):
        self.ag_database([self.ag_generation(self.ag_usage())], cascade='different-session')
        self.assertIsNone(c.antigravity_sessions(self.path)[0]['tokens'])

    def test_antigravity_bad_row_does_not_publish_partial_total(self):
        self.ag_database([self.ag_generation(self.ag_usage()), b'\x0a\x04\x80'])
        self.assertIsNone(c.antigravity_sessions(self.path)[0]['tokens'])

    def test_antigravity_repeated_envelopes_validate_each_frame(self):
        malformed = self.proto(1, b'\x08') + self.proto(1, b'\x01')
        with self.assertRaises(ValueError):
            c.antigravity_generation(malformed)

    def test_antigravity_missing_model_does_not_claim_model_attribution(self):
        self.ag_database([self.ag_generation(self.ag_usage(), model=None)])
        session = c.antigravity_sessions(self.path)[0]
        self.assertEqual(session['tokens']['total_tokens'], 130)
        self.assertFalse(session['model_usage_attributable'])
        self.assertEqual(session['models'], [])

    def test_antigravity_empty_generation_table_is_unknown_not_zero(self):
        self.ag_database([])
        self.assertIsNone(c.antigravity_sessions(self.path)[0]['tokens'])

    def test_missing_database_is_not_created(self):
        missing = self.path.parent / 'missing.db'
        with self.assertRaises(sqlite3.Error):
            c.science_sessions(missing)
        self.assertFalse(missing.exists())

    def test_connection_is_read_only(self):
        self.db.execute('CREATE TABLE probe(id TEXT)')
        self.db.commit()
        ro = c.readonly_db(self.path)
        try:
            with self.assertRaises(sqlite3.Error):
                ro.execute("INSERT INTO probe VALUES('forbidden')")
        finally:
            ro.close()


if __name__ == '__main__':
    unittest.main()
