import time
from django.core.management.base import BaseCommand
from backend.cadence import tick
class Command(BaseCommand):
    help='Run the approval-only publishing scheduler. Start one worker.'
    def add_arguments(self,p):p.add_argument('--once',action='store_true')
    def handle(self,*args,**opts):
        while True:
            tick()
            if opts['once']:break
            time.sleep(20)
