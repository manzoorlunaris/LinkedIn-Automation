from django.core.management.base import BaseCommand

from leads import llm, sources


class Command(BaseCommand):
    help = 'Check that the free job sources and the AI provider are reachable from this machine.'

    def handle(self, *args, **opts):
        for name, r in sources.check_sources().items():
            self.stdout.write(f"{'OK  ' if r['ok'] else 'FAIL'} {name}: {r['count']} results {r['error']}")
        self.stdout.write(f"AI: {llm.model_info()} ready={llm.ready()}")
