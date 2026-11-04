"""Board rendering checks on synthetic collect JSON; nothing is written to disk."""
import importlib.machinery
import importlib.util
from html.parser import HTMLParser
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'board'
loader = importlib.machinery.SourceFileLoader('board_native', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
b = importlib.util.module_from_spec(spec)
loader.exec_module(b)


def s(app, sid, total, models=('m1',), start='2026-11-01T18:00:00Z', assoc='已关联', notes=()):
    return dict(app=app, session_id=sid, association=assoc, models=list(models),
                started_at=start, last_recorded_at=start, state='本轮执行结束',
                tokens=None if total is None else dict(total_tokens=total), notes=list(notes))


class Board(unittest.TestCase):
    def page(self, sessions, quota=None):
        return b.render(dict(generated_at='2026-11-01T18:00:00Z', sessions=sessions,
                             quota=quota or {}, issues=[]))

    def test_apps_never_summed(self):
        roll, _ = b.rollup([s('Codex', 'a', 100), s('Claude Code', 'b', 7)])
        day = {app: r['tokens'] for (_, app), r in roll['day'].items()}
        self.assertEqual(day, {'Codex': 100, 'Claude Code': 7})
        self.assertNotIn('107', self.page([s('Codex', 'a', 100), s('Claude Code', 'b', 7)]))

    def test_unknown_is_not_zero(self):
        roll, _ = b.rollup([s('Codex', 'a', None)])
        row = next(iter(roll['day'].values()))
        self.assertEqual((row['sessions'], row['known']), (1, 0))
        self.assertIn('未知', b.period_tables(roll))

    def test_multi_model_not_attributed(self):
        rows, multi = b.by_model([s('Codex', 'a', 50, models=('x', 'y')), s('Codex', 'b', 5, models=('x',))])
        self.assertEqual(rows[('Codex', 'x')]['tokens'], 5)
        self.assertEqual(multi[('Codex', '多模型')], 1)

    def test_undated_session_reported(self):
        _, undated = b.rollup([s('Codex', 'a', 5, start=None)])
        self.assertEqual(undated['Codex'], 1)

    def test_values_escaped(self):
        page = self.page([s('Codex', '<script>x</script>', 1, notes=('<b>n</b>',))])
        self.assertNotIn('<script>x', page)
        self.assertIn('&lt;script&gt;', page)

    def test_quota_unknown_and_read(self):
        page = self.page([], quota={'Codex': dict(status='已读取', observed_at='2026-11-01T18:00:00Z',
            windows=[dict(bucket='default', window='primary', remaining_percent=82,
                          window_minutes=300, resets_at=1793560000)]),
            'Claude Code': dict(status='未知', note='无入口')})
        self.assertIn('5 小时窗口', page)
        self.assertIn('剩余 82%', page)
        self.assertIn('无入口', page)

    def test_unknown_bars_are_not_zero(self):
        today = b.datetime.now().astimezone().isoformat()
        roll, _ = b.rollup([s('Codex', 'a', None, start=today)])
        html = b.bars(roll['day'], ['Codex'], days=2)
        self.assertIn('：未知', html)
        self.assertIn('：无记录', html)
        self.assertNotIn('：0', html)
        self.assertIn('已知峰值 <span class="unk">未知</span>', html)

    def test_confirmed_zero_bar_remains_zero(self):
        today = b.datetime.now().astimezone().isoformat()
        roll, _ = b.rollup([s('Codex', 'a', 0, start=today)])
        html = b.bars(roll['day'], ['Codex'], days=1)
        self.assertIn('：0', html)
        self.assertIn('已知峰值 0', html)

    def test_unassociated_usage_is_excluded(self):
        session = s('Codex', 'a', 123456789, assoc='无法关联')
        self.assertIsNone(b.total(session))
        self.assertNotIn('123,456,789', self.page([session]))
        rows, _ = b.by_model([session])
        self.assertEqual(rows[('Codex', 'm1')]['known'], 0)

    def test_source_and_coverage_are_visible_and_escaped(self):
        session = s('Codex', 'a', 1)
        session['coverage'] = '部分：样本'
        session['sources'] = [{'path': '/tmp/<script>bad</script>.jsonl', 'line': 12}]
        page = self.page([session])
        self.assertIn('部分：样本', page)
        self.assertIn('/tmp/&lt;script&gt;', page)
        self.assertNotIn('/tmp/<script>', page)
        self.assertIn('回查原记录', page)

    def test_cross_day_label_and_app_availability(self):
        session = s('Codex', 'a', 10, start='2026-09-01T12:00:00Z')
        session['last_recorded_at'] = '2026-11-01T12:00:00Z'
        page = b.render(dict(sessions=[session], apps=[dict(app='Grok', availability='未知',
                         dispatch='手动', note='<script>not executable</script>')]))
        self.assertIn('按会话开始日分组的累计用量', page)
        self.assertIn('不表示每天实际消耗', page)
        self.assertNotIn('近 30 天每日 token', page)
        self.assertIn('App 接入状态', page)
        self.assertIn('Grok', page)
        self.assertNotIn('<script>not executable', page)

    def test_desktop_surface_not_a_duplicate_usage_bucket(self):
        session = s('Claude Code', 'a', 10)
        session['surfaces'] = ['Claude Code', 'Claude 桌面 Code']
        page = b.render(dict(sessions=[session], apps=[dict(app='Claude 桌面 Code',
            availability='已关联', note='1 个原生 CLI 会话已关联并去重')]))
        self.assertIn('1 个原生 CLI 会话已关联并去重', page)
        self.assertIn('App 关联', page)
        self.assertNotIn('<b>Claude 桌面 Code</b>', page)
        self.assertIn('<b>Claude Code</b>', page)

    def test_partial_token_components_and_unconfirmed_report_visible(self):
        session = s('Claude Science', 'a', None)
        session['tokens'] = {'input_tokens': 25, 'aux_input_tokens': None, 'total_tokens': None}
        session['reported_tokens'] = {'total_tokens': 9999999, '<script>field</script>': 1}
        page = self.page([session])
        self.assertIsNone(b.total(session))
        self.assertIn('原始用量分项', page)
        self.assertIn('aux_input_tokens', page)
        self.assertIn('归属未确认，不计入统计', page)
        self.assertIn('9999999', page)
        self.assertNotIn('9,999,999', page)
        self.assertNotIn('<script>field', page)


    def test_only_valid_quota_is_featured_and_unknowns_are_folded(self):
        html = b.quota_cards({
            'Codex': dict(status='已读取', observed_at='2026-11-01T18:00:00Z',
                          windows=[dict(used_percent=18, window_minutes=300,
                                        resets_at='2026-11-01T20:00:00Z')]),
            'Claude Code': dict(status='未知', note='原入口未提供'),
            'Cursor': dict(status='未知', windows=[dict(remaining_percent=100)]),
        })
        self.assertEqual(html.count('class="card quota-card"'), 1)
        self.assertIn('剩余 82%', html)
        self.assertIn('已用 18%', html)
        self.assertIn('重置：' + b.when('2026-11-01T20:00:00Z'), html)
        self.assertIn('额度读取于 ' + b.when('2026-11-01T18:00:00Z'), html)
        self.assertIn('<details class="quota-unavailable">', html)
        self.assertIn('尚未读取的额度 · 2 个 App', html)
        self.assertNotIn('剩余 100%', html)

    def test_exhausted_window_remains_visible_with_source(self):
        html = b.quota_cards({'Codex': dict(status='已读取',
            source='Codex 原生 app-server stdio / account/rateLimits/read',
            observed_at='2026-11-01T18:00:00Z', windows=[
                dict(used_percent=100, remaining_percent=0, window_minutes=300),
                dict(used_percent=44, remaining_percent=56, window_minutes=10080)])})
        self.assertEqual(html.count('class="card quota-card"'), 1)
        self.assertIn('5 小时窗口', html)
        self.assertIn('7 天窗口', html)
        self.assertIn('剩余 0%', html)
        self.assertIn('已用 100%', html)
        self.assertIn('剩余 56%', html)
        self.assertIn('style="width:100.0%"', html)
        self.assertIn('Codex 原生 app-server stdio / account/rateLimits/read', html)
        self.assertNotIn('尚未读取的额度', html)

    def test_invalid_percentages_cannot_appear_as_quota(self):
        for value in (float('nan'), float('inf'), -1, 101, True, '82'):
            with self.subTest(value=value):
                html = b.quota_cards({'Codex': dict(status='已读取',
                    windows=[dict(remaining_percent=value)])})
                self.assertNotIn('class="card quota-card"', html)
                self.assertNotIn('style="width:', html)
                self.assertIn('尚未取得账户额度', html)

    def test_session_filters_preserve_literal_values_and_recent_order(self):
        class Tags(HTMLParser):
            def __init__(self):
                super().__init__()
                self.rows = []
                self.controls = []
            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                if tag == 'tr' and 'data-session-row' in values:
                    self.rows.append(values)
                if tag in ('input', 'select'):
                    self.controls.append(values)
        app = 'App "<name>'
        sid = 'ID " onmouseover="oops <script>'
        old = s(app, 'old', 1, start='2026-10-01T12:00:00Z')
        new = s(app, sid, 1, models=('MODEL "<new>',))
        page = self.page([old, new])
        parsed = Tags()
        parsed.feed(page)
        self.assertEqual(len(parsed.rows), 2)
        self.assertEqual(parsed.rows[0]['data-app'], app)
        self.assertEqual(parsed.rows[0]['data-search'], (sid + ' MODEL "<new>').lower())
        self.assertEqual(set(parsed.rows[0]), {'data-session-row', 'data-app', 'data-search'})
        self.assertEqual(parsed.rows[1]['data-search'], 'old m1')
        self.assertEqual({c['id'] for c in parsed.controls},
                         {'session-app', 'session-search', 'session-limit'})
        self.assertNotIn('<script>\"', page)

    def test_page_prioritizes_account_quota_then_tokens_then_sessions(self):
        page = self.page([s('Codex', 'a', 1)])
        self.assertLess(page.index('id="quota-title"'), page.index('id="tokens-title"'))
        self.assertLess(page.index('id="sessions-title"'), page.index('用量趋势与分组统计'))
        self.assertIn('双击 <code>打开Agent看板.command</code>', page)
        self.assertIn('浏览器刷新只重读已有页面，不会重新采集', page)
        self.assertNotIn('<script src=', page)
        self.assertNotIn('<link ', page)

    def test_provider_tabs_cover_catalog_and_quota_with_safe_ids(self):
        class Tags(HTMLParser):
            def __init__(self):
                super().__init__()
                self.tabs, self.panels = [], []
            def handle_starttag(self, tag, attrs):
                a = dict(attrs)
                if a.get('role') == 'tab': self.tabs.append(a)
                if a.get('role') == 'tabpanel': self.panels.append(a)
        malicious = 'App "<script>alert(1)</script>'
        html = b.provider_panel(dict(apps=[dict(app='Grok'), dict(app='Cursor'),
            dict(app=malicious)], quota={'Gemini': dict(status='未知'),
            'Codex': dict(status='未知')}), [s('Claude Code', 'x', 9)])
        tags = Tags()
        tags.feed(html)
        self.assertEqual(len(tags.tabs), 6)
        self.assertEqual(len(tags.panels), 6)
        for i, (tab, panel) in enumerate(zip(tags.tabs, tags.panels)):
            self.assertEqual(tab['aria-controls'], panel['id'])
            self.assertEqual(panel['aria-labelledby'], tab['id'])
            self.assertEqual(tab['aria-selected'], 'true' if i == 0 else 'false')
            self.assertEqual(tab['tabindex'], '0' if i == 0 else '-1')
            self.assertEqual('hidden' in panel, i != 0)
        self.assertLess(html.index('>Codex</span>'), html.index('>Claude Code</span>'))
        self.assertLess(html.index('>Claude Code</span>'), html.index('>Cursor</span>'))
        self.assertNotIn('<script>alert', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn('data-show-sessions="App &quot;&lt;script&gt;', html)

    def test_provider_unknown_has_no_synthetic_meter_or_cost(self):
        html = b.provider_panel(dict(quota={'Claude Code': dict(status='未知',
            note='未返回额度 <script>x</script>', windows=[dict(remaining_percent=100)])}),
            [s('Claude Code', 'x', None)])
        self.assertNotIn('role="meter"', html)
        self.assertNotIn('剩余 100%', html)
        self.assertIn('额度未知', html)
        self.assertIn('未返回额度 &lt;script&gt;', html)
        self.assertIn('class="usage-number"><span class="unk">未知</span>', html)
        self.assertNotIn('$', html)

    def test_provider_keeps_real_zero_and_partial_usage_separate(self):
        html = b.provider_panel(dict(quota={'Codex': dict(status='已读取',
            windows=[dict(used_percent=100, remaining_percent=0, window_minutes=300)])}),
            [s('Codex', 'a', 0), s('Codex', 'b', None), s('Codex', 'c', 200, assoc='无法关联')])
        self.assertIn('剩余 0%', html)
        self.assertIn('class="usage-number">0</div>', html)
        self.assertIn('<b>1 / 3</b>', html)
        self.assertNotIn('>200<', html)
        self.assertIn('aria-valuenow="100"', html)

    def test_desktop_provider_does_not_duplicate_code_usage(self):
        html = b.provider_panel(dict(apps=[dict(app='Claude 桌面 Code')]),
            [s('Claude Code', 'a', 12345)])
        self.assertEqual(html.count('12,345'), 1)
        self.assertIn('与 Claude Code 共用原会话记录', html)


if __name__ == '__main__':
    unittest.main()
