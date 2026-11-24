"""Request-local context; never mutate process environment for a caller."""
from contextvars import ContextVar

CURRENT = ContextVar('pharos_request', default=None)


class ReviewPending(Exception):
    def __init__(self, task):
        self.task = task
        super().__init__('Independent review is pending: ' + task['task_id'])
