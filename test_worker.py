"""Offline mocked checks; these do not connect to AWS or PostgreSQL."""
import importlib.util
import sys
import types
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from pathlib import Path

# Allow logic-only tests when pg8000 isn't installed locally.
if importlib.util.find_spec('pg8000') is None:
    pg = types.ModuleType('pg8000')
    pg.dbapi = MagicMock()
    sys.modules['pg8000'] = pg
import worker

ORDER = {'user_id': '22222222-2222-4222-8222-222222222222',
         'request_id': '33333333-3333-4333-8333-333333333333',
         'event_id': '11111111-1111-4111-8111-111111111111', 'quantity': 2}

class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value
        @contextmanager
        def db():
            yield self.conn
        self.p = patch.object(worker, 'database', db)
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_confirm(self):
        self.cur.fetchone.side_effect = [(ORDER['request_id'],), (98,)]
        worker.process_order(ORDER)
        self.assertEqual(self.cur.execute.call_count, 3)
        self.assertEqual(self.cur.execute.call_args.args[1][0], 'confirmed')

    def test_duplicate(self):
        self.cur.fetchone.return_value = None
        worker.process_order(ORDER)
        self.assertEqual(self.cur.execute.call_count, 1)

    def test_reject(self):
        self.cur.fetchone.side_effect = [(ORDER['request_id'],), None]
        worker.process_order(ORDER)
        self.assertEqual(self.cur.execute.call_args.args[1][0], 'rejected')

    def test_lookup(self):
        self.cur.fetchone.return_value = (ORDER['event_id'], 2, 'confirmed')
        self.assertEqual(worker.get_order(ORDER)['status'], 'confirmed')
        self.assertEqual(self.cur.execute.call_args.args[1], (ORDER['user_id'], ORDER['request_id']))

    def test_lookup_missing(self):
        self.cur.fetchone.return_value = None
        self.assertIsNone(worker.get_order(ORDER))

    def test_invalid_quantity(self):
        with self.assertRaises(ValueError):
            worker.process_order({**ORDER, 'quantity': True})
        self.cur.execute.assert_not_called()

    def test_partial_failure(self):
        import json
        with patch.object(worker, 'process_order', side_effect=[None, RuntimeError('test failure')]):
            with self.assertLogs(worker.log, level='ERROR'):
                result = worker.handler({'Records': [{'messageId': i, 'body': json.dumps(ORDER)} for i in ['a','b']]}, None)
        self.assertEqual(result, {'batchItemFailures': [{'itemIdentifier': 'b'}]})

    def test_init(self):
        self.assertEqual(worker.init_handler({'action': 'initialize'}, None)['status'], 'initialized')
        self.assertEqual(self.cur.execute.call_count, 3)

if __name__ == '__main__':
    unittest.main()
