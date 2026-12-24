"""Persistent, manually driven local preparation. No browser or submission calls."""
from contextlib import contextmanager
import fcntl
import os

PREPARATION_STAGES = ('Analysing', 'Generating Resume', 'Generating Cover Letter', 'Preparing Application')
REVIEW_STAGES = ('Awaiting Review', 'Approved', 'Ready to Apply', 'Application Page Opened', 'Submitted — Confirmed')
QUEUE_STATUSES = ('Queued', *PREPARATION_STAGES, *REVIEW_STAGES, 'Failed', 'Paused', 'Skipped')
_TRANSITIONS = {
    'Queued': ('Paused', 'Skipped'), 'Failed': ('Queued', 'Paused', 'Skipped'),
    'Paused': ('Queued', 'Skipped'), 'Skipped': ('Queued',),
    **{old: (new,) for old, new in zip(REVIEW_STAGES, REVIEW_STAGES[1:])},
}


class BusyQueue(ValueError):
    pass


class ApplicationQueue:
    def __init__(self, store):
        self.store = store

    @contextmanager
    def _exclusive_worker(self):
        lock = self.store.path.resolve().with_suffix('.queue.lock')
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BusyQueue('A local preparation is still running') from None
            yield
        finally:
            os.close(fd)

    def add(self, job_ids):
        with self.store._connection() as conn:
            return conn.executemany('INSERT OR IGNORE INTO application_queue(job_id) SELECT id FROM jobs WHERE id=?',
                                    ((i,) for i in set(job_ids))).rowcount

    def rows(self):
        with self.store._connection() as conn:
            return [dict(row) for row in conn.execute('SELECT * FROM application_queue ORDER BY priority DESC, created_at, job_id')]

    def priority(self, job_id, priority):
        if type(priority) is not int or not -1000 <= priority <= 1000:
            raise ValueError('Priority must be an integer from -1000 to 1000')
        with self.store._connection() as conn:
            return bool(conn.execute('UPDATE application_queue SET priority=?, updated_at=CURRENT_TIMESTAMP WHERE job_id=?',
                                     (priority, job_id)).rowcount)

    def remove(self, job_id):
        with self._exclusive_worker(), self.store._connection() as conn:
            return bool(conn.execute('DELETE FROM application_queue WHERE job_id=?', (job_id,)).rowcount)

    def options(self, status):
        return _TRANSITIONS.get(status, ())

    def change(self, job_id, status, *, confirmed=False):
        with self._exclusive_worker(), self.store._connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT status FROM application_queue WHERE job_id=?', (job_id,)).fetchone()
            if not row or status not in self.options(row['status']):
                raise ValueError('This queue transition is not allowed')
            if status in REVIEW_STAGES and confirmed is not True:
                raise ValueError('Confirm this action personally before recording it')
            if status == 'Submitted — Confirmed':
                from .application_tracker import check_submission_overlap

                check_submission_overlap(conn, job_id)
            conn.execute('UPDATE application_queue SET status=?, error=\'\', updated_at=CURRENT_TIMESTAMP WHERE job_id=?',
                         (status, job_id))

    def recover(self):
        """Only recover interrupted steps when no preparation worker holds the lock."""
        try:
            with self._exclusive_worker(), self.store._connection() as conn:
                return conn.execute(f'''UPDATE application_queue SET status='Failed', error='Interrupted; retry to continue',
                    updated_at=CURRENT_TIMESTAMP WHERE status IN ({','.join('?' for _ in PREPARATION_STAGES)})''',
                                    PREPARATION_STAGES).rowcount
        except BusyQueue:
            return 0

    def prepare(self, job_id, handlers):
        """Run one selected job with durable checkpoints and type-only error logging."""
        with self._exclusive_worker():
            with self.store._connection() as conn:
                row = conn.execute('SELECT status, completed_steps FROM application_queue WHERE job_id=?', (job_id,)).fetchone()
                if not row or row['status'] != 'Queued':
                    raise ValueError('Only a queued job can be prepared')
                conn.execute('UPDATE application_queue SET attempts=attempts+1 WHERE job_id=?', (job_id,))
                start = row['completed_steps']
            for index in range(start, len(PREPARATION_STAGES)):
                stage = PREPARATION_STAGES[index]
                self._checkpoint(job_id, stage, index)
                try:
                    handlers[stage](job_id)
                except Exception as exc:
                    self._checkpoint(job_id, 'Failed', index, f'{stage}: {type(exc).__name__}')
                    return 'Failed'
                next_status = PREPARATION_STAGES[index + 1] if index + 1 < len(PREPARATION_STAGES) else 'Awaiting Review'
                self._checkpoint(job_id, next_status, index + 1)
            return 'Awaiting Review'

    def _checkpoint(self, job_id, status, completed, error=''):
        with self.store._connection() as conn:
            conn.execute('''UPDATE application_queue SET status=?, completed_steps=?, error=?, updated_at=CURRENT_TIMESTAMP
                WHERE job_id=?''', (status, completed, error, job_id))
