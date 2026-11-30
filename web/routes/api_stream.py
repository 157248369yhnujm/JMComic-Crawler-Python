"""Server-sent events for download status and progress."""

import json
import queue
from threading import Event

from flask import Blueprint, Response, current_app

from download_manager import subscribe_progress

stream_bp = Blueprint('stream', __name__)


def _event(event_type, payload):
    return f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _generate_events(get_snapshot):
    pending = queue.Queue(maxsize=512)
    overflow = Event()

    def put(payload):
        try:
            pending.put_nowait(payload)
        except queue.Full:
            overflow.set()

    unsubscribe = subscribe_progress(put)
    try:
        yield _event('snapshot', {'tasks': get_snapshot()})
        while True:
            if overflow.is_set():
                overflow.clear()
                # Drain at most a queue's worth so producers cannot starve a snapshot.
                for _ in range(pending.maxsize):
                    try:
                        pending.get_nowait()
                    except queue.Empty:
                        break
                yield _event('snapshot', {'tasks': get_snapshot()})
                continue
            try:
                payload = pending.get(timeout=15)
            except queue.Empty:
                yield ': heartbeat\n\n'
                continue
            event_type = payload.get('type', 'progress')
            yield _event(event_type, {key: value for key, value in payload.items() if key != 'type'})
    finally:
        unsubscribe()


@stream_bp.route('/api/stream/downloads', methods=['GET'])
def stream_downloads():
    manager = current_app.config.get('download_manager')

    def get_snapshot():
        return [task.to_dict() for task in manager.list_tasks()] if manager is not None else []

    return Response(_generate_events(get_snapshot), mimetype='text/event-stream', headers={
        'Cache-Control': 'no-cache, no-transform',
        'X-Accel-Buffering': 'no',
        'Connection': 'keep-alive',
    })
