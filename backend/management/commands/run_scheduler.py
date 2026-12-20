import time
from django.core.management.base import BaseCommand
from backend.cadence import tick
class Command(BaseCommand):
    help='Run the approval-only publishing scheduler. Start one worker.'
    def add_arguments(self,p):p.add_argument('--once',action='store_true')
    def handle(self,*args,**opts):
        while True:
            tick()
            try:
                from leads.pipeline import auto_tick
                auto_tick()
            except Exception as e:  # lead search problems must never stop LinkedIn publishing
                print('leads auto search failed:', type(e).__name__)
            if opts['once']:break
            time.sleep(20)
