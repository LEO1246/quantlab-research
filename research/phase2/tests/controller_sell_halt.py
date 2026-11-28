"""Independent four-symbol full CLI proof: synthetic only."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

base=Path(sys.argv[1]).resolve()
weeks=[['2025-01-06','2025-01-09','2025-01-10'],['2025-01-13','2025-01-16','2025-01-17'],['2025-01-20','2025-01-21','2025-01-22','2025-01-24']]
dates=sum(weeks,[])
with tempfile.TemporaryDirectory(dir=base) as tmp:
    import hashlib
    root=Path(tmp)
    data=root/'data.json'
    rows=[]
    for d in dates:
        for s in 'ABCD':
            if s=='A' and d==weeks[2][0]: continue
            c=2000 if (d,s) in [(weeks[1][-1],'C'),(weeks[1][-1],'D')] else 1000
            rows.append(dict(symbol=s,session=d,open_milli=1000,close_milli=c))
    data.write_text(json.dumps(dict(sessions=dates,rows=rows)),encoding='utf-8')
    track=dict(name='x',kind='raw',source='synthetic',snapshot_version='v1',available_at='close')
    cfg=dict(schema='phase2-multi-etf/config/v1', symbols=list('ABCD'), mode='per_symbol',initial_cash='100000',portfolio_budget='10000',per_symbol_budget='5000',fee_rate='0.0003',default_direction_state='assumed_open',calendar=dates,window=dict(first=dates[0],last=dates[-1]),tracks=dict(signal=track,execution=track),data=dict(kind='json',path=str(data)),expected=dict(data_sha256=hashlib.sha256(data.read_bytes()).hexdigest()),events=[dict(symbol='A',session=weeks[2][0],can_buy=False,can_sell=False,reason='synthetic halt',basis='synthetic',open_valid_at='session_open',missing_bar=True,stale_ok=True),dict(symbol='A',session=weeks[2][1],can_buy=False,can_sell=False,reason='synthetic late resume',basis='synthetic',open_valid_at='later')])
    conf=root/'config.json'; conf.write_text(json.dumps(cfg),encoding='utf-8')
    out=root/'out'
    r=subprocess.run([sys.executable,'-B',str(base/'phase2_entry.py'),'--config',str(conf),'--out',str(out)],cwd=base,capture_output=True)
    if r.returncode: raise RuntimeError(r.stderr.decode(errors='replace'))
    ledger=json.loads((out/'ledger.json').read_bytes())
    days={d['session']:d for d in ledger['plans']['rotation']['days']}
    def legs(day): return [(x['side'],x['symbol'],x['qty'],x['fee']) for x in days[day]['execution']['trades']]
    halt,late,open_again=weeks[2][:3]
    assert legs(weeks[1][0])==[('BUY','A',5000,'1.50'),('BUY','B',5000,'1.50')]
    assert legs(halt)==[('SELL','B',5000,'1.50'),('BUY','C',2500,'0.75'),('BUY','D',2500,'0.75')]
    assert days[halt]['positions']=={'A':5000,'C':2500,'D':2500}
    assert days[halt]['cash']=='89994.00' and days[halt]['nav']=='99994.00'
    assert days[halt]['locked_exposure']=='5000.00' or days[halt]['locked_exposure']=='5000'
    assert not legs(late) and days[late]['cash']=='89994.00'
    assert legs(open_again)==[('SELL','A',5000,'1.50')]
    assert days[open_again]['positions']=={'C':2500,'D':2500}
    assert days[open_again]['cash']=='94992.50' and days[open_again]['nav']=='99992.50'
    for day, reason in ((halt,'synthetic halt'),(late,'synthetic late resume')):
        assert any('A' in line and reason in line for line in ledger['reasons'][day]), (day,ledger['reasons'][day])
    print('Full CLI 4-symbol halt, allocation, reopening, fees, cash and report reasons: OK')
