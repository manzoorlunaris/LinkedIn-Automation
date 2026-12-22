import time
from django.core.management.base import BaseCommand
from backend.cadence import tick


class Command(BaseCommand):
    help = 'Run the scheduler: scheduled and recurring LinkedIn posts, the automatic lead search and the draft waiting list. Start one worker.'

    def add_arguments(self, p):
        p.add_argument('--once', action='store_true')

    def handle(self, *args, **opts):
        auto_tick = heartbeat = None
        try:
            from leads.pipeline import auto_tick, heartbeat, recover_stuck
            recover_stuck(0)            # nothing runs in a fresh process: put back anything a crash left half done
        except Exception as e:
            print('leads recovery failed:', type(e).__name__, str(e)[:200], flush=True)
        print('Scheduler started. Press Ctrl+C to stop.', flush=True)

        def beat():                     # lets the app show "Scheduler running"
            if heartbeat:
                try:
                    heartbeat()
                except Exception:
                    pass
        while True:
            beat()
            try:
                tick()
            except Exception as e:      # one bad project must never stop the scheduler
                print('LinkedIn tick failed:', type(e).__name__, str(e)[:200], flush=True)
            beat()
            if auto_tick:
                try:
                    auto_tick(background=not opts['once'])
                except Exception as e:  # lead search problems must never stop LinkedIn publishing
                    print('leads auto search failed:', type(e).__name__, str(e)[:200], flush=True)
            if opts['once']:
                break
            time.sleep(20)
