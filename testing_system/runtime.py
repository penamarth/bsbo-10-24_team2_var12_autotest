import logging
from threading import Event, Thread


logger = logging.getLogger(__name__)


class Runtime:
    def __init__(self, scheduler, runner):
        self.scheduler = scheduler
        self.runner = runner
        self.stop_event = Event()
        self.threads = []

    def __enter__(self):
        for name, task in (("scheduler", self.scheduler.tick), ("runner", self.runner.run_next)):
            thread = Thread(target=self.loop, args=(task,), name=name, daemon=True)
            self.threads.append(thread)
            thread.start()
        return self

    def __exit__(self, *_):
        self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=2)

    def loop(self, task):
        while not self.stop_event.is_set():
            try:
                if task():
                    continue
            except Exception:
                logger.exception("Сбой фоновой задачи %s", task.__name__)
            self.stop_event.wait(0.5)
