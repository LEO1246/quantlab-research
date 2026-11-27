"""Controller's independent synthetic full-flow rereview tests."""
import unittest
from decimal import Decimal as D

import core
import research_entry as app

DAYS = ['2025-01-02', '2025-01-03', '2025-01-06', '2025-01-07', '2025-01-08']
CONFIG = {'mode':'atomic_skip','position_budget':'1000','fee_rate':'0.0003','initial_cash':'10000','symbols':['A','B']}


def scenario(events=(), perturb=False):
    a=[1000,1500,1500,1500,1500]
    b=[1000,1000,1500,1600,1700]
    closes={d:{'A':a[i],'B':b[i]} for i,d in enumerate(DAYS)}
    opens={d:{'A':1000,'B':1000} for d in DAYS}
    adjusted={d:dict(row) for d,row in closes.items()}
    if perturb:
        opens[DAYS[-1]]={'A':2300,'B':3300}
        closes[DAYS[-1]]={'A':700,'B':2800}
        adjusted[DAYS[-1]]={'A':3200,'B':900}
        events=(*events,core.Event('B',DAYS[-1],False,False,'future synthetic halt','fixture'))
    raw=core.Track('raw','raw','fixture','v1','close')
    signal=core.Track('signal','back_adjusted','fixture','v1','close')
    return core.Dataset(DAYS,adjusted,closes,signal,raw,opens,
                        {(e.symbol,e.session):e for e in events},'assumed_open',('A','B'))


class ControllerRereview(unittest.TestCase):
    def test_buy_leg_blocked_then_full_switch_after_resumption(self):
        later=core.Event('B',DAYS[3],False,False,'late reopening','fixture',open_valid_at='later')
        days=app.simulate(CONFIG,scenario([later]))['days']
        self.assertEqual(days[2]['positions'],{'A':600})
        self.assertEqual(days[2]['cash'],D('9399.82'))
        self.assertEqual(days[3]['execution']['status'],'SKIPPED')
        self.assertEqual(days[3]['execution']['trades'],[])
        self.assertEqual(days[3]['positions'],{'A':600})
        self.assertEqual(days[3]['cash'],D('9399.82'))
        self.assertEqual([(t['side'],t['symbol'],t['qty']) for t in days[4]['execution']['trades']], [('SELL','A',600),('BUY','B',600)])
        self.assertEqual(days[4]['cash'],D('9399.46'))
        self.assertEqual(days[4]['positions'],{'B':600})

    def test_perturb_future_open_two_closes_and_state_after_real_trade(self):
        base=app.simulate(CONFIG,scenario())['days']
        altered=app.simulate(CONFIG,scenario(perturb=True))['days']
        self.assertTrue(base[2]['execution']['trades'])
        self.assertTrue(base[3]['execution']['trades'])
        self.assertEqual(base[:-1],altered[:-1])
        self.assertNotEqual(base[-1],altered[-1])
