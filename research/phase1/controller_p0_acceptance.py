"""Controller probes: synthetic inputs only. Pass candidate directory as argument."""
import json
import sys
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

root=Path(sys.argv.pop(1)).resolve()
sys.path.insert(0,str(root))
import core
import research_entry as app

DATES=['2025-01-02','2025-01-03','2025-01-06']

def save(path, obj):
    path.write_text(json.dumps(obj),encoding='utf-8')


def config(folder, dates=DATES, price=1000, budget='1000'):
    data=folder/'data.json'
    save(data,{'sessions':dates,'rows':[{'symbol':s,'session':d,'open_milli':price,'close_milli':price} for d in dates for s in ('A','B')]})
    track={'name':'test','kind':'raw','source':'synthetic','snapshot_version':'v1','available_at':'close'}
    result={'schema':app.SCHEMA_VERSION,'symbols':['A','B'],'mode':'atomic_skip','initial_cash':'10000','position_budget':budget,'fee_rate':'0.0003','default_direction_state':'assumed_open','tracks':{'execution':track,'signal':dict(track)},'window':{'first':dates[0],'last':dates[-1]}, 'data':{'kind':'json','path':str(data)},'expected':{'data_sha256':app.sha256_file(data)},'events':[]}
    return result


class ControllerAcceptance(unittest.TestCase):
    def isolate(self):
        td=tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(td.cleanup)
        return Path(td.name)

    def run_cfg(self, folder, cfg):
        p=folder/'config.json'
        save(p,cfg)
        return app.run(p,folder/'out')

    def test_bad_shape_is_rejected_and_logged(self):
        folder=self.isolate()
        with self.assertRaises(app.ConfigError):
            self.run_cfg(folder,[])
        receipt=json.loads((folder/'out/receipt.json').read_bytes())
        self.assertEqual(receipt['status'],'rejected')
        self.assertFalse((folder/'out/ledger.json').exists())
        self.assertFalse((folder/'out/report.md').exists())

    def test_boolean_rejects_for_direction_flag(self):
        folder=self.isolate()
        cfg=config(folder)
        cfg['events']=[dict(symbol='A',session=DATES[1],can_buy='yes',can_sell=True,reason='synthetic',basis='synthetic',open_valid_at='session_open')]
        with self.assertRaisesRegex(app.ConfigError,'booleans'):
            self.run_cfg(folder,cfg)
        self.assertTrue((folder/'out/receipt.json').is_file())

    def test_short_window_omits_each_buyhold(self):
        folder=self.isolate()
        res=self.run_cfg(folder,config(folder,DATES[:1]))
        self.assertEqual(res['results']['omitted_benchmarks'],{'hold_A':'SHORT_WINDOW','hold_B':'SHORT_WINDOW'})

    def test_missing_sizing_price_omission_is_explicit(self):
        folder=self.isolate()
        cfg=config(folder)
        path=folder/'data.json'
        raw=json.loads(path.read_bytes())
        raw['rows']=[r for r in raw['rows'] if (r['symbol'],r['session'])!=('A',DATES[1])]
        save(path,raw)
        cfg['expected']['data_sha256']=app.sha256_file(path)
        cfg['events']=[dict(symbol='A',session=DATES[1],can_buy=False,can_sell=False,reason='synthetic',basis='synthetic',open_valid_at='session_open',missing_bar=True,stale_ok=True)]
        res=self.run_cfg(folder,cfg)
        self.assertEqual(res['results']['omitted_benchmarks']['hold_A'],'NO_SIZING_CLOSE')

    def test_full_day_double_block_with_bars_excluded_at_both_ends(self):
        folder=self.isolate()
        cfg=config(folder)
        cfg['events']=[dict(symbol='A',session=DATES[1],can_buy=False,can_sell=False,reason='synthetic halt',basis='synthetic',open_valid_at='session_open',missing_bar=False)]
        ds=app.load_dataset(cfg)
        self.assertEqual([row['ranking'] for row in app.signals_for(ds)],[[],['B'],['B']])

    def test_direct_event_overrides_are_fail_closed(self):
        folder=self.isolate()
        ds=app.load_dataset(config(folder))
        for d, later, missing in [(DATES[1],True,False),(DATES[2],False,True)]:
            ds.events[('A',d)]=core.Event('A',d,True,True,'synthetic','synthetic',open_valid_at='later' if later else 'session_open',missing_bar=missing)
            self.assertFalse(ds.can_buy('A',d)[0])
            self.assertFalse(ds.can_sell('A',d)[0])

    def test_decimal_sizing_and_invalid_values_in_core(self):
        self.assertEqual(core.shares_for(1001,D('100.10')),100)
        self.assertEqual(core.shares_for(1001,D('100.09')),0)
        for budget, lot in ((D('-1'),100),(D('NaN'),100),(D('100'),0),(D('100'),True)):
            with self.assertRaises((app.ConfigError,core.P0)):
                core.shares_for(1000,budget,lot)


    def test_declared_sizing_budget_does_not_spend_on_fees(self):
        folder=self.isolate()
        ds=app.load_dataset(config(folder))
        book=core.Book(D('1000'))
        r=core.execute(book,{'B':100},DATES[1],ds,'per_symbol',D('0.0003'),position_budget=D('100'))
        self.assertEqual(len(r['trades']),1)
        self.assertEqual(book.cash,D('899.97'))

    def test_kept_position_uses_preopen_mark_not_today_close(self):
        folder=self.isolate()
        ds=app.load_dataset(config(folder))
        def replay(cl):
            ds.execution[DATES[1]]['A']=cl
            book=core.Book(D('1000'))
            book.add('A',100,DATES[0])
            r=core.execute(book,{'A':100,'B':100},DATES[1],ds,'per_symbol',D(0),position_budget=D('210'))
            return len(r['trades']),book.cash
        self.assertEqual(replay(1000),(1,D('900')))
        self.assertEqual(replay(3000),(1,D('900')))

    def test_retained_sellable_portion_is_not_erased_by_partial_lock(self):
        folder=self.isolate()
        ds=app.load_dataset(config(folder))
        book=core.Book(D('1000'))
        book.add('A',100,DATES[0]); book.add('A',100,DATES[1])
        r=core.execute(book,{'A':200,'B':100},DATES[1],ds,'per_symbol',D(0),position_budget=D('250'))
        self.assertEqual(core.locked_exposure(book,ds,DATES[1],r['locked']),D('100'))
        self.assertFalse(r['trades'])
        self.assertEqual(book.cash,D('1000'))

    def test_atomic_locks_report_but_dont_block_an_unchanged_leg(self):
        folder=self.isolate()
        ds=app.load_dataset(config(folder))
        ds.events[('A',DATES[1])]=core.Event('A',DATES[1],False,False,'synthetic','synthetic')
        book=core.Book(D('1000'))
        book.add('A',100,DATES[0])
        r=core.execute(book,{'A':100,'B':100},DATES[1],ds,'atomic_skip',D(0),position_budget=D('1000'))
        self.assertEqual(r['status'],'EXECUTED')
        self.assertEqual(book.snapshot(),{'A':100,'B':100})
        self.assertEqual({x['symbol'] for x in r['locked']},{'A'})

    def test_malformed_inner_config_is_rejected_and_logged(self):
        folder=self.isolate()
        cfg=config(folder)
        cfg['data']=[]
        with self.assertRaises(app.ConfigError):
            self.run_cfg(folder,cfg)
        receipt=json.loads((folder/'out/receipt.json').read_bytes())
        self.assertEqual(receipt['status'],'rejected')
        self.assertFalse((folder/'out/ledger.json').exists())

    def test_invalid_config_numeric_is_rejected_with_receipt(self):
        for key,val in (('fee_rate','1'),('initial_cash','0'),('position_budget','-1')):
            folder=self.isolate()
            cfg=config(folder)
            cfg[key]=val
            with self.subTest(key=key):
                with self.assertRaises(app.ConfigError):
                    self.run_cfg(folder,cfg)
                self.assertTrue((folder/'out/receipt.json').is_file())

    def test_adjusted_outside_window_rejects_before_decision_lookup(self):
        folder=self.isolate()
        cfg=config(folder)
        cfg['tracks']['signal']['kind']='back_adjusted'
        path=folder/'signal.json'
        save(path,{'rows':[dict(symbol='A',session='2030-01-03',close_milli=1000,available_at='2025-01-02T15:00:00+08:00')]})
        cfg['data']['signal_path']=str(path)
        cfg['expected']['signal_sha256']=app.sha256_file(path)
        cfg['signal_decision']={'time_of_day':'15:00:00','utc_offset':'+08:00'}
        with self.assertRaisesRegex(app.ConfigError,'(?i)outside|undeclared|calendar|grid'):
            self.run_cfg(folder,cfg)
        self.assertTrue((folder/'out/receipt.json').is_file())


    def test_fully_locked_holding_is_not_counted_twice(self):
        folder=self.isolate()
        ds=app.load_dataset(config(folder))
        ds.events[('A',DATES[1])]=core.Event('A',DATES[1],False,False,'synthetic','synthetic')
        book=core.Book(D('500')); book.add('A',100,DATES[0])
        r=core.execute(book,{'A':100,'B':100},DATES[1],ds,'per_symbol',D(0),position_budget=D('210'))
        self.assertEqual(len(r['trades']),1)
        self.assertEqual(book.cash,D('400'))
        self.assertEqual(core.locked_exposure(book,ds,DATES[1],r['locked']),D('100'))

    def test_rejected_sell_leaves_real_unsold_exposure(self):
        folder=self.isolate()
        ds=app.load_dataset(config(folder))
        book=core.Book(D('500')); book.add('A',100,DATES[0]); book.add('A',100,DATES[1])
        r=core.execute(book,{'B':100},DATES[1],ds,'per_symbol',D(0),position_budget=D('250'))
        self.assertEqual([row['symbol'] for row in r['locked']], ['A'])
        self.assertEqual(core.locked_exposure(book,ds,DATES[1],r['locked']),D('100'))
        self.assertFalse(r['trades'])
        self.assertEqual(book.snapshot(),{'A':200})
        self.assertEqual(book.cash,D('500'))

    def test_non_utf8_input_becomes_config_error_with_receipt(self):
        folder=self.isolate()
        cfg=config(folder)
        price_file=folder/'data.json'
        price_file.write_bytes(b'\xff\xfe\x00')
        cfg['expected']['data_sha256']=app.sha256_file(price_file)
        with self.assertRaises(app.ConfigError):
            self.run_cfg(folder,cfg)
        self.assertTrue((folder/'out/receipt.json').is_file())
        self.assertFalse((folder/'out/report.md').exists())

    def test_hashed_non_sqlite_bytes_fail_with_receipt(self):
        folder=self.isolate()
        cfg=config(folder)
        database=folder/'daily.sqlite3'
        database.write_bytes(b'not a sqlite data file')
        sessions=folder/'sessions.json'; save(sessions,DATES)
        cfg['data']={'kind':'sqlite','path':str(database),'sessions_file':str(sessions)}
        cfg['expected']={'data_sha256':app.sha256_file(database),'sessions_sha256':app.sha256_file(sessions)}
        with self.assertRaises(app.ConfigError):
            self.run_cfg(folder,cfg)
        self.assertTrue((folder/'out/receipt.json').is_file())
        self.assertFalse((folder/'out/report.md').exists())


if __name__=='__main__':
    unittest.main()
