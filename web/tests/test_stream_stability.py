import unittest

from isolated_web import isolated_app
from download_manager import DownloadTask, _emit_event, _progress_subscribers
from routes.api_stream import _generate_events


class StreamStabilityTest(unittest.TestCase):
    def test_all_subscribers_receive_the_same_event_type(self):
        first, second = _generate_events(lambda: []), _generate_events(lambda: [])
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        next(first)
        next(second)
        _emit_event(DownloadTask('fixture', 'album', '123'), 'status')
        self.assertTrue(next(first).startswith('event: status'))
        self.assertTrue(next(second).startswith('event: status'))

    def test_disconnect_after_snapshot_removes_subscriber(self):
        before = len(_progress_subscribers)
        stream = _generate_events(lambda: [])
        next(stream)
        stream.close()
        self.assertEqual(len(_progress_subscribers), before)

    def test_subscription_exists_before_collecting_snapshot(self):
        task = DownloadTask('fixture', 'album', '123')
        def snapshot():
            _emit_event(task, 'status')
            return []
        stream = _generate_events(snapshot)
        self.addCleanup(stream.close)
        self.assertTrue(next(stream).startswith('event: snapshot'))
        self.assertTrue(next(stream).startswith('event: status'))

    def test_event_envelope_is_preserved(self):
        with isolated_app() as fixture:
            response = fixture.client.get('/api/stream/downloads', buffered=False)
            try:
                self.assertEqual(response.mimetype, 'text/event-stream')
                self.assertIn(b'"tasks": []', next(response.response))
            finally:
                response.close()

    def test_overflow_resynchronizes_a_slow_subscriber(self):
        task = DownloadTask('fixture', 'album', '123')
        stream = _generate_events(lambda: [task.to_dict()])
        self.addCleanup(stream.close)
        next(stream)
        for _ in range(513):
            _emit_event(task, 'progress')
        task.status = 'completed'
        update = next(stream)
        self.assertTrue(update.startswith('event: snapshot'))
        self.assertIn('"status": "completed"', update)
