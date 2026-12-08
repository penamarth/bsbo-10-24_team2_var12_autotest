import logging
from functools import partial
from threading import Event, Thread


logger = logging.getLogger(__name__)


class Runtime:
    def __init__(self, scheduler, runner):
        self.scheduler = scheduler
        self.runner = runner
        self.stop_event = Event()
        self.threads = []

    def __enter__(self):
        self.stop_event.clear()
        tasks = (
            ("scheduler", self.scheduler.tick),
            ("runner", partial(self.runner.run_next, stop_event=self.stop_event)),
        )
        for name, task in tasks:
            thread = Thread(target=self.loop, args=(name, task), name=name, daemon=True)
            self.threads.append(thread)
            thread.start()
        return self

    def __exit__(self, *_):
        self.stop_event.set()
        for thread in self.threads:
            thread.join()
        self.threads.clear()

    def loop(self, name, task):
        while not self.stop_event.is_set():
            try:
                if task():
                    continue
            except Exception:
                logger.exception("Сбой фоновой задачи %s", name)
            self.stop_event.wait(0.5)
