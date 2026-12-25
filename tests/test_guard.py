import unittest,sys,subprocess
sys.path.insert(0,'scripts')
import run

class GuardTest(unittest.TestCase):
    def test_classifier(self):
        for log,expected in [('AssertionError: site1.test/api/auth/login returned 401',True),('foreign marker',False),('AssertionError: site0.test/api/auth/login returned 403',False),('401',False)]:
            err=subprocess.CalledProcessError(1,['docker','start'],output=log)
            self.assertEqual(run.guard_login_failed(err),expected)

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

MESSAGE = 'AssertionError: site1.test/api/auth/login returned 401'

def failure(text=MESSAGE):
    return subprocess.CalledProcessError(1,['docker','start','-a','runner'],output=text)

class GuardRetry(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name)/'current-10-1'
        self.failed = self.dest.with_name(self.dest.name+'.failed-1')
        self.events = []

    def log(self,step,status,**data):
        self.events.append((step,status,data))

    def exercise(self, errors, expected_calls, error_type=None):
        def guard(path):
            path.mkdir(parents=True)
            error=next(errors)
            if error:
                raise error
        def trial(path,*args):
            (path/'ops.jsonl').write_text('test')
        def execute():
            run.run_point(self.dest,self.log,self.dest.name,10,'current',1,'full')
        with patch.object(run,'isolation',side_effect=guard) as check, \
             patch.object(run,'trial',side_effect=trial) as load, \
             patch.object(run,'trial_summary'):
            if error_type:
                with self.assertRaises(error_type):
                    execute()
                load.assert_not_called()
            else:
                execute()
                load.assert_called_once()
            self.assertEqual(check.call_count,expected_calls)

    def test_one_retry(self):
        self.exercise(iter([failure('notice\n'+MESSAGE+'\n401 !== 200'),None]),2)
        self.assertIn('401',(self.failed/'guard-error.txt').read_text())
        self.assertTrue((self.dest/'ops.jsonl.gz').is_file())
        self.assertEqual([(s,d['attempt']) for _,s,d in self.events],
                         [('start',1),('failed',1),('start',2),('complete',2)])

    def test_second_failure_stops(self):
        self.exercise(iter([failure(),failure()]),2,subprocess.CalledProcessError)
        for path in (self.dest,self.failed):
            self.assertTrue((path/'guard-error.txt').exists())
        self.assertEqual([s for _,s,_ in self.events],['start','failed','start','failed'])

    def test_other_failures_stop(self):
        self.exercise(iter([failure('foreign marker')]),1,subprocess.CalledProcessError)
        self.assertFalse(self.failed.exists())
        self.assertEqual([s for _,s,_ in self.events],['start','failed'])

    def test_different_command_or_exception(self):
        self.assertFalse(run.guard_login_failed(subprocess.CalledProcessError(1,['docker','rm'],output=MESSAGE)))
        self.assertFalse(run.guard_login_failed(RuntimeError(MESSAGE)))
        self.assertFalse(run.guard_login_failed(failure(MESSAGE+'0')))
        self.assertFalse(run.guard_login_failed(failure(MESSAGE+'\nforeign marker')))

    def test_multiple_error_headers(self):
        for other in ('Error: database connection lost', 'TypeError: unknown',
                      '  RangeError: unexpected', 'ERROR: database disconnected', MESSAGE):
            for text in (MESSAGE+'\n'+other, other+'\n'+MESSAGE):
                with self.subTest(text=text):
                    self.assertFalse(run.guard_login_failed(failure(text)))
