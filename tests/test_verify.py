import unittest,sys
sys.path.insert(0,'scripts')
from verify import validate
class Negative(unittest.TestCase):
    def test_loss(self):
        for error in ('timeout','foreign','crash',None):
            with self.assertRaises((ValueError,AssertionError)):
                validate([{'kind':'op','ok':not error,'error':error},{'kind':'result','ok':True}],10,'smoke')


def smoke_log():
    """One site, ten clients, 156 operations in an otherwise valid attempt."""
    rows = []
    serial = client = page = 0
    now = 0
    for phase in ('first','idle1','connect','warm','normal','peak','idle2','reopen'):
        def emit(kind, **fields):
            rows.append(dict(kind=kind, phase=phase, at=now, **fields))

        emit('phase', event='start')
        if phase == 'connect':
            for j in range(10):
                emit('connect', client=j, site=0, ok=True, error=None, durationUs=1)
        count = {'first':1, 'warm':20, 'normal':20, 'peak':100, 'reopen':1}.get(phase,0)
        for i in range(count):
            planned = i * (1_000_000 // count)
            for protocol in (['http','ws'] if count > 1 and i % 10 == 0 else ['http']):
                serial += 1
                http = protocol == 'http'
                emit('op', protocol=protocol, id=serial, site=0, status=200 if http else None,
                     expected='SITE_0_END', marker='SITE_0_END', ok=True, error=None,
                     durationUs=i+1, inWindow=True, plannedUs=planned, startUs=planned, lagUs=0,
                     client=client%10, page=page%100 if count>1 else 0)
                if not http:
                    client += 1
                elif count>1:
                    page += 1
        now += 1000
        emit('phase', event='end', durationUs=1_000_000)
    rows.append(dict(kind='result', planned=serial, completed=serial, skipped=0, errors=0,
                     foreign=False, ok=True, at=now, phase='all'))
    return rows


class LogChecks(unittest.TestCase):
    def test_rank(self):
        metrics = validate(smoke_log(), 1, 'smoke')
        self.assertEqual(metrics['operations'],156)
        peak = metrics['phases']['peak']['http']
        self.assertEqual((peak['p50Us'],peak['p95Us']),(50,95))

    def test_corruption_despite_success_counters(self):
        for change in ({'marker':'SITE_10_END'}, {'durationUs':5000001}, {'error':'timeout'},
                       {'status':500}, {'id':2}, {'site':1}):
            rows = smoke_log()
            rows[1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate(rows,1,'smoke')

    def test_missing_operation_and_crash(self):
        rows = smoke_log()
        with self.assertRaisesRegex(ValueError,'count'):
            validate(rows[:1]+rows[2:],1,'smoke')
        with self.assertRaisesRegex(ValueError,'missing final result'):
            validate(rows[:-1],1,'smoke')

    def test_window_threshold(self):
        rows = smoke_log()
        peak = [r for r in rows if r.get('protocol') == 'http' and r['phase'] == 'peak']
        for r in peak[-2:]:
            r.update(inWindow=False,startUs=1_000_000,lagUs=1_000_000-r['plannedUs'])
        with self.assertRaisesRegex(ValueError,'missed window'):
            validate(rows,1,'smoke')
        peak[-2].update(inWindow=True,startUs=peak[-2]['plannedUs'],lagUs=0)
        validate(rows,1,'smoke')
